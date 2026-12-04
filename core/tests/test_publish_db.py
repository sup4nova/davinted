from __future__ import annotations

import random
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select

from autolister.models import Experiment, IntakeBatch, Item, Photo, PublishAttempt
from autolister.vinted.api import UncertainOutcome, ValidationRejected, VintedBlocked, VintedError
from autolister.workers.publish import Publisher, build_fields, in_window

from .conftest import make_photo

TZ = ZoneInfo("Europe/Paris")
NOON = datetime(2026, 6, 3, 12, 0, tzinfo=TZ)


class FakeApi:
    def __init__(self, *, raises=None, listings=None):
        self.raises, self.created, self.listings = list(raises or []), [], listings or []

    def create_listing(self, fields, photo_paths, draft):
        if self.raises:
            exc = self.raises.pop(0)
            if exc:
                raise exc
        self.created.append((fields, list(photo_paths), draft))
        return {"id": 5000 + len(self.created), "is_draft": draft}

    def my_listings(self):
        return self.listings


def approved(db, tmp_path, label="jean", **over):
    with db() as s:
        b = s.scalars(select(IntakeBatch)).first() or IntakeBatch(source_path="x", mode="folder", signature="s")
        s.add(b)
        s.flush()
        base = {"label": label, "batch_id": b.id, "state": "APPROVED", "title": f"Jean {label}", "description": "Jean droit en bon état.",
                    "price": Decimal(20), "catalog_id": 1839, "condition_id": 2, "package_size_id": 1, "brand_id": 10,
                    "brand_title": "Levi's", "size_id": 1739, "color_ids": [1], "attributes": {"size": [1739], "material": [44]},
                    "approved_at": NOON}
        it = Item(**{**base, **over})
        s.add(it)
        s.flush()
        for i in range(2):
            path = make_photo(tmp_path / f"{label}{i}.jpg", mark=hash(label) % 40 + i + 1, size=(300, 300))
            s.add(Photo(id=f"ph_{label}{i}", sha256=f"{label}{i}".ljust(64, "0"), batch_id=b.id, item_id=it.id, position=i,
                        original_path=str(path), upload_path=str(path), llm_path=str(path)))
        return it.id


def publisher(cfg, db, api, **kw):
    cfg.publish.delay_min_s = cfg.publish.delay_max_s = 0
    sleeps = []
    p = Publisher(cfg, api, session=db, now=lambda: kw.pop("at", NOON), sleep=sleeps.append, rng=random.Random(1))
    p.sleeps = sleeps
    return p


def state(db, i):
    with db() as s:
        return s.get(Item, i)


def test_build_fields_drops_empty_and_handled_attributes():
    it = Item(title="t", description="d", price=Decimal("12.5"), catalog_id=1, condition_id=2, package_size_id=3,
              attributes={"size": [9], "material": [4], "color": [1]}, color_ids=[], size_id=9)
    f = build_fields(it)
    assert f["attributes"] == {"material": [4]} and "brand_id" not in f and f["condition"] == 2


def test_active_window_wraps_midnight():
    from datetime import time
    assert in_window(NOON, time(9), time(21)) and not in_window(NOON.replace(hour=22), time(9), time(21))
    assert in_window(NOON.replace(hour=23), time(22), time(6)) and in_window(NOON.replace(hour=3), time(22), time(6))


def test_draft_publication_records_everything(db, cfg, tmp_path):
    i = approved(db, tmp_path)
    api = FakeApi()
    res = publisher(cfg, db, api).run(5)
    assert [(r.outcome) for r in res] == ["ok"]
    it = state(db, i)
    assert it.state == "DRAFTED" and it.vinted_draft_id == 5001 and it.vinted_item_id is None and it.published_mode == "draft"
    fields, paths, draft = api.created[0]
    assert draft is True and len(paths) == 2 and fields["price"] == 20.0 and fields["attributes"] == {"material": [44]}
    with db() as s:
        a = s.scalars(select(PublishAttempt)).one()
    assert a.outcome == "ok" and a.vinted_id == 5001 and a.mode == "draft"


def test_publish_mode_and_pause_between_items(db, cfg, tmp_path):
    cfg.publish.mode = "publish"
    a, _b = approved(db, tmp_path, "a"), approved(db, tmp_path, "b")
    p = publisher(cfg, db, FakeApi())
    cfg.publish.delay_min_s, cfg.publish.delay_max_s = 240, 600
    assert [r.outcome for r in p.run(5)] == ["ok", "ok"]
    assert state(db, a).state == "PUBLISHED" and state(db, a).vinted_item_id == 5001
    assert len(p.sleeps) == 1 and 240 <= p.sleeps[0] <= 600  # one pause, between the two, never after the last


