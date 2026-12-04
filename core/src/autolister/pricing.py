"""Price rule. First source that gives a number wins:

1. ``prix:`` in notes.txt, kept as is (the seller knows).
2. Vinted's recommendation: midpoint, minus ``discount_pct``, rounded to ``rounding``.
3. The LLM's own estimate, rounded (a last resort, flagged for review).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal


@dataclass(frozen=True)
class Price:
    amount: Decimal
    source: str  # notes | vinted_mid | llm


def round_to(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).quantize(Decimal(1), rounding=ROUND_HALF_UP) * step


def _dec(v: object) -> Decimal | None:
    try:
        d = Decimal(str(v))
    except Exception:  # noqa: BLE001 - any unreadable value means "no number"
        return None
    return d if d > 0 else None


def choose_price(*, notes_price: Decimal | None, vinted: dict | None, llm_estimate: float | None,
                 discount_pct: float, rounding: float) -> Price | None:
    step = Decimal(str(rounding))
    if notes_price is not None and notes_price > 0:
        return Price(notes_price, "notes")
    mid = _dec((vinted or {}).get("midpoint"))
    if mid is not None:
        price = round_to(mid * (Decimal(100) - Decimal(str(discount_pct))) / 100, step)
        if price > 0:
            return Price(price, "vinted_mid")
    est = _dec(llm_estimate)
    if est is not None:
        price = round_to(est, step)
        if price > 0:
            return Price(price, "llm")
    return None
