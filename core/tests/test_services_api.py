from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from autolister import services
from autolister.api import create_app
from autolister.models import BoosterAction, DecisionTrace, Event, IntakeBatch, Item, Job, Photo, SellerList
from autolister.vinted.api import VintedBlocked
from autolister.workers import jobs
from autolister.workers.daemon import Deps, Worker

TOKEN = "t0ken-for-tests"


def make_item(db, **over):
    with db() as s:
        base = {"label": "jean", "state": "NEEDS_REVIEW", "title": "Jean", "description": "Jean droit en bon état.", "price": Decimal(20),
                    "price_source": "vinted_mid", "catalog_id": 1839, "condition_id": 2, "package_size_id": 1,
                    "llm_output": {"title": "Jean"}, "attributes": {"size": [5]}}
        it = Item(**{**base, **over})
        s.add(it)
        s.flush()
        return it.id


def get(db, i):
    with db() as s:
        return s.get(Item, i)


def test_review_edits_are_traced_against_what_the_ai_proposed(db):
    i = make_item(db)
    out = services.patch_item(i, {"price": "17,5".replace(",", "."), "title": "Jean Levi's W32", "location": "bac-2"}, session=db)
    assert out["changed"] == {"price": "17.5", "title": "Jean Levi's W32", "location": "bac-2"}
    it = get(db, i)
    assert it.price == Decimal("17.5") and it.price_source == "human" and it.location == "bac-2"
    with db() as s:
        rows = {r.field: (r.ai_value, r.human_value) for r in s.scalars(select(DecisionTrace))}
    assert rows == {"price": ("20.00", "17.5"), "title": ("Jean", "Jean Levi's W32")}  # location is not an AI field
    assert services.patch_item(i, {"price": "17.50"}, session=db)["changed"] == {}  # same value: nothing recorded


def test_edits_outside_review_are_not_traced_and_unknown_or_late_edits_refused(db):
    i = make_item(db, state="GROUPED", llm_output=None)
    services.patch_item(i, {"title": "autre"}, session=db)
    with db() as s:
        assert s.scalars(select(DecisionTrace)).all() == []
    with pytest.raises(services.ServiceError, match="non modifiables"):
        services.patch_item(i, {"state": "READY"}, session=db)  # state moves only through the transition services
    done = make_item(db, label="p", state="PUBLISHED")
    with pytest.raises(services.ServiceError, match="refusée"):
        services.patch_item(done, {"price": 5}, session=db)
    with pytest.raises(services.ServiceError, match="nombre"):
        services.patch_item(i, {"price": "abc"}, session=db)


def test_attribute_edit_keeps_size_and_colours_in_step(db):
    i = make_item(db)
    services.patch_item(i, {"attributes": {"size": [9], "color": [1, 3]}}, session=db)
    it = get(db, i)
    assert it.size_id == 9 and it.color_ids == [1, 3]


def test_approval_needs_every_field_then_can_be_withdrawn_until_published(db):
    i = make_item(db, package_size_id=None, review_reasons=["colis"], questions=["q"])
    with pytest.raises(services.ServiceError, match="format de colis"):
        services.approve(i, session=db)
    services.patch_item(i, {"package_size_id": 1}, session=db)
    assert services.approve(i, session=db)["state"] == "APPROVED"
    it = get(db, i)
    assert it.approved_at and it.review_reasons == [] and it.questions == []
    assert services.withdraw(i, session=db)["state"] == "READY"
    with pytest.raises(services.ServiceError, match="approuvé"):
        services.withdraw(i, session=db)
    assert services.reprepare(i, session=db)["state"] == "GROUPED"
    assert services.reject(i, "doublon", session=db)["state"] == "REJECTED"
    with pytest.raises(services.ServiceError):
        services.approve(i, session=db)


# -- API ---------------------------------------------------------------------------------------


@pytest.fixture
def client(db, cfg):
    return TestClient(create_app(cfg, TOKEN, session=db))


H = {"Authorization": f"Bearer {TOKEN}"}


