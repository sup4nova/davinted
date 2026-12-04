"""Deal score, zero token. Every number is shown to the person; the weights are in config.yaml.

resale   median of comparable market listings (confirmed-gone ones first), with n and interquartile range
cost     what Vinted says the buyer pays (``total_price``); else price + estimated protection; plus shipping when known
margin   resale - resale commission - cost - handling cost
roi      margin / cost
speed    share of the cohort confirmed gone (0.5 when unknown)
score    weighted mix of margin, roi, speed and confidence, each scaled to 0..1
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from ..config import SourcingCfg
from ..keywords import fold


@dataclass
class Resale:
    median: Decimal | None
    p25: Decimal | None
    p75: Decimal | None
    n: int
    gone_share: float | None
    level: str          # which cohort was used: brand+cat+size+cond | brand+cat+cond | brand+cat | cat | none
    weak: bool


def _d(v: Any) -> Decimal | None:
    try:
        return Decimal(str(v)) if v not in (None, "") else None
    except Exception:  # noqa: BLE001
        return None


def select_comps(rows: list[dict[str, Any]], listing: dict[str, Any], min_comps: int) -> tuple[list[dict[str, Any]], str]:
    """Widen the cohort step by step until it has ``min_comps`` listings; return the widest tried otherwise."""
    brand, size, cond = fold(listing.get("brand") or ""), fold(listing.get("size") or ""), fold(listing.get("condition") or "")
    cat = listing.get("catalog_id")

    def keep(r: dict[str, Any], *, b: bool, c: bool, s: bool, k: bool) -> bool:
        if r.get("vinted_item_id") == listing.get("id"):
            return False
        return ((not b or (brand and fold(r.get("brand") or "") == brand))
                and (not c or (cat and r.get("catalog_id") == cat))
                and (not s or (size and fold(r.get("size") or "") == size))
                and (not k or (cond and fold(r.get("condition") or "") == cond)))

    levels = [("brand+cat+size+cond", {"b": True, "c": True, "s": True, "k": True}), ("brand+cat+cond", {"b": True, "c": True, "s": False, "k": True}),
              ("brand+cat", {"b": True, "c": True, "s": False, "k": False}), ("cat", {"b": False, "c": True, "s": False, "k": False})]
    best: tuple[list[dict[str, Any]], str] = ([], "none")
    for name, kw in levels:
        got = [r for r in rows if keep(r, **kw)]
        if len(got) >= min_comps:
            return got, name
        if len(got) > len(best[0]):
            best = (got, name)
    return best


def estimate_resale(comps: list[dict[str, Any]], level: str, min_comps: int) -> Resale:
    gone = [r for r in comps if r.get("gone")]
    pool = gone if len(gone) >= min_comps else comps  # confirmed-gone prices are closer to what people actually pay
    prices = sorted(p for p in (_d(r.get("price")) for r in pool) if p is not None)
    if not prices:
        return Resale(None, None, None, 0, None, level, True)
    q = statistics.quantiles([float(p) for p in prices], n=4) if len(prices) >= 4 else None
    share = len(gone) / len(comps) if comps else None
    return Resale(Decimal(str(statistics.median(prices))).quantize(Decimal("0.01")),
                  Decimal(str(q[0])).quantize(Decimal("0.01")) if q else prices[0],
                  Decimal(str(q[2])).quantize(Decimal("0.01")) if q else prices[-1],
                  len(prices), share, level, len(prices) < min_comps)


def buyer_cost(listing: dict[str, Any], shipping: Decimal | None, cfg: SourcingCfg) -> tuple[Decimal, bool]:
    """(total the buyer pays, estimated?). Vinted's own total_price wins over our 5 % + 0.70 estimate."""
    total = _d(listing.get("total_price"))
    est = total is None
    if total is None:
        price = _d(listing.get("price")) or Decimal(0)
        total = price + price * Decimal(str(cfg.protection_pct)) / 100 + Decimal(str(cfg.protection_fixed_eur))
    return (total + (shipping or Decimal(0))).quantize(Decimal("0.01")), est


def clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def deal_score(*, margin: Decimal, roi: float, speed: float | None, confidence: float, cfg: SourcingCfg) -> float:
    w = cfg.weights
    parts = {"margin": clamp01(float(margin) / cfg.margin_target_eur), "roi": clamp01(roi / cfg.roi_target),
             "speed": clamp01(0.5 if speed is None else speed), "confidence": clamp01(confidence)}
    total_w = sum(w.get(k, 0) for k in parts) or 1
    return round(sum(parts[k] * w.get(k, 0) for k in parts) / total_w, 4)


def evaluate(listing: dict[str, Any], comps_rows: list[dict[str, Any]], cfg: SourcingCfg,
             shipping: Decimal | None = None) -> dict[str, Any]:
    comps, level = select_comps(comps_rows, listing, cfg.min_comps)
    resale = estimate_resale(comps, level, cfg.min_comps)
    cost, cost_estimated = buyer_cost(listing, shipping, cfg)
    out: dict[str, Any] = {"cost": str(cost), "cost_estimated": cost_estimated, "shipping_known": shipping is not None,
                           "comps": resale.n, "cohort": resale.level, "weak": resale.weak,
                           "resale": str(resale.median) if resale.median is not None else None,
                           "p25": str(resale.p25) if resale.p25 is not None else None,
                           "p75": str(resale.p75) if resale.p75 is not None else None}
    if resale.median is None:
        out.update(margin=None, roi=None, deal_score=0.0, confidence=0.0)
        return out
    commission = resale.median * Decimal(str(cfg.resale_commission_pct)) / 100
    margin = (resale.median - commission - cost - Decimal(str(cfg.handling_cost_eur))).quantize(Decimal("0.01"))
    roi = float(margin / cost) if cost > 0 else 0.0
    confidence = clamp01(resale.n / (2 * cfg.min_comps)) * (0.6 if resale.weak else 1.0)
    out.update(margin=str(margin), roi=round(roi, 3), speed=resale.gone_share, confidence=round(confidence, 3),
               deal_score=deal_score(margin=margin, roi=roi, speed=resale.gone_share, confidence=confidence, cfg=cfg))
    return out


# -- risk flags (shown, never blocking) --------------------------------------------------------

OUTSIDE = ("whatsapp", "telegram", "paypal", "virement", "hors vinted", "contacte moi", "http", "www.", "@")


def risk_flags(listing: dict[str, Any], detail: dict[str, Any] | None, score: dict[str, Any]) -> list[str]:
    flags: list[str] = []
    resale, cost = _d(score.get("resale")), _d(score.get("cost"))
    if resale is not None and cost is not None and cost < resale * Decimal("0.3") and not score.get("weak"):
        flags.append("prix très inférieur au marché : vérifier (contrefaçon, arnaque ou erreur)")
    d = detail or {}
    text = fold(f"{listing.get('title') or ''} {d.get('description') or ''}")
    if any(k in text for k in OUTSIDE):
        flags.append("lien, e-mail ou paiement hors Vinted dans le texte")
    if d.get("photo_count") == 1:
        flags.append("une seule photo")
    if d.get("seller_reviews") == 0:
        flags.append("vendeur sans avis")
    if d.get("seller_reviews") is None and d.get("seller_rating") is None and detail is not None:
        flags.append("vendeur : note inconnue")
    return flags
