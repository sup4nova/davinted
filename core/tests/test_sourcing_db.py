from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from autolister.models import Event, Item, MarketListing, Monitor, Purchase, SellerList, SourcingSeen
from autolister.sourcing.actions import Actions
from autolister.sourcing.pricewatch import add_watch, check_watches
from autolister.sourcing.purchase import PurchaseError, PurchaseService
from autolister.sourcing.runner import RateLimiter, Sourcing
from autolister.vinted.api import UncertainOutcome, VintedBlocked, VintedError
from autolister.workers.intake import Intake

from .conftest import make_photo

TZ = ZoneInfo("Europe/Paris")
DAY = datetime(2026, 6, 3, 14, 0, tzinfo=TZ)
NIGHT = datetime(2026, 6, 3, 2, 0, tzinfo=TZ)


class Notif:
    def __init__(self):
        self.cards, self.texts = [], []

    def send_card(self, card):
        self.cards.append(card)

    def send_text(self, text):
        self.texts.append(text)


class Anon:
    def __init__(self, found=None, raises=None, detail=None):
        self.found, self.raises, self.detail_data, self.calls = found or [], list(raises or []), detail or {}, []

    def search_listings(self, **kw):
        self.calls.append(("search", kw))
        if self.raises:
            exc = self.raises.pop(0)
            if exc:
                raise exc
        return self.found

    def listing_detail(self, vid):
        self.calls.append(("detail", vid))
        return self.detail_data


def listing(i=1, price="12", total="13.30", **kw):
    return {"id": i, "title": "Jean Levi's 501 bleu", "price": price, "total_price": total, "brand": "Levi's", "size": "M",
            "condition": "Très bon état", "seller_id": 7, "url": f"https://www.vinted.fr/items/{i}", "photo": "p", **kw}


def seed(db, comps=16):
    with db() as s:
        m = Monitor(name="levis", filters={"text": "levis", "catalog_ids": [1839]}, local_rules={"exclude": ["enfant"]})
        s.add(m)
        for i in range(comps):
            s.add(MarketListing(vinted_item_id=100000 + i, title="Jean Levi's", brand="Levi's", catalog_id=1839, size="M",
                                condition="Très bon état", price=Decimal(30 + i % 3), gone_at=DAY if i % 2 == 0 else None))
        s.flush()
        return m.id


def sourcing(cfg, db, api, notif, at=DAY, **kw):
    return Sourcing(cfg, api, session=db, notifier=notif, now=lambda: at, **kw)


def seen(db):
    with db() as s:
        return {r.vinted_item_id: r for r in s.scalars(select(SourcingSeen))}


def test_good_deal_alerts_once_with_numbers_and_never_again(db, cfg):
    seed(db)
    api, notif = Anon([listing()], detail={"photo_count": 4, "seller_reviews": 30, "seller_rating": 5}), Notif()
    rep, cards = sourcing(cfg, db, api, notif).run_once()
    assert (rep.searched, rep.new, rep.alerted) == (1, 1, 1) and len(notif.cards) == 1
    s = cards[0].score
    assert Decimal(s["margin"]) > 10 and s["comps"] == 8 and not s["weak"]  # 8 confirmed-gone comparables and cards[0].flags == []
    assert seen(db)[1].status == "alerted" and seen(db)[1].score["deal_score"] >= 0.6
    assert ("detail", 1) in api.calls  # a candidate gets its detail page read, once
    sourcing(cfg, db, api, notif, limiter=RateLimiter(20)).run_once()
    assert len(notif.cards) == 1  # same listing: nothing new (deduplicated by the primary key)


def test_local_rules_filter_and_remember(db, cfg):
    seed(db)
    api = Anon([listing(2, title="Jean Levi's enfant")])
    rep, _ = sourcing(cfg, db, api, Notif()).run_once()
    assert (rep.new, rep.filtered, rep.alerted) == (1, 1, 0)
    assert seen(db)[2].status == "filtered" and "enfant" in seen(db)[2].score["reasons"][0]


