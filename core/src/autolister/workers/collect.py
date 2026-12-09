"""collect: my own listings (views, favourites, sold) and the market (listings, prices, still online?).

Read-only toward Vinted. Only fields useful for decisions are stored: no seller profiles beyond the
id, no photos of other sellers, no message contents. For other sellers' listings that includes the
public description, photo count and publication date (one page read each, bounded per run).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from ..config import Settings
from ..db import session as db_session
from ..models import Item, ItemSnapshot, MarketListing, MarketPrice, MarketQuery
from ..vinted.api import VintedApi, VintedBlocked, VintedError

log = logging.getLogger("collect")


def _dec(v: Any) -> Decimal | None:
    try:
        return Decimal(str(v)) if v not in (None, "") else None
    except Exception:  # noqa: BLE001
        return None


def _ts(v: Any) -> datetime | None:
    """A timestamp as Vinted gives it: epoch seconds (int or str) or ISO 8601. None when unreadable."""
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)) or str(v).isdigit():
            return datetime.fromtimestamp(float(v), UTC)
        d = datetime.fromisoformat(str(v))
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    except (ValueError, OverflowError, OSError):
        return None


def collect_own(api: VintedApi, *, session: Callable = db_session, now: datetime | None = None) -> dict[str, int]:
    """One snapshot per listing of mine that the database knows; marks sold items."""
    now = now or datetime.now(UTC)
    listings = {it["id"]: it for it in api.my_listings()}
    snaps = sold = 0
    with session() as s:
        for item in s.scalars(select(Item).where(Item.vinted_item_id.is_not(None))):
            it = listings.get(item.vinted_item_id)
            if it is None:
                continue
            flags = {k: it[k] for k in ("is_closed", "is_reserved", "is_hidden") if it.get(k)}
            s.add(ItemSnapshot(item_id=item.id, ts=now, views=it.get("views"), favourites=it.get("favourites"),
                               price=_dec(it.get("price")), flags=flags))
            snaps += 1
            if it.get("is_closed") and item.sold_at is None:
                item.sold_at, item.sold_price = now, _dec(it.get("price")) or item.price
                sold += 1
    return {"snapshots": snaps, "newly_sold": sold}


def collect_market(api: VintedApi, cfg: Settings, *, session: Callable = db_session,
                   now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(UTC)
    seen = new = changed = 0
    with session() as s:
        for q in s.scalars(select(MarketQuery).where(MarketQuery.active.is_(True))):
            rows = api.search_listings(text=q.text, catalog_id=q.catalog_id, brand_id=q.brand_id,
                                       price_from=float(q.price_from) if q.price_from else None,
                                       price_to=float(q.price_to) if q.price_to else None, pages=cfg.collect.market_pages)
            for r in rows:
                seen += 1
                price = _dec(r.get("price"))
                row = s.get(MarketListing, int(r["id"]))
                if row is None:
                    row = MarketListing(vinted_item_id=int(r["id"]), query_id=q.id, first_seen_at=now, title=r.get("title") or "")
                    s.add(row)
                    new += 1
                    if price is not None:
                        s.flush()
                        s.add(MarketPrice(vinted_item_id=row.vinted_item_id, ts=now, price=price))
                elif price is not None and row.price is not None and price != row.price:
                    s.add(MarketPrice(vinted_item_id=row.vinted_item_id, ts=now, price=price))
                    changed += 1
                row.last_seen_at, row.gone_at = now, None
                row.title, row.brand, row.size, row.condition = r.get("title") or row.title, r.get("brand"), r.get("size"), r.get("condition")
                row.price, row.total_price = price, _dec(r.get("total_price"))
                row.favourites, row.views = r.get("favourite_count"), r.get("view_count")
                row.seller_id, row.url = r.get("seller_id"), r.get("url")
                if q.catalog_id:
                    row.catalog_id = q.catalog_id
            q.last_run_at = now
    return {"seen": seen, "new": new, "price_changes": changed}


def check_gone(api: VintedApi, cfg: Settings, *, session: Callable = db_session, now: datetime | None = None) -> dict[str, int]:
    """Listings that dropped out of the first result pages are not necessarily sold: ask Vinted, a few per run."""
    now = now or datetime.now(UTC)
    limit = cfg.collect.gone_checks_per_run
    checked = gone = 0
    if limit <= 0:
        return {"checked": 0, "gone": 0}
    cutoff = now - timedelta(days=cfg.collect.gone_after_days)
    with session() as s:
        for row in s.scalars(select(MarketListing).where(MarketListing.gone_at.is_(None), MarketListing.last_seen_at < cutoff)
                             .order_by(MarketListing.last_seen_at).limit(limit)):
            checked += 1
            if api.listing_exists(row.vinted_item_id):
                row.last_seen_at = now  # still online, just out of the scanned pages
            else:
                row.gone_at = now
                gone += 1
    return {"checked": checked, "gone": gone}


def fetch_details(api: VintedApi, cfg: Settings, *, session: Callable = db_session,
                  now: datetime | None = None) -> dict[str, int]:
    """Read the page of market listings still online that have no details yet, newest first, a few per run.

    A refusal from Vinted (403/429) stops the run and is raised to the caller. A page that cannot be read
    is marked as done so it is not asked again; a listing that is gone is left to :func:`check_gone`.
    """
    now = now or datetime.now(UTC)
    limit = cfg.collect.detail_fetches_per_run
    done = empty = 0
    if limit <= 0:
        return {"details": 0, "details_empty": 0}
    with session() as s:
        rows = s.scalars(select(MarketListing).where(MarketListing.details_at.is_(None), MarketListing.gone_at.is_(None))
                         .order_by(MarketListing.first_seen_at.desc()).limit(limit)).all()
        for row in rows:
            try:
                d = api.listing_detail(row.vinted_item_id)
            except VintedBlocked:
                s.commit()  # keep what was read before the refusal
                raise
            except VintedError as exc:
                log.info("detail unavailable", extra={"data": {"listing": row.vinted_item_id, "why": str(exc)[:120]}})
                row.details_at = now
                empty += 1
                continue
            desc = (d.get("description") or "").strip()
            row.description = desc or None
            row.photo_count = d.get("photo_count")
            row.published_at = _ts(d.get("published_at"))
            if row.seller_id is None and d.get("seller_id") is not None:
                row.seller_id = int(d["seller_id"])
            row.details_at = now
            done += 1
    return {"details": done, "details_empty": empty}