def test_quota_and_hours_defer_without_calling_vinted(db, cfg, tmp_path):
    approved(db, tmp_path)
    api = FakeApi()
    assert publisher(cfg, db, api, at=NOON.replace(hour=23)).run(5)[0].outcome == "deferred"
    cfg.publish.daily_quota = 1
    assert [r.outcome for r in publisher(cfg, db, api).run(5)] == ["ok"]
    approved(db, tmp_path, "second")
    res = publisher(cfg, db, api).run(5)
    assert res[0].outcome == "deferred" and "quota" in res[0].detail and len(api.created) == 1


def test_incomplete_item_goes_back_to_review_not_to_vinted(db, cfg, tmp_path):
    i = approved(db, tmp_path, package_size_id=None)
    api = FakeApi()
    res = publisher(cfg, db, api).run(5)
    assert res[0].outcome == "review" and api.created == []
    assert "format de colis" in state(db, i).review_reasons[0] and state(db, i).state == "NEEDS_REVIEW"


def test_validation_refusal_fails_the_item_with_a_readable_reason(db, cfg, tmp_path):
    i = approved(db, tmp_path)
    res = publisher(cfg, db, FakeApi(raises=[ValidationRejected("title: trop long")])).run(5)
    it = state(db, i)
    assert res[0].outcome == "failed" and it.state == "FAILED" and "trop long" in it.fail_reason


def test_block_stops_the_run_and_returns_the_item_to_approved(db, cfg, tmp_path):
    a, b = approved(db, tmp_path, "a"), approved(db, tmp_path, "b")
    api = FakeApi(raises=[VintedBlocked("anti-bot")])
    res = publisher(cfg, db, api).run(5)
    assert [r.outcome for r in res] == ["blocked"] and state(db, a).state == "APPROVED" and state(db, b).state == "APPROVED"


def test_uncertain_outcome_stays_publishing_and_is_never_retried(db, cfg, tmp_path):
    i = approved(db, tmp_path)
    api = FakeApi(raises=[UncertainOutcome("connexion coupée")])
    assert publisher(cfg, db, api).run(5)[0].outcome == "uncertain"
    assert state(db, i).state == "PUBLISHING"
    # next start: Vinted does not know it -> back to APPROVED, then published normally
    api2 = FakeApi(listings=[])
    assert [r.outcome for r in publisher(cfg, db, api2).run(5)] == ["ok"]
    assert state(db, i).state == "DRAFTED"


def test_recovery_finds_the_listing_that_went_through(db, cfg, tmp_path):
    i = approved(db, tmp_path)
    publisher(cfg, db, FakeApi(raises=[UncertainOutcome("coupé")])).run(5)
    api2 = FakeApi(listings=[{"id": 777, "title": "Jean jean", "price": "20.00", "is_draft": True}])
    assert publisher(cfg, db, api2).run(5) == []  # nothing left to publish
    it = state(db, i)
    assert it.state == "DRAFTED" and it.vinted_draft_id == 777 and api2.created == []


def test_consecutive_transport_errors_stop_the_run(db, cfg, tmp_path):
    cfg.publish.max_consecutive_errors = 2
    ids = [approved(db, tmp_path, n) for n in "abc"]
    api = FakeApi(raises=[VintedError("500"), VintedError("500"), None])
    res = publisher(cfg, db, api).run(5)
    assert [r.outcome for r in res] == ["failed", "failed"] and state(db, ids[2]).state == "APPROVED"
    assert all(state(db, i).state == "APPROVED" for i in ids)  # nothing reached Vinted: they stay approved


def test_dry_run_changes_nothing_and_shows_the_fields(db, cfg, tmp_path):
    i = approved(db, tmp_path)
    api = FakeApi()
    res = publisher(cfg, db, api).run(5, dry_run=True)
    assert res[0].outcome == "dry-run" and res[0].fields["title"] == "Jean jean" and api.created == []
    assert state(db, i).state == "APPROVED"
    with db() as s:
        assert s.scalars(select(PublishAttempt)).all() == []


def test_running_experiment_assigns_and_applies_a_variant(db, cfg, tmp_path):
    with db() as s:
        s.add(Experiment(name="prix", kind="ab", variable="price_discount_pct", status="running",
                         variants=[{"name": "A", "params": {"pct": 50}}, {"name": "B", "params": {"pct": 50}}]))
    i = approved(db, tmp_path)
    api = FakeApi()
    publisher(cfg, db, api).run(5)
    assert api.created[0][0]["price"] == 10.0
    assert state(db, i).variant["variable"] == "price_discount_pct" and state(db, i).variant["variant"] in ("A", "B")
