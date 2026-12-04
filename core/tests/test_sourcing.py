from datetime import UTC, datetime
from decimal import Decimal

import pytest

from autolister.config import SourcingCfg
from autolister.sourcing.actions import suggest_offer
from autolister.sourcing.alerts import Card, classify, in_window
from autolister.sourcing.purchase import PurchaseError, parse_total, same_total
from autolister.sourcing.rules import Rules, detail_stage, search_stage
from autolister.sourcing.runner import RateLimiter
from autolister.sourcing.score import buyer_cost, deal_score, estimate_resale, evaluate, risk_flags, select_comps
from autolister.sourcing.url import BadSearchUrl, parse_search_url

CFG = SourcingCfg()


def test_search_url_becomes_filters_and_shows_what_it_ignored():
    p = parse_search_url("https://www.vinted.fr/catalog?search_text=levis%20501&catalog[]=1839&brand_ids[]=10&brand_ids[]=11"
                         "&status_ids[]=2&status_ids[]=3&price_from=5&price_to=20,5&order=newest_first&page=2&time=123")
    assert p.filters == {"text": "levis 501", "catalog_ids": [1839], "brand_ids": [10, 11], "conditions": [2, 3],
                         "price_from": 5.0, "price_to": 20.5}
    assert set(p.ignored) == {"order", "page", "time"}
    assert "levis 501" in p.summary() and "20.5" in p.summary()


@pytest.mark.parametrize("url", ["", "ftp://www.vinted.fr/x", "https://evil.example/catalog?search_text=a", "https://notvinted.fr/c"])
def test_search_url_rejects_foreign_hosts(url):
    with pytest.raises(BadSearchUrl):
        parse_search_url(url)


def test_rules_whole_words_accents_lots_and_sellers():
    r = Rules(include=["levi's", "wrangler"], exclude=["enfant", "taille S"], exclude_lots=True)
    assert search_stage(r, {"title": "Jean Levi's 501", "seller_id": 1}, black=set(), white=set()) == []
    assert "aucun mot demandé" in search_stage(r, {"title": "Jean Diesel", "seller_id": 1}, black=set(), white=set())[0]
    assert search_stage(r, {"title": "Jean Levi's ENFANT", "seller_id": 1}, black=set(), white=set()) == ["mot exclu : enfant"]
    assert "lot détecté" in search_stage(r, {"title": "Lot de 3 jeans Levi's"}, black=set(), white=set())
    assert search_stage(r, {"title": "Jean Levi's x3"}, black=set(), white=set()) == ["lot détecté"]
    assert search_stage(r, {"title": "Pantalon enfantin Levi's"}, black=set(), white=set()) == []  # "enfant" is not "enfantin"
    assert search_stage(r, {"title": "x", "seller_id": 9}, black={9}, white=set())[0] == "vendeur en liste noire"
    assert search_stage(r, {"title": "x enfant", "seller_id": 9}, black={9}, white={9}) == []  # whitelist wins


def test_detail_rules_never_reject_on_unknown_values():
    r = Rules(min_photos=3, min_seller_rating=4.5, min_seller_reviews=5, countries=["FR"])
    assert detail_stage(r, {}) == []
    why = detail_stage(r, {"photo_count": 1, "seller_rating": 0.8, "seller_reviews": 2, "seller_country": "DE"})
    assert len(why) == 4 and "4.0 < 4.5" in why[1]


def comps(n, price=30, **kw):
    return [{"vinted_item_id": i, "brand": "Levi's", "catalog_id": 1, "size": "M", "condition": "Très bon état", "price": price + i % 3,
             "gone": i % 2 == 0, **kw} for i in range(n)]


def test_cohort_widens_until_enough_comparables():
    listing = {"id": 999, "brand": "Levi's", "catalog_id": 1, "size": "M", "condition": "Très bon état"}
    got, level = select_comps(comps(10), listing, 8)
    assert level == "brand+cat+size+cond" and len(got) == 10
    other = [{**c, "size": "L"} for c in comps(10)]
    assert select_comps(other, listing, 8)[1] == "brand+cat+cond"
    got3, level3 = select_comps(comps(3), listing, 8)
    assert len(got3) == 3 and level3 == "brand+cat+size+cond"  # nothing wider found either: the largest tried
    assert select_comps([], listing, 8) == ([], "none")


