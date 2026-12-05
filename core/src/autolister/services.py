"""Item review operations: the only place (besides workers) that changes items on behalf of a person.

Used by the API (Studio) and the CLI. Edits to a prepared listing are recorded in ``decision_trace``
(what the AI proposed vs what the person kept), which ``learn`` turns into learnings.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from .db import session as db_session
from .models import DecisionTrace, Item
from .pipeline import State, TransitionError, needs_review, transition
from .workers.publish import missing_fields

EDITABLE = {"title", "description", "price", "floor_price", "catalog_id", "category_path", "condition_id", "brand_id",
            "brand_title", "size_id", "color_ids", "package_size_id", "attributes", "location", "cost"}
DECIMALS = {"price", "floor_price", "cost"}
TRACED = {"title", "description", "price", "catalog_id", "condition_id", "brand_id", "brand_title", "size_id",
          "color_ids", "package_size_id", "attributes"}
REVIEWABLE = (State.NEEDS_REVIEW.value, State.READY.value)


class ServiceError(ValueError):
    pass


def _norm(key: str, value: Any) -> Any:
    if key in DECIMALS and value not in (None, ""):
        try:
            return Decimal(str(value))
        except Exception as exc:
            raise ServiceError(f"{key} : nombre attendu") from exc
    return None if value == "" else value


def _jsonable(v: Any) -> Any:
    return str(v) if isinstance(v, Decimal) else v


def patch_item(item_id: int, changes: dict[str, Any], *, session: Callable = db_session) -> dict[str, Any]:
    unknown = set(changes) - EDITABLE
    if unknown:
        raise ServiceError(f"champs non modifiables : {', '.join(sorted(unknown))}")
    with session() as s:
        item = s.get(Item, item_id)
        if item is None:
            raise ServiceError("article introuvable")
        if item.state in (State.PUBLISHING.value, State.PUBLISHED.value, State.DRAFTED.value):
            raise ServiceError(f"article en état {item.state} : modification refusée ici")
        traced = item.state in REVIEWABLE
        diff = {}
        for key, raw in changes.items():
            new, old = _norm(key, raw), getattr(item, key)
            if new == old or (isinstance(new, Decimal) and old is not None and Decimal(str(old)) == new):
                continue
            if traced and key in TRACED and item.llm_output is not None:
                s.add(DecisionTrace(item_id=item.id, field=key, ai_value=_jsonable(old), human_value=_jsonable(new),
                                    context={"state": item.state, "catalog_id": item.catalog_id}))
            setattr(item, key, new)
            diff[key] = _jsonable(new)
            if key == "price":
                item.price_source = "human"
        if "attributes" in diff:  # keep the size and colour columns in step with the attribute map
            attrs = item.attributes or {}
            item.size_id = (attrs.get("size") or [None])[0]
            item.color_ids = attrs.get("color", [])
        return {"id": item.id, "changed": diff}


def _get(s, item_id: int) -> Item:
    item = s.get(Item, item_id)
    if item is None:
        raise ServiceError("article introuvable")
    return item


def approve(item_id: int, *, session: Callable = db_session) -> dict[str, Any]:
    with session() as s:
        item = _get(s, item_id)
        if item.state not in REVIEWABLE:
            raise ServiceError(f"approbation impossible depuis {item.state}")
        missing = missing_fields(item)
        if missing:
            raise ServiceError(f"il manque : {', '.join(missing)}")
        item.approved_at = datetime.now(UTC)
        item.review_reasons, item.questions = [], []
        transition(s, item, State.APPROVED)
        return {"id": item.id, "state": item.state}


def withdraw(item_id: int, *, session: Callable = db_session) -> dict[str, Any]:
    """Undo an approval, as long as the publisher has not picked the item up."""
    with session() as s:
        item = _get(s, item_id)
        if item.state != State.APPROVED.value:
            raise ServiceError("seul un article approuvé peut être retiré de la file")
        transition(s, item, State.READY)
        return {"id": item.id, "state": item.state}


def reject(item_id: int, reason: str | None = None, *, session: Callable = db_session) -> dict[str, Any]:
    with session() as s:
        item = _get(s, item_id)
        try:
            transition(s, item, State.REJECTED, detail={"reason": reason} if reason else None)
        except TransitionError as exc:
            raise ServiceError(str(exc)) from exc
        return {"id": item.id, "state": item.state}


def reprepare(item_id: int, *, session: Callable = db_session) -> dict[str, Any]:
    """Ask for a new preparation (e.g. after adding photos or notes). Review reasons are cleared."""
    with session() as s:
        item = _get(s, item_id)
        try:
            transition(s, item, State.GROUPED)
        except TransitionError as exc:
            raise ServiceError(str(exc)) from exc
        item.review_reasons = []
        return {"id": item.id, "state": item.state}


def send_to_review(item_id: int, reason: str, *, session: Callable = db_session) -> dict[str, Any]:
    with session() as s:
        item = _get(s, item_id)
        try:
            needs_review(s, item, [reason])
        except TransitionError as exc:
            raise ServiceError(str(exc)) from exc
        return {"id": item.id, "state": item.state}


def open_trace(*, session: Callable = db_session) -> int:
    with session() as s:
        return len(s.scalars(select(DecisionTrace.id).where(DecisionTrace.learned_at.is_(None))).all())
