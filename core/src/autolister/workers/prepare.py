"""prepare: GROUPED -> ENRICHING -> DESCRIBING -> READY | NEEDS_REVIEW.

Per item: Vinted's own proposals (no token), one describe call, a second Vinted call for the price
once brand and condition are known, then the review rules in :mod:`assemble`.
A run stops at once on a Vinted refusal, on a spent LLM budget, or after a few errors in a row.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select

from ..config import Settings
from ..db import session as db_session
from ..keywords import hints as keyword_hints
from ..llm.client import BudgetExceeded, LlmClient, LlmError
from ..llm.prompts import DESCRIBE_SYSTEM
from ..llm.schemas import DescribeOutput
from ..models import Item, Photo
from ..pipeline import State, needs_review, transition
from ..vinted.api import VintedApi, VintedBlocked, VintedError
from ..vinted.enrich import Cache, Enricher
from .assemble import assemble

log = logging.getLogger("prepare")

LlmFactory = Callable[..., LlmClient | None]  # (batch_id, item_id=) -> client


@dataclass
class PrepareResult:
    item_id: int
    label: str
    outcome: str                     # READY | NEEDS_REVIEW | deferred | error
    reasons: list[str] = field(default_factory=list)


def read_learnings(path: Path, limit: int) -> list[str]:
    """Bullet lines of learnings.md, at most ``limit`` (the file is rewritten by ``learn``)."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [ln[2:].strip() for ln in lines if ln.startswith("- ") and ln[2:].strip()][:limit]


def build_user_text(*, notes_text: str, label: str, candidates: list[dict[str, Any]], attributes: list[dict[str, Any]],
                    learnings: list[str], hints: list[str] | None = None) -> str:
    """Everything variable, after the fixed system prompt (so the prefix stays cacheable)."""
    parts = [f"Nom du dossier : {label}", "", "Notes du vendeur :", notes_text or "(aucune)", ""]
    parts.append("Catégories possibles (id: chemin) :")
    parts.extend(f"{c['id']}: {c['path']}" for c in candidates) if candidates else parts.append("(aucune)")
    asked = [a for a in attributes if a["required"] or a["code"] == "color"]
    if asked:
        parts += ["", "Attributs (code, titre, options id:libellé ; la couleur est facultative) :"]
        for a in asked:
            opts = " | ".join(f"{o['id']}:{o['title']}" for o in a["options"])
            parts.append(f"- {a['code']} « {a['title']} » : {opts}")
    if hints:
        parts += ["", "Mots qui parlent aux acheteurs dans cette catégorie (à n'utiliser que s'ils décrivent vraiment "
                      "l'article) : " + ", ".join(hints)]
    if learnings:
        parts += ["", "Corrections habituelles du vendeur :"] + [f"- {x}" for x in learnings]
    return "\n".join(parts)


