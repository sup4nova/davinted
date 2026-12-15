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
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from ..config import BoosterCfg, Settings
from ..db import session as db_session
from ..models import BoosterAction, Item, ItemSnapshot, Photo
from ..notify import ntfy
from ..sourcing.alerts import in_window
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


def propose_relist(*, published_at: datetime, relist_count: int, favourites: int | None, now: datetime,
                   cfg: BoosterCfg) -> Proposal | None:
    """Fewer than ``relist_max_favourites`` likes after ``relist_after_days`` online, or (when
    ``relist_popular_after_days`` is set) any listing after that longer time.

    ``favourites`` is None when no reading of the current listing exists: then nothing is proposed."""
    age = now - published_at
    if relist_count >= cfg.max_relists_per_item or age < timedelta(days=cfg.relist_after_days) or favourites is None:
        return None
    online = f"{age.days} jours" if age >= timedelta(days=2) else f"{int(age.total_seconds() // 3600)} h"
    if favourites < cfg.relist_max_favourites:
        return Proposal(0, "relist", {}, f"en ligne depuis {online}, {favourites} like(s) seulement")
    if cfg.relist_popular_after_days is not None and age >= timedelta(days=cfg.relist_popular_after_days):
        return Proposal(0, "relist", {}, f"en ligne depuis {online}, {favourites} likes : relance programmée")
    return None


def propose_offers(*, price: Decimal, floor: Decimal | None, likers: list[dict[str, Any]], contacted: set[int],
                   cfg: BoosterCfg, slots: int | None = None) -> list[Proposal]:
    """Offers to people who liked the listing, newest first, never to someone in ``contacted``.

    At most ``slots`` of them (default ``cfg.offers_per_item``): a few at a time, not a burst of messages."""
    slots = cfg.offers_per_item if slots is None else slots
    new = max(_round(price * (100 - Decimal(str(cfg.offer_discount_pct))) / 100), floor_for(price, floor))
    if new >= price:
        return []
    return [Proposal(0, "offer_liker", {"user_id": int(u["user_id"]), "login": u.get("login"), "price": str(new)},
                     f"{u.get('login') or u['user_id']} a mis l'article en favori")
            for u in likers if int(u["user_id"]) not in contacted][:max(0, slots)]


# -- database side ---------------------------------------------------------------------------


def _gain(snaps: list[ItemSnapshot], since: datetime, field: str) -> int | None:
    """Increase of a counter since ``since`` (None when we have no snapshot that old)."""
    old = [x for x in snaps if x.ts <= since and getattr(x, field) is not None]
    new = [x for x in snaps if getattr(x, field) is not None]
    if not old or not new:
        return None
    return getattr(new[-1], field) - getattr(old[-1], field)


def _likes_by_item(api: VintedApi, now: datetime, min_age: timedelta) -> tuple[dict[int, list[dict[str, Any]]], dict[int, datetime]]:
    """All likes on my listings in one read, newest first, only those at least ``min_age`` old; and the
    time of the newest like of each listing, whatever its age."""
    from .collect import _ts

    out: dict[int, list[dict[str, Any]]] = {}
    newest: dict[int, datetime] = {}
    for like in api.item_likers():
        at = _ts(like.get("at"))
        if at is not None:
            vid = int(like["item_id"])
            newest[vid] = max(at, newest.get(vid, at))
        if at is not None and now - at < min_age:
            continue
        out.setdefault(int(like["item_id"]), []).append(like)
    return out, newest


