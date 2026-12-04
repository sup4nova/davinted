"""Local filters, applied after the API's. Whole words only, regex-escaped, accents ignored."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..keywords import fold

LOT = re.compile(r"\b(lot|pack|bundle)\b|\bx\s?[2-9]\b|\b[2-9]\s?x\b|\b[2-9]\s?(pieces|pcs|articles|vetements)\b")


@dataclass
class Rules:
    include: list[str] = field(default_factory=list)       # at least one must appear in the title
    exclude: list[str] = field(default_factory=list)       # none may appear
    min_photos: int = 0
    exclude_lots: bool = False
    min_seller_rating: float | None = None                 # 0..5; known at detail stage only
    min_seller_reviews: int | None = None
    countries: list[str] = field(default_factory=list)     # ISO codes; known at detail stage only

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Rules:
        return cls(**{k: v for k, v in (d or {}).items() if k in cls.__dataclass_fields__})


def _has(word: str, text: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(fold(word))}(?![a-z0-9])", text) is not None


def search_stage(rules: Rules, listing: dict[str, Any], *, black: set[int], white: set[int]) -> list[str]:
    """Reasons to drop a listing with only what search results show. Empty list = keep."""
    sid = listing.get("seller_id")
    if sid in white:
        return []
    why: list[str] = []
    if sid in black:
        why.append("vendeur en liste noire")
    title = fold(listing.get("title") or "")
    if rules.include and not any(_has(w, title) for w in rules.include):
        why.append("aucun mot demandé dans le titre")
    hit = [w for w in rules.exclude if _has(w, title)]
    if hit:
        why.append(f"mot exclu : {hit[0]}")
    if rules.exclude_lots and LOT.search(title):
        why.append("lot détecté")
    return why


def detail_stage(rules: Rules, detail: dict[str, Any]) -> list[str]:
    """Rules needing the item page. A value we could not read never rejects: it is shown as unknown instead."""
    why: list[str] = []
    if rules.min_photos and detail.get("photo_count") is not None and detail["photo_count"] < rules.min_photos:
        why.append(f"moins de {rules.min_photos} photos")
    if rules.min_seller_rating is not None and detail.get("seller_rating") is not None:
        rating = float(detail["seller_rating"])
        rating = rating * 5 if rating <= 1 else rating  # Vinted gives 0..1 on some endpoints
        if rating < rules.min_seller_rating:
            why.append(f"note vendeur {rating:.1f} < {rules.min_seller_rating}")
    if rules.min_seller_reviews is not None and detail.get("seller_reviews") is not None \
            and detail["seller_reviews"] < rules.min_seller_reviews:
        why.append(f"moins de {rules.min_seller_reviews} avis")
    if rules.countries and detail.get("seller_country") and detail["seller_country"].upper() not in {c.upper() for c in rules.countries}:
        why.append(f"vendeur en {detail['seller_country']}")
    return why