class Prepare:
    def __init__(self, cfg: Settings, api: VintedApi, *, session: Callable = db_session,
                 llm_for: LlmFactory | None = None, cache: Cache | None = None) -> None:
        self.cfg, self.api, self.session = cfg, api, session
        self.llm_for = llm_for or (lambda _batch, **_kw: None)
        self.enricher = Enricher(api, cache or Cache(cfg.paths.data / "cache"))

    # -- run -----------------------------------------------------------------------------

    def run(self, limit: int) -> list[PrepareResult]:
        probe = self.llm_for(None)
        if probe is None:
            return [PrepareResult(0, "-", "deferred", ["aucun moteur LLM disponible"])]
        why = probe.blocked()
        if why:
            return [PrepareResult(0, "-", "deferred", [why])]
        results: list[PrepareResult] = []
        seen: set[int] = set()
        errors = 0
        while len(results) < limit:
            claimed = self._claim(seen)
            if claimed is None:
                break
            item_id, label = claimed
            seen.add(item_id)
            try:
                res = self._process(item_id, label)
            except (VintedBlocked, BudgetExceeded) as exc:
                self._rewind(item_id, str(exc))
                results.append(PrepareResult(item_id, label, "deferred", [str(exc)]))
                break
            except VintedError as exc:
                self._rewind(item_id, str(exc))
                errors += 1
                results.append(PrepareResult(item_id, label, "error", [str(exc)]))
                if errors >= self.cfg.prepare.max_consecutive_errors:
                    break
                continue
            except Exception as exc:
                log.exception("prepare failed", extra={"data": {"item": item_id}})
                self._fail(item_id, f"erreur interne : {type(exc).__name__}")
                results.append(PrepareResult(item_id, label, "error", [type(exc).__name__]))
                continue
            errors = 0
            results.append(res)
        return results

    def _claim(self, seen: set[int]) -> tuple[int, str] | None:
        with self.session() as s:
            q = select(Item).where(Item.state == State.GROUPED.value).order_by(Item.id).limit(1)
            if seen:
                q = q.where(Item.id.not_in(seen))
            item = s.scalars(q.with_for_update(skip_locked=True)).first()
            if item is None:
                return None
            transition(s, item, State.ENRICHING)
            return item.id, item.label or f"item {item.id}"

    def _rewind(self, item_id: int, why: str) -> None:
        with self.session() as s:
            item = s.get(Item, item_id)
            if item and item.state in (State.ENRICHING.value, State.DESCRIBING.value):
                transition(s, item, State.GROUPED, detail={"rewind": why[:200]})

    def _fail(self, item_id: int, why: str) -> None:
        with self.session() as s:
            item = s.get(Item, item_id)
            if item and item.state in (State.ENRICHING.value, State.DESCRIBING.value):
                transition(s, item, State.FAILED, reason=why)

    # -- one item ------------------------------------------------------------------------

    def _process(self, item_id: int, label: str) -> PrepareResult:
        with self.session() as s:
            item = s.get(Item, item_id)
            photos = list(s.scalars(select(Photo).where(Photo.item_id == item_id, Photo.excluded.is_(False))
                                    .order_by(Photo.position)))
            notes, enrichment, enriched_at = item.notes or {}, item.enrichment, item.enriched_at
        usable = [p for p in photos if p.upload_path and p.llm_path]
        if not usable:
            return self._to_review(item_id, label, ["aucune photo exploitable"])

        # 1. what Vinted proposes (reused while fresh and for the same main photo)
        fresh = (enrichment and enriched_at and enrichment.get("main_photo") == usable[0].id
                 and datetime.now(UTC) - enriched_at < timedelta(hours=self.cfg.prepare.enrichment_ttl_h))
        if not fresh:
            enrichment = {**self.enricher.candidates(Path(usable[0].upload_path)), "main_photo": usable[0].id}
        cands = enrichment["category_candidates"]
        top = cands[0]["id"] if cands else None
        per_cat = self.enricher.for_category(top) if top else {"attributes": [], "package_sizes": []}
        with self.session() as s:
            item = s.get(Item, item_id)
            item.enrichment, item.enriched_at = enrichment, datetime.now(UTC)
            transition(s, item, State.DESCRIBING)

        # 2. one describe call
        llm = self.llm_for(None, item_id=item_id)
        if llm is None:
            raise BudgetExceeded("aucun moteur LLM disponible")
        user_text = build_user_text(
            notes_text=_notes_for_llm(notes), label=label, candidates=cands, attributes=per_cat["attributes"],
            learnings=read_learnings(self.cfg.paths.learnings, self.cfg.prepare.learnings_max),
            hints=keyword_hints(top, self.cfg.prepare.keyword_hints_max, session=self.session))
        try:
            out, _usage = llm.json_call("describe", DESCRIBE_SYSTEM, user_text, DescribeOutput,
                                        images=[Path(p.llm_path) for p in usable[:3]], max_tokens=1500)
        except BudgetExceeded:
            raise
        except LlmError as exc:
            return self._to_review(item_id, label, [f"IA : {str(exc)[:160]}"], enrichment=enrichment)

        # 3. brand and price, now that brand and condition are known (no token)
        cat = out.category_id if out.category_id in [c["id"] for c in cands] else top
        brand = None
        name = notes.get("brand") or out.brand
        if name and cat:
            brand = self.api.find_brand(name, cat)
        cond = notes.get("condition_id") or out.condition_id
        price_rec = None
        if cat and not notes.get("price"):
            try:
                price_rec = self.enricher.price(enrichment, cat, brand["id"] if brand else None, cond)
            except VintedBlocked:
                raise
            except VintedError as exc:
                log.warning("price suggestion unavailable", extra={"data": {"item": item_id, "why": str(exc)}})
        enrichment = {**enrichment, "price": price_rec}

        res = assemble(out=out, notes=notes, enrichment=enrichment, attributes=per_cat["attributes"],
                       attributes_category=top, categories=self.enricher.categories(),
                       package_sizes=per_cat["package_sizes"] if cat == top else [], brand=brand,
                       price_rec=price_rec, prepare=self.cfg.prepare, pricing=self.cfg.pricing)
        with self.session() as s:
            item = s.get(Item, item_id)
            for k, v in res.fields.items():
                setattr(item, k, v)
            item.enrichment, item.llm_output = enrichment, out.model_dump(mode="json")
            item.review_reasons, item.questions = [], list(dict.fromkeys([*(notes.get("questions") or []), *res.questions]))
            blockers = res.reasons + item.questions
            if blockers:
                needs_review(s, item, res.reasons, res.questions)
            else:
                transition(s, item, State.READY)
        return PrepareResult(item_id, label, "NEEDS_REVIEW" if blockers else "READY", blockers)

    def _to_review(self, item_id: int, label: str, reasons: list[str], *,
                   enrichment: dict | None = None) -> PrepareResult:
        with self.session() as s:
            item = s.get(Item, item_id)
            if enrichment is not None:
                item.enrichment = enrichment
            needs_review(s, item, reasons)
        return PrepareResult(item_id, label, "NEEDS_REVIEW", reasons)


def _notes_for_llm(notes: dict[str, Any]) -> str:
    from ..intake.notes import Notes

    return Notes.model_validate({k: v for k, v in notes.items() if k in Notes.model_fields}).for_llm()
