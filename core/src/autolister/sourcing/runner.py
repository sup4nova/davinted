"""Monitor runner. One cycle: due monitors -> search -> dedupe -> local rules -> score -> alerts.

Anonymous session only (a separate client from the seller account). Rate limited per minute for the
whole process with a little random spread; when the limit is reached the remaining monitors wait for
the next cycle (a missed listing is accepted). The first refusal (403, 429, anti-bot) pauses every
monitor and sends one message: no retry, no workaround.
"""

from __future__ import annotations

import logging
import random
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select

from ..config import Settings
from ..db import session as db_session
from ..models import MarketListing, Monitor, SellerList, SourcingSeen
from ..vinted.api import VintedApi, VintedBlocked, VintedError
from .alerts import Card, ConsoleNotifier, Notifier, classify, digest_text, in_window
from .rules import Rules, detail_stage, search_stage
from .score import evaluate, risk_flags

log = logging.getLogger("sourcing")
DIGEST_MIN_SCORE = 0.3


@dataclass
class Report:
    searched: int = 0
    new: int = 0
    filtered: int = 0
    alerted: int = 0
    digested: int = 0
    paused: str | None = None
    notes: list[str] = field(default_factory=list)


class RateLimiter:
    """At most ``per_minute`` requests in any rolling minute (injectable clock for tests)."""

    def __init__(self, per_minute: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.per_minute, self.clock, self.stamps = per_minute, clock, deque()

    def take(self) -> bool:
        now = self.clock()
        while self.stamps and now - self.stamps[0] >= 60:
            self.stamps.popleft()
        if len(self.stamps) >= self.per_minute:
            return False
        self.stamps.append(now)
        return True


def due(m: Monitor, default_interval: int, jitter: float, now: datetime, rng: random.Random) -> bool:
    if m.last_run_at is None:
        return True
    base = m.interval_s or default_interval
    return now - m.last_run_at >= timedelta(seconds=base * (1 + rng.uniform(-jitter, jitter)))


def age_minutes(published_at: Any, now: datetime) -> int | None:
    if not published_at:
        return None
    try:
        ts = datetime.fromtimestamp(float(published_at), tz=UTC) if not isinstance(published_at, datetime) else published_at
    except (TypeError, ValueError):
        return None
    return max(0, int((now - ts).total_seconds() // 60))


class Sourcing:
    def __init__(self, cfg: Settings, api: VintedApi, *, session: Callable = db_session, notifier: Notifier | None = None,
                 now: Callable[[], datetime] | None = None, rng: random.Random | None = None,
                 limiter: RateLimiter | None = None) -> None:
        self.cfg, self.api, self.session = cfg, api, session
        self.notifier = notifier or ConsoleNotifier()
        self.tz = ZoneInfo(cfg.timezone)
        self.now = now or (lambda: datetime.now(self.tz))
        self.rng = rng or random.Random()
        self.limiter = limiter or RateLimiter(cfg.sourcing.anon_max_req_per_min)

    def _comps(self, s, listing: dict[str, Any], catalog_id: int | None) -> list[dict[str, Any]]:
        q = select(MarketListing)
        if listing.get("brand"):
            q = q.where(MarketListing.brand == listing["brand"])
        elif catalog_id:
            q = q.where(MarketListing.catalog_id == catalog_id)
        else:
            return []
        return [{"vinted_item_id": m.vinted_item_id, "brand": m.brand, "catalog_id": m.catalog_id, "size": m.size,
                 "condition": m.condition, "price": m.price, "gone": m.gone_at is not None}
                for m in s.scalars(q.limit(2000))]

    def run_once(self, *, dry_run: bool = False) -> tuple[Report, list[Card]]:
        rep, cards = Report(), []
        now = self.now()
        if not in_window(now, self.cfg.sourcing.monitor_hours) and not dry_run:
            rep.notes.append("hors des heures de veille")
            return rep, cards
        with self.session() as s:
            monitors = list(s.scalars(select(Monitor).where(Monitor.active.is_(True), Monitor.paused_reason.is_(None))
                                      .order_by(Monitor.last_run_at.asc().nullsfirst(), Monitor.id)))
            black = set(s.scalars(select(SellerList.seller_id).where(SellerList.kind == "black")))
            white = set(s.scalars(select(SellerList.seller_id).where(SellerList.kind == "white")))
        for m in monitors:
            if not due(m, self.cfg.sourcing.monitor_interval_s, self.cfg.sourcing.jitter, now, self.rng) and not dry_run:
                continue
            if not self.limiter.take():
                rep.notes.append("plafond de requêtes atteint : les autres moniteurs attendent le prochain cycle")
                break
            try:
                found = self.api.search_listings(pages=1, **_search_kwargs(m.filters))
            except VintedBlocked as exc:
                rep.paused = str(exc)
                if not dry_run:
                    self._pause_all(f"refus de Vinted : {exc}")
                break
            except VintedError as exc:
                rep.notes.append(f"{m.name} : {exc}")
                continue
            rep.searched += 1
            cards += self._handle(m, found, black, white, rep, now, dry_run)
        if not dry_run:
            for c in cards:
                if classify(c.score.get("deal_score") or 0, self.cfg.sourcing, now, weak=bool(c.score.get("weak"))) == "instant":
                    self.notifier.send_card(c)
                    self._mark(c.vinted_item_id, "alerted", now)
                    rep.alerted += 1
                else:
                    self._mark(c.vinted_item_id, "digest", now)
                    rep.digested += 1
        return rep, cards

    def _handle(self, m: Monitor, found: list[dict[str, Any]], black: set[int], white: set[int], rep: Report,
                now: datetime, dry_run: bool) -> list[Card]:
        rules = Rules.from_dict(m.local_rules)
        cat = (m.filters.get("catalog_ids") or [None])[0] if len(m.filters.get("catalog_ids") or []) == 1 else None
        cards: list[Card] = []
        with self.session() as s:
            known = set(s.scalars(select(SourcingSeen.vinted_item_id).where(
                SourcingSeen.vinted_item_id.in_([int(x["id"]) for x in found]))))
            for r in found:
                vid = int(r["id"])
                if vid in known:
                    continue
                rep.new += 1
                why = search_stage(rules, r, black=black, white=white)
                row = SourcingSeen(vinted_item_id=vid, monitor_id=m.id, title=r.get("title") or "", brand=r.get("brand"),
                                   size=r.get("size"), condition=r.get("condition"), price=_dec(r.get("price")),
                                   total_price=_dec(r.get("total_price")), seller_id=r.get("seller_id"), url=r.get("url"),
                                   photo=r.get("photo"), first_seen_at=now)
                if why:
                    rep.filtered += 1
                    row.status, row.score = "filtered", {"reasons": why}
                else:
                    sc = evaluate({**r, "id": vid, "catalog_id": cat}, self._comps(s, r, cat), self.cfg.sourcing)
                    flags: list[str] = []
                    if (sc.get("deal_score") or 0) >= self.cfg.sourcing.instant_alert_score * 0.8:
                        detail = self._detail(vid)
                        if detail is not None:
                            late = detail_stage(rules, detail)
                            if late:
                                rep.filtered += 1
                                row.status, row.score = "filtered", {"reasons": late}
                                if not dry_run:
                                    s.add(row)
                                continue
                            sc = evaluate({**r, "id": vid, "catalog_id": cat}, self._comps(s, r, cat), self.cfg.sourcing,
                                          shipping=_shipping(detail))
                        flags = risk_flags(r, detail, sc)
                    row.score = {**sc, "flags": flags}
                    if (sc.get("deal_score") or 0) >= DIGEST_MIN_SCORE and sc.get("margin") is not None and Decimal(sc["margin"]) > 0:
                        cards.append(Card(vid, row.title, str(row.price), sc, flags, m.name, row.url, row.photo, row.seller_id,
                                          age_minutes(r.get("published_at"), now)))
                if not dry_run:
                    s.add(row)
            if not dry_run:
                m.last_run_at = now
                s.add(m)
        return cards

    def _detail(self, vid: int) -> dict[str, Any] | None:
        if not self.limiter.take():
            return None
        try:
            return self.api.listing_detail(vid)
        except VintedBlocked:
            raise
        except VintedError:
            return None

    def _mark(self, vid: int, status: str, now: datetime) -> None:
        with self.session() as s:
            row = s.get(SourcingSeen, vid)
            if row:
                row.status, row.alerted_at = status, now

    def _pause_all(self, why: str) -> None:
        with self.session() as s:
            for m in s.scalars(select(Monitor).where(Monitor.paused_reason.is_(None))):
                m.paused_reason = why[:300]
        self.notifier.send_text(f"Veille Vinted en pause : {why}. Je ne réessaie pas. Reprise à la main dans le Studio.")

    def flush_digest(self) -> int:
        """Send the waiting digest as one message (called every ``digest_every_min`` outside quiet hours)."""
        now = self.now()
        if in_window(now, self.cfg.sourcing.quiet_hours):
            return 0
        with self.session() as s:
            rows = list(s.scalars(select(SourcingSeen).where(SourcingSeen.status == "digest").order_by(SourcingSeen.first_seen_at)))
            cards = [Card(r.vinted_item_id, r.title, str(r.price), r.score, r.score.get("flags", []), "", r.url, r.photo, r.seller_id)
                     for r in rows]
            if not cards:
                return 0
            self.notifier.send_text(digest_text(cards))
            for r in rows:
                r.status, r.alerted_at = "alerted", now
        return len(cards)


def _dec(v: Any) -> Decimal | None:
    try:
        return Decimal(str(v)) if v not in (None, "") else None
    except Exception:  # noqa: BLE001
        return None


def _shipping(detail: dict[str, Any]) -> Decimal | None:
    sh = detail.get("shipping")
    amount = sh.get("amount") if isinstance(sh, dict) else sh
    return _dec(amount)


def _search_kwargs(filters: dict[str, Any]) -> dict[str, Any]:
    allowed = {"text", "catalog_ids", "brand_ids", "size_ids", "color_ids", "conditions", "price_from", "price_to"}
    return {k: v for k, v in (filters or {}).items() if k in allowed}
