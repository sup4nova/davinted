"""The worker: one process, one Vinted session, runs queued jobs and the scheduled tasks one at a time.

A tick runs at most one job, otherwise the tasks that are due. Nothing here sleeps for minutes: pacing
between publications is a "not before" time, so the loop stays responsive (Telegram buttons, jobs).
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from ..config import Settings
from ..db import session as db_session
from ..models import BoosterAction, Item, ScheduleState
from ..vinted.api import VintedApi, VintedBlocked, VintedError, VintedRateLimited
from . import jobs
from .booster import execute_approved, propose_all
from .collect import check_gone, collect_market, collect_own, fetch_details
from .intake import Intake
from .prepare import Prepare
from .publish import Publisher

log = logging.getLogger("worker")


class Deps:
    """What the worker needs from outside. Real ones are built in cli.py; tests pass fakes."""

    def __init__(self, *, account: Callable[[], VintedApi], anon: Callable[[], VintedApi], llm_for: Callable,
                 notifier: Any, telegram: Any | None = None) -> None:
        self.account, self.anon, self.llm_for, self.notifier, self.telegram = account, anon, llm_for, notifier, telegram


class Worker:
    def __init__(self, cfg: Settings, deps: Deps, *, session: Callable = db_session,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC), rng: random.Random | None = None) -> None:
        self.cfg, self.deps, self.session, self.now = cfg, deps, session, now
        self.rng = rng or random.Random()
        self.publish_not_before = now()
        self.paused: dict[str, str] = {}  # task -> why (a refusal pauses that task, a human resumes)
        self.backoff: dict[str, tuple[datetime, float]] = {}  # task -> (not before, last wait in s)

    # -- schedule bookkeeping --------------------------------------------------------------

    def _due(self, task: str, every_s: float) -> bool:
        with self.session() as s:
            row = s.get(ScheduleState, task)
            return row is None or self.now() - row.last_at >= timedelta(seconds=every_s)

    def _ran(self, task: str) -> None:
        with self.session() as s:
            row = s.get(ScheduleState, task)
            if row is None:
                s.add(ScheduleState(task=task, last_at=self.now()))
            else:
                row.last_at = self.now()

    # -- lifecycle -------------------------------------------------------------------------

    def startup(self) -> None:
        n = jobs.requeue_running(session=self.session)
        if n:
            log.warning("jobs left running by a crash were marked failed", extra={"data": {"count": n}})
        try:
            Publisher(self.cfg, self.deps.account(), session=self.session).recover()
        except Exception as exc:  # noqa: BLE001 - the worker must still start; items stay paused for a human
            log.warning("startup recovery incomplete", extra={"data": {"why": type(exc).__name__}})

    def tick(self) -> list[str]:
        """Run one job, or the due tasks. Returns what ran (for logs and tests)."""
        ran: list[str] = []
        claimed = jobs.claim(session=self.session)
        if claimed:
            job_id, kind, params = claimed
            try:
                result = self.run_job(kind, params)
                jobs.finish(job_id, True, result, session=self.session)
            except Exception as exc:
                log.exception("job failed", extra={"data": {"job": job_id, "kind": kind}})
                jobs.finish(job_id, False, {"error": f"{type(exc).__name__}: {exc}"[:300]}, session=self.session)
            return [f"job:{kind}"]
        for name, fn in self._tasks():
            if name in self.paused:
                continue
            if name in self.backoff and self.now() < self.backoff[name][0]:
                continue
            try:
                if fn():
                    ran.append(name)
                self.backoff.pop(name, None)
            except VintedBlocked as exc:
                self._back_off(name, exc)
            except Exception:
                log.exception("task failed", extra={"data": {"task": name}})
        return ran

    #: After a 429: 30 min, doubled at each new refusal, up to 6 h. After a 403 / anti-bot page: 6 h.
    RATE_LIMIT_FIRST_WAIT_S, MAX_WAIT_S = 1800.0, 6 * 3600.0

    def _back_off(self, name: str, exc: VintedBlocked) -> None:
        """A refused task waits, then tries again on its own; nothing is retried before the wait ends."""
        if isinstance(exc, VintedRateLimited):
            last = self.backoff.get(name, (None, 0.0))[1]
            wait = min(self.MAX_WAIT_S, last * 2 if last else self.RATE_LIMIT_FIRST_WAIT_S)
        else:
            wait = self.MAX_WAIT_S
        self.backoff[name] = (self.now() + timedelta(seconds=wait), wait)
        log.warning("task refused by Vinted, waiting", extra={"data": {"task": name, "wait_s": wait, "error": str(exc)[:160]}})
        self.deps.notifier.send_text(f"« {name} » en pause {int(wait // 60)} min : Vinted a refusé une requête ({exc}). Nouvel essai ensuite.")

    # -- scheduled tasks (each returns True when it did something) ---------------------------

    def _tasks(self):
        yield "telegram", self._telegram
        yield "intake", self._intake
        yield "prepare", self._prepare
        yield "publish", self._publish
        yield "booster_execute", self._booster_execute
        yield "engage", self._engage
        yield "collect_own", self._collect_own
        yield "collect_market", self._collect_market
        yield "booster_propose", self._booster_propose
        yield "booster_relist", self._booster_relist
        yield "sourcing", self._sourcing
        yield "digest", self._digest
        yield "price_watch", self._price_watch

    def _intake(self) -> bool:
        if not self._due("intake", self.cfg.intake.scan_every_s):
            return False
        Intake(self.cfg, session=self.session, llm_for=self.deps.llm_for).scan_once()
        self._ran("intake")
        return True

    def _count(self, state: str) -> int:
        with self.session() as s:
            return s.scalar(select(func.count()).select_from(Item).where(Item.state == state)) or 0

    def _prepare(self) -> bool:
        if not self._due("prepare", 60) or not self._count("GROUPED"):
            return False
        self._ran("prepare")
        res = Prepare(self.cfg, self.deps.account(), session=self.session, llm_for=self.deps.llm_for).run(5)
        return bool(res)

    def _publish(self) -> bool:
        if self.now() < self.publish_not_before or not self._count("APPROVED"):
            return False
        res = Publisher(self.cfg, self.deps.account(), session=self.session, now=lambda: self.now().astimezone(), sleep=lambda _s: None).run(1)
        ok = any(r.outcome == "ok" for r in res)
        deferred = res and res[0].outcome == "deferred"
        gap = self.rng.uniform(self.cfg.publish.delay_min_s, self.cfg.publish.delay_max_s) if ok else 300 if deferred else 60
        self.publish_not_before = self.now() + timedelta(seconds=gap)
        return bool(res) and not deferred

    def _booster_execute(self) -> bool:
        if not self._due("booster_execute", 60):
            return False
        with self.session() as s:
            if not s.scalar(select(func.count()).select_from(BoosterAction).where(BoosterAction.status == "approved")):
                return False
        self._ran("booster_execute")
        execute_approved(self.cfg, self.deps.account(), session=self.session)
        return True

    def _engage(self) -> bool:
        if not self.cfg.engage.enabled or not self._due("engage", self.cfg.engage.every_min * 60) or not self._count("PUBLISHED"):
            return False
        self._ran("engage")
        from .engage import send_like_messages

        return bool(send_like_messages(self.deps.account(), self.cfg, session=self.session, now=self.now()).get("sent"))

    def _collect_own(self) -> bool:
        if not self._due("collect_own", self.cfg.collect.own_every_h * 3600):
            return False
        self._ran("collect_own")
        collect_own(self.deps.account(), session=self.session)
        return True

    def _collect_market(self) -> bool:
        if not self._due("collect_market", self.cfg.collect.market_every_h * 3600):
            return False
        self._ran("collect_market")
        from .. import keywords

        api = self.deps.anon()
        collect_market(api, self.cfg, session=self.session)
        check_gone(api, self.cfg, session=self.session)
        fetch_details(api, self.cfg, session=self.session)
        keywords.refresh(session=self.session)
        return True

    def _booster_relist(self) -> bool:
        """Relist (and price-drop) proposals between two daily runs: database only, no liker read on Vinted."""
        if not self._due("booster_relist", self.cfg.booster.relist_check_every_h * 3600):
            return False
        self._ran("booster_relist")
        return bool(propose_all(self.cfg, None, session=self.session))

    def _booster_propose(self) -> bool:
        if not self._due("booster_propose", self.cfg.booster.offers_check_every_h * 3600):
            return False
        self._ran("booster_propose")
        propose_all(self.cfg, self.deps.account(), session=self.session)
        return True

    def _sourcing(self) -> bool:
        if not self._due("sourcing", 15):
            return False
        self._ran("sourcing")
        from ..sourcing.runner import Sourcing

        Sourcing(self.cfg, self.deps.anon(), session=self.session, notifier=self.deps.notifier).run_once()
        return True

    def _digest(self) -> bool:
        if not self._due("digest", self.cfg.sourcing.digest_every_min * 60):
            return False
        self._ran("digest")
        from ..sourcing.runner import Sourcing

        return Sourcing(self.cfg, self.deps.anon(), session=self.session, notifier=self.deps.notifier).flush_digest() > 0

    def _price_watch(self) -> bool:
        if not self._due("price_watch", self.cfg.sourcing.price_watch_every_h * 3600):
            return False
        self._ran("price_watch")
        from ..sourcing.pricewatch import check_watches

        return bool(check_watches(self.cfg, self.deps.anon(), self.deps.notifier, session=self.session))

    def _telegram(self) -> bool:
        tg = self.deps.telegram
        if tg is None or not self._due("telegram", 3):
            return False
        self._ran("telegram")
        from ..sourcing.actions import Actions

        presses = tg.poll()
        if not presses:
            return False
        actions = Actions(self.cfg, self.deps.account(), session=self.session)
        for callback_id, data in presses:
            tg.answer(callback_id, actions.handle(data))
        return True

    # -- jobs ------------------------------------------------------------------------------

    def run_job(self, kind: str, params: dict[str, Any]) -> dict[str, Any]:
        from ..sourcing.actions import Actions
        from ..sourcing.purchase import PurchaseError, PurchaseService

        cfg, s = self.cfg, self.session
        if kind == "prepare":
            res = Prepare(cfg, self.deps.account(), session=s, llm_for=self.deps.llm_for).run(int(params.get("limit", 5)))
            return {"results": [r.__dict__ for r in res]}
        if kind == "publish":
            res = Publisher(cfg, self.deps.account(), session=s).run(int(params.get("limit", 1)), dry_run=bool(params.get("dry_run")),
                                                                    mode=params.get("mode"))
            return {"results": [{k: str(v) if k == "fields" else v for k, v in r.__dict__.items()} for r in res]}
        if kind == "booster_propose":
            return {"proposals": len(propose_all(cfg, self.deps.account(), session=s))}
        if kind == "booster_execute":
            return {"results": [r.__dict__ for r in execute_approved(cfg, self.deps.account(), session=s)]}
        if kind == "collect_own":
            return collect_own(self.deps.account(), session=s)
        if kind == "collect_market":
            api = self.deps.anon()
            return {**collect_market(api, cfg, session=s), **check_gone(api, cfg, session=s),
                    **fetch_details(api, cfg, session=s)}
        if kind == "keywords_refresh":
            from .. import keywords
            return {"keywords": keywords.refresh(session=s)}
        if kind == "sourcing_run":
            from ..sourcing.runner import Sourcing
            rep, _ = Sourcing(cfg, self.deps.anon(), session=s, notifier=self.deps.notifier).run_once(dry_run=bool(params.get("dry_run")))
            return rep.__dict__
        if kind == "sourcing_action":
            return {"reply": Actions(cfg, self.deps.account(), session=s).handle(str(params["data"]))}
        if kind in ("purchase_confirm", "purchase_cancel", "purchase_in_transit", "purchase_received"):
            svc = PurchaseService(cfg, self.deps.account(), session=s)
            pid = int(params["id"])
            try:
                if kind == "purchase_confirm":
                    p = svc.confirm(pid, str(params["total"]))
                elif kind == "purchase_cancel":
                    svc.cancel(pid)
                    return {"state": "CANCELLED"}
                elif kind == "purchase_in_transit":
                    p = svc.mark_in_transit(pid)
                else:
                    p = svc.mark_received(pid)
            except PurchaseError as exc:  # a readable refusal, not a crash
                return {"refused": str(exc)}
            return {"state": p.state, "note": p.note}
        if kind == "session_check":
            me = self.deps.account().me()
            return {"login": me.get("login"), "id": me.get("id")}
        if kind == "learn":
            from .learn import run_learn
            llm = self.deps.llm_for(None)
            return {"learn": run_learn(cfg, llm, session=s) if llm else "aucun moteur LLM disponible"}
        if kind == "price_watch_check":
            from ..sourcing.pricewatch import check_watches
            return {"lines": check_watches(cfg, self.deps.anon(), self.deps.notifier, session=s)}
        raise VintedError(f"tâche inconnue : {kind}")


def loop(worker: Worker, *, interval_s: float = 2.0, sleep: Callable[[float], None] = time.sleep,
         stop: Callable[[], bool] = lambda: False) -> None:
    worker.startup()
    while not stop():
        worker.tick()
        sleep(interval_s)