def test_api_refuses_without_the_token_and_cannot_start_without_one(client, cfg):
    assert client.get("/health").status_code == 200
    assert client.post("/jobs", json={"kind": "learn"}).status_code == 401
    assert client.post("/jobs", json={"kind": "learn"}, headers={"Authorization": "Bearer nope"}).status_code == 401
    with pytest.raises(RuntimeError):
        create_app(cfg, "")


def test_api_review_flow_and_validation(client, db):
    i = make_item(db)
    assert client.patch(f"/items/{i}", json={"changes": {"price": 15}}, headers=H).json()["changed"] == {"price": "15"}
    assert client.patch(f"/items/{i}", json={"changes": {"state": "READY"}}, headers=H).status_code == 422
    assert client.patch(f"/items/{i}", json={"changes": {}, "extra": 1}, headers=H).status_code == 422  # unknown body field
    assert client.post(f"/items/{i}/approve", headers=H).json()["state"] == "APPROVED"
    assert client.post(f"/items/{i}/withdraw", headers=H).json()["state"] == "READY"
    assert client.post("/items/999/approve", headers=H).status_code == 422


def test_api_queues_jobs_and_reports_them(client, db):
    assert client.post("/jobs", json={"kind": "hack"}, headers=H).status_code == 422
    jid = client.post("/jobs", json={"kind": "publish", "params": {"limit": 2, "dry_run": True}}, headers=H).json()["id"]
    j = client.get(f"/jobs/{jid}", headers=H).json()
    assert j["status"] == "queued" and j["params"] == {"limit": 2, "dry_run": True}
    assert client.get("/jobs/999", headers=H).status_code == 404


def test_api_sourcing_url_monitors_and_sellers(client, db):
    r = client.post("/sourcing/parse-url", json={"url": "https://www.vinted.fr/catalog?search_text=levis&price_to=20"}, headers=H).json()
    assert r["filters"] == {"text": "levis", "price_to": 20.0} and "levis" in r["summary"]
    assert client.post("/sourcing/parse-url", json={"url": "https://evil.example/x"}, headers=H).status_code == 422
    mid = client.post("/monitors", json={"name": "levis", "filters": r["filters"]}, headers=H).json()["id"]
    assert client.patch(f"/monitors/{mid}", json={"active": False}, headers=H).status_code == 200
    assert client.patch(f"/monitors/{mid}", json={"id": 5}, headers=H).status_code == 422
    client.post("/sellers/7/black", headers=H)
    with db() as s:
        assert s.get(SellerList, 7).kind == "black"
    client.post("/sellers/7/clear", headers=H)
    assert client.post("/sellers/7/oops", headers=H).status_code == 422


def test_api_booster_decisions_and_one_experiment_at_a_time(client, db):
    i = make_item(db, state="PUBLISHED")
    with db() as s:
        s.add(BoosterAction(item_id=i, kind="drop_price", params={"to": "18"}, reason="test"))
    assert client.post("/booster/actions/1/approve", headers=H).json()["status"] == "approved"
    assert client.post("/booster/actions/1/skip", headers=H).status_code == 422  # already decided
    ab = {"name": "prix", "kind": "ab", "variable": "price_discount_pct",
          "variants": [{"name": "A", "params": {"pct": 0}}, {"name": "B", "params": {"pct": 10}}]}
    assert client.post("/experiments", json={**ab, "variable": "nonsense"}, headers=H).status_code == 422
    assert client.post("/experiments", json={**ab, "variants": [ab["variants"][0]]}, headers=H).status_code == 422
    e1, e2 = (client.post("/experiments", json=ab, headers=H).json()["id"] for _ in range(2))
    assert client.post(f"/experiments/{e1}/start", headers=H).json()["status"] == "running"
    assert client.post(f"/experiments/{e2}/start", headers=H).status_code == 422
    res = client.get(f"/experiments/{e1}/result", headers=H).json()
    assert res["verdict"] == "pas assez de données" and res["experiment"]["status"] == "running"
    assert client.get("/lab/regression", headers=H).json()["verdict"] == "pas assez de données"
    cfg_json = client.get("/config/public", headers=H).json()
    assert "booster" in cfg_json and "token" not in str(cfg_json).lower()


# -- worker ------------------------------------------------------------------------------------


