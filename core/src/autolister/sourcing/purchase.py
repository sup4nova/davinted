"""Purchases. The rule: no payment unless a person confirmed this exact total for this exact purchase.

native_link  the Core prepares the checkout and hands over Vinted's own page: you pay there.
assisted     the Core shows the exact total; you retype it; only then does it start the card payment, once.

Whatever is unclear ("uncertain") is never retried: a human looks at Vinted first.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy import func, select

from ..config import Settings
from ..db import session as db_session
from ..models import Event, Item, Purchase
from ..pipeline import State, resume
from ..vinted.api import UncertainOutcome, VintedApi, VintedError

log = logging.getLogger("purchase")

ALLOWED = {
    "PREPARED": {"AWAITING_HUMAN", "IN_TRANSIT", "CANCELLED", "UNCERTAIN"},
    "AWAITING_HUMAN": {"PAID", "IN_TRANSIT", "UNCERTAIN", "CANCELLED"},
    "PAID": {"IN_TRANSIT", "RECEIVED"},
    "UNCERTAIN": {"IN_TRANSIT", "CANCELLED"},    # a human decided after checking Vinted
    "IN_TRANSIT": {"RECEIVED"},
    "CANCELLED": set(), "RECEIVED": set(),
}
OPEN = ("PREPARED", "AWAITING_HUMAN", "UNCERTAIN", "PAID", "IN_TRANSIT")


class PurchaseError(Exception):
    """A readable reason the purchase cannot go on. Nothing was paid."""


def parse_total(text: str) -> Decimal:
    """What a person types: "23,40", "23.4 €", "23.40". Anything else is an error, never a guess."""
    m = re.fullmatch(r"\s*(\d+(?:[.,]\d{1,2})?)\s*(?:€|eur|euros?)?\s*", text.lower())
    if not m:
        raise PurchaseError("montant illisible : retape le total exact, par exemple 23,40")
    try:
        return Decimal(m.group(1).replace(",", ".")).quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise PurchaseError("montant illisible") from exc


def same_total(quoted: Decimal | None, typed: Decimal) -> bool:
    return quoted is not None and quoted.quantize(Decimal("0.01")) == typed.quantize(Decimal("0.01"))


class PurchaseService:
    def __init__(self, cfg: Settings, api: VintedApi, *, session: Callable = db_session,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.cfg, self.api, self.session, self.now = cfg, api, session, now

    # -- helpers ---------------------------------------------------------------------------

    def _move(self, p: Purchase, dst: str) -> None:
        if dst not in ALLOWED[p.state]:
            raise PurchaseError(f"achat {p.id} : {p.state} -> {dst} impossible")
        p.state, p.updated_at = dst, self.now()

    def _caps(self, s, price: Decimal, total: Decimal) -> None:
        c = self.cfg.sourcing
        if price > Decimal(str(c.max_item_price_eur)):
            raise PurchaseError(f"prix {price} € au-dessus du plafond par article ({c.max_item_price_eur} €)")
        day = self.now() - timedelta(days=1)
        today = s.scalars(select(Purchase).where(Purchase.created_at >= day, Purchase.state != "CANCELLED")).all()
        if len(today) >= c.max_purchases_per_day:
            raise PurchaseError(f"plafond de {c.max_purchases_per_day} achats par jour atteint")
        spent = sum((x.quoted_total or Decimal(0)) for x in today)
        if spent + total > Decimal(str(c.daily_spend_cap_eur)):
            raise PurchaseError(f"plafond de dépense du jour ({c.daily_spend_cap_eur} €) dépassé : {spent} € déjà engagés")

    # -- steps -----------------------------------------------------------------------------

    def start(self, vinted_item_id: int, *, title: str, price: Decimal, est_resale: Decimal | None = None,
              est_margin: Decimal | None = None, monitor_id: int | None = None) -> Purchase:
        mode = self.cfg.sourcing.purchase_mode
        with self.session() as s:
            if s.scalar(select(func.count()).select_from(Purchase).where(
                    Purchase.vinted_item_id == vinted_item_id, Purchase.state.in_(OPEN))):
                raise PurchaseError("un achat est déjà en cours pour cette annonce")
            self._caps(s, price, price)
        try:
            quote = self.api.checkout_prepare(vinted_item_id)  # builds the quote, pays nothing
        except VintedError as exc:
            raise PurchaseError(f"Vinted n'a pas préparé le paiement : {exc}") from exc
        total = Decimal(quote["total"]) if quote.get("total") else None
        with self.session() as s:
            if total is not None:
                self._caps(s, price, total)
            p = Purchase(vinted_item_id=vinted_item_id, title=title, mode=mode, state="PREPARED", quoted_total=total,
                         vinted_purchase_id=quote["purchase_id"], checkout_url=quote.get("checkout_url"),
                         est_resale=est_resale, est_margin=est_margin, monitor_id=monitor_id,
                         note="; ".join(quote.get("problems") or []) or None, created_at=self.now(), updated_at=self.now())
            if mode == "assisted":
                if not quote.get("ready") or total is None:
                    p.mode = "native_link"  # automatic payment impossible here: finish on Vinted's page
                    p.note = (p.note or "") + " paiement automatique impossible : utilise le lien"
                else:
                    p.state = "AWAITING_HUMAN"
            s.add(p)
            s.flush()
            s.expunge(p)
            return p

    def confirm(self, purchase_id: int, typed_total: str) -> Purchase:
        """Assisted mode only: the typed total must equal the quote to the cent, then pay once."""
        typed = parse_total(typed_total)
        with self.session() as s:
            p = s.get(Purchase, purchase_id)
            if p is None or p.mode != "assisted" or p.state != "AWAITING_HUMAN":
                raise PurchaseError("cet achat n'attend pas de confirmation")
            if not same_total(p.quoted_total, typed):
                raise PurchaseError(f"le total tapé ({typed} €) n'est pas celui de Vinted ({p.quoted_total} €) : rien n'est payé")
            p.confirmed_total, vid = typed, p.vinted_purchase_id
            pid_vinted, quoted = vid, str(p.quoted_total)
        try:
            out = self.api.checkout_pay(pid_vinted, quoted)
            status = out.get("status") or ""
        except UncertainOutcome:
            status, out = "payment_outcome_unknown", {"reason": "connexion coupée pendant le paiement"}
        except VintedError as exc:  # raised before any payment request was sent
            with self.session() as s:
                p = s.get(Purchase, purchase_id)
                p.note, p.updated_at = f"paiement non envoyé : {exc}", self.now()
            raise PurchaseError(f"paiement non envoyé : {exc}") from exc
        with self.session() as s:
            p = s.get(Purchase, purchase_id)
            if status in ("card_payment_confirmed", "card_payment_pending", "card_authentication_required"):
                self._move(p, "PAID")
                p.checkout_url = out.get("checkout_url") or p.checkout_url
            elif status == "card_payment_failed" or status == "payment_refused":
                self._move(p, "CANCELLED")
            else:  # anything unclear: stop, a human checks Vinted. No retry path exists from here.
                self._move(p, "UNCERTAIN")
            p.note = (out.get("reason") or "")[:300]
            s.flush()
            s.expunge(p)
            return p

    def cancel(self, purchase_id: int) -> None:
        with self.session() as s:
            p = s.get(Purchase, purchase_id)
            self._move(p, "CANCELLED")

    def mark_in_transit(self, purchase_id: int) -> Purchase:
        """The person paid (native link) or checked Vinted (uncertain): the item is on its way. Stock gets a placeholder."""
        with self.session() as s:
            p = s.get(Purchase, purchase_id)
            self._move(p, "IN_TRANSIT")
            if p.item_id is None:
                label = (p.title or f"achat {p.id}")[:60]
                item = Item(label=label, state=State.PAUSED.value, prev_state=State.DETECTED.value, source=f"sourcing:{p.id}",
                            cost=p.confirmed_total or p.quoted_total, title=p.title,
                            review_reasons=["Acheté — en transit"],
                            folder=str(self.cfg.paths.inbox / f"{_slug(label)}-{p.id}"))
                s.add(item)
                s.flush()
                p.item_id = item.id
                s.add(Event(item_id=item.id, kind="note", detail={"purchase": p.id, "cost": str(item.cost)}))
            s.flush()
            s.expunge(p)
            return p

    def mark_received(self, purchase_id: int) -> Purchase:
        """Arrived: the item leaves "in transit", its inbox folder is created, the photo pipeline takes over."""
        with self.session() as s:
            p = s.get(Purchase, purchase_id)
            if p.state in ("PAID", "UNCERTAIN", "PREPARED", "AWAITING_HUMAN"):
                raise PurchaseError("marque d'abord l'achat comme payé / en transit")
            self._move(p, "RECEIVED")
            item = s.get(Item, p.item_id)
            if item and item.state == State.PAUSED.value:
                resume(s, item)
                folder = Path(item.folder)
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "notes.txt").write_text(f"achat: {item.cost}\n", encoding="utf-8")
            s.flush()
            s.expunge(p)
            return p


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "achat"
