"""Item states and the only code allowed to change them.

Every change goes through :func:`transition`, which checks it against ``ALLOWED`` and logs an
``events`` row. ``recover_stale`` runs at start-up and rewinds items a crash left mid-step.
"""

from __future__ import annotations

import enum
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Event, Item


class State(str, enum.Enum):
    DETECTED = "DETECTED"
    GROUPED = "GROUPED"
    ENRICHING = "ENRICHING"
    DESCRIBING = "DESCRIBING"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    READY = "READY"
    APPROVED = "APPROVED"
    PUBLISHING = "PUBLISHING"
    DRAFTED = "DRAFTED"
    PUBLISHED = "PUBLISHED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    PAUSED = "PAUSED"


S = State

#: Steps a worker is in the middle of. A crash can leave an item there.
TRANSIENT = frozenset({S.ENRICHING, S.DESCRIBING, S.PUBLISHING})

#: Where nothing more happens without a human.
TERMINAL = frozenset({S.PUBLISHED, S.REJECTED})

ALLOWED: dict[State, frozenset[State]] = {
    S.DETECTED: frozenset({S.GROUPED, S.NEEDS_REVIEW, S.FAILED, S.REJECTED}),
    S.GROUPED: frozenset({S.ENRICHING, S.NEEDS_REVIEW, S.FAILED, S.REJECTED}),
    S.ENRICHING: frozenset({S.DESCRIBING, S.GROUPED, S.NEEDS_REVIEW, S.FAILED}),
    S.DESCRIBING: frozenset({S.READY, S.NEEDS_REVIEW, S.GROUPED, S.FAILED}),
    # the human fixes what was missing and approves directly, or asks for a new preparation
    S.NEEDS_REVIEW: frozenset({S.READY, S.APPROVED, S.GROUPED, S.REJECTED}),
    S.READY: frozenset({S.APPROVED, S.NEEDS_REVIEW, S.GROUPED, S.REJECTED}),
    # an approval can be withdrawn until the worker picks the item up (the undo window)
    S.APPROVED: frozenset({S.PUBLISHING, S.READY, S.NEEDS_REVIEW, S.REJECTED}),
    S.PUBLISHING: frozenset({S.DRAFTED, S.PUBLISHED, S.APPROVED, S.FAILED}),
    S.DRAFTED: frozenset({S.PUBLISHING, S.REJECTED}),
    S.PUBLISHED: frozenset(),
    S.FAILED: frozenset({S.GROUPED, S.NEEDS_REVIEW, S.APPROVED, S.REJECTED}),
    S.REJECTED: frozenset({S.NEEDS_REVIEW}),
    S.PAUSED: frozenset(),  # leaves only through resume(), back to where it was
}


class TransitionError(ValueError):
    pass


def can_transition(src: State, dst: State) -> bool:
    if dst is S.PAUSED:
        return src not in TERMINAL and src is not S.PAUSED
    return dst in ALLOWED[src]


def _log(s: Session, item: Item, kind: str, src: str | None, dst: str | None, detail: dict[str, Any]) -> None:
    s.add(Event(item_id=item.id, kind=kind, from_state=src, to_state=dst, detail=detail))


def transition(s: Session, item: Item, dst: State, *, reason: str | None = None,
               detail: dict[str, Any] | None = None) -> None:
    """Move ``item`` to ``dst`` or raise :class:`TransitionError`. ``reason`` is required for FAILED."""
    src = State(item.state)
    if not can_transition(src, dst):
        raise TransitionError(f"item {item.id}: {src.value} -> {dst.value} is not allowed")
    if dst is S.FAILED and not reason:
        raise TransitionError("FAILED needs a readable reason")
    if dst is S.PAUSED:
        item.prev_state = src.value
    item.state = dst.value
    item.fail_reason = reason if dst is S.FAILED else None
    _log(s, item, "transition", src.value, dst.value, {**(detail or {}), **({"reason": reason} if reason else {})})


def resume(s: Session, item: Item) -> None:
    """PAUSED -> the state it was paused from."""
    if item.state != S.PAUSED.value or not item.prev_state:
        raise TransitionError(f"item {item.id} is not paused")
    back = item.prev_state
    item.state, item.prev_state = back, None
    _log(s, item, "transition", S.PAUSED.value, back, {"resume": True})


def needs_review(s: Session, item: Item, reasons: list[str], questions: list[str] | None = None) -> None:
    """Send an item to the human with readable reasons (kept, not overwritten)."""
    item.review_reasons = list(dict.fromkeys([*(item.review_reasons or []), *reasons]))
    if questions:
        item.questions = list(dict.fromkeys([*(item.questions or []), *questions]))
    transition(s, item, S.NEEDS_REVIEW, detail={"reasons": reasons})


# --- crash recovery ------------------------------------------------------------------------


class Remote(enum.Enum):
    """What Vinted says about an item caught in PUBLISHING."""

    ABSENT = "absent"      # not in my listings: safe to try again
    FOUND = "found"        # it went through before the crash
    UNKNOWN = "unknown"    # could not check (no session, circuit open, network)


@dataclass(frozen=True)
class RemoteCheck:
    status: Remote
    vinted_id: int | None = None
    is_draft: bool = False


def recover_target(state: State, check: RemoteCheck | None = None) -> tuple[State, str]:
    """Pure rule: where a stale item goes back to, and why.

    ENRICHING and DESCRIBING restart preparation from GROUPED (stored enrichment is reused if
    fresh). PUBLISHING goes back to APPROVED only once Vinted confirms the listing does not
    exist; if it does, the item is recorded as done; if nobody can tell, it is paused for a human.
    """
    if state in (S.ENRICHING, S.DESCRIBING):
        return S.GROUPED, "interrupted during preparation"
    if state is S.PUBLISHING:
        if check is None or check.status is Remote.UNKNOWN:
            return S.PAUSED, "interrupted while publishing; Vinted could not be checked"
        if check.status is Remote.ABSENT:
            return S.APPROVED, "interrupted while publishing; not found on Vinted"
        return (S.DRAFTED if check.is_draft else S.PUBLISHED), "interrupted while publishing; found on Vinted"
    raise ValueError(f"{state.value} is not a transient state")


def recover_stale(s: Session, check_remote: Callable[[Item], RemoteCheck] | None = None) -> list[str]:
    """Rewind items left in a transient state. Returns readable notes."""
    notes: list[str] = []
    stale = s.scalars(select(Item).where(Item.state.in_([t.value for t in TRANSIENT])).with_for_update()).all()
    for item in stale:
        src = State(item.state)
        check = None
        if src is S.PUBLISHING:
            try:
                check = check_remote(item) if check_remote else None
            except Exception as exc:  # noqa: BLE001 - a failed check must pause, not crash start-up
                check = RemoteCheck(Remote.UNKNOWN)
                notes.append(f"item {item.id}: Vinted check failed ({type(exc).__name__})")
        dst, why = recover_target(src, check)
        if check and check.status is Remote.FOUND:
            item.vinted_item_id = None if check.is_draft else check.vinted_id
            item.vinted_draft_id = check.vinted_id if check.is_draft else None
        transition(s, item, dst, detail={"recover": why})
        notes.append(f"item {item.id}: {src.value} -> {dst.value} ({why})")
    return notes
