"""Keywords from the market watch: which title words belong to listings that move.

Score = log(1 + listings) * (0.5 + gone_share) * (1 + avg_favourites / 10). Only words that appear in at
least ``min_listings`` titles are kept. The score ranks hints for the describe prompt, which may use a
word only when it truly describes the item (no stuffing). ``gone_share`` counts listings confirmed gone.
"""

from __future__ import annotations

import itertools
import math
import re
import statistics
import unicodedata
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import delete, select

from .db import session as db_session
from .models import Keyword, MarketListing

STOP = frozenset(["le", "la", "les", "un", "une", "des", "de", "du", "d", "l", "et", "ou", "en", "au", "aux", "a", "à", "pour", "sur", "sous", "avec", "sans", "par", "dans", "ce", "cet", "cette", "ces", "mon", "ma", "mes", "ton", "ta", "tes", "son", "sa", "ses", "taille", "t", "size", "très", "tres", "bon", "bonne", "etat", "état", "neuf", "neuve", "occasion", "comme", "the", "and", "for", "femme", "homme", "fille", "garcon", "garçon", "enfant", "lot"])
TOKEN = re.compile(r"[a-z0-9']{3,}")


def fold(s: str) -> str:
    return unicodedata.normalize("NFKD", s.casefold()).encode("ascii", "ignore").decode()


def terms(title: str) -> set[str]:
    """Unigrams and bigrams of a title, without filler words."""
    words = [w.strip("'") for w in TOKEN.findall(fold(title))]
    words = [w for w in words if w and fold(w) not in {fold(x) for x in STOP}]
    return set(words) | {f"{a} {b}" for a, b in itertools.pairwise(words)}


def score(listings: int, gone_share: float, avg_favs: float) -> float:
    return math.log1p(listings) * (0.5 + gone_share) * (1 + avg_favs / 10)


def compute(rows: list[dict], min_listings: int = 5) -> list[dict]:
    """``rows``: title, catalog_id, price, favourites, gone (bool). Returns one entry per (term, catalog) and per term overall."""
    buckets: dict[tuple[str, int], list[dict]] = defaultdict(list)
    for r in rows:
        for t in terms(r["title"]):
            buckets[(t, 0)].append(r)
            if r.get("catalog_id"):
                buckets[(t, int(r["catalog_id"]))].append(r)
    out = []
    for (t, cat), rs in buckets.items():
        if len(rs) < min_listings:
            continue
        gone = sum(1 for r in rs if r.get("gone")) / len(rs)
        favs = [float(r["favourites"]) for r in rs if r.get("favourites") is not None]
        prices = [float(r["price"]) for r in rs if r.get("price") is not None]
        avg = sum(favs) / len(favs) if favs else 0.0
        out.append({"term": t, "catalog_id": cat, "listings": len(rs), "gone_share": round(gone, 4),
                    "avg_favs": round(avg, 2), "median_price": round(statistics.median(prices), 2) if prices else None,
                    "score": round(score(len(rs), gone, avg), 4)})
    return sorted(out, key=lambda e: e["score"], reverse=True)


def refresh(*, session: Callable = db_session, min_listings: int = 5, now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    with session() as s:
        rows = [{"title": m.title, "catalog_id": m.catalog_id, "price": m.price, "favourites": m.favourites,
                 "gone": m.gone_at is not None} for m in s.scalars(select(MarketListing))]
        entries = compute(rows, min_listings)
        s.execute(delete(Keyword))
        for e in entries:
            s.add(Keyword(computed_at=now, **{k: (Decimal(str(v)) if isinstance(v, float) else v) for k, v in e.items()}))
    return len(entries)


def hints(catalog_id: int | None, limit: int, *, session: Callable = db_session) -> list[str]:
    """Best terms for a category (falls back to all categories), for the describe prompt."""
    if limit <= 0:
        return []
    with session() as s:
        for cat in ([catalog_id] if catalog_id else []) + [0]:
            found = s.scalars(select(Keyword.term).where(Keyword.catalog_id == cat).order_by(Keyword.score.desc()).limit(limit)).all()
            if found:
                return list(found)
    return []
