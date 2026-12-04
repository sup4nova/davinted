"""Intake against a real PostgreSQL (skipped when none is reachable)."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select

from autolister.config import LlmCfg
from autolister.llm.client import LlmClient
from autolister.llm.usage import recorder
from autolister.models import Event, IntakeBatch, Item, LlmUsage, Photo
from autolister.pipeline import Remote, RemoteCheck, recover_stale
from autolister.workers.intake import Intake

from .conftest import make_photo


def items(db):
    with db() as s:
        return {i.label: i for i in s.scalars(select(Item).order_by(Item.id))}


def photos_of(db, item_id):
    with db() as s:
        return s.scalars(select(Photo).where(Photo.item_id == item_id).order_by(Photo.position)).all()


def test_folder_mode_three_items_with_notes_duplicates_and_unreadable(db, cfg):
    inbox = cfg.paths.inbox
    a = make_photo(inbox / "jean-levis" / "01.jpg", mark=1)
    make_photo(inbox / "jean-levis" / "02.jpg", mark=2)
    (inbox / "jean-levis" / "notes.txt").write_text("taille: W32\nétat: très bon\nprix: 25", encoding="utf-8")
    make_photo(inbox / "pull" / "01.jpg", mark=3)
    (inbox / "pull" / "02.jpg").write_bytes(b"garbage")
    (inbox / "pull" / "03.jpg").write_bytes(a.read_bytes())  # same photo as jean-levis/01
    make_photo(inbox / "robe" / "01.jpg", mark=4)
    (inbox / "robe" / "notes.txt").write_text("état: impeccable", encoding="utf-8")

    res = Intake(cfg, session=db).scan_once()
    assert sorted(r.outcome for r in res) == ["item created"] * 3

    by = items(db)
    assert {k: v.state for k, v in by.items()} == {"jean-levis": "GROUPED", "pull": "GROUPED", "robe": "GROUPED"}
    jean = by["jean-levis"]
    assert jean.notes["size"] == "W32" and jean.notes["condition_id"] == 2 and jean.notes["price"] == "25"
    assert by["robe"].questions and "impeccable" in by["robe"].questions[0]

    pull = photos_of(db, by["pull"].id)
    assert [(p.position, p.excluded) for p in pull] == [(0, False), (None, True)]  # garbage kept, excluded
    assert pull[1].exclude_reason.startswith("illisible")
    with db() as s:
        report = s.scalar(select(IntakeBatch.report).where(IntakeBatch.source_path.like("%/pull")))
    assert report["duplicates"][0]["file"] == "03.jpg" and report["duplicates"][0]["item_id"] == jean.id
    for p in photos_of(db, jean.id):
        assert p.upload_path.endswith(f"{p.id}.jpg") and p.llm_path

    # rescanning changes nothing
    assert Intake(cfg, session=db).scan_once() == []
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Item)) == 3


def test_photos_added_later_join_the_item_and_ready_goes_back_to_review(db, cfg):
    folder = cfg.paths.inbox / "veste"
    make_photo(folder / "01.jpg", mark=10)
    Intake(cfg, session=db).scan_once()
    with db() as s:
        it = s.scalars(select(Item)).one()
        it.state = "READY"  # as if prepare had run
    make_photo(folder / "02.jpg", mark=11)
    res = Intake(cfg, session=db).scan_once()
    assert res[0].outcome.startswith("1 photo")
    it = items(db)["veste"]
    assert it.state == "NEEDS_REVIEW" and "Dossier modifié" in it.review_reasons[0]
    assert [p.position for p in photos_of(db, it.id)] == [0, 1]


def test_photos_added_after_approval_are_kept_but_excluded(db, cfg):
    folder = cfg.paths.inbox / "sac"
    make_photo(folder / "01.jpg", mark=20)
    Intake(cfg, session=db).scan_once()
    with db() as s:
        s.scalars(select(Item)).one().state = "APPROVED"
    make_photo(folder / "02.jpg", mark=21)
    Intake(cfg, session=db).scan_once()
    it = items(db)["sac"]
    assert it.state == "APPROVED"
    late = photos_of(db, it.id)[-1]
    assert late.excluded and "APPROVED" in late.exclude_reason


def test_unstable_folder_waits(db, cfg):
    cfg.intake.stable_seconds = 3600
    make_photo(cfg.paths.inbox / "chaussures" / "01.jpg", mark=30)
    res = Intake(cfg, session=db).scan_once()
    assert res[0].outcome.startswith("waiting") and items(db) == {}


# --- bulk mode -------------------------------------------------------------------------------


class FakeBackend:
    """Stands in for claude -p: returns queued answers and a plan-usage report."""

    provider, model = "claude-code", "claude-haiku-5-5"

    def __init__(self, answers):
        self.answers = list(answers)

    def complete(self, function, system, user_text, images, max_tokens):
        from autolister.llm.client import Completion

        return Completion(text=self.answers.pop(0), model=self.model, input_tokens=900, cached_tokens=500,
                          output_tokens=80, quota={"windows": {"five_hour": {"utilization": 0.2, "resets_at": 4102444800,
                                                                             "status": "allowed"}}})


def llm_factory(db, backend, **cfg):
    from autolister.llm.usage import usage_today

    def make(batch_id):
        c = LlmCfg(**cfg)
        return LlmClient(c, backend, usage_today=usage_today(db, "Europe/Paris"), record=recorder(db, batch_id=batch_id))
    return make


def bulk_folder(cfg, n=6):
    t0 = datetime(2026, 6, 1, 14, 0, 0)
    for i in range(n):
        make_photo(cfg.paths.inbox / "vrac-samedi" / f"IMG_{i:03d}.jpg", mark=100 + i,
                   taken_at=t0 + timedelta(seconds=10 * i))


def test_bulk_mode_groups_and_excludes(db, cfg):
    bulk_folder(cfg)
    api = FakeBackend([('{"items": [{"photos": [1, 2, 3], "name": "jean bleu"}, {"photos": [4, 5], "name": "pull gris"}],'
                   ' "excluded": [{"photo": 6, "reason": "photo du sol"}]}')])
    res = Intake(cfg, session=db, llm_for=llm_factory(db, api)).scan_once()
    assert res[0].outcome == "2 item(s) from 1 sheet(s)"
    by = items(db)
    assert {k: v.state for k, v in by.items()} == {"jean bleu": "GROUPED", "pull gris": "GROUPED"}
    with db() as s:
        excl = s.scalars(select(Photo).where(Photo.item_id.is_(None))).one()
        usage = s.scalars(select(LlmUsage)).one()
    assert excl.exclude_reason == "IA : photo du sol"
    assert usage.function == "group" and usage.ok and usage.batch_id is not None and usage.cost_eur == 0
    assert usage.quota["windows"]["five_hour"]["utilization"] == 0.2
    assert any((cfg.paths.data / "sheets").glob("batch-*-1.jpg"))


def test_bulk_mode_incomplete_answer_goes_to_review(db, cfg):
    bulk_folder(cfg)
    api = FakeBackend(['{"items": [{"photos": [1, 2], "name": "jean"}, {"photos": [2, 3], "name": "pull"}]}'])
    Intake(cfg, session=db, llm_for=llm_factory(db, api)).scan_once()
    by = items(db)
    assert all(i.state == "NEEDS_REVIEW" for i in by.values())
    leftover = by["à trier (planche 1)"]
    assert len(photos_of(db, leftover.id)) == 4  # photo 2 (twice) + 4, 5, 6 (forgotten)
    with db() as s:  # every photo is somewhere
        assert s.scalar(select(func.count()).select_from(Photo)) == 6


def test_bulk_mode_without_llm_or_with_bad_json(db, cfg):
    bulk_folder(cfg, 3)
    Intake(cfg, session=db).scan_once()  # no LLM configured
    by = items(db)
    assert list(by) == ["à trier (planche 1)"]
    assert "aucun moteur" in by["à trier (planche 1)"].review_reasons[0]


def test_bulk_mode_waits_when_the_plan_or_call_cap_is_spent(db, cfg):
    bulk_folder(cfg, 3)
    with db() as s:
        s.add(LlmUsage(function="describe", provider="p", model="m", ok=True))
    res = Intake(cfg, session=db, llm_for=llm_factory(db, FakeBackend([]), daily_max_calls=1)).scan_once()
    assert res[0].outcome.startswith("deferred") and "plafond" in res[0].outcome
    with db() as s:
        assert s.scalar(select(func.count()).select_from(IntakeBatch)) == 0  # nothing written, retried later
    with db() as s:
        s.add(LlmUsage(function="group", provider="p", model="m", ok=True, quota={"windows": {"seven_day": {
            "utilization": 0.9, "resets_at": 4102444800, "status": "allowed"}}}))
    res = Intake(cfg, session=db, llm_for=llm_factory(db, FakeBackend([]))).scan_once()
    assert res[0].outcome.startswith("deferred") and "seven_day" in res[0].outcome


# --- recovery ---------------------------------------------------------------------------------


def test_recover_stale_against_the_database(db):
    with db() as s:
        a = Item(label="a", state="DESCRIBING")
        b = Item(label="b", state="PUBLISHING")
        c = Item(label="c", state="PUBLISHING")
        d = Item(label="d", state="PUBLISHING")
        s.add_all([a, b, c, d])

    answers = {"b": RemoteCheck(Remote.ABSENT), "c": RemoteCheck(Remote.FOUND, 777, is_draft=True)}

    def check(item):
        if item.label == "d":
            raise ConnectionError("no network")
        return answers[item.label]

    with db() as s:
        notes = recover_stale(s, check)
    assert len(notes) == 5  # 4 recoveries + the failed check
    by = items(db)
    assert by["a"].state == "GROUPED" and by["b"].state == "APPROVED"
    assert by["c"].state == "DRAFTED" and by["c"].vinted_draft_id == 777
    assert by["d"].state == "PAUSED" and by["d"].prev_state == "PUBLISHING"
    with db() as s:
        kinds = s.scalars(select(Event.detail).where(Event.item_id == by["a"].id)).all()
    assert kinds[-1]["recover"]