def test_resale_prefers_gone_listings_and_flags_small_samples():
    rows = [{"price": 20, "gone": True}] * 8 + [{"price": 40, "gone": False}] * 8
    r = estimate_resale(rows, "cat", 8)
    assert r.median == Decimal("20.00") and r.gone_share == 0.5 and not r.weak
    weak = estimate_resale([{"price": 20, "gone": False}] * 3, "cat", 8)
    assert weak.weak and weak.n == 3
    assert estimate_resale([], "none", 8).median is None


def test_buyer_cost_trusts_vinted_total_over_the_estimate():
    assert buyer_cost({"price": "20", "total_price": "22.10"}, None, CFG) == (Decimal("22.10"), False)
    cost, est = buyer_cost({"price": "20"}, Decimal("3.5"), CFG)
    assert est and cost == Decimal("25.20")  # 20 + 5 % + 0.70 + shipping


def test_evaluate_margin_roi_and_score_are_shown_numbers():
    listing = {"id": 999, "brand": "Levi's", "catalog_id": 1, "size": "M", "condition": "Très bon état", "price": "12",
               "total_price": "13.30"}
    sc = evaluate(listing, comps(16, price=30), CFG)
    assert sc["resale"] and Decimal(sc["margin"]) == Decimal(sc["resale"]) - Decimal("13.30") - Decimal("1.0")
    assert sc["roi"] > 1 and 0 < sc["deal_score"] <= 1 and not sc["weak"]
    none = evaluate(listing, [], CFG)
    assert none["resale"] is None and none["deal_score"] == 0.0


def test_deal_score_weights_are_config_not_a_black_box():
    kw = {"margin": Decimal(15), "roi": 1.0, "speed": 1.0, "confidence": 1.0}
    assert deal_score(cfg=CFG, **kw) == 1.0
    assert deal_score(cfg=SourcingCfg(weights={"margin": 1, "roi": 0, "speed": 0, "confidence": 0}),
                      **{**kw, "margin": Decimal("7.5")}) == 0.5


def test_risk_flags_inform_without_blocking():
    sc = {"resale": "60", "cost": "10", "weak": False}
    flags = risk_flags({"title": "Jean neuf"}, {"description": "Contacte-moi sur WhatsApp", "photo_count": 1, "seller_reviews": 0}, sc)
    assert len(flags) == 4 and risk_flags({"title": "ok"}, None, {"resale": "60", "cost": "40", "weak": False}) == []
    assert risk_flags({"title": "x"}, None, {"resale": "60", "cost": "10", "weak": True}) == []  # weak estimate: no claim


def test_alert_classification_and_quiet_hours():
    day, night = datetime(2026, 6, 3, 14, tzinfo=UTC), datetime(2026, 6, 3, 2, tzinfo=UTC)
    assert classify(0.9, CFG, day) == "instant" and classify(0.4, CFG, day) == "digest"
    assert classify(0.9, CFG, night) == "digest"  # nothing instant at night
    assert in_window(night, "23:00-07:00") and not in_window(day, "23:00-07:00")


def test_card_text_and_buttons():
    c = Card(42, "Jean Levi's", "12", {"cost": "13.30", "resale": "30", "p25": "25", "p75": "33", "comps": 16, "margin": "15.7",
                                       "roi": 1.18, "deal_score": 0.8}, ["une seule photo"], seller_id=7, age_min=4)
    t = c.text()
    assert "Marge : 15.7" in t and "ROI 118 %" in t and "une seule photo" in t and "4 min" in t
    data = [b["callback_data"] for row in c.keyboard() for b in row]
    assert data == ["fav:42", "off:42", "buy:42", "ign:42", "mute:7"]


def test_rate_limiter_is_a_rolling_minute():
    t = [0.0]
    lim = RateLimiter(2, clock=lambda: t[0])
    assert lim.take() and lim.take() and not lim.take()
    t[0] = 61
    assert lim.take()


def test_total_parsing_and_exact_comparison():
    assert parse_total("23,40 €") == Decimal("23.40") and parse_total(" 23.4 ") == Decimal("23.40") and parse_total("12") == Decimal("12.00")
    for bad in ("", "vingt", "23,456", "1 000"):
        with pytest.raises(PurchaseError):
            parse_total(bad)
    assert same_total(Decimal("23.4"), Decimal("23.40")) and not same_total(Decimal("23.40"), Decimal("23.41"))
    assert not same_total(None, Decimal(1))


def test_offer_suggestion_respects_the_minimum():
    assert suggest_offer(Decimal(20), {}, 10) == Decimal(18)
    assert suggest_offer(Decimal(20), {"min_price": "19.5"}, 10) == Decimal("19.5")
    assert suggest_offer(Decimal(20), {"min_price": {"amount": "25"}}, 10) == Decimal(20)  # never above the price
