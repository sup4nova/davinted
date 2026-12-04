"""booster: proposals first, a human approves, the Core executes one at a time.

It does only what a seller does by hand on their own account:
- lower the price of a listing nobody is looking at (never under the floor price);
- offer a price to someone who favourited the item, once per cooldown;
- relist one stale listing, at most ``max_relists_per_item`` times (never a loop).

No fake activity, nothing aimed at people who did not show interest. Every action needs an approval
in the Studio, is rate limited, and an uncertain result stops the run: Vinted is checked by a human.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from ..config import BoosterCfg, Settings
from ..db import session as db_session
from ..models import BoosterAction, Item, ItemSnapshot, Photo
from ..vinted.api import UncertainOutcome, VintedApi, VintedBlocked, VintedError

log = logging.getLogger("booster")
LIVE = ("PUBLISHED",)


@dataclass(frozen=True)
class Proposal:
    item_id: int
    kind: str
    params: dict[str, Any]
    reason: str


def _round(v: Decimal) -> Decimal:
    return v.quantize(Decimal(1), rounding=ROUND_HALF_UP)


def floor_for(price: Decimal, floor: Decimal | None) -> Decimal:
    """The lowest price the booster may propose: the seller's floor, else half of the current price."""
    return floor if floor is not None else _round(price / 2)


def propose_drop(*, price: Decimal, floor: Decimal | None, price_set_at: datetime, fav_gain: int | None,
                 views_gain: int | None, now: datetime, cfg: BoosterCfg) -> Proposal | None:
    """Stale = price unchanged for ``stale_days`` and no new favourite in that time. Returns params or None."""
    if now - price_set_at < timedelta(days=cfg.stale_days):
        return None
    if fav_gain is None or fav_gain > 0:  # unknown or still attracting interest: leave it alone
        return None
    new = _round(price * (100 - Decimal(str(cfg.drop_pct))) / 100)
    low = floor_for(price, floor)
    new = max(new, low)
    if new >= price:
        return None
    days = (now - price_set_at).days
    return Proposal(0, "drop_price", {"from": str(price), "to": str(new)},
                    f"{days} jours au même prix, aucun nouveau favori" + (f", {views_gain} vues" if views_gain is not None else ""))


def propose_relist(*, published_at: datetime, relist_count: int, fav_gain_total: int | None, now: datetime,
                   cfg: BoosterCfg) -> Proposal | None:
    if relist_count >= cfg.max_relists_per_item or now - published_at < timedelta(days=cfg.relist_after_days):
        return None
    if fav_gain_total is not None and fav_gain_total >= 5:  # it attracts people: relisting would waste that
        return None
    return Proposal(0, "relist", {}, f"en ligne depuis {(now - published_at).days} jours, peu d'intérêt")


def propose_offers(*, price: Decimal, floor: Decimal | None, likers: list[dict[str, Any]], contacted: set[int],
                   cfg: BoosterCfg) -> list[Proposal]:
    new = max(_round(price * (100 - Decimal(str(cfg.offer_discount_pct))) / 100), floor_for(price, floor))
    if new >= price:
        return []
    return [Proposal(0, "offer_liker", {"user_id": int(u["user_id"]), "login": u.get("login"), "price": str(new)},
                     f"{u.get('login') or u['user_id']} a mis l'article en favori")
            for u in likers if int(u["user_id"]) not in contacted][:1]  # one at a time: no bursts of messages


# -- database side ---------------------------------------------------------------------------


def _gain(snaps: list[ItemSnapshot], since: datetime, field: str) -> int | None:
    """Increase of a counter since ``since`` (None when we have no snapshot that old)."""
    old = [x for x in snaps if x.ts <= since and getattr(x, field) is not None]
    new = [x for x in snaps if getattr(x, field) is not None]
    if not old or not new:
        return None
    return getattr(new[-1], field) - getattr(old[-1], field)


