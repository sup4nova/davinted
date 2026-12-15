"""A short message to whoever likes a published listing, sent on its own.

One message per run (the worker's schedule spaces them out), only inside ``engage.active_hours``, at most
``engage.max_per_day`` a day, only for listings that are published (never a draft) and only for recent
likes. The (listing, person) row is written *before* the message goes out and never retried when the
outcome is unclear: nobody gets the same message twice.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from ..config import Settings
from ..db import session as db_session
from ..models import Item, LikeMessage
from ..sourcing.alerts import in_window
from ..vinted.api import UncertainOutcome, VintedApi, VintedBlocked, VintedError

log = logging.getLogger("engage")


def _when(value: Any, default: datetime) -> datetime:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, UTC)
    try:
        d = datetime.fromisoformat(str(value))
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    except ValueError:
        return default


def _pending(api: VintedApi, cfg: Settings, session: Callable, now: datetime) -> Iterator[dict[str, Any]]:
    """Likes that would get a message, newest first: published listing, nobody messaged yet, recent enough."""
    with session() as s:
        live = {i.vinted_item_id: (i.id, i.title) for i in s.scalars(select(Item).where(
            Item.state == "PUBLISHED", Item.vinted_item_id.is_not(None)))}
        known = {(m.vinted_item_id, m.user_id) for m in s.scalars(select(LikeMessage))}
    if not live:
        return
    for like in api.item_likers():                      # newest first
        key = (like["item_id"], like["user_id"])
        if like["item_id"] not in live or key in known:
            continue
        liked_at = _when(like.get("at"), now)
        if now - liked_at > timedelta(days=cfg.engage.max_age_days):
            continue
        known.add(key)
        item_id, title = live[like["item_id"]]
        yield {"vinted_item_id": like["item_id"], "user_id": like["user_id"], "login": like.get("login"),
               "item_id": item_id, "title": title, "liked_at": liked_at,
               "text": cfg.engage.message.format(login=like.get("login") or "", title=title or "")}


def preview_like_messages(api: VintedApi, cfg: Settings, *, session: Callable = db_session,
                          now: datetime | None = None) -> dict[str, Any]:
    """What the worker would send once ``engage.enabled`` is on. Reads likers only: nothing sent, nothing written."""
    now = now or datetime.now(UTC)
    c = cfg.engage
    msgs = [{**m, "liked_at": m["liked_at"].isoformat()} for m in _pending(api, cfg, session, now)]
    return {"enabled": c.enabled, "max_per_day": c.max_per_day, "active_hours": c.active_hours,
            "max_age_days": c.max_age_days, "count": len(msgs), "messages": msgs}


def send_like_messages(api: VintedApi, cfg: Settings, *, session: Callable = db_session,
                       now: datetime | None = None) -> dict[str, Any]:
    c = cfg.engage
    now = now or datetime.now(UTC)
    local = now.astimezone(ZoneInfo(cfg.timezone))
    if not c.enabled:
        return {"sent": 0, "why": "disabled"}
    if not in_window(local, c.active_hours):
        return {"sent": 0, "why": "outside active hours"}
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
    with session() as s:
        today = s.scalar(select(func.count()).select_from(LikeMessage).where(
            LikeMessage.sent_at >= midnight, LikeMessage.status.in_(("sent", "uncertain")))) or 0
        if today >= c.max_per_day:
            return {"sent": 0, "why": "daily limit"}
        if not s.scalar(select(func.count()).select_from(Item).where(
                Item.state == "PUBLISHED", Item.vinted_item_id.is_not(None))):
            return {"sent": 0, "why": "no published listing"}
    for m in _pending(api, cfg, session, now):
        with session() as s:                              # claimed before sending: never twice
            row = LikeMessage(vinted_item_id=m["vinted_item_id"], user_id=m["user_id"], login=m["login"],
                              item_id=m["item_id"], message=m["text"], liked_at=m["liked_at"])
            s.add(row)
            s.flush()
            row_id = row.id
        status, error = "sent", None
        try:
            api.message_liker(m["vinted_item_id"], m["user_id"], m["text"])
        except VintedBlocked:
            _finish(session, row_id, "failed", "blocked", now)
            raise
        except UncertainOutcome as exc:
            status, error = "uncertain", str(exc)[:200]
        except VintedError as exc:
            status, error = "failed", str(exc)[:200]
        _finish(session, row_id, status, error, now)
        log.info("like message", extra={"data": {"item": m["item_id"], "user": m["user_id"], "status": status}})
        return {"sent": int(status == "sent"), "status": status}
    return {"sent": 0, "why": "nothing new"}


def _finish(session: Callable, row_id: int, status: str, error: str | None, now: datetime) -> None:
    with session() as s:
        row = s.get(LikeMessage, row_id)
        row.status, row.error = status, error
        if status in ("sent", "uncertain"):
            row.sent_at = now
