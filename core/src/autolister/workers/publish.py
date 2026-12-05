"""publish: APPROVED -> PUBLISHING -> DRAFTED | PUBLISHED.

Safety rules:
- only items a human approved; a draft is the default mode;
- daily quota, active hours, a random pause between items (never "as fast as possible");
- all photos uploaded again in a fresh upload session at this moment;
- a write is never retried: a mid-flight failure leaves the item in PUBLISHING and the next start
  asks Vinted whether the listing exists (``recover_stale``) before anything else;
- a refusal by Vinted (403, anti-bot, 429) stops the run at once.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from ..config import Settings
from ..db import session as db_session
from ..lab import apply_variant, assign
from ..models import Experiment, Item, Photo, PublishAttempt
from ..pipeline import Remote, RemoteCheck, State, needs_review, recover_stale, transition
from ..vinted.api import UncertainOutcome, ValidationRejected, VintedApi, VintedBlocked, VintedError

log = logging.getLogger("publish")

REQUIRED = {"title": "titre", "description": "description", "price": "prix", "catalog_id": "catégorie",
            "condition_id": "état", "package_size_id": "format de colis"}


@dataclass
class PublishResult:
    item_id: int
    label: str
    outcome: str  # ok | failed | uncertain | blocked | deferred | dry-run | review
    detail: str = ""
    fields: dict[str, Any] = field(default_factory=dict)


def build_fields(item: Item) -> dict[str, Any]:
    attrs = {k: v for k, v in (item.attributes or {}).items() if k not in ("size", "color", "condition", "brand")}
    fields: dict[str, Any] = {
        "title": item.title, "description": item.description,
        "price": Decimal(str(item.price)) if item.price is not None else None,
        "catalog_id": item.catalog_id, "condition": item.condition_id, "brand_id": item.brand_id,
        "brand": item.brand_title, "size_id": item.size_id, "color_ids": list(item.color_ids or []),
        "package_size_id": item.package_size_id, "attributes": attrs,
    }
    return {k: v for k, v in fields.items() if v not in (None, [], {})}


def missing_fields(item: Item) -> list[str]:
    return [label for key, label in REQUIRED.items() if getattr(item, key) in (None, "")]


def in_window(now: datetime, start, end) -> bool:
    t = now.time()
    return start <= t <= end if start <= end else (t >= start or t <= end)


class Publisher:
    def __init__(self, cfg: Settings, api: VintedApi, *, session: Callable = db_session,
                 now: Callable[[], datetime] | None = None, sleep: Callable[[float], None] = time.sleep,
                 rng: random.Random | None = None) -> None:
        self.cfg, self.api, self.session, self.sleep = cfg, api, session, sleep
        self.tz = ZoneInfo(cfg.timezone)
        self.now = now or (lambda: datetime.now(self.tz))
        self.rng = rng or random.Random()

    # -- recovery --------------------------------------------------------------------------

    def check_remote(self, item: Item) -> RemoteCheck:
        """Is the listing this item was publishing already on Vinted? Matches title and price."""
        for it in self.api.my_listings():
            same_price = it["price"] is not None and item.price is not None and Decimal(str(it["price"])) == Decimal(str(item.price))
            if it["title"] == item.title and same_price:
                return RemoteCheck(Remote.FOUND, it["id"], is_draft=it["is_draft"])
        return RemoteCheck(Remote.ABSENT)

    def recover(self) -> list[str]:
        """Rewind items a crash left mid-step; PUBLISHING ones are checked against Vinted first."""
        with self.session() as s:
            notes = recover_stale(s, self.check_remote)
        for note in notes:
            log.info("recovered", extra={"data": {"note": note}})
        return notes

    # -- run -------------------------------------------------------------------------------

    def run(self, limit: int, *, dry_run: bool = False, mode: str | None = None) -> list[PublishResult]:
        mode = mode or self.cfg.publish.mode
        results: list[PublishResult] = []
        if not dry_run:
            self.recover()
            now = self.now()
            start, end = self.cfg.publish.window()
            if not in_window(now, start, end):
                return [PublishResult(0, "-", "deferred", f"hors des heures actives ({self.cfg.publish.active_hours})")]
            remaining = self.cfg.publish.daily_quota - self._used_today(now)
            if remaining <= 0:
                return [PublishResult(0, "-", "deferred", f"quota du jour atteint ({self.cfg.publish.daily_quota})")]
            limit = min(limit, remaining)
        errors, seen = 0, set()
        while len(results) < limit:
            claimed = self._claim(seen, dry_run)
            if claimed is None:
                break
            item_id = claimed
            seen.add(item_id)
            if results and not dry_run:  # a pause only when another listing really follows
                self.sleep(self.rng.uniform(self.cfg.publish.delay_min_s, self.cfg.publish.delay_max_s))
            res = self._publish_one(item_id, mode, dry_run)
            results.append(res)
            if res.outcome in ("blocked", "uncertain"):
                break
            errors = errors + 1 if res.outcome == "failed" else 0
            if errors >= self.cfg.publish.max_consecutive_errors:
                break
        return results

    def _used_today(self, now: datetime) -> int:
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        with self.session() as s:
            return int(s.scalar(select(func.count()).select_from(PublishAttempt).where(
                PublishAttempt.started_at >= day_start, PublishAttempt.outcome.in_(["ok", "uncertain"]) | PublishAttempt.outcome.is_(None))) or 0)

    def _claim(self, seen: set[int], dry_run: bool) -> int | None:
        with self.session() as s:
            q = select(Item.id).where(Item.state == State.APPROVED.value).order_by(Item.approved_at, Item.id).limit(1)
            if seen:
                q = q.where(Item.id.not_in(seen))
            return s.scalar(q)

    def _variant(self, s, item: Item) -> tuple[dict | None, str | None, dict | None]:
        exp = s.scalars(select(Experiment).where(Experiment.status == "running").order_by(Experiment.id).limit(1)).first()
        if exp is None or not exp.variants:
            return None, None, None
        v = assign(exp.id, item.id, exp.variants)
        return {"experiment_id": exp.id, "variant": v["name"], "variable": exp.variable}, exp.variable, v.get("params") or {}

    def _publish_one(self, item_id: int, mode: str, dry_run: bool) -> PublishResult:
        with self.session() as s:
            item = s.get(Item, item_id)
            label = item.label or f"item {item_id}"
            if item.state != State.APPROVED.value:
                return PublishResult(item_id, label, "deferred", "plus approuvé")
            photos = list(s.scalars(select(Photo).where(Photo.item_id == item_id, Photo.excluded.is_(False))
                                    .order_by(Photo.position)))
            paths = [Path(p.upload_path) for p in photos if p.upload_path and Path(p.upload_path).is_file()]
            missing = missing_fields(item)
            if not paths:
                missing.append("photos")
            if missing:
                if not dry_run:
                    needs_review(s, item, [f"publication impossible, il manque : {', '.join(missing)}"])
                return PublishResult(item_id, label, "review", ", ".join(missing))
            fields = build_fields(item)
            variant, variable, params = self._variant(s, item)
            if variant:
                fields = apply_variant(fields, variable, params)
            if dry_run:
                return PublishResult(item_id, label, "dry-run", f"{len(paths)} photo(s), mode {mode}", fields)
            fields["price"] = float(fields["price"])
            transition(s, item, State.PUBLISHING)
            item.variant = variant
            attempt = PublishAttempt(item_id=item_id, mode=mode)
            s.add(attempt)
            s.flush()
            attempt_id = attempt.id
        outcome, detail, vinted_id = "ok", "", None
        try:
            created = self.api.create_listing(fields, paths, draft=(mode == "draft"))
            vinted_id = created["id"]
        except VintedBlocked as exc:
            outcome, detail = "blocked", str(exc)
        except UncertainOutcome as exc:
            outcome, detail = "uncertain", str(exc)
        except ValidationRejected as exc:
            outcome, detail = "failed", f"Vinted a refusé : {exc}"
        except VintedError as exc:
            outcome, detail = "failed", str(exc)
        self._finish(item_id, attempt_id, mode, outcome, detail, vinted_id, fields)
        return PublishResult(item_id, label, outcome, detail)

    def _finish(self, item_id: int, attempt_id: int, mode: str, outcome: str, detail: str, vinted_id: int | None,
                fields: dict[str, Any]) -> None:
        with self.session() as s:
            item, attempt = s.get(Item, item_id), s.get(PublishAttempt, attempt_id)
            attempt.finished_at, attempt.outcome, attempt.error, attempt.vinted_id = self.now(), outcome, detail or None, vinted_id
            if outcome == "ok":
                if mode == "draft":
                    item.vinted_draft_id = vinted_id
                else:
                    item.vinted_item_id = vinted_id
                item.published_mode, item.published_at, item.price_set_at = mode, self.now(), self.now()
                transition(s, item, State.DRAFTED if mode == "draft" else State.PUBLISHED, detail={"vinted_id": vinted_id})
            elif outcome == "failed":
                # validation: a human has to change the content; a transport failure that never reached Vinted: retry later
                if detail.startswith("Vinted a refusé"):
                    transition(s, item, State.FAILED, reason=detail[:300])
                else:
                    transition(s, item, State.APPROVED, detail={"retry": detail[:200]})
            elif outcome == "blocked":
                transition(s, item, State.APPROVED, detail={"blocked": detail[:200]})
            # uncertain: stays PUBLISHING on purpose; recover_stale asks Vinted at the next start