def propose_all(cfg: Settings, api: VintedApi | None, *, session: Callable = db_session,
                now: datetime | None = None) -> list[Proposal]:
    """Create ``proposed`` actions (skipping those already open). ``api`` is only used to read likers."""
    now = now or datetime.now(UTC)
    b = cfg.booster
    made: list[Proposal] = []
    with session() as s:
        relists_today = s.scalar(select(func.count()).select_from(BoosterAction).where(
            BoosterAction.kind == "relist", BoosterAction.proposed_at >= now - timedelta(days=1))) or 0
        for item in s.scalars(select(Item).where(Item.state.in_(LIVE), Item.vinted_item_id.is_not(None),
                                                 Item.sold_at.is_(None)).order_by(Item.id)):
            snaps = list(s.scalars(select(ItemSnapshot).where(ItemSnapshot.item_id == item.id).order_by(ItemSnapshot.ts)))
            open_kinds = set(s.scalars(select(BoosterAction.kind).where(
                BoosterAction.item_id == item.id, BoosterAction.status.in_(["proposed", "approved"]))))
            since = now - timedelta(days=b.stale_days)
            candidates: list[Proposal] = []
            if item.price is not None and item.price_set_at and "drop_price" not in open_kinds:
                p = propose_drop(price=item.price, floor=item.floor_price, price_set_at=item.price_set_at,
                                 fav_gain=_gain(snaps, since, "favourites"), views_gain=_gain(snaps, since, "views"),
                                 now=now, cfg=b)
                if p:
                    candidates.append(p)
            if item.published_at and "relist" not in open_kinds and relists_today + sum(m.kind == "relist" for m in made) < b.relist_daily_max:
                p = propose_relist(published_at=item.published_at, relist_count=item.relist_count,
                                   fav_gain_total=_gain(snaps, item.published_at, "favourites"), now=now, cfg=b)
                if p:
                    candidates.append(p)
            if api is not None and item.price is not None and "offer_liker" not in open_kinds:
                recent = set()
                for params in s.scalars(select(BoosterAction.params).where(
                        BoosterAction.item_id == item.id, BoosterAction.kind == "offer_liker",
                        BoosterAction.proposed_at >= now - timedelta(days=b.offer_cooldown_days))):
                    recent.add(int(params.get("user_id", 0)))
                if not recent and (snaps and (snaps[-1].favourites or 0) > 0):
                    candidates.extend(propose_offers(price=item.price, floor=item.floor_price,
                                                     likers=api.likers(item.vinted_item_id), contacted=recent, cfg=b))
            for p in candidates:
                s.add(BoosterAction(item_id=item.id, kind=p.kind, params=p.params, reason=p.reason))
                made.append(Proposal(item.id, p.kind, p.params, p.reason))
    return made


@dataclass
class ActionResult:
    action_id: int
    kind: str
    outcome: str  # done | failed | uncertain | blocked | deferred
    detail: str = ""


def execute_approved(cfg: Settings, api: VintedApi, *, session: Callable = db_session,
                     now: Callable[[], datetime] = lambda: datetime.now(UTC),
                     sleep: Callable[[float], None] = time.sleep) -> list[ActionResult]:
    """Run approved actions one by one, ``action_interval_s`` apart, up to ``daily_max_actions`` a day."""
    b = cfg.booster
    results: list[ActionResult] = []
    with session() as s:
        done_today = s.scalar(select(func.count()).select_from(BoosterAction).where(
            BoosterAction.status == "done", BoosterAction.executed_at >= now() - timedelta(days=1))) or 0
        ids = list(s.scalars(select(BoosterAction.id).where(BoosterAction.status == "approved").order_by(BoosterAction.decided_at)))
    for n, action_id in enumerate(ids):
        if done_today + len([r for r in results if r.outcome == "done"]) >= b.daily_max_actions:
            results.append(ActionResult(action_id, "-", "deferred", f"plafond de {b.daily_max_actions} actions par jour"))
            break
        if n:
            sleep(b.action_interval_s)
        res = _execute(action_id, cfg, api, session, now)
        results.append(res)
        if res.outcome in ("uncertain", "blocked"):
            break
    return results


def _execute(action_id: int, cfg: Settings, api: VintedApi, session: Callable, now: Callable[[], datetime]) -> ActionResult:
    with session() as s:
        a = s.get(BoosterAction, action_id)
        item = s.get(Item, a.item_id)
        kind, params = a.kind, dict(a.params)
        vinted_id, paths = item.vinted_item_id, [Path(p.upload_path) for p in s.scalars(
            select(Photo).where(Photo.item_id == item.id, Photo.excluded.is_(False)).order_by(Photo.position)) if p.upload_path]
    outcome, detail, new_id = "done", "", None
    try:
        if vinted_id is None:
            raise VintedError("l'article n'est pas en ligne")
        if kind == "drop_price":
            api.set_price(vinted_id, float(params["to"]))
        elif kind == "offer_liker":
            api.offer_to_liker(vinted_id, int(params["user_id"]), float(params["price"]), None)
        elif kind == "relist":
            new_id = api.relist(vinted_id, paths)["id"]
    except VintedBlocked as exc:
        outcome, detail = "blocked", str(exc)
    except UncertainOutcome as exc:
        outcome, detail = "uncertain", str(exc)
    except VintedError as exc:
        outcome, detail = "failed", str(exc)
    with session() as s:
        a = s.get(BoosterAction, action_id)
        item = s.get(Item, a.item_id)
        if outcome == "blocked":
            return ActionResult(action_id, kind, outcome, detail)  # stays approved: nothing was applied
        a.status = "done" if outcome == "done" else "failed"
        a.executed_at, a.result = now(), {"outcome": outcome, "detail": detail}
        if outcome == "done" and kind == "drop_price":
            item.price, item.price_set_at = Decimal(params["to"]), now()
        elif outcome == "done" and kind == "relist":
            item.vinted_item_id, item.relist_count, item.published_at, item.price_set_at = new_id, item.relist_count + 1, now(), now()
    return ActionResult(action_id, kind, outcome, detail)
