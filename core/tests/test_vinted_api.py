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
