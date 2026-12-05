"""Job queue: the API writes rows, the single worker process runs them (one Vinted session, one program)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from ..db import session as db_session
from ..models import Job

log = logging.getLogger("jobs")

KINDS = {"prepare", "publish", "booster_propose", "booster_execute", "collect_own", "collect_market", "keywords_refresh",
         "sourcing_run", "sourcing_action", "purchase_confirm", "purchase_cancel", "purchase_in_transit", "purchase_received",
         "session_check", "learn", "price_watch_check"}


def enqueue(kind: str, params: dict[str, Any] | None = None, *, session: Callable = db_session) -> int:
    if kind not in KINDS:
        raise ValueError(f"tâche inconnue : {kind}")
    with session() as s:
        job = Job(kind=kind, params=params or {})
        s.add(job)
        s.flush()
        return job.id


def claim(*, session: Callable = db_session) -> tuple[int, str, dict[str, Any]] | None:
    with session() as s:
        job = s.scalars(select(Job).where(Job.status == "queued").order_by(Job.id).limit(1).with_for_update(skip_locked=True)).first()
        if job is None:
            return None
        job.status, job.started_at = "running", datetime.now(UTC)
        return job.id, job.kind, dict(job.params)


def finish(job_id: int, ok: bool, result: dict[str, Any], *, session: Callable = db_session) -> None:
    with session() as s:
        job = s.get(Job, job_id)
        job.status, job.result, job.finished_at = ("done" if ok else "failed"), result, datetime.now(UTC)


def requeue_running(*, session: Callable = db_session) -> int:
    """After a crash a job left 'running' is marked failed: it may have half-run, so it is never replayed silently."""
    with session() as s:
        n = 0
        for job in s.scalars(select(Job).where(Job.status == "running")):
            job.status, job.finished_at = "failed", datetime.now(UTC)
            job.result = {"error": "le worker s'est arrêté pendant cette tâche ; vérifier avant de relancer"}
            n += 1
        return n
