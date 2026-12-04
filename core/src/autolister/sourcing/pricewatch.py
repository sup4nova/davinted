"""Price watch: a few specific listings, checked every ``price_watch_every_h`` hours, one watch per listing."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..config import Settings
from ..db import session as db_session
from ..models import PriceWatch
from ..vinted.api import VintedApi, VintedBlocked, VintedError
from .alerts import Notifier


def add_watch(vinted_item_id: int, *, title: str | None = None, url: str | None = None, alert_below: Decimal | None = None,
              session: Callable = db_session) -> bool:
    """False when this listing is already watched (the unique key is the deduplication)."""
    try:
        with session() as s:
            s.add(PriceWatch(vinted_item_id=vinted_item_id, title=title, url=url, alert_below=alert_below))
        return True
    except IntegrityError:
        return False


def check_watches(cfg: Settings, api: VintedApi, notifier: Notifier, *, session: Callable = db_session,
                  now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> list[str]:
    """Reads the seller's own wardrobe-free item pages: one ``listing_detail``-like read per due watch."""
    t = now()
    sent: list[str] = []
    with session() as s:
        for w in s.scalars(select(PriceWatch).where(PriceWatch.status == "active")):
            if w.last_checked_at and t - w.last_checked_at < timedelta(hours=cfg.sourcing.price_watch_every_h):
                continue
            try:
                exists = api.listing_exists(w.vinted_item_id)
                hits = api.search_listings(text=w.title or "", pages=1) if exists and w.title else []
            except VintedBlocked:
                notifier.send_text("Suivi des prix en pause : Vinted a refusé une requête.")
                return sent
            except VintedError:
                continue
            w.last_checked_at = t
            if not exists:
                w.status = "gone"
                sent.append(f"{w.title or w.vinted_item_id} : plus en ligne (vendu ou retiré)")
                continue
            mine = next((h for h in hits if int(h["id"]) == w.vinted_item_id), None)
            if mine is None:
                continue
            price = Decimal(str(mine["price"]))
            if mine.get("status", {}).get("is_reserved"):
                w.status = "reserved"
                sent.append(f"{w.title} : réservé")
            elif w.last_price is not None and price < w.last_price and (w.alert_below is None or price <= w.alert_below):
                w.status = "dropped"
                sent.append(f"{w.title} : {w.last_price} € → {price} €")
            w.last_price = price
    for line in sent:
        notifier.send_text(line)
    return sent