def test_weak_or_unprofitable_listings_do_not_alert(db, cfg):
    seed(db, comps=3)
    notif = Notif()
    rep, cards = sourcing(cfg, db, Anon([listing(3)]), notif).run_once()
    assert notif.cards == [] and cards and cards[0].score["weak"]  # a weak estimate waits for the digest, never instant
    assert rep.digested == 1


def test_instant_becomes_digest_at_night_and_flushes_in_the_morning(db, cfg):
    seed(db)
    notif = Notif()
    cfg.sourcing.monitor_hours = "00:00-23:59"
    rep, _ = sourcing(cfg, db, Anon([listing(5)]), notif, at=NIGHT).run_once()
    assert rep.alerted == 0 and rep.digested == 1 and notif.cards == [] and seen(db)[5].status == "digest"
    assert sourcing(cfg, db, Anon(), notif, at=NIGHT).flush_digest() == 0  # still quiet
    assert sourcing(cfg, db, Anon(), notif, at=DAY).flush_digest() == 1
    assert len(notif.texts) == 1 and "1 annonce" in notif.texts[0] and seen(db)[5].status == "alerted"


def test_a_refusal_pauses_every_monitor_and_nothing_retries(db, cfg):
    seed(db)
    with db() as s:
        s.add(Monitor(name="autre", filters={"text": "pull"}))
    api, notif = Anon(raises=[VintedBlocked("403 anti-bot")]), Notif()
    rep, _ = sourcing(cfg, db, api, notif).run_once()
    assert rep.paused and len(api.calls) == 1 and "pause" in notif.texts[0].lower()
    with db() as s:
        assert all(m.paused_reason for m in s.scalars(select(Monitor)))
    api2 = Anon([listing(9)])
    assert sourcing(cfg, db, api2, notif).run_once()[0].searched == 0 and api2.calls == []  # stays paused


def test_request_cap_spreads_monitors_over_cycles(db, cfg):
    seed(db)
    with db() as s:
        s.add(Monitor(name="b", filters={"text": "pull"}))
    api = Anon()
    rep, _ = sourcing(cfg, db, api, Notif(), limiter=RateLimiter(1)).run_once()
    assert rep.searched == 1 and "plafond" in rep.notes[0]
    rep, _ = sourcing(cfg, db, api, Notif(), at=DAY.replace(minute=30), limiter=RateLimiter(1)).run_once()
    assert rep.searched == 1  # the other one, not the first again
    with db() as s:
        assert all(m.last_run_at for m in s.scalars(select(Monitor)))


def test_outside_watch_hours_and_dry_run_touch_nothing(db, cfg):
    seed(db)
    assert sourcing(cfg, db, Anon([listing()]), Notif(), at=NIGHT).run_once()[0].notes == ["hors des heures de veille"]
    api = Anon([listing(7)])
    _rep, cards = sourcing(cfg, db, api, Notif(), at=NIGHT).run_once(dry_run=True)
    assert cards and seen(db) == {}  # shown, never stored, never sent


# -- purchases --------------------------------------------------------------------------------


class Shop:
    def __init__(self, total="23.40", ready=True, pay_status="card_payment_confirmed", pay_raises=None, prep_raises=None):
        self.total, self.ready, self.pay_status, self.pay_raises, self.prep_raises = total, ready, pay_status, pay_raises, prep_raises
        self.paid, self.prepared = [], 0

    def checkout_prepare(self, vid):
        if self.prep_raises:
            raise self.prep_raises
        self.prepared += 1
        return {"purchase_id": f"P{vid}", "total": self.total, "checkout_url": f"https://www.vinted.fr/checkout?purchase_id=P{vid}",
                "ready": self.ready, "problems": []}

    def checkout_pay(self, purchase_id, confirmed_total):
        self.paid.append((purchase_id, confirmed_total))
        if self.pay_raises:
            raise self.pay_raises
        return {"status": self.pay_status, "reason": "ok", "checkout_url": None}


