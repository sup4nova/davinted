"""Lab results from the database: rows per variant (A/B) and the regression dataset."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select

from ..db import session as db_session
from ..lab import ab_result, regression_result
from ..models import Experiment, Item, ItemSnapshot, Photo


def _last_snapshot(s, item_id: int) -> ItemSnapshot | None:
    return s.scalars(select(ItemSnapshot).where(ItemSnapshot.item_id == item_id).order_by(ItemSnapshot.ts.desc()).limit(1)).first()


def _days(item: Item) -> float | None:
    if item.sold_at and item.published_at:
        return max(0.0, (item.sold_at - item.published_at).total_seconds() / 86400)
    return None


def experiment_result(experiment_id: int, min_sample: int, *, session: Callable = db_session) -> dict[str, Any]:
    with session() as s:
        exp = s.get(Experiment, experiment_id)
        if exp is None:
            raise ValueError("expérience introuvable")
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for v in exp.variants:
            groups[v["name"]] = []
        items = s.scalars(select(Item).where(Item.variant["experiment_id"].astext == str(experiment_id),
                                             Item.published_mode == "publish")).all()
        for it in items:
            snap = _last_snapshot(s, it.id)
            groups[it.variant["variant"]].append({"sold": it.sold_at is not None, "days_to_sell": _days(it),
                                                  "views": snap.views if snap else None,
                                                  "favourites": snap.favourites if snap else None})
        out = ab_result(dict(groups), min_sample) if exp.kind == "ab" else regression_result(regression_rows(s), min_sample)
        return {"experiment": {"id": exp.id, "name": exp.name, "variable": exp.variable, "status": exp.status, "kind": exp.kind},
                **out}


def regression_rows(s) -> list[dict[str, Any]]:
    rows = []
    for it in s.scalars(select(Item).where(Item.sold_at.is_not(None), Item.published_at.is_not(None))):
        mid = ((it.enrichment or {}).get("price") or {}).get("midpoint")
        photos = s.scalar(select(func.count()).select_from(Photo).where(Photo.item_id == it.id, Photo.excluded.is_(False)))
        rows.append({"days_to_sell": _days(it), "photo_count": photos, "title_length": len(it.title or ""),
                     "price_vs_market": float(it.price / Decimal(str(mid))) if it.price and mid and Decimal(str(mid)) > 0 else None})
    return rows


def regression_now(min_sample: int, *, session: Callable = db_session) -> dict[str, Any]:
    with session() as s:
        return regression_result(regression_rows(s), min_sample)
