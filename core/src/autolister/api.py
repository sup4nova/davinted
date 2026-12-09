"""Core HTTP API, used only by the Studio. Bearer token required.

It never talks to Vinted: anything that needs the account becomes a job in the queue, run by the single
worker process. Everything it writes goes through the same services the CLI uses.
"""

from __future__ import annotations

import hmac
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from . import services
from .config import Settings
from .db import session as db_session
from .models import BoosterAction, Expense, Experiment, Job, MarketQuery, Monitor, PriceWatch, SellerList
from .sourcing.url import BadSearchUrl, parse_search_url
from .workers import jobs, labdata


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ItemPatch(Strict):
    changes: dict[str, Any]


class Reason(Strict):
    reason: str | None = None


class MergeBody(Strict):
    sources: list[int]
    first: bool = False  # the sources' photos go before the target's


class JobRequest(Strict):
    kind: str
    params: dict[str, Any] = {}


class MonitorIn(Strict):
    name: str = Field(min_length=1, max_length=80)
    url: str | None = None
    filters: dict[str, Any] = {}
    local_rules: dict[str, Any] = {}
    interval_s: int | None = Field(None, ge=10)
    active: bool = True


class QueryIn(Strict):
    label: str
    text: str = ""
    catalog_id: int | None = None
    brand_id: int | None = None
    price_from: float | None = None
    price_to: float | None = None
    active: bool = True


class ExperimentIn(Strict):
    name: str
    hypothesis: str | None = None
    kind: str = Field(pattern="^(ab|regression)$")
    variable: str
    variants: list[dict[str, Any]] = []


class ExpenseIn(Strict):
    kind: str
    amount: float = Field(gt=0)
    item_id: int | None = None
    note: str | None = None


class WatchIn(Strict):
    vinted_item_id: int
    title: str | None = None
    url: str | None = None
    alert_below: float | None = None


