from decimal import Decimal

from autolister.config import PrepareCfg, PricingCfg
from autolister.llm.schemas import DescribeOutput
from autolister.workers.assemble import assemble

ENRICH = {"category_candidates": [{"id": 100, "path": "Femmes > Jeans"}, {"id": 101, "path": "Hommes > Jeans"}]}
ATTRS = [
    {"code": "size", "title": "Taille", "required": True,
     "options": [{"id": 5, "title": "M / 38 / 10"}, {"id": 6, "title": "L / 40 / 12"}]},
    {"code": "color", "title": "Couleur", "required": True, "options": [{"id": 20, "title": "Bleu"}]},
]
CATS = {100: {"id": 100, "path": "Femmes > Vêtements > Jeans"}}
PKG = [{"id": 1, "title": "Petit"}]
BRAND = {"id": 9, "title": "Levi's"}
REC = {"minimum": "10", "midpoint": "20", "maximum": "30"}


def out(**kw):
    base = {"title": "Jean Levi's 501 bleu W32", "description": "Jean droit en bon état, aucune tache visible.",
                "category_id": 100, "brand": "Levi's", "condition_id": 2, "attributes": {"size": [5], "color": [20]},
                "price_estimate": 25, "confidence": {"category": 0.9, "brand": 0.9, "condition": 0.8, "attributes": 0.9,
                                               "price": 0.7}}
    return DescribeOutput(**{**base, **kw})


def run(o=None, notes=None, **kw):
    args = {"out": o or out(), "notes": notes or {}, "enrichment": ENRICH, "attributes": ATTRS, "attributes_category": 100,
                "categories": CATS, "package_sizes": PKG, "brand": BRAND, "price_rec": REC, "prepare": PrepareCfg(),
                "pricing": PricingCfg()}
    return assemble(**{**args, **kw})


def test_clean_answer_is_ready():
    a = run()
    assert a.ready, (a.reasons, a.questions)
    f = a.fields
    assert (f["catalog_id"], f["category_path"], f["condition_id"], f["brand_id"]) == (100, "Femmes > Vêtements > Jeans", 2, 9)
    assert (f["size_id"], f["color_ids"], f["package_size_id"]) == (5, [20], 1)
    assert (f["price"], f["price_source"]) == (Decimal(20), "vinted_mid")


def test_ids_outside_the_offered_lists_are_dropped_not_trusted():
    a = run(out(attributes={"size": [999], "color": [20]}, category_id=555))
    assert not a.ready
    assert any("hors de la liste" in r for r in a.reasons)
    assert any("attribut requis manquant : Taille" in r for r in a.reasons)
    assert "size" not in a.fields["attributes"] and a.fields["catalog_id"] == 100  # fell back to Vinted's first
    assert any("par défaut" in r for r in a.reasons)


def test_notes_win_over_the_llm():
    a = run(out(brand="Wrangler", condition_id=4, attributes={"size": [6], "color": [20]}),
            notes={"brand": "Levi's", "condition_id": 1, "size": "M", "price": "25"})
    f = a.fields
    assert (f["condition_id"], f["size_id"], f["brand_title"], f["price"], f["price_source"]) == (
        1, 5, "Levi's", Decimal(25), "notes")
    assert a.ready


def test_unmatched_size_in_notes_becomes_a_question():
    a = run(notes={"size": "W32"})
    assert any("W32" in q for q in a.questions) and not a.ready


def test_low_confidence_and_missing_pieces_go_to_review():
    a = run(out(condition_id=None, confidence={"category": 0.3, "brand": 0.2, "price": 0.1}), brand=None,
            package_sizes=[{"id": 1, "title": "Petit"}, {"id": 2, "title": "Moyen"}], price_rec=None)
    text = " | ".join(a.reasons)
    for part in ("confiance faible : category", "état de l'article inconnu", "marque non reconnue",
                 "format de colis", "prix estimé par l'IA seulement"):
        assert part in text
    assert a.fields["brand_title"] == "Levi's" and a.fields["brand_id"] is None  # name kept, no guessed id


def test_default_package_title_resolves_several_sizes():
    pk = [{"id": 1, "title": "Petit"}, {"id": 2, "title": "Moyen"}]
    a = run(package_sizes=pk, prepare=PrepareCfg(default_package="moyen"))
    assert a.fields["package_size_id"] == 2


def test_text_pointing_outside_vinted_is_flagged():
    a = run(out(description="Contacte-moi sur WhatsApp au 06 12 34 56 78 pour un meilleur prix."))
    assert any("hors Vinted" in r for r in a.reasons)


def test_no_price_at_all_and_llm_questions():
    a = run(out(price_estimate=None, questions=["Quelle est la longueur ?"]), price_rec=None)
    assert any("aucun prix" in r for r in a.reasons) and a.questions == ["Quelle est la longueur ?"]


def test_category_changed_by_the_llm_flags_attributes():
    a = run(out(category_id=101), attributes_category=100)
    assert a.fields["catalog_id"] == 101 and any("catégorie différente" in r for r in a.reasons)
