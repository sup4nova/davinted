"""Item review operations: the only place (besides workers) that changes items on behalf of a person.

Used by the API (Studio) and the CLI. Edits to a prepared listing are recorded in ``decision_trace``
(what the AI proposed vs what the person kept), which ``learn`` turns into learnings.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from .db import session as db_session
from .models import DecisionTrace, Event, Item, Photo
from .pipeline import State, TransitionError, needs_review, transition
from .workers.publish import missing_fields

EDITABLE = {"title", "description", "price", "floor_price", "catalog_id", "category_path", "condition_id", "brand_id",
            "brand_title", "size_id", "color_ids", "package_size_id", "attributes", "location", "cost"}
DECIMALS = {"price", "floor_price", "cost"}
TRACED = {"title", "description", "price", "catalog_id", "condition_id", "brand_id", "brand_title", "size_id",
          "color_ids", "package_size_id", "attributes"}
REVIEWABLE = (State.NEEDS_REVIEW.value, State.READY.value)


class ServiceError(ValueError):
    pass


def _norm(key: str, value: Any) -> Any:
    if key in DECIMALS and value not in (None, ""):
        try:
            return Decimal(str(value))
        except Exception as exc:
            raise ServiceError(f"{key} : nombre attendu") from exc
    return None if value == "" else value


def _jsonable(v: Any) -> Any:
    return str(v) if isinstance(v, Decimal) else v


def patch_item(item_id: int, changes: dict[str, Any], *, session: Callable = db_session) -> dict[str, Any]:
    unknown = set(changes) - EDITABLE
    if unknown:
        raise ServiceError(f"champs non modifiables : {', '.join(sorted(unknown))}")
    with session() as s:
        item = s.get(Item, item_id)
        if item is None:
            raise ServiceError("article introuvable")
        if item.state in (State.PUBLISHING.value, State.PUBLISHED.value, State.DRAFTED.value):
            raise ServiceError(f"article en état {item.state} : modification refusée ici")
        traced = item.state in REVIEWABLE
        diff = {}
        for key, raw in changes.items():
            new, old = _norm(key, raw), getattr(item, key)
            if new == old or (isinstance(new, Decimal) and old is not None and Decimal(str(old)) == new):
                continue
            if traced and key in TRACED and item.llm_output is not None:
                s.add(DecisionTrace(item_id=item.id, field=key, ai_value=_jsonable(old), human_value=_jsonable(new),
                                    context={"state": item.state, "catalog_id": item.catalog_id}))
            setattr(item, key, new)
            diff[key] = _jsonable(new)
            if key == "price":
                item.price_source = "human"
        if "attributes" in diff:  # keep the size and colour columns in step with the attribute map
            attrs = item.attributes or {}
            item.size_id = (attrs.get("size") or [None])[0]
            item.color_ids = attrs.get("color", [])
        return {"id": item.id, "changed": diff}


def _get(s, item_id: int) -> Item:
    item = s.get(Item, item_id)
    if item is None:
        raise ServiceError("article introuvable")
    return item


def approve(item_id: int, *, session: Callable = db_session) -> dict[str, Any]:
    with session() as s:
        item = _get(s, item_id)
        if item.state not in REVIEWABLE:
            raise ServiceError(f"approbation impossible depuis {item.state}")
        missing = missing_fields(item)
        if missing:
            raise ServiceError(f"il manque : {', '.join(missing)}")
        item.approved_at = datetime.now(UTC)
        item.review_reasons, item.questions = [], []
        transition(s, item, State.APPROVED)
        return {"id": item.id, "state": item.state}


def withdraw(item_id: int, *, session: Callable = db_session) -> dict[str, Any]:
    """Undo an approval, as long as the publisher has not picked the item up."""
    with session() as s:
        item = _get(s, item_id)
        if item.state != State.APPROVED.value:
            raise ServiceError("seul un article approuvé peut être retiré de la file")
        transition(s, item, State.READY)
        return {"id": item.id, "state": item.state}


def reject(item_id: int, reason: str | None = None, *, session: Callable = db_session) -> dict[str, Any]:
    with session() as s:
        item = _get(s, item_id)
        try:
            transition(s, item, State.REJECTED, detail={"reason": reason} if reason else None)
        except TransitionError as exc:
            raise ServiceError(str(exc)) from exc
        return {"id": item.id, "state": item.state}


def reprepare(item_id: int, *, session: Callable = db_session) -> dict[str, Any]:
    """Ask for a new preparation (e.g. after adding photos or notes). Review reasons are cleared."""
    with session() as s:
        item = _get(s, item_id)
        try:
            transition(s, item, State.GROUPED)
        except TransitionError as exc:
            raise ServiceError(str(exc)) from exc
        item.review_reasons = []
        return {"id": item.id, "state": item.state}


def send_to_review(item_id: int, reason: str, *, session: Callable = db_session) -> dict[str, Any]:
    with session() as s:
        item = _get(s, item_id)
        try:
            needs_review(s, item, [reason])
        except TransitionError as exc:
            raise ServiceError(str(exc)) from exc
        return {"id": item.id, "state": item.state}


MERGEABLE = (State.GROUPED.value, State.NEEDS_REVIEW.value, State.READY.value)


def merge_items(target_id: int, source_ids: list[int], *, first: bool = False,
                session: Callable = db_session) -> dict[str, Any]:
    """Put the photos of several items into one (e.g. worn shots with the flat shots of the same garment).

    The sources are rejected with a note pointing at the target (nothing is deleted, the history stays).
    ``first=True`` puts the sources' photos before the target's, so the main photo comes from a source.
    The target goes back to GROUPED: its description must be written again from all the photos.
    """
    ids = list(dict.fromkeys(source_ids))
    if not ids or target_id in ids:
        raise ServiceError("il faut au moins un article à fusionner, différent de la cible")
    with session() as s:
        target = _get(s, target_id)
        sources = [_get(s, i) for i in ids]
        for it in (target, *sources):
            if it.state not in MERGEABLE:
                raise ServiceError(f"fusion impossible : l'article {it.id} est {it.state}")
        mine = list(s.scalars(select(Photo).where(Photo.item_id == target.id).order_by(Photo.position)))
        moved = [p for src in sources for p in s.scalars(select(Photo).where(Photo.item_id == src.id).order_by(Photo.position))]
        ordered = [*moved, *mine] if first else [*mine, *moved]
        for pos, photo in enumerate(ordered):
            photo.item_id, photo.position = target.id, pos
        for src in sources:
            s.add(Event(item_id=src.id, kind="merge", detail={"into": target.id}))
            transition(s, src, State.REJECTED, detail={"reason": f"fusionné dans l'article {target.id}"})
        s.add(Event(item_id=target.id, kind="merge", detail={"from": ids, "photos": len(ordered)}))
        if target.state != State.GROUPED.value:
            transition(s, target, State.GROUPED)
        target.review_reasons = []
        return {"id": target.id, "photos": len(ordered), "merged": ids}


def rotate_photo(photo_id: str, degrees: int, cfg: Any, *, session: Callable = db_session) -> dict[str, Any]:
    """Set the rotation of a photo (clockwise degrees, absolute: 0, 90, 180 or 270) and rebuild its derived copies."""
    from pathlib import Path

    from .intake.derive import derive
    from .intake.manifest import inspect

    if degrees not in (0, 90, 180, 270):
        raise ServiceError("la rotation doit être 0, 90, 180 ou 270 degrés")
    with session() as s:
        photo = s.get(Photo, photo_id)
        if photo is None:
            raise ServiceError("photo introuvable")
        photo.rotation = degrees
        for f in (photo.upload_path, photo.llm_path):
            if f:
                Path(f).unlink(missing_ok=True)
        c = cfg.intake
        up, small = derive(inspect(Path(photo.original_path)), cfg.paths.derived, upload_max_px=c.upload_max_px,
                           llm_max_px=c.llm_max_px, llm_quality=c.llm_jpeg_quality, look=c.look, rotation=degrees, retouch=photo.retouch,
                           worn=photo.position == 0)
        photo.upload_path, photo.llm_path = str(up), str(small)
        return {"id": photo.id, "rotation": degrees}


def retouch_photo(photo_id: str, regions: list[dict[str, Any]], cfg: Any, *, session: Callable = db_session) -> dict[str, Any]:
    """Set the regions erased on a photo's derived copies (see intake/retouch.py) and rebuild them."""
    from pathlib import Path

    from .intake.derive import derive
    from .intake.manifest import inspect

    for r in regions:
        if len(r.get("polygon", [])) < 3 or len(r.get("skin", [])) != 2:
            raise ServiceError("une zone à effacer a besoin d'un polygone (3 points ou plus) et d'un point de peau")
    with session() as s:
        photo = s.get(Photo, photo_id)
        if photo is None:
            raise ServiceError("photo introuvable")
        photo.retouch = regions
        for f in (photo.upload_path, photo.llm_path):
            if f:
                Path(f).unlink(missing_ok=True)
        c = cfg.intake
        up, small = derive(inspect(Path(photo.original_path)), cfg.paths.derived, upload_max_px=c.upload_max_px,
                           llm_max_px=c.llm_max_px, llm_quality=c.llm_jpeg_quality, look=c.look,
                           rotation=photo.rotation, retouch=regions, worn=photo.position == 0)
        photo.upload_path, photo.llm_path = str(up), str(small)
        return {"id": photo.id, "regions": len(regions)}


def open_trace(*, session: Callable = db_session) -> int:
    with session() as s:
        return len(s.scalars(select(DecisionTrace.id).where(DecisionTrace.learned_at.is_(None))).all())
