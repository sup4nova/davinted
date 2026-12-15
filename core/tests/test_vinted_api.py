"""RealVinted parsing and refusal handling, against stub responses shaped like the real ones."""

from types import SimpleNamespace

import pytest

from autolister.vinted.api import RealVinted, VintedBlocked, VintedError, flat_options


def resp(data=None, status=200, blocked=False):
    ok = 200 <= status < 300
    return SimpleNamespace(ok=ok, status=status, data=data, blocked=blocked, error_reason=f"HTTP {status}")


class StubClient:
    def __init__(self, **answers):
        self.answers = answers

    def __getattr__(self, name):
        def call(*a, **kw):
            r = self.answers[name]
            if isinstance(r, Exception):
                raise r
            return r
        return call


def test_flat_options_flattens_groups_and_keeps_everything():
    opts = [{"id": 1, "title": "XS"}, {"type": "group", "title": "Numériques", "options": [
        {"id": 2, "title": "36"}, {"id": 3, "title": "38"}]}, {"type": "group", "title": "vide"}]
    assert [o["id"] for o in flat_options(opts)] == [1, 2, 3]


def test_attributes_keep_required_flag_and_all_options():
    raw = {"attributes": [{"code": "size", "configuration": {"title": "Taille", "required": True,
                                                              "options": [{"id": i, "title": str(i)} for i in range(103)]}},
                          {"code": "brand", "configuration": None}]}
    out = RealVinted(StubClient(upload_attributes=resp(raw))).attributes(1839)
    assert out[0]["code"] == "size" and out[0]["required"] and len(out[0]["options"]) == 103
    assert out[1] == {"code": "brand", "title": "brand", "required": False, "options": []}


def test_brand_needs_an_exact_match_never_a_near_one():
    brands = {"brands": [{"id": 1, "title": "Levi's Vintage"}, {"id": 10, "title": "Levi's"}]}
    v = RealVinted(StubClient(brands=resp(brands)))
    assert v.find_brand("levi's", 1) == {"id": 10, "title": "Levi's"}
    assert RealVinted(StubClient(brands=resp({"brands": [{"id": 1, "title": "Levi's Vintage"}]}))).find_brand("Levi's", 1) is None


def test_refusals_stop_the_run_other_failures_do_not():
    with pytest.raises(VintedBlocked):
        RealVinted(StubClient(upload_attributes=resp("<html>", 403, blocked=True))).attributes(1)
    with pytest.raises(VintedBlocked):
        RealVinted(StubClient(upload_attributes=resp({}, 429))).attributes(1)
    with pytest.raises(VintedError) as e:
        RealVinted(StubClient(upload_attributes=resp({}, 500))).attributes(1)
    assert not isinstance(e.value, VintedBlocked)


def test_price_suggestion_reads_amounts_and_tolerates_absence():
    ps = {"price_suggestion": {"minimum": {"amount": "8"}, "midpoint": {"amount": "15"}, "maximum": {"amount": "25"}}}
    v = RealVinted(StubClient(send=resp(ps)))
    assert v.price_suggestion(1, 10, 2, []) == {"minimum": "8", "midpoint": "15", "maximum": "25"}
    assert RealVinted(StubClient(send=resp({}))).price_suggestion(1, None, None, []) is None


class PagedWardrobe:
    def __init__(self, pages, fail_on=None):
        self.pages, self.fail_on, self.calls = pages, fail_on, []

    def my_id(self):
        return 1

    def user_items(self, uid, *, page=1, per_page=20):
        self.calls.append(page)
        if page == self.fail_on:
            return resp({}, 429)
        return resp({"items": self.pages[page - 1], "pagination": {"total_pages": len(self.pages)}})


def test_my_listings_reads_every_page_and_keeps_drafts():
    one = [{"id": i, "title": f"t{i}", "price": {"amount": "10.0"}, "photo": {"high_resolution": {"timestamp": 1767225600}}}
           for i in range(96)]
    two = [{"id": 500, "title": "brouillon", "price": "5", "is_draft": True}]
    stub = PagedWardrobe([one, two])
    out = RealVinted(stub).my_listings()
    assert stub.calls == [1, 2] and len(out) == 97
    assert out[0]["price"] == "10.0" and out[0]["photo_ts"] == 1767225600
    assert out[-1]["is_draft"] is True


def test_my_listings_stops_on_refusal():
    with pytest.raises(VintedBlocked):
        RealVinted(PagedWardrobe([[{"id": 1}], [{"id": 2}]], fail_on=2)).my_listings()


def test_a_429_given_only_in_the_text_is_a_refusal():
    from vinted_mcp.http import ApiError

    with pytest.raises(VintedBlocked):
        RealVinted(StubClient(item=ApiError("HTTP 429"))).listing_detail(1)
    with pytest.raises(VintedBlocked):
        RealVinted(StubClient(item=ApiError("HTTP 403"))).listing_exists(1)
    with pytest.raises(VintedError) as e:
        RealVinted(StubClient(item=ApiError("HTTP 500"))).listing_detail(1)
    assert not isinstance(e.value, VintedBlocked)


def test_my_listings_takes_the_main_photo_time_from_the_photos_list():
    row = {"id": 1, "title": "t", "price": "5", "photos": [{"is_main": False, "high_resolution": {"timestamp": 1}},
                                                           {"is_main": True, "high_resolution": {"timestamp": 1767225600}}]}
    assert RealVinted(PagedWardrobe([[row]])).my_listings()[0]["photo_ts"] == 1767225600
