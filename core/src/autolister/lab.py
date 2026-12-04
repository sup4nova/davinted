"""Lab: A/B tests and regression on my own listings. Pure functions; the database layer is in workers/.

An experiment changes one thing at publication time (``apply_variant``). Results are read from what
happened afterwards (sold or not, days to sell, views, favourites). Nothing is declared a winner
below ``min_sample`` listings per variant, and a difference only counts when a two-proportion
z-test says it is unlikely to be chance.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

VARIABLES = ("price_discount_pct", "title_brand_first")


def assign(experiment_id: int, item_id: int, variants: list[dict[str, Any]]) -> dict[str, Any]:
    """Stable pseudo-random split: the same item always gets the same variant."""
    if not variants:
        raise ValueError("an experiment needs at least one variant")
    h = int(hashlib.sha256(f"{experiment_id}:{item_id}".encode()).hexdigest(), 16)
    return variants[h % len(variants)]


def apply_variant(fields: dict[str, Any], variable: str, params: dict[str, Any]) -> dict[str, Any]:
    """A copy of the listing fields with the variant applied. Unknown variables change nothing."""
    out = dict(fields)
    if variable == "price_discount_pct" and out.get("price") is not None:
        pct = Decimal(str(params.get("pct", 0)))
        out["price"] = (Decimal(str(out["price"])) * (100 - pct) / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    elif variable == "title_brand_first" and params.get("on") and out.get("brand"):
        title, brand = out.get("title") or "", out["brand"]
        if not title.casefold().startswith(brand.casefold()):
            out["title"] = f"{brand} {title}"[:100]
    return out


# -- A/B results -------------------------------------------------------------------------------


@dataclass
class VariantStats:
    name: str
    n: int
    sold: int
    sold_share: float
    median_days_to_sell: float | None
    avg_views: float | None
    avg_favourites: float | None


def _median(xs: list[float]) -> float | None:
    xs = sorted(xs)
    if not xs:
        return None
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2


def _mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def variant_stats(name: str, rows: list[dict[str, Any]]) -> VariantStats:
    """``rows``: one dict per listing: sold (bool), days_to_sell, views, favourites."""
    sold = [r for r in rows if r.get("sold")]
    return VariantStats(
        name=name, n=len(rows), sold=len(sold), sold_share=len(sold) / len(rows) if rows else 0.0,
        median_days_to_sell=_median([float(r["days_to_sell"]) for r in sold if r.get("days_to_sell") is not None]),
        avg_views=_mean([float(r["views"]) for r in rows if r.get("views") is not None]),
        avg_favourites=_mean([float(r["favourites"]) for r in rows if r.get("favourites") is not None]))


def two_proportion_p(x1: int, n1: int, x2: int, n2: int) -> float | None:
    """Two-sided p-value of "same sold share in both groups" (normal approximation). None if undefined."""
    if n1 == 0 or n2 == 0:
        return None
    p = (x1 + x2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    if se == 0:
        return None
    z = (x1 / n1 - x2 / n2) / se
    return math.erfc(abs(z) / math.sqrt(2))


def ab_result(groups: dict[str, list[dict[str, Any]]], min_sample: int, alpha: float = 0.05) -> dict[str, Any]:
    stats = [variant_stats(n, rows) for n, rows in groups.items()]
    out: dict[str, Any] = {"variants": [s.__dict__ for s in stats], "verdict": "pas assez de données", "p_value": None,
                           "winner": None}
    short = [s.name for s in stats if s.n < min_sample]
    if len(stats) < 2 or short:
        out["note"] = f"il faut {min_sample} annonces par variante" + (f" (manque : {', '.join(short)})" if short else "")
        return out
    best, second = sorted(stats, key=lambda s: s.sold_share, reverse=True)[:2]
    p = two_proportion_p(best.sold, best.n, second.sold, second.n)
    out["p_value"] = p
    if p is not None and p < alpha and best.sold_share > second.sold_share:
        out.update(verdict="différence significative", winner=best.name)
    else:
        out["verdict"] = "pas de différence nette"
    return out


# -- regression --------------------------------------------------------------------------------


def _solve(a: list[list[float]], b: list[float]) -> list[float] | None:
    """Gaussian elimination with partial pivoting. None when the matrix is singular."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            return None
        m[col], m[piv] = m[piv], m[col]
        for r in range(col + 1, n):
            f = m[r][col] / m[col][col]
            for c in range(col, n + 1):
                m[r][c] -= f * m[col][c]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        x[i] = (m[i][n] - sum(m[i][j] * x[j] for j in range(i + 1, n))) / m[i][i]
    return x


def ols(features: list[list[float]], y: list[float]) -> dict[str, Any] | None:
    """Least squares with an intercept. Returns coefficients (intercept first) and R², or None if degenerate."""
    n = len(y)
    if n == 0:
        return None
    k = len(features[0]) + 1
    x = [[1.0, *row] for row in features]
    xtx = [[sum(x[r][i] * x[r][j] for r in range(n)) for j in range(k)] for i in range(k)]
    xty = [sum(x[r][i] * y[r] for r in range(n)) for i in range(k)]
    beta = _solve(xtx, xty)
    if beta is None:
        return None
    mean = sum(y) / n
    ss_tot = sum((v - mean) ** 2 for v in y)
    ss_res = sum((y[r] - sum(beta[i] * x[r][i] for i in range(k))) ** 2 for r in range(n))
    return {"coefficients": beta, "r2": 1 - ss_res / ss_tot if ss_tot else None, "n": n}


REGRESSION_FEATURES = ("price_vs_market", "photo_count", "title_length")


def regression_result(rows: list[dict[str, Any]], min_sample: int) -> dict[str, Any]:
    """Days to sell explained by price vs. market, photo count and title length (sold listings only)."""
    usable = [r for r in rows if r.get("days_to_sell") is not None and all(r.get(f) is not None
                                                                          for f in REGRESSION_FEATURES)]
    if len(usable) < min_sample:
        return {"verdict": "pas assez de données", "n": len(usable),
                "note": f"il faut {min_sample} articles vendus avec toutes les mesures"}
    fit = ols([[float(r[f]) for f in REGRESSION_FEATURES] for r in usable], [float(r["days_to_sell"]) for r in usable])
    if fit is None:
        return {"verdict": "calcul impossible (variables trop corrélées ou constantes)", "n": len(usable)}
    return {"verdict": "ok", "n": fit["n"], "r2": fit["r2"], "intercept": fit["coefficients"][0],
            "effects": dict(zip(REGRESSION_FEATURES, fit["coefficients"][1:], strict=True)),
            "reading": "effet = jours de vente en plus (ou en moins) par unité de la variable; corrélation, pas preuve"}