def svc(cfg, db, shop, mode="native_link"):
    cfg.sourcing.purchase_mode = mode
    return PurchaseService(cfg, shop, session=db, now=lambda: DAY)


def buy(service, vid=1, price="20"):
    return service.start(vid, title="Jean Levi's", price=Decimal(price), est_resale=Decimal(40), est_margin=Decimal(15))


def test_native_link_hands_over_vinteds_page_and_pays_nothing(db, cfg):
    shop = Shop()
    s = svc(cfg, db, shop)
    p = buy(s)
    assert p.state == "PREPARED" and p.mode == "native_link" and "checkout?purchase_id=P1" in p.checkout_url and shop.paid == []
    with pytest.raises(PurchaseError, match="déjà en cours"):
        buy(s)  # one open purchase per listing: no double buy by construction
    with pytest.raises(PurchaseError, match="n'attend pas"):
        s.confirm(p.id, "23,40")  # native links are never paid by the Core


def test_assisted_pays_only_after_the_exact_total_and_only_once(db, cfg):
    shop = Shop()
    s = svc(cfg, db, shop, "assisted")
    p = buy(s)
    assert p.state == "AWAITING_HUMAN" and p.quoted_total == Decimal("23.40")
    for wrong in ("23,41", "23", "abc"):
        with pytest.raises(PurchaseError):
            s.confirm(p.id, wrong)
    assert shop.paid == []  # three wrong tries, no payment
    done = s.confirm(p.id, "23,40 €")
    assert done.state == "PAID" and shop.paid == [("P1", "23.40")]
    with pytest.raises(PurchaseError):
        s.confirm(p.id, "23,40")  # a second confirmation cannot pay again
    assert len(shop.paid) == 1


def test_unclear_payment_outcome_is_uncertain_and_cannot_be_retried(db, cfg):
    shop = Shop(pay_raises=UncertainOutcome("coupé"))
    s = svc(cfg, db, shop, "assisted")
    p = buy(s)
    assert s.confirm(p.id, "23.40").state == "UNCERTAIN"
    with pytest.raises(PurchaseError):
        s.confirm(p.id, "23.40")
    with pytest.raises(PurchaseError, match="déjà en cours"):
        buy(s)  # and the listing stays locked until a human decides
    assert len(shop.paid) == 1
    assert s.mark_in_transit(p.id).state == "IN_TRANSIT"  # the human checked Vinted: it did go through


def test_refused_payment_cancels_and_a_failed_send_keeps_waiting(db, cfg):
    s = svc(cfg, db, Shop(pay_status="payment_refused"), "assisted")
    p = buy(s)
    assert s.confirm(p.id, "23,40").state == "CANCELLED"
    buy(s)  # cancelled purchases free the listing
    s2 = svc(cfg, db, Shop(pay_raises=VintedError("pas envoyé")), "assisted")
    q = buy(s2, vid=2)
    with pytest.raises(PurchaseError, match="non envoyé"):
        s2.confirm(q.id, "23,40")
    with db() as sess:
        assert sess.get(Purchase, q.id).state == "AWAITING_HUMAN"  # nothing left Vinted, still waiting


def test_spending_caps(db, cfg):
    cfg.sourcing.max_item_price_eur, cfg.sourcing.max_purchases_per_day, cfg.sourcing.daily_spend_cap_eur = 40, 2, 50
    s = svc(cfg, db, Shop())
    with pytest.raises(PurchaseError, match="par article"):
        buy(s, 1, "41")
    buy(s, 1)
    buy(s, 2)
    with pytest.raises(PurchaseError, match="2 achats"):
        buy(s, 3)
    cfg.sourcing.max_purchases_per_day = 9
    with pytest.raises(PurchaseError, match="dépense"):
        buy(s, 3)  # 23.40 * 2 + 23.40 > 50


