"""LLM usage in the database: one row per call; today's totals and the latest plan usage for the guards."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..models import LlmUsage
from .client import Usage, UsageToday

SessionFactory = Callable[[], AbstractContextManager[Session]]

_TODAY = "ts >= (date_trunc('day', now() AT TIME ZONE :tz) AT TIME ZONE :tz)"


def recorder(session: SessionFactory, *, item_id: int | None = None,
             batch_id: int | None = None) -> Callable[[Usage], None]:
    """A callback that stores each call in its own transaction (kept even if the caller rolls back)."""

    def record(u: Usage) -> None:
        with session() as s:
            s.add(LlmUsage(function=u.function, item_id=item_id, batch_id=batch_id, provider=u.provider,
                           model=u.model, input_tokens=u.input_tokens, cached_tokens=u.cached_tokens,
                           output_tokens=u.output_tokens, cost_eur=round(u.cost_eur, 5), ok=u.ok, error=u.error,
                           quota=u.quota))

    return record


def usage_today(session: SessionFactory, tz: str) -> Callable[[], UsageToday]:
    def today() -> UsageToday:
        with session() as s:
            eur, calls = s.execute(text(
                f"SELECT coalesce(sum(cost_eur), 0), count(*) FROM llm_usage WHERE {_TODAY}"), {"tz": tz}).one()
            quota = s.execute(text(
                "SELECT quota FROM llm_usage WHERE quota ? 'windows' ORDER BY ts DESC, id DESC LIMIT 1")).scalar()
        return UsageToday(eur=float(eur), calls=int(calls), last_quota=quota)

    return today
