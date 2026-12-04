from decimal import Decimal

from autolister.lab import ab_result, apply_variant, assign, ols, regression_result, two_proportion_p

V = [{"name": "A", "params": {"pct": 0}}, {"name": "B", "params": {"pct": 10}}]


def test_assignment_is_stable_and_roughly_balanced():
    assert assign(1, 42, V) == assign(1, 42, V)
    counts = {"A": 0, "B": 0}
    for i in range(400):
        counts[assign(7, i, V)["name"]] += 1
    assert 150 < counts["A"] < 250


def test_apply_variant():
    f = {"price": Decimal(20), "title": "Jean bleu W32", "brand": "Levi's"}
    assert apply_variant(f, "price_discount_pct", {"pct": 10})["price"] == Decimal(18)
    assert apply_variant(f, "title_brand_first", {"on": True})["title"] == "Levi's Jean bleu W32"
    assert apply_variant({**f, "title": "Levi's 501"}, "title_brand_first", {"on": True})["title"] == "Levi's 501"
    assert apply_variant(f, "unknown", {}) == f and f["price"] == Decimal(20)  # input never mutated


def rows(n, sold, days=10):
    return [{"sold": i < sold, "days_to_sell": days, "views": 20, "favourites": 2} for i in range(n)]


def test_ab_needs_a_sample_before_any_verdict():
    r = ab_result({"A": rows(10, 5), "B": rows(40, 30)}, min_sample=30)
    assert r["verdict"] == "pas assez de données" and "A" in r["note"] and r["winner"] is None


def test_ab_significant_difference_and_no_difference():
    r = ab_result({"A": rows(100, 20), "B": rows(100, 45)}, min_sample=30)
    assert r["winner"] == "B" and r["p_value"] < 0.05
    r = ab_result({"A": rows(100, 30), "B": rows(100, 33)}, min_sample=30)
    assert r["winner"] is None and r["verdict"] == "pas de différence nette"


def test_two_proportion_edge_cases():
    assert two_proportion_p(0, 0, 1, 2) is None
    assert two_proportion_p(0, 10, 0, 10) is None  # no variance


def test_ols_recovers_a_known_line():
    xs = [[float(i), float(i % 3)] for i in range(30)]
    ys = [5 + 2 * a - 3 * b for a, b in xs]
    fit = ols(xs, ys)
    assert [round(c, 6) for c in fit["coefficients"]] == [5.0, 2.0, -3.0] and round(fit["r2"], 6) == 1.0
    assert ols([[1.0], [1.0], [1.0]], [1.0, 2.0, 3.0]) is None  # constant feature: singular


def test_regression_guards_and_reads_effects():
    assert regression_result([], 30)["verdict"] == "pas assez de données"
    data = [{"days_to_sell": 5 + 10 * (i % 5) * 0.1 + i % 7, "price_vs_market": 0.5 + (i % 5) * 0.1,
             "photo_count": 3 + i % 4, "title_length": 30 + i % 11} for i in range(60)]
    r = regression_result(data, 30)
    assert r["verdict"] == "ok" and set(r["effects"]) == {"price_vs_market", "photo_count", "title_length"}