def test_prepare_failure_is_a_readable_error_and_nothing_is_stored(db, cfg):
    s = svc(cfg, db, Shop(prep_raises=VintedError("HTTP 500")))
    with pytest.raises(PurchaseError, match="n'a pas préparé"):
        buy(s)
    with db() as sess:
        assert sess.scalars(select(Purchase)).all() == []


def test_a_purchase_feeds_the_stock_and_the_photo_pipeline(db, cfg):
    s = svc(cfg, db, Shop())
    p = buy(s)
    with pytest.raises(PurchaseError):
        s.mark_received(p.id)  # not paid yet
    p = s.mark_in_transit(p.id)
    with db() as sess:
        item = sess.get(Item, p.item_id)
        assert item.state == "PAUSED" and item.prev_state == "DETECTED" and item.cost == Decimal("23.40")
        assert item.source.startswith("sourcing:") and "en transit" in item.review_reasons[0]
        folder = item.folder
    s.mark_received(p.id)
    with db() as sess:
        assert sess.get(Item, p.item_id).state == "DETECTED"
    make_photo(cfg.paths.inbox / folder.rsplit("/", 1)[1] / "01.jpg", mark=3, size=(400, 300))
    res = Intake(cfg, session=db).scan_once()
    assert res and res[0].items == [p.item_id]  # the photos join the purchased item, no duplicate item
    with db() as sess:
        it = sess.get(Item, p.item_id)
        assert it.state == "GROUPED" and it.notes["cost"] == "23.40"
        assert len(sess.scalars(select(Item)).all()) == 1


# -- actions and price watch -------------------------------------------------------------------


class Account(Shop):
    def __init__(self):
        super().__init__()
        self.log = []

    def set_favourite(self, vid, on):
        self.log.append(("fav", vid, on))

    def offer_constraints(self, vid, price):
        return {"min_price": "17"}

    def send_offer(self, vid, price):
        self.log.append(("offer", vid, price))


def test_buttons_do_their_one_thing_and_are_budgeted(db, cfg):
    seed(db)
    with db() as s:
        s.add(SourcingSeen(vinted_item_id=1, title="Jean", price=Decimal(20), seller_id=7, score={"resale": "40", "margin": "15"}))
    cfg.sourcing.daily_actions_max = 3
    acc = Account()
    a = Actions(cfg, acc, session=db, now=lambda: DAY, sleep=lambda _s: None)
    assert a.handle("fav:1") == "ajoutée aux favoris" and acc.log[0] == ("fav", 1, True)
    assert "18" in a.handle("off:1") and acc.log[1] == ("offer", 1, 18.0)  # 10 % off, above Vinted's minimum 17
    assert a.handle("ign:1") == "ignorée" and seen(db)[1].status == "ignored"  # ignoring costs no account action
    assert "Paie toi-même" in a.handle("buy:1")
    assert "plafond" in a.handle("fav:1")  # 3 account actions today (fav, offer, buy prepare)
    assert a.handle("mute:7") == "vendeur muté"
    with db() as s:
        assert s.get(SellerList, 7).kind == "black"
        assert s.scalars(select(Event).where(Event.kind == "account_action")).all()
    assert a.handle("nonsense") == "commande illisible"


def test_price_watch_is_unique_and_reports_drops_and_gone(db, cfg):
    assert add_watch(55, title="Jean", session=db) and not add_watch(55, title="Jean", session=db)
    notif = Notif()

    class Api:
        def __init__(self):
            self.price, self.exists = "30", True

        def listing_exists(self, vid):
            return self.exists

        def search_listings(self, **kw):
            return [{"id": 55, "price": self.price}]

    api = Api()
    assert check_watches(cfg, api, notif, session=db, now=lambda: DAY) == []  # first read: sets the baseline
    api.price = "24"
    later = DAY.replace(hour=22)
    assert check_watches(cfg, api, notif, session=db, now=lambda: later) == ["Jean : 30.00 € → 24 €"]
    add_watch(56, title="Pull", session=db)
    api.exists = False
    assert any("plus en ligne" in x for x in check_watches(cfg, api, notif, session=db, now=lambda: later.replace(day=5)))