class Acct:
    def __init__(self, listings=None, boom=None):
        self.listings, self.boom = listings or [], boom

    def my_listings(self):
        if self.boom:
            raise self.boom
        return self.listings

    def me(self):
        raise RuntimeError("no session")


class Anon:
    def __init__(self, blocked=False):
        self.blocked, self.calls = blocked, 0

    def search_listings(self, **kw):
        self.calls += 1
        if self.blocked:
            raise VintedBlocked("anti-bot")
        return []


class Notif:
    def __init__(self):
        self.texts = []

    def send_text(self, t):
        self.texts.append(t)

    def send_card(self, c):
        pass


def worker(cfg, db, acct=None, anon=None, notif=None, at=None):
    deps = Deps(account=lambda: acct or Acct(), anon=lambda: anon or Anon(), llm_for=lambda *_a, **_k: None, notifier=notif or Notif())
    clock = [at or datetime(2026, 6, 3, 12, 0, tzinfo=UTC)]
    w = Worker(cfg, deps, session=db, now=lambda: clock[0])
    w.clock = clock
    return w


def test_a_queued_job_runs_alone_and_its_result_is_stored(db, cfg):
    jid = jobs.enqueue("collect_own", session=db)
    w = worker(cfg, db, acct=Acct([{"id": 1, "title": "t", "price": "5"}]))
    assert w.tick() == ["job:collect_own"]
    with db() as s:
        j = s.get(Job, jid)
        assert j.status == "done" and j.result == {"snapshots": 0, "newly_sold": 0} and j.finished_at


def test_a_failing_job_is_recorded_and_the_loop_survives(db, cfg):
    jid = jobs.enqueue("session_check", session=db)
    w = worker(cfg, db)
    assert w.tick() == ["job:session_check"]
    with db() as s:
        j = s.get(Job, jid)
        assert j.status == "failed" and "no session" in j.result["error"]
    assert isinstance(w.tick(), list)  # still alive


def test_jobs_left_running_by_a_crash_are_failed_not_replayed(db, cfg):
    with db() as s:
        s.add(Job(kind="publish", status="running"))
    w = worker(cfg, db)
    w.startup()
    with db() as s:
        j = s.scalars(select(Job)).one()
        assert j.status == "failed" and "vérifier" in j.result["error"]


def test_scheduled_tasks_run_when_due_and_not_before(db, cfg):
    w = worker(cfg, db)
    first = w.tick()
    assert "intake" in first and "sourcing" in first
    assert "intake" not in w.tick() and "sourcing" not in w.tick()  # just ran
    w.clock[0] += timedelta(seconds=10)
    assert w.tick() == []  # neither is due yet (intake every 30 s, sourcing every 15 s)
    w.clock[0] += timedelta(seconds=cfg.intake.scan_every_s)
    again = w.tick()
    assert "intake" in again and "sourcing" in again


def test_a_refusal_pauses_that_task_only_and_never_retries(db, cfg):
    anon, notif = Anon(blocked=True), Notif()
    from autolister.models import Monitor
    with db() as s:
        s.add(Monitor(name="m", filters={"text": "x"}))
    cfg.sourcing.monitor_hours = "00:00-23:59"
    w = worker(cfg, db, anon=anon, notif=notif)
    w.tick()
    assert anon.calls == 1 and any("pause" in t.lower() for t in notif.texts)
    w.clock[0] += timedelta(hours=1)
    w.tick()
    assert anon.calls == 1  # monitors stay paused until a human resumes them
    with db() as s:
        assert s.scalars(select(Monitor)).one().paused_reason


def _photos(db, item_id, *names):
    with db() as s:
        b = s.scalars(select(IntakeBatch)).first() or IntakeBatch(source_path="x", mode="bulk", signature="s")
        s.add(b)
        s.flush()
        for pos, n in enumerate(names):
            s.add(Photo(id=f"ph_{n}", sha256=n.ljust(64, "0"), batch_id=b.id, item_id=item_id, position=pos, original_path=n))


def _order(db, item_id):
    with db() as s:
        return [p.original_path for p in s.scalars(select(Photo).where(Photo.item_id == item_id).order_by(Photo.position))]


