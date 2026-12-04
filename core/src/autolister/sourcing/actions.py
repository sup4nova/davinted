"""Account actions on a card (favourite, offer, buy, ignore, mute). A person pressed the button each time.

Rate limited (``account_action_min_interval_s`` between two, ``daily_actions_max`` a day) on the account
session. An uncertain outcome is reported as such and never retried.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select

from ..config import Settings
from ..db import session as db_session
from ..models import Event, SellerList, SourcingSeen
from ..vinted.api import UncertainOutcome, VintedApi, VintedError
from .purchase import PurchaseError, PurchaseService


def suggest_offer(price: Decimal, constraints: dict[str, Any], pct: float = 10) -> Decimal:
    """A round offer ``pct`` % under the price, never under the minimum Vinted allows (read defensively)."""
    offer = (price * (100 - Decimal(str(pct))) / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    for key, value in constraints.items():
        if "min" in key.lower():
            amount = value.get("amount") if isinstance(value, dict) else value
            if amount is not None and str(amount).replace(".", "", 1).isdigit():
                offer = max(offer, Decimal(str(amount)))
    return min(offer, price)


class Actions:
    def __init__(self, cfg: Settings, api: VintedApi, *, session: Callable = db_session,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC), sleep: Callable[[float], None] = time.sleep) -> None:
        self.cfg, self.api, self.session, self.now, self.sleep = cfg, api, session, now, sleep
        self.purchases = PurchaseService(cfg, api, session=session, now=now)
        self._last = 0.0

    def _budget(self) -> None:
        c = self.cfg.sourcing
        with self.session() as s:
            n = s.scalar(select(func.count()).select_from(Event).where(
                Event.kind == "account_action", Event.ts >= self.now() - timedelta(days=1))) or 0
        if n >= c.daily_actions_max:
            raise PurchaseError(f"plafond de {c.daily_actions_max} actions par jour atteint")
        wait = c.account_action_min_interval_s - (time.monotonic() - self._last)
        if wait > 0:
            self.sleep(wait)
        self._last = time.monotonic()

    def _log(self, what: str, vid: int) -> None:
        with self.session() as s:
            s.add(Event(kind="account_action", detail={"action": what, "vinted_item_id": vid}))

    def _status(self, vid: int, status: str) -> SourcingSeen | None:
        with self.session() as s:
            row = s.get(SourcingSeen, vid)
            if row:
                row.status = status
                s.flush()
                s.expunge(row)
            return row

    def handle(self, data: str) -> str:
        """``fav:<id>``, ``off:<id>``, ``buy:<id>``, ``ign:<id>``, ``mute:<seller>``. Returns the reply to show."""
        try:
            action, _, arg = data.partition(":")
            ident = int(arg)
        except ValueError:
            return "commande illisible"
        try:
            if action == "ign":
                self._status(ident, "ignored")
                return "ignorée"
            if action == "mute":
                with self.session() as s:
                    if ident and s.get(SellerList, ident) is None:
                        s.add(SellerList(seller_id=ident, kind="black", reason="muté depuis une alerte"))
                return "vendeur muté"
            self._budget()
            if action == "fav":
                self.api.set_favourite(ident, True)
                self._log("favourite", ident)
                self._status(ident, "favourited")
                return "ajoutée aux favoris"
            if action == "off":
                row = self._status(ident, "offered")
                price = row.price if row and row.price else None
                if price is None:
                    return "prix inconnu : fais l'offre dans le Studio"
                offer = suggest_offer(price, self.api.offer_constraints(ident, float(price)), self.cfg.booster.offer_discount_pct)
                self.api.send_offer(ident, float(offer))
                self._log("offer", ident)
                return f"offre de {offer} € envoyée"
            if action == "buy":
                with self.session() as s:
                    row = s.get(SourcingSeen, ident)
                    title, price, sc, mon = (row.title, row.price, row.score, row.monitor_id) if row else ("", None, {}, None)
                if price is None:
                    return "annonce inconnue"
                p = self.purchases.start(ident, title=title, price=price, est_resale=_d(sc.get("resale")),
                                         est_margin=_d(sc.get("margin")), monitor_id=mon)
                self._log("checkout_prepare", ident)
                self._status(ident, "buying")
                if p.state == "AWAITING_HUMAN":
                    return f"Total exact : {p.quoted_total} €. Confirme dans le Studio en le retapant (achat #{p.id})."
                return f"Paie toi-même sur la page Vinted : {p.checkout_url} (achat #{p.id})"
        except PurchaseError as exc:
            return f"refusé : {exc}"
        except UncertainOutcome as exc:
            return f"résultat incertain, vérifie sur Vinted avant tout : {exc}"
        except VintedError as exc:
            return f"échec : {exc}"
        return "commande inconnue"


def _d(v: Any) -> Decimal | None:
    try:
        return Decimal(str(v)) if v not in (None, "") else None
    except Exception:  # noqa: BLE001
        return None
