"""prepare against a real PostgreSQL, with a fake Vinted and a fake LLM."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select

from autolister.llm.client import Completion, LlmClient
from autolister.llm.usage import recorder, usage_today
from autolister.models import DecisionTrace, Event, Item, LlmUsage
from autolister.vinted.api import VintedBlocked
from autolister.workers.intake import Intake
from autolister.workers.learn import run_learn
from autolister.workers.prepare import Prepare, read_learnings

from .conftest import make_photo

GOOD = {"title": "Jean Levi's 501 bleu W32", "description": "Jean droit en bon état, aucune tache visible.",
        "category_id": 100, "brand": "Levi's", "condition_id": 2, "attributes": {"size": [5], "color": [20]},
        "price_estimate": 25, "confidence": {"category": 0.9, "brand": 0.9, "condition": 0.9, "attributes": 0.9,
                                             "price": 0.9}, "questions": []}


class FakeVinted:
    def __init__(self, *, block_upload=False):
        self.calls: list[str] = []
        self.block_upload = block_upload

    def _c(self, name):
        self.calls.append(name)

    def me(self):
        return {"login": "x", "id": 1}

    def categories(self):
        self._c("categories")
        return [{"id": 100, "title": "Jeans", "path": "Femmes > Vêtements > Jeans", "leaf": True},
                {"id": 101, "title": "Jeans", "path": "Hommes > Vêtements > Jeans", "leaf": True}]

    def upload_photo(self, path, session_id):
        self._c("upload_photo")
        if self.block_upload:
            raise VintedBlocked("upload_photo: blocked by anti-bot protection")
        return {"id": 1, "hr_id": 11}

    def category_candidates(self, session_id, image_metadata):
        return [100, 101]

    def attributes(self, catalog_id):
        self._c("attributes")
        return [{"code": "size", "title": "Taille", "required": True,
                 "options": [{"id": 5, "title": "M / 38 / 10"}, {"id": 6, "title": "L / 40 / 12"}]},
                {"code": "condition", "title": "État", "required": True, "options": [{"id": 2, "title": "Très bon état"}]},
                {"code": "brand", "title": "Marque", "required": False, "options": []},
                {"code": "color", "title": "Couleur", "required": False, "options": []}]

    def colors(self):
        return [{"id": 20, "title": "Bleu"}]

    def package_sizes(self, catalog_id):
        return [{"id": 1, "title": "Petit"}, {"id": 2, "title": "Moyen"}]

    def find_brand(self, name, catalog_id):
        return {"id": 9, "title": "Levi's"} if name.casefold() == "levi's" else None

    def price_suggestion(self, catalog_id, brand_id, condition_id, image_metadata):
        self._c("price")
        return {"minimum": "10", "midpoint": "20.0", "maximum": "30"}


class FakeBackend:
    provider, model = "claude-code", "claude-sonnet-5-5"

    def __init__(self, answers):
        self.answers, self.seen = list(answers), []

    def complete(self, function, system, user_text, images, max_tokens):
        self.seen.append((function, user_text, list(images)))
        a = self.answers.pop(0)
        return Completion(text=a if isinstance(a, str) else json.dumps(a), model=self.model, input_tokens=1200,
                          cached_tokens=900, output_tokens=200,
                          quota={"windows": {"five_hour": {"utilization": 0.3, "resets_at": 4102444800,
                                                           "status": "allowed"}}})


def llm_factory(db, backend, **cfg):
    from autolister.config import LlmCfg

    def make(batch_id=None, *, item_id=None):
        return LlmClient(LlmCfg(**cfg), backend, usage_today=usage_today(db, "Europe/Paris"),
                         record=recorder(db, batch_id=batch_id, item_id=item_id))
    return make


def grouped(db, cfg, name="jean", notes=None, photos=3):
    folder = cfg.paths.inbox / name
    for i in range(photos):
        make_photo(folder / f"{i}.jpg", mark=hash(name) % 50 + i + 1, size=(900, 700))
    if notes:
        (folder / "notes.txt").write_text(notes, encoding="utf-8")
    Intake(cfg, session=db).scan_once()


def item(db, label):
    with db() as s:
        return s.scalars(select(Item).where(Item.label == label)).one()


NOTES = "marque: Levi's\ntaille: M\nétat: très bon"


def test_happy_path_ready_with_one_describe_call(db, cfg):
    cfg.prepare.default_package = "Petit"
    grouped(db, cfg, notes=NOTES)
    vinted, backend = FakeVinted(), FakeBackend([GOOD])
    res = Prepare(cfg, vinted, session=db, llm_for=llm_factory(db, backend)).run(5)
    assert [(r.outcome, r.reasons) for r in res] == [("READY", [])]
    it = item(db, "jean")
    assert it.state == "READY" and it.title == GOOD["title"] and it.catalog_id == 100
    assert (it.size_id, it.brand_id, it.package_size_id, float(it.price), it.price_source) == (5, 9, 1, 20.0, "vinted_mid")
    assert it.enrichment["price"]["midpoint"] == "20.0" and it.llm_output["title"] == GOOD["title"]
    assert vinted.calls.count("upload_photo") == 1  # only the main photo
    assert len(backend.seen) == 1
    function, text, images = backend.seen[0]
    assert function == "describe" and len(images) == 3 and "brand: Levi's" in text and "5:M / 38 / 10" in text
    with db() as s:
        usage = s.scalars(select(LlmUsage)).one()
        steps = [(e.from_state, e.to_state) for e in s.scalars(select(Event).where(Event.kind == "transition")
                                                                .order_by(Event.id))]
    assert usage.function == "describe" and usage.item_id == it.id and usage.ok
    assert steps[-3:] == [("GROUPED", "ENRICHING"), ("ENRICHING", "DESCRIBING"), ("DESCRIBING", "READY")]


def test_missing_package_goes_to_review_and_notes_price_is_kept(db, cfg):
    grouped(db, cfg, notes=NOTES + "\nprix: 17,50")
    vinted = FakeVinted()
    Prepare(cfg, vinted, session=db, llm_for=llm_factory(db, FakeBackend([GOOD]))).run(5)
    it = item(db, "jean")
    assert it.state == "NEEDS_REVIEW" and any("colis" in r for r in it.review_reasons)
    assert (float(it.price), it.price_source) == (17.5, "notes")
    assert "price" not in vinted.calls  # a price in notes.txt needs no suggestion


def test_bad_llm_json_goes_to_review_with_the_reason(db, cfg):
    grouped(db, cfg)
    Prepare(cfg, FakeVinted(), session=db, llm_for=llm_factory(db, FakeBackend(["pas du json"]))).run(5)
    it = item(db, "jean")
    assert it.state == "NEEDS_REVIEW" and it.review_reasons[0].startswith("IA :") and it.enrichment
    with db() as s:
        assert s.scalars(select(LlmUsage)).one().ok is False


def test_vinted_refusal_stops_the_run_and_leaves_items_grouped(db, cfg):
    grouped(db, cfg, "a")
    grouped(db, cfg, "b")
    backend = FakeBackend([])
    res = Prepare(cfg, FakeVinted(block_upload=True), session=db, llm_for=llm_factory(db, backend)).run(5)
    assert [r.outcome for r in res] == ["deferred"] and "anti-bot" in res[0].reasons[0]
    with db() as s:
        assert {i.state for i in s.scalars(select(Item))} == {"GROUPED"}
    assert backend.seen == []


def test_spent_budget_defers_before_touching_anything(db, cfg):
    grouped(db, cfg)
    with db() as s:
        s.add(LlmUsage(function="group", provider="p", model="m", ok=True))
    vinted = FakeVinted()
    res = Prepare(cfg, vinted, session=db, llm_for=llm_factory(db, FakeBackend([]), daily_max_calls=1)).run(5)
    assert res[0].outcome == "deferred" and vinted.calls == [] and item(db, "jean").state == "GROUPED"


def test_without_any_llm_nothing_happens(db, cfg):
    grouped(db, cfg)
    res = Prepare(cfg, FakeVinted(), session=db).run(5)
    assert res[0].outcome == "deferred" and item(db, "jean").state == "GROUPED"


def test_limit_and_catalog_cache(db, cfg):
    for n in "abc":
        grouped(db, cfg, n)
    vinted = FakeVinted()
    prep = Prepare(cfg, vinted, session=db, llm_for=llm_factory(db, FakeBackend([GOOD, GOOD, GOOD])))
    assert len(prep.run(2)) == 2
    assert len(prep.run(2)) == 1  # the third
    assert vinted.calls.count("categories") == 1 and vinted.calls.count("attributes") == 1  # cached on disk
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Item).where(Item.state.in_(["READY", "NEEDS_REVIEW"]))) == 3


def test_item_without_usable_photo_goes_to_review(db, cfg):
    grouped(db, cfg, photos=1)
    with db() as s:
        for p in s.scalars(select(__import__("autolister.models", fromlist=["Photo"]).Photo)):
            p.excluded, p.exclude_reason = True, "test"
    Prepare(cfg, FakeVinted(), session=db, llm_for=llm_factory(db, FakeBackend([]))).run(5)
    assert item(db, "jean").review_reasons == ["aucune photo exploitable"]


def test_learn_rewrites_the_file_and_prepare_reads_it(db, cfg):
    grouped(db, cfg, "x")
    with db() as s:
        i = s.scalars(select(Item)).one()
        s.add(DecisionTrace(item_id=i.id, field="price", ai_value=30, human_value=20, context={}))
    backend = FakeBackend([{"learnings": ["Baisser les prix de 30 % sur les jeans", "  "]}])
    msg = run_learn(cfg, llm_factory(db, backend)(None), session=db)
    assert msg == "1 règle(s) pour 1 écart(s)"
    assert read_learnings(cfg.paths.learnings, 15) == ["Baisser les prix de 30 % sur les jeans"]
    with db() as s:
        assert s.scalars(select(DecisionTrace)).one().learned_at is not None
    assert run_learn(cfg, llm_factory(db, backend)(None), session=db) == "rien à apprendre"
    cfg.prepare.default_package = "Petit"
    backend2 = FakeBackend([GOOD])
    Prepare(cfg, FakeVinted(), session=db, llm_for=llm_factory(db, backend2)).run(1)
    assert "Baisser les prix de 30 %" in backend2.seen[0][1]


@pytest.mark.parametrize("text,expected", [("- a\n- b\nnot a bullet\n- c", ["a", "b"]), ("", [])])
def test_read_learnings_limits(tmp_path, text, expected):
    p = tmp_path / "l.md"
    p.write_text(text, encoding="utf-8")
    assert read_learnings(p, 2) == expected
