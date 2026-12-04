from decimal import Decimal

import pytest

from autolister.intake.notes import parse_condition, parse_notes, parse_price


def test_full_notes():
    n = parse_notes("""
taille: M
Marque : Levi's
ÉTAT: très bon état
prix: 25,50 €
plancher: 18
défauts: petite tache manche gauche; ourlet décousu
mesures: aisselle-aisselle 52 cm
emplacement: bac-2
achat: 4
porté deux fois
""")
    assert (n.size, n.brand, n.condition_id) == ("M", "Levi's", 2)
    assert n.price == Decimal("25.50") and n.floor_price == Decimal(18) and n.cost == Decimal(4)
    assert n.defects == ["petite tache manche gauche", "ourlet décousu"]
    assert n.location == "bac-2" and n.remarks == ["porté deux fois"] and n.questions == []


@pytest.mark.parametrize("text,cid", [
    ("neuf avec étiquettes", 6), ("Neuf sans étiquette", 1), ("très bon", 2), ("bon état", 3),
    ("satisfaisant", 4), ("jamais porté", 1), ("neuf", None), ("comme neuf", None),
])
def test_conditions(text, cid):
    assert parse_condition(text) == cid


def test_never_worn_line_sets_condition_only_without_explicit_state():
    assert parse_notes("jamais porté").condition_id == 1
    n = parse_notes("jamais porté\nétat: bon")
    assert n.never_worn and n.condition_id == 3


def test_unreadable_values_become_questions_not_guesses():
    n = parse_notes("état: impeccable\nprix: vingt euros")
    assert n.condition_id is None and n.price is None
    assert len(n.questions) == 2


def test_floor_above_price_is_flagged():
    assert parse_notes("prix: 10\nplancher: 15").questions


@pytest.mark.parametrize("raw,val", [("15", "15"), ("15,5", "15.5"), ("15.50€", "15.50"), ("15 euros", "15")])
def test_prices(raw, val):
    assert parse_price(raw) == Decimal(val)


def test_for_llm_is_compact_and_empty_when_nothing():
    assert parse_notes("").for_llm() == ""
    assert "defects: tache" in parse_notes("défauts: tache").for_llm()
