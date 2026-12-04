from decimal import Decimal

from autolister.pricing import choose_price, round_to

REC = {"minimum": "10", "midpoint": "22.40", "maximum": "35"}


def test_notes_price_beats_everything_and_is_not_rounded_or_discounted():
    p = choose_price(notes_price=Decimal("17.50"), vinted=REC, llm_estimate=40, discount_pct=10, rounding=1)
    assert (p.amount, p.source) == (Decimal("17.50"), "notes")


def test_vinted_midpoint_minus_discount_rounded():
    p = choose_price(notes_price=None, vinted=REC, llm_estimate=40, discount_pct=10, rounding=1)
    assert (p.amount, p.source) == (Decimal(20), "vinted_mid")  # 22.40 * 0.9 = 20.16
    p = choose_price(notes_price=None, vinted=REC, llm_estimate=None, discount_pct=0, rounding=0.5)
    assert p.amount == Decimal("22.5")


def test_llm_estimate_is_the_last_resort_and_nothing_means_none():
    p = choose_price(notes_price=None, vinted=None, llm_estimate=18.4, discount_pct=50, rounding=1)
    assert (p.amount, p.source) == (Decimal(18), "llm")  # the discount is for Vinted's number only
    assert choose_price(notes_price=None, vinted={"midpoint": None}, llm_estimate=None, discount_pct=0, rounding=1) is None
    assert choose_price(notes_price=None, vinted={"midpoint": "abc"}, llm_estimate=0, discount_pct=0, rounding=1) is None


def test_round_half_up():
    assert round_to(Decimal("2.5"), Decimal(1)) == Decimal(3)
