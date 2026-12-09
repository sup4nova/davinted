"""collect, market, keywords and booster against a real PostgreSQL with a fake Vinted."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select

from autolister import keywords
from autolister.config import BoosterCfg
from autolister.models import (
    BoosterAction,
    IntakeBatch,
    Item,
    ItemSnapshot,
    Keyword,
    MarketListing,
    MarketPrice,
    MarketQuery,
)
from autolister.vinted.api import UncertainOutcome, VintedBlocked, VintedError
from autolister.workers import booster
from autolister.workers.collect import check_gone, collect_market, collect_own, fetch_details

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def days(n):
    return T0 + timedelta(days=n)


class Api:
    def __init__(self, listings=None, search=None, exists=None, likers=None, raises=None, details=None):
        self.listings, self.search, self.exists_map, self.liker_rows = listings or [], search or [], exists or {}, likers or []
        self.details = details or {}
        self.calls, self.raises = [], list(raises or [])

    def _maybe(self):
        if self.raises:
            exc = self.raises.pop(0)
            if exc:
                raise exc

    def my_listings(self):
        return self.listings

    def search_listings(self, **kw):
        self.calls.append(("search", kw))
        return self.search

    def listing_exists(self, vid):
        return self.exists_map.get(vid, True)

    def likers(self, vid):
        return self.liker_rows

    def listing_detail(self, vid):
        self.calls.append(("detail", vid))
        d = self.details.get(vid, {})
        if isinstance(d, Exception):
            raise d
        return d

    def set_price(self, vid, price):
        self._maybe()
        self.calls.append(("set_price", vid, price))

    def offer_to_liker(self, vid, uid, price, text):
        self._maybe()
        self.calls.append(("offer", vid, uid, price))

    def relist(self, vid, paths):
        self._maybe()
        self.calls.append(("relist", vid, len(paths)))
        return {"id": vid + 1000}


def live_item(db, vid=9001, **over):
    with db() as s:
        b = IntakeBatch(source_path="x", mode="folder", signature="s")
        s.add(b)
        s.flush()
        base = {"label": "jean", "batch_id": b.id, "state": "PUBLISHED", "title": "Jean Levi's", "price": Decimal(20),
                    "vinted_item_id": vid, "published_at": days(-40), "price_set_at": days(-20)}
        it = Item(**{**base, **over})
        s.add(it)
        s.flush()
        return it.id


def test_collect_own_snapshots_and_marks_sold(db):
    live_item(db, 9001)
    live_item(db, 9002, label="pull")
    api = Api(listings=[{"id": 9001, "title": "t", "price": "20", "views": 30, "favourites": 2, "is_closed": False},
                        {"id": 9002, "title": "t", "price": "18.5", "views": 5, "favourites": 0, "is_closed": True}])
    assert collect_own(api, session=db, now=days(0)) == {"snapshots": 2, "newly_sold": 1}
    assert collect_own(api, session=db, now=days(1))["newly_sold"] == 0  # sold once, not again
    with db() as s:
        sold = s.scalars(select(Item).where(Item.vinted_item_id == 9002)).one()
        assert sold.sold_at is not None and sold.sold_price == Decimal("18.50")
        assert len(s.scalars(select(ItemSnapshot)).all()) == 4


def test_market_collection_tracks_price_changes_and_gone_checks(db, cfg):
    with db() as s:
        s.add(MarketQuery(label="levis", text="levis 501", catalog_id=1839))
    row = {"id": 1, "title": "Jean Levi's 501 W32", "price": "25", "total_price": "27.3", "brand": "Levi's",
           "favourite_count": 4, "view_count": 50, "seller_id": 7, "url": "u"}
    api = Api(search=[row, {**row, "id": 2, "title": "Jean 501"}])
    assert collect_market(api, cfg, session=db, now=days(0)) == {"seen": 2, "new": 2, "price_changes": 0}
    api.search = [{**row, "price": "22"}]
    assert collect_market(api, cfg, session=db, now=days(1)) == {"seen": 1, "new": 0, "price_changes": 1}
    with db() as s:
        assert [float(p.price) for p in s.scalars(select(MarketPrice).where(MarketPrice.vinted_item_id == 1).order_by(MarketPrice.ts))] == [25.0, 22.0]
        assert s.get(MarketListing, 1).catalog_id == 1839
    # listing 2 was not seen for 4 days: ask Vinted instead of assuming it is sold
    api.exists_map = {2: False}
    assert check_gone(api, cfg, session=db, now=days(5)) == {"checked": 2, "gone": 1}
    with db() as s:
        two = s.get(MarketListing, 2)
        assert two.gone_at is not None


def test_gone_check_is_bounded_and_keeps_online_listings(db, cfg):
    cfg.collect.gone_checks_per_run = 1
    with db() as s:
        for i in (1, 2):
            s.add(MarketListing(vinted_item_id=i, title="x", first_seen_at=days(0), last_seen_at=days(0)))
    api = Api(exists={1: True, 2: False})
    assert check_gone(api, cfg, session=db, now=days(10)) == {"checked": 1, "gone": 0}  # oldest first, still online
    with db() as s:
        assert s.get(MarketListing, 1).last_seen_at == days(10) and s.get(MarketListing, 1).gone_at is None


def _listings(db, *ids, **over):
    with db() as s:
        for i in ids:
            s.add(MarketListing(vinted_item_id=i, title=f"t{i}", first_seen_at=days(i), last_seen_at=days(i), **over))


def test_fetch_details_stores_description_photos_and_publication_date(db, cfg):
    _listings(db, 1)
    api = Api(details={1: {"description": "  Jean bleu, un petit accroc au genou.  ", "photo_count": 6, "seller_id": 77,
                           "published_at": 1_780_000_000}})
    assert fetch_details(api, cfg, session=db, now=days(9)) == {"details": 1, "details_empty": 0}
    with db() as s:
        row = s.get(MarketListing, 1)
        assert row.description == "Jean bleu, un petit accroc au genou." and row.photo_count == 6
        assert row.seller_id == 77 and row.details_at == days(9)
        assert row.published_at == datetime.fromtimestamp(1_780_000_000, UTC)
    assert fetch_details(api, cfg, session=db, now=days(10))["details"] == 0  # read once, never asked again
    assert [c for c in api.calls if c[0] == "detail"] == [("detail", 1)]


def test_fetch_details_is_bounded_newest_first_and_skips_gone(db, cfg):
    cfg.collect.detail_fetches_per_run = 2
    _listings(db, 1, 2, 3)
    _listings(db, 4, gone_at=days(5))
    api = Api(details={i: {"description": f"d{i}"} for i in (1, 2, 3, 4)})
    assert fetch_details(api, cfg, session=db, now=days(9))["details"] == 2
    assert [c[1] for c in api.calls if c[0] == "detail"] == [3, 2]
    cfg.collect.detail_fetches_per_run = 0
    assert fetch_details(api, cfg, session=db, now=days(9)) == {"details": 0, "details_empty": 0}


def test_fetch_details_unreadable_page_is_marked_and_blocked_run_stops(db, cfg):
    _listings(db, 1, 2, 3)
    api = Api(details={3: VintedError("item 3: HTTP 404"), 2: {"description": ""}, 1: VintedBlocked("429")})
    try:
        fetch_details(api, cfg, session=db, now=days(9))
        raise AssertionError("a Vinted refusal must reach the caller")
    except VintedBlocked:
        pass
    with db() as s:
        assert s.get(MarketListing, 3).details_at == days(9) and s.get(MarketListing, 3).description is None
        assert s.get(MarketListing, 2).details_at == days(9) and s.get(MarketListing, 2).description is None  # empty text -> None
        assert s.get(MarketListing, 1).details_at is None  # refused: will be retried later


def test_keywords_scores_and_hints(db):
    rows = [{"title": f"Jean Levi's 501 bleu {i}", "catalog_id": 1839, "price": 20 + i, "favourites": 5, "gone": i < 4}
            for i in range(8)] + [{"title": "Robe longue fleurie", "catalog_id": 5, "price": 15, "favourites": 0, "gone": False}] * 2
    out = {(e["term"], e["catalog_id"]): e for e in keywords.compute(rows, min_listings=5)}
    assert ("levi's 501", 1839) in out and ("501", 0) in out and not any(t == "robe" for t, _ in out)  # rare words dropped
    assert out[("levi's", 1839)]["gone_share"] == 0.5 and out[("levi's", 1839)]["listings"] == 8
    assert "de" not in {t for t, _ in out}  # filler words are not keywords
    with db() as s:
        for i, r in enumerate(rows):
            s.add(MarketListing(vinted_item_id=i + 1, title=r["title"], catalog_id=r["catalog_id"], price=r["price"],
                                favourites=r["favourites"], gone_at=days(0) if r["gone"] else None))
    assert keywords.refresh(session=db) > 0
    top = keywords.hints(1839, 3, session=db)
    assert len(top) == 3 and all(t in {"jean", "levi's", "501", "bleu"} or " " in t for t in top)
    assert keywords.hints(999, 2, session=db) == keywords.hints(None, 2, session=db) != []  # unknown category: global list
    assert keywords.hints(1839, 0, session=db) == []
    with db() as s:
        assert s.scalars(select(Keyword)).first() is not None


# -- booster ----------------------------------------------------------------------------------

CFG = BoosterCfg()


def test_drop_only_when_stale_unliked_and_never_under_the_floor():
    kw = {"price": Decimal(20), "floor": None, "price_set_at": days(-12), "fav_gain": 0, "views_gain": 3, "now": days(0), "cfg": CFG}
    p = booster.propose_drop(**kw)
    assert p.params == {"from": "20", "to": "18"} and "12 jours" in p.reason
    assert booster.propose_drop(**{**kw, "fav_gain": 1}) is None          # still attracting interest
    assert booster.propose_drop(**{**kw, "fav_gain": None}) is None       # unknown: leave it alone
    assert booster.propose_drop(**{**kw, "price_set_at": days(-5)}) is None  # not stale yet
    assert booster.propose_drop(**{**kw, "floor": Decimal(19)}).params["to"] == "19"  # floor wins
    assert booster.propose_drop(**{**kw, "floor": Decimal(20)}) is None   # already at the floor


def test_no_floor_means_never_below_half_the_price():
    big = BoosterCfg(drop_pct=80)
    p = booster.propose_drop(price=Decimal(20), floor=None, price_set_at=days(-30), fav_gain=0, views_gain=None,
                             now=days(0), cfg=big)
    assert p.params["to"] == "10"


def test_relist_is_rare_and_capped():
    kw = {"published_at": days(-40), "relist_count": 0, "fav_gain_total": 1, "now": days(0), "cfg": CFG}
    assert booster.propose_relist(**kw) is not None
    assert booster.propose_relist(**{**kw, "relist_count": 1}) is None       # never a loop
    assert booster.propose_relist(**{**kw, "published_at": days(-10)}) is None
    assert booster.propose_relist(**{**kw, "fav_gain_total": 9}) is None     # it attracts people


def test_offer_goes_to_one_liker_only_never_twice():
    likers = [{"user_id": 1, "login": "a"}, {"user_id": 2, "login": "b"}]
    p = booster.propose_offers(price=Decimal(20), floor=None, likers=likers, contacted=set(), cfg=CFG)
    assert len(p) == 1 and p[0].params["price"] == "18" and p[0].params["user_id"] == 1
    assert booster.propose_offers(price=Decimal(20), floor=None, likers=likers, contacted={1}, cfg=CFG)[0].params["user_id"] == 2
    assert booster.propose_offers(price=Decimal(20), floor=Decimal(20), likers=likers, contacted=set(), cfg=CFG) == []


def with_snaps(db, item_id, favs_old, favs_new):
    with db() as s:
        s.add(ItemSnapshot(item_id=item_id, ts=days(-11), views=10, favourites=favs_old))
        s.add(ItemSnapshot(item_id=item_id, ts=days(-1), views=14, favourites=favs_new))


def test_propose_all_creates_open_actions_once(db, cfg):
    i = live_item(db)
    with_snaps(db, i, 2, 2)
    made = booster.propose_all(cfg, None, session=db, now=days(0))
    assert sorted(m.kind for m in made) == ["drop_price", "relist"]
    assert booster.propose_all(cfg, None, session=db, now=days(0)) == []  # already open: no duplicates
    with db() as s:
        assert {a.status for a in s.scalars(select(BoosterAction))} == {"proposed"}


def test_propose_all_offers_to_a_liker_when_there_are_favourites(db, cfg):
    cfg.booster.max_relists_per_item = 0
    i = live_item(db, price_set_at=days(-1))
    with_snaps(db, i, 3, 3)
    made = booster.propose_all(cfg, Api(likers=[{"user_id": 5, "login": "zoe"}]), session=db, now=days(0))
    assert [m.kind for m in made] == ["offer_liker"] and made[0].params["user_id"] == 5


def approve_all(db):
    with db() as s:
        for a in s.scalars(select(BoosterAction)):
            a.status, a.decided_at = "approved", days(0)


def run_exec(cfg, db, api):
    sleeps = []
    res = booster.execute_approved(cfg, api, session=db, now=lambda: days(0), sleep=sleeps.append)
    return res, sleeps


def test_only_approved_actions_run_and_state_follows(db, cfg):
    i = live_item(db)
    with_snaps(db, i, 2, 2)
    booster.propose_all(cfg, None, session=db, now=days(0))
    api = Api()
    assert run_exec(cfg, db, api)[0] == [] and api.calls == []  # nothing approved: nothing happens
    approve_all(db)
    res, sleeps = run_exec(cfg, db, api)
    assert [r.outcome for r in res] == ["done", "done"] and sleeps == [cfg.booster.action_interval_s]
    with db() as s:
        it = s.get(Item, i)
        assert it.price == Decimal(18) and it.relist_count == 1 and it.vinted_item_id == 10001
        assert {a.status for a in s.scalars(select(BoosterAction))} == {"done"}


def test_daily_cap_blocks_and_uncertain_or_block_stop_the_run(db, cfg):
    i = live_item(db)
    with_snaps(db, i, 2, 2)
    booster.propose_all(cfg, None, session=db, now=days(0))
    approve_all(db)
    cfg.booster.daily_max_actions = 1
    res, _ = run_exec(cfg, db, Api())
    assert [r.outcome for r in res] == ["done", "deferred"]
    # uncertain: marked failed with the reason, run stops
    with db() as s:
        for a in s.scalars(select(BoosterAction)):
            a.status = "approved"
        s.get(Item, i).price_set_at = days(-20)
    cfg.booster.daily_max_actions = 30
    res, _ = run_exec(cfg, db, Api(raises=[UncertainOutcome("coupé")]))
    assert res[0].outcome == "uncertain" and len(res) == 1
    # blocked: nothing applied, action stays approved for later
    with db() as s:
        a = s.scalars(select(BoosterAction).where(BoosterAction.kind == "drop_price")).one()
        a.status = "approved"
    res, _ = run_exec(cfg, db, Api(raises=[VintedBlocked("403")]))
    assert res[0].outcome == "blocked"
    with db() as s:
        assert s.scalars(select(BoosterAction).where(BoosterAction.kind == "drop_price")).one().status == "approved"