def propose_all(cfg: Settings, api: VintedApi | None, *, session: Callable = db_session,
                now: datetime | None = None) -> list[Proposal]:
    """Create actions (skipping those already open): ``proposed``, or ``approved`` for the kinds in
    ``booster.auto_kinds``. ``api`` is only used to read the likes (one read for all listings)."""
    now = now or datetime.now(UTC)
    b = cfg.booster
    made: list[Proposal] = []
    likes, newest_like = _likes_by_item(api, now, timedelta(hours=b.offer_after_like_h)) if api is not None else ({}, {})
    with session() as s:
        local = now.astimezone(ZoneInfo(cfg.timezone))
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)  # "a day" is the local calendar day
        relists_today = s.scalar(select(func.count()).select_from(BoosterAction).where(
            BoosterAction.kind == "relist", BoosterAction.proposed_at >= midnight)) or 0
        last_relist = s.scalar(select(func.max(BoosterAction.proposed_at)).where(BoosterAction.kind == "relist"))
        gap = timedelta(hours=b.relist_min_gap_h)
        relist_room = max(0, b.relist_daily_max - relists_today)
        if gap and last_relist is not None and now - last_relist < gap:
            relist_room = 0
        elif gap:
            relist_room = min(relist_room, 1)  # spread over the day: one per run, the next one after the gap
        if b.relist_hours and not in_window(local, b.relist_hours):
            relist_room = 0  # outside the relist hours: offers and price drops only
        relist_pool: list[tuple[int, int, int, Proposal]] = []  # (likes, views, item id, proposal): weakest first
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
            offer_rows = list(s.scalars(select(BoosterAction).where(
                BoosterAction.item_id == item.id, BoosterAction.kind == "offer_liker",
                (BoosterAction.proposed_at >= now - timedelta(days=b.offer_cooldown_days))
                | BoosterAction.status.in_(["proposed", "approved"]))))
            offers: list[Proposal] = []
            if api is not None and item.price is not None and likes.get(item.vinted_item_id):
                slots = b.offers_per_item - len(offer_rows)
                if slots > 0:
                    offers = propose_offers(
                        price=item.price, floor=item.floor_price, likers=likes[item.vinted_item_id],
                        contacted={int(a.params.get("user_id", 0)) for a in offer_rows}, cfg=b, slots=slots)
            candidates.extend(offers)
            # relisting deletes the listing: never while an offer on it is waiting, or was made too recently
            grace = now - timedelta(hours=b.relist_offer_grace_h)
            protected = offers or any(a.status in ("proposed", "approved") or a.proposed_at >= grace for a in offer_rows)
            # a fresh like is waiting for its offer: relisting now would delete it before the offer goes out
            if item.vinted_item_id in newest_like:
                item.notes = {**(item.notes or {}), "last_like_at": newest_like[item.vinted_item_id].isoformat()}
            last_like = (item.notes or {}).get("last_like_at")
            if last_like and now - datetime.fromisoformat(last_like) < timedelta(hours=b.offer_after_like_h + 1):
                protected = True
            if item.published_at and "relist" not in open_kinds and not protected and relist_room:
                current = [x for x in snaps if x.ts >= item.published_at and x.favourites is not None]
                p = propose_relist(published_at=item.published_at, relist_count=item.relist_count,
                                   favourites=current[-1].favourites if current else None, now=now, cfg=b)
                if p:
                    if (item.notes or {}).get("description_next"):
                        p = Proposal(p.item_id, p.kind, {"description": item.notes["description_next"]},
                                     p.reason + " ; nouvelle description à la republication")
                    views = current[-1].views if current and current[-1].views is not None else 0
                    relist_pool.append((current[-1].favourites, views, item.id, Proposal(item.id, p.kind, p.params, p.reason)))
            for p in candidates:
                _add(s, b, item.id, p, now, made)
        # relists: the weakest listings first (fewest likes, then fewest views), within the room left today
        for _, _, item_id, p in sorted(relist_pool, key=lambda r: r[:3])[:relist_room]:
            _add(s, b, item_id, p, now, made)
    return made


def _add(s: Any, b: BoosterCfg, item_id: int, p: Proposal, now: datetime, made: list[Proposal]) -> None:
    auto = p.kind in b.auto_kinds
    s.add(BoosterAction(item_id=item_id, kind=p.kind, params=p.params, proposed_at=now,
                        reason=p.reason + (" (approuvé automatiquement)" if auto else ""),
                        status="approved" if auto else "proposed", decided_at=now if auto else None))
    made.append(Proposal(item_id, p.kind, p.params, p.reason))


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
        next_text = (item.notes or {}).get("description_next") or None  # a reviewed rewrite, published at relist
        if kind == "relist" and cfg.booster.relist_rotate_cover and len(paths) > 1:
            k = (item.relist_count + 1) % len(paths)  # next photo as cover, the others keep their order
            paths = [paths[k]] + paths[:k] + paths[k + 1:]
    outcome, detail, new_id = "done", "", None
    try:
        if vinted_id is None:
            raise VintedError("l'article n'est pas en ligne")
        if kind == "drop_price":
            api.set_price(vinted_id, float(params["to"]))
        elif kind == "offer_liker":
            api.offer_to_liker(vinted_id, int(params["user_id"]), float(params["price"]), None)
        elif kind == "relist":
            new_id = api.relist(vinted_id, paths, description=next_text)["id"]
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
            if next_text:
                item.description = next_text
                item.notes = {k: v for k, v in (item.notes or {}).items() if k != "description_next"}
        title = item.title or f"article {item.id}"
    if kind == "relist" and outcome != "blocked":  # blocked: nothing changed, it is retried later
        _notify_relist(cfg, title, outcome, detail, new_id, vinted_id, bool(next_text))
    return ActionResult(action_id, kind, outcome, detail)


def _notify_relist(cfg: Settings, title: str, outcome: str, detail: str, new_id: int | None, old_id: int | None,
                   new_text: bool) -> None:
    url = f"https://www.vinted.{cfg.vinted.domain}/items/"
    if outcome == "done":
        ntfy(cfg.ntfy, f"{title}\n" + ("Nouvelle description en ligne.\n" if new_text else "") + f"{url}{new_id}",
             title="Annonce republiée", tags="white_check_mark", click=f"{url}{new_id}")
        return
    what = {"uncertain": "ancienne annonce peut-être supprimée sans nouvelle en ligne : vérifie ton profil",
            "failed": "échec, l'annonce n'a pas été touchée"}.get(outcome, outcome)
    ntfy(cfg.ntfy, f"{title}\n{what}\n{detail[:200]}", title="Republication à vérifier", tags="warning", priority=4,
         click=f"{url}{old_id}" if old_id else "")