def create_app(cfg: Settings, token: str, *, session: Callable = db_session) -> FastAPI:
    if not token:
        raise RuntimeError("CORE_API_TOKEN is not set: the API refuses to start without one")
    app = FastAPI(title="autolister core", docs_url=None, redoc_url=None, openapi_url=None)

    def auth(authorization: str = Header(default="")) -> None:
        given = authorization.removeprefix("Bearer ").strip()
        if not hmac.compare_digest(given.encode(), token.encode()):
            raise HTTPException(401, "unauthorized")

    guard = [Depends(auth)]

    def run(fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except services.ServiceError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "time": datetime.now(UTC).isoformat()}

    # -- items (review) ---------------------------------------------------------------------

    @app.patch("/items/{item_id}", dependencies=guard)
    def patch_item(item_id: int, body: ItemPatch) -> dict[str, Any]:
        return run(lambda: services.patch_item(item_id, body.changes, session=session))

    @app.post("/items/{item_id}/approve", dependencies=guard)
    def approve(item_id: int) -> dict[str, Any]:
        return run(lambda: services.approve(item_id, session=session))

    @app.post("/items/{item_id}/withdraw", dependencies=guard)
    def withdraw(item_id: int) -> dict[str, Any]:
        return run(lambda: services.withdraw(item_id, session=session))

    @app.post("/items/{item_id}/reject", dependencies=guard)
    def reject(item_id: int, body: Reason) -> dict[str, Any]:
        return run(lambda: services.reject(item_id, body.reason, session=session))

    @app.post("/items/{item_id}/merge", dependencies=guard)
    def merge(item_id: int, body: MergeBody) -> dict[str, Any]:
        return run(lambda: services.merge_items(item_id, body.sources, first=body.first, session=session))

    @app.post("/items/{item_id}/reprepare", dependencies=guard)
    def reprepare(item_id: int) -> dict[str, Any]:
        return run(lambda: services.reprepare(item_id, session=session))

    # -- jobs (anything that needs Vinted or an LLM) ------------------------------------------

    @app.post("/jobs", dependencies=guard)
    def queue(req: JobRequest) -> dict[str, Any]:
        try:
            return {"id": jobs.enqueue(req.kind, req.params, session=session)}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/jobs/{job_id}", dependencies=guard)
    def job(job_id: int) -> dict[str, Any]:
        with session() as s:
            j = s.get(Job, job_id)
            if j is None:
                raise HTTPException(404, "not found")
            return {"id": j.id, "kind": j.kind, "status": j.status, "result": j.result, "params": j.params}

    # -- sourcing ---------------------------------------------------------------------------

    @app.post("/sourcing/parse-url", dependencies=guard)
    def parse_url(body: dict[str, str]) -> dict[str, Any]:
        try:
            p = parse_search_url(body.get("url", ""))
        except BadSearchUrl as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"filters": p.filters, "ignored": p.ignored, "summary": p.summary()}

    @app.post("/monitors", dependencies=guard)
    def add_monitor(body: MonitorIn) -> dict[str, Any]:
        with session() as s:
            m = Monitor(**body.model_dump())
            s.add(m)
            s.flush()
            return {"id": m.id}

    @app.patch("/monitors/{monitor_id}", dependencies=guard)
    def patch_monitor(monitor_id: int, body: dict[str, Any]) -> dict[str, Any]:
        allowed = {"name", "filters", "local_rules", "interval_s", "active", "paused_reason"}
        with session() as s:
            m = s.get(Monitor, monitor_id)
            if m is None or set(body) - allowed:
                raise HTTPException(422, "monitor not found or field not editable")
            for k, v in body.items():
                setattr(m, k, v)
            return {"id": m.id}

    @app.delete("/monitors/{monitor_id}", dependencies=guard)
    def delete_monitor(monitor_id: int) -> dict[str, Any]:
        with session() as s:
            m = s.get(Monitor, monitor_id)
            if m is not None:
                s.delete(m)
            return {"deleted": m is not None}

    @app.post("/sellers/{seller_id}/{kind}", dependencies=guard)
    def seller_list(seller_id: int, kind: str) -> dict[str, Any]:
        if kind not in ("black", "white", "clear"):
            raise HTTPException(422, "kind: black | white | clear")
        with session() as s:
            row = s.get(SellerList, seller_id)
            if kind == "clear":
                if row:
                    s.delete(row)
            elif row:
                row.kind = kind
            else:
                s.add(SellerList(seller_id=seller_id, kind=kind))
            return {"seller_id": seller_id, "kind": kind}

    @app.post("/price-watches", dependencies=guard)
    def add_price_watch(body: WatchIn) -> dict[str, Any]:
        from .sourcing.pricewatch import add_watch

        return {"created": add_watch(body.vinted_item_id, title=body.title, url=body.url,
                                     alert_below=body.alert_below, session=session)}

    @app.delete("/price-watches/{watch_id}", dependencies=guard)
    def stop_price_watch(watch_id: int) -> dict[str, Any]:
        with session() as s:
            w = s.get(PriceWatch, watch_id)
            if w:
                w.status = "stopped"
            return {"stopped": w is not None}

    # -- market, booster, lab, costs --------------------------------------------------------------

    @app.post("/market/queries", dependencies=guard)
    def add_query(body: QueryIn) -> dict[str, Any]:
        with session() as s:
            q = MarketQuery(**body.model_dump())
            s.add(q)
            s.flush()
            return {"id": q.id}

    @app.patch("/market/queries/{qid}", dependencies=guard)
    def toggle_query(qid: int, body: dict[str, bool]) -> dict[str, Any]:
        with session() as s:
            q = s.get(MarketQuery, qid)
            if q is None or set(body) - {"active"}:
                raise HTTPException(422, "query not found or field not editable")
            q.active = body["active"]
            return {"id": q.id, "active": q.active}

    @app.post("/booster/actions/{action_id}/{decision}", dependencies=guard)
    def decide(action_id: int, decision: str) -> dict[str, Any]:
        if decision not in ("approve", "skip"):
            raise HTTPException(422, "decision: approve | skip")
        with session() as s:
            a = s.get(BoosterAction, action_id)
            if a is None or a.status != "proposed":
                raise HTTPException(422, "only a proposed action can be decided")
            a.status, a.decided_at = ("approved" if decision == "approve" else "skipped"), datetime.now(UTC)
            return {"id": a.id, "status": a.status}

    @app.post("/experiments", dependencies=guard)
    def add_experiment(body: ExperimentIn) -> dict[str, Any]:
        from .lab import VARIABLES

        if body.kind == "ab" and (body.variable not in VARIABLES or len(body.variants) < 2):
            raise HTTPException(422, f"un test A/B porte sur {', '.join(VARIABLES)} et demande 2 variantes au moins")
        with session() as s:
            e = Experiment(**body.model_dump())
            s.add(e)
            s.flush()
            return {"id": e.id}

    @app.post("/experiments/{eid}/{action}", dependencies=guard)
    def experiment_action(eid: int, action: str) -> dict[str, Any]:
        if action not in ("start", "stop"):
            raise HTTPException(422, "action: start | stop")
        with session() as s:
            e = s.get(Experiment, eid)
            if e is None:
                raise HTTPException(404, "not found")
            if action == "start":
                running = s.scalar(select(Experiment.id).where(Experiment.status == "running", Experiment.id != eid))
                if running:  # one change at a time, or the results cannot be told apart
                    raise HTTPException(422, f"l'expérience {running} tourne déjà : une seule à la fois")
                e.status, e.started_at = "running", datetime.now(UTC)
            else:
                e.status, e.ended_at = "stopped", datetime.now(UTC)
            return {"id": e.id, "status": e.status}

    @app.get("/experiments/{eid}/result", dependencies=guard)
    def experiment_result(eid: int) -> dict[str, Any]:
        try:
            return labdata.experiment_result(eid, cfg.lab.min_sample, session=session)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/lab/regression", dependencies=guard)
    def regression() -> dict[str, Any]:
        return labdata.regression_now(cfg.lab.min_sample, session=session)

    @app.post("/expenses", dependencies=guard)
    def add_expense(body: ExpenseIn) -> dict[str, Any]:
        with session() as s:
            e = Expense(**body.model_dump())
            s.add(e)
            s.flush()
            return {"id": e.id}

    @app.get("/config/public", dependencies=guard)
    def public_config() -> dict[str, Any]:
        """Settings the Studio shows (never secrets)."""
        return {"publish": cfg.publish.model_dump(), "booster": cfg.booster.model_dump(), "lab": cfg.lab.model_dump(),
                "pricing": cfg.pricing.model_dump(), "stock": cfg.stock.model_dump(),
                "llm": {"backend": cfg.llm.backend, "daily_max_calls": cfg.llm.daily_max_calls},
                "sourcing": {"purchase_mode": cfg.sourcing.purchase_mode, "weights": cfg.sourcing.weights,
                             "max_item_price_eur": cfg.sourcing.max_item_price_eur,
                             "daily_spend_cap_eur": cfg.sourcing.daily_spend_cap_eur,
                             "max_purchases_per_day": cfg.sourcing.max_purchases_per_day}}

    return app
