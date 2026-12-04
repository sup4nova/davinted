"""LLM spend in the database: one row per call, today's total for the budget."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..models import LlmUsage
from .client import Usage

SessionFactory = Callable[[], AbstractContextManager[Session]]


def recorder(session: SessionFactory, *, item_id: int | None = None,
             batch_id: int | None = None) -> Callable[[Usage], None]:
    """A callback that stores each call in its own transaction (kept even if the caller rolls back)."""

    def record(u: Usage) -> None:
        with session() as s:
            s.add(LlmUsage(function=u.function, item_id=item_id, batch_id=batch_id, provider=u.provider,
                           model=u.model, input_tokens=u.input_tokens, cached_tokens=u.cached_tokens,
                           output_tokens=u.output_tokens, cost_eur=round(u.cost_eur, 5), ok=u.ok, error=u.error))

    return record


def spent_today(session: SessionFactory, tz: str) -> Callable[[], float]:
    def spent() -> float:
        with session() as s:
            v = s.execute(text(
                "SELECT coalesce(sum(cost_eur), 0) FROM llm_usage "
                "WHERE ts >= (date_trunc('day', now() AT TIME ZONE :tz) AT TIME ZONE :tz)"
            ), {"tz": tz}).scalar_one()
        return float(v)

    return spent