def test_merge_puts_worn_photos_first_and_keeps_the_history(db):
    flat = make_item(db, state="GROUPED", label="veste à plat")
    worn = make_item(db, state="NEEDS_REVIEW", label="veste portée", review_reasons=["L'IA hésite : ..."])
    _photos(db, flat, "flat1", "flat2")
    _photos(db, worn, "worn1")
    out = services.merge_items(flat, [worn], first=True, session=db)
    assert out == {"id": flat, "photos": 3, "merged": [worn]}
    assert _order(db, flat) == ["worn1", "flat1", "flat2"] and _order(db, worn) == []
    assert get(db, worn).state == "REJECTED" and get(db, flat).state == "GROUPED" and get(db, flat).review_reasons == []
    with db() as s:
        kinds = {(e.item_id, e.kind) for e in s.scalars(select(Event))}
    assert (worn, "merge") in kinds and (flat, "merge") in kinds


def test_merge_appends_by_default_and_refuses_what_it_cannot_do(db):
    a, b = make_item(db, state="GROUPED"), make_item(db, state="GROUPED")
    _photos(db, a, "a1")
    _photos(db, b, "b1", "b2")
    services.merge_items(a, [b], session=db)
    assert _order(db, a) == ["a1", "b1", "b2"]
    published = make_item(db, state="PUBLISHED")
    c = make_item(db, state="GROUPED")
    for target, sources in ((c, [published]), (published, [c]), (c, [c]), (c, [])):
        with pytest.raises(services.ServiceError):
            services.merge_items(target, sources, session=db)
    with pytest.raises(services.ServiceError):
        services.merge_items(c, [99999], session=db)


def test_rotate_photo_rebuilds_the_derived_copies_and_validates(db, cfg, tmp_path):
    from PIL import Image

    from autolister.intake.derive import derive
    from autolister.intake.manifest import inspect

    from .conftest import make_photo

    src = make_photo(tmp_path / "flat.jpg", size=(2400, 1200), gps=False)
    cfg.intake.look.reframe = False
    rec = inspect(src)
    up, small = derive(rec, cfg.paths.derived, upload_max_px=1600, llm_max_px=512, llm_quality=70)
    item = make_item(db, state="GROUPED")
    with db() as s:
        b = IntakeBatch(source_path="x", mode="bulk", signature="s")
        s.add(b)
        s.flush()
        s.add(Photo(id=rec.id, sha256=rec.sha256, batch_id=b.id, item_id=item, position=0, original_path=str(src),
                    upload_path=str(up), llm_path=str(small)))
    assert services.rotate_photo(rec.id, 90, cfg, session=db) == {"id": rec.id, "rotation": 90}
    with Image.open(up) as im:
        assert im.height > im.width                      # turned: now portrait
    assert services.rotate_photo(rec.id, 0, cfg, session=db)["rotation"] == 0
    with Image.open(up) as im:
        assert im.width > im.height
    for bad in ((rec.id, 45), ("ph_missing", 90)):
        with pytest.raises(services.ServiceError):
            services.rotate_photo(*bad, cfg, session=db)
    with db() as s:
        assert s.get(Photo, rec.id).rotation == 0


def test_a_429_makes_a_task_wait_longer_each_time_then_retry_on_its_own(db, cfg):
    from autolister.vinted.api import VintedRateLimited

    w = worker(cfg, db)
    calls = []

    def flaky():
        calls.append(w.clock[0])
        if len(calls) <= 2:
            raise VintedRateLimited("x: HTTP 429")
        return True

    w._tasks = lambda: iter([("flaky", flaky)])
    w.tick()
    w.clock[0] += timedelta(minutes=29)
    w.tick()
    assert len(calls) == 1                                   # waiting 30 min
    w.clock[0] += timedelta(minutes=2)
    w.tick()
    assert len(calls) == 2                                   # refused again: now 60 min
    w.clock[0] += timedelta(minutes=59)
    w.tick()
    assert len(calls) == 2
    w.clock[0] += timedelta(minutes=2)
    assert w.tick() == ["flaky"] and "flaky" not in w.backoff
