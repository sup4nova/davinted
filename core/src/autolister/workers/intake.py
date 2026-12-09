"""intake: inbox folders -> photos and items.

- ``inbox/<name>/``: one item, zero LLM call (default).
- ``inbox/<bulk_prefix>*/``: a pile of photos for several items, grouped by one LLM call per
  contact sheet.

The inbox is never modified (it may be a Syncthing/Samba share). A folder is taken once its
files stopped changing for ``stable_seconds``; a later change is taken again and only new
photos are added. Every photo ends up visible: in an item, excluded with a reason, or listed
as a duplicate in the batch report.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..db import session as db_session
from ..intake.contact_sheet import plan_sheets, render_sheet
from ..intake.derive import derive
from ..intake.grouping import SheetPlan, fallback_plan, group_sheet, plan_from_output
from ..intake.manifest import FolderScan, PhotoRecord, capture_order, folder_signature, scan_folder
from ..intake.notes import parse_notes
from ..llm.client import BudgetExceeded, LlmClient, LlmError
from ..models import Event, IntakeBatch, Item, Photo
from ..pipeline import State, needs_review, transition

log = logging.getLogger("intake")

#: Items that can still receive photos dropped later in their folder.
OPEN_STATES = frozenset({"DETECTED", "GROUPED", "NEEDS_REVIEW", "READY", "FAILED"})
#: Items that still own their folder (a new item is not created next to them).
LIVE_STATES = OPEN_STATES | {"ENRICHING", "DESCRIBING", "APPROVED", "PUBLISHING", "PAUSED"}

LlmFactory = Callable[[int | None], LlmClient | None]  # batch id -> client (None: no LLM configured)


@dataclass
class FolderResult:
    folder: str
    mode: str
    outcome: str
    items: list[int] = field(default_factory=list)
    detail: dict[str, Any] = field(default_factory=dict)


class Intake:
    def __init__(self, cfg: Settings, *, session: Callable = db_session, llm_for: LlmFactory | None = None) -> None:
        self.cfg = cfg
        self.session = session
        self.llm_for = llm_for or (lambda _batch_id: None)

    # -- scanning ------------------------------------------------------------------------

    def scan_once(self, now: float | None = None) -> list[FolderResult]:
        now = time.time() if now is None else now
        inbox = self.cfg.paths.inbox
        inbox.mkdir(parents=True, exist_ok=True)
        results: list[FolderResult] = []
        loose = [p.name for p in inbox.iterdir() if p.is_file() and not p.name.startswith(".")]
        if loose:
            results.append(FolderResult(str(inbox), "-", "loose files ignored: put them in a sub-folder",
                                        detail={"files": loose[:50]}))
        for folder in sorted(p for p in inbox.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))):
            try:
                r = self._maybe_take(folder, now)
            except Exception as exc:  # one bad folder must not stop the others
                log.exception("intake failed for %s", folder)
                r = FolderResult(str(folder), "?", f"error: {type(exc).__name__}: {exc}")
            if r:
                results.append(r)
        return results

    def _maybe_take(self, folder: Path, now: float) -> FolderResult | None:
        sig, newest = folder_signature(folder)
        if newest == 0:
            return None  # empty
        if now - newest < self.cfg.intake.stable_seconds:
            return FolderResult(str(folder), "-", "waiting: files still changing")
        with self.session() as s:
            done = s.scalar(select(IntakeBatch.id).where(
                IntakeBatch.source_path == str(folder.resolve()), IntakeBatch.signature == sig,
                IntakeBatch.report["status"].astext == "done"))
        if done:
            return None
        bulk = folder.name.lower().startswith(self.cfg.intake.bulk_prefix.lower())
        scan = scan_folder(folder)
        return self._take_bulk(scan, sig) if bulk else self._take_folder(scan, sig)

    # -- shared steps --------------------------------------------------------------------

    def _split_known(self, s: Session, scan: FolderScan) -> tuple[list[PhotoRecord], list[dict[str, Any]]]:
        """New photos, and duplicates (already ingested, or twice in this folder)."""
        hashes = [r.sha256 for r in scan.photos]
        known = {p.sha256: p for p in s.scalars(select(Photo).where(Photo.sha256.in_(hashes)))} if hashes else {}
        fresh: list[PhotoRecord] = []
        dups: list[dict[str, Any]] = []
        seen: dict[str, PhotoRecord] = {}
        for r in scan.photos:
            if r.sha256 in known:
                p = known[r.sha256]
                dups.append({"file": r.path.name, "duplicate_of": p.id, "item_id": p.item_id})
            elif r.sha256 in seen:
                dups.append({"file": r.path.name, "duplicate_of": seen[r.sha256].path.name, "item_id": None})
            else:
                seen[r.sha256] = r
                fresh.append(r)
        return fresh, dups

    def _derive(self, recs: list[PhotoRecord]) -> dict[str, tuple[Path, Path]]:
        c = self.cfg.intake
        out = {}
        for r in recs:
            if not r.readable:
                continue
            try:
                out[r.id] = derive(r, self.cfg.paths.derived, upload_max_px=c.upload_max_px,
                                   llm_max_px=c.llm_max_px, llm_quality=c.llm_jpeg_quality, look=c.look)
            except (OSError, ValueError) as exc:
                r.error = f"derive failed: {type(exc).__name__}: {exc}"[:300]
        return out

    @staticmethod
    def _photo_row(r: PhotoRecord, batch_id: int, derived: dict[str, tuple[Path, Path]], *,
                   item_id: int | None, position: int | None, exclude: str | None = None) -> Photo:
        up, small = derived.get(r.id, (None, None))
        reason = f"illisible : {r.error}" if r.error else exclude
        return Photo(id=r.id, sha256=r.sha256, batch_id=batch_id, item_id=item_id,
                     position=None if reason else position, original_path=str(r.path),
                     upload_path=str(up) if up else None, llm_path=str(small) if small else None,
                     width=r.width, height=r.height, format=r.format, taken_at=r.taken_at, error=r.error,
                     excluded=reason is not None, exclude_reason=reason)

    @staticmethod
    def _report(scan: FolderScan, dups: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
        return {"status": "done", "photos": len(scan.photos), "duplicates": dups,
                "unreadable": [r.path.name for r in scan.photos if r.error], "other_files": scan.other_files, **extra}

    # -- folder mode ---------------------------------------------------------------------

    def _take_folder(self, scan: FolderScan, sig: str) -> FolderResult:
        folder = str(scan.folder)
        res = FolderResult(folder, "folder", "")
        with self.session() as s:
            fresh, dups = self._split_known(s, scan)
            derived = self._derive(fresh)
            notes = parse_notes(scan.notes_text)
            batch = IntakeBatch(source_path=folder, mode="folder", signature=sig, report={"status": "pending"})
            s.add(batch)
            s.flush()
            item = s.scalars(select(Item).where(Item.folder == folder, Item.state.in_(LIVE_STATES))
                             .order_by(Item.id.desc()).limit(1)).first()
            if item is None:
                if not fresh:
                    res.outcome = "nothing new (all photos already known)"
                else:
                    item = self._new_folder_item(s, batch, scan, fresh, derived, notes)
                    res.outcome, res.items = "item created", [item.id]
            else:
                res.outcome, res.items = self._update_folder_item(s, item, batch, scan, fresh, derived, notes), [item.id]
            batch.report = self._report(scan, dups, outcome=res.outcome, items=res.items)
            res.detail = batch.report
        return res

    def _new_folder_item(self, s: Session, batch: IntakeBatch, scan: FolderScan, fresh: list[PhotoRecord],
                         derived: dict[str, tuple[Path, Path]], notes: Any) -> Item:
        item = Item(batch_id=batch.id, folder=str(scan.folder), label=scan.folder.name, notes_raw=scan.notes_text,
                    notes=notes.model_dump(mode="json"), questions=list(notes.questions), state=State.DETECTED.value)
        s.add(item)
        s.flush()
        pos = 0
        for r in fresh:
            s.add(self._photo_row(r, batch.id, derived, item_id=item.id, position=pos))
            pos += r.readable
        s.add(Event(item_id=item.id, kind="intake", detail={"batch": batch.id, "photos": len(fresh)}))
        if not any(r.readable for r in fresh):
            needs_review(s, item, ["Aucune photo lisible dans le dossier."])
        else:
            transition(s, item, State.GROUPED, detail={"mode": "folder"})
        return item

    def _update_folder_item(self, s: Session, item: Item, batch: IntakeBatch, scan: FolderScan,
                            fresh: list[PhotoRecord], derived: dict[str, tuple[Path, Path]], notes: Any) -> str:
        changes = []
        is_open = item.state in OPEN_STATES
        if fresh:
            last = max((p.position for p in item.photos if p.position is not None), default=-1)
            for i, r in enumerate(fresh):
                s.add(self._photo_row(r, batch.id, derived, item_id=item.id, position=last + 1 + i,
                                      exclude=None if is_open else f"ajoutée après passage en {item.state} : à traiter à la main"))
            changes.append(f"{len(fresh)} photo(s) ajoutée(s)")
            if item.state == State.DETECTED.value:  # an item waiting for its photos (bought, not yet shot)
                transition(s, item, State.GROUPED)
        if scan.notes_text != item.notes_raw:
            if is_open:
                item.notes_raw, item.notes = scan.notes_text, notes.model_dump(mode="json")
                item.questions = list(dict.fromkeys([*item.questions, *notes.questions]))
                changes.append("notes.txt mis à jour")
            else:
                changes.append(f"notes.txt modifié après passage en {item.state} : ignoré")
        if not changes:
            return "nothing new"
        s.add(Event(item_id=item.id, kind="intake", detail={"batch": batch.id, "changes": changes}))
        if is_open and item.state == State.READY.value:
            needs_review(s, item, [f"Dossier modifié après la préparation ({', '.join(changes)})."])
        return "; ".join(changes)

    # -- bulk mode -----------------------------------------------------------------------

    def _take_bulk(self, scan: FolderScan, sig: str) -> FolderResult:
        folder = str(scan.folder)
        res = FolderResult(folder, "bulk", "")
        with self.session() as s:
            fresh, dups = self._split_known(s, scan)
        if not fresh:
            return FolderResult(folder, "bulk", "nothing new (all photos already known)", detail={"duplicates": dups})
        derived = self._derive(fresh)
        readable = capture_order([r for r in fresh if r.readable])

        probe = self.llm_for(None)
        why = probe.blocked() if probe is not None else None
        if why:
            return FolderResult(folder, "bulk", f"deferred: {why}")  # retried next scan
        with self.session() as s:  # committed now: LLM usage rows point to this batch
            batch = IntakeBatch(source_path=folder, mode="bulk", signature=sig, report={"status": "pending"})
            s.add(batch)
        llm = self.llm_for(batch.id)

        sheets_dir = self.cfg.paths.data / "sheets"
        sheets_dir.mkdir(parents=True, exist_ok=True)
        plans: list[tuple[list[PhotoRecord], SheetPlan, str]] = []
        for k, rng in enumerate(plan_sheets([r.taken_at for r in readable], self.cfg.intake.contact_sheet_size), 1):
            recs = [readable[i] for i in rng]
            sheet_path = sheets_dir / f"batch-{batch.id}-{k}.jpg"
            render_sheet([derived[r.id][1] for r in recs]).save(sheet_path, quality=85)
            if llm is None:
                plan = fallback_plan(len(recs), "aucun moteur LLM disponible")
            else:
                try:
                    out, _ = group_sheet(llm, sheet_path, len(recs))
                    plan = plan_from_output(len(recs), out)
                except BudgetExceeded as exc:  # wait for the quota instead of dumping photos into "à trier"
                    with self.session() as s:
                        s.get(IntakeBatch, batch.id).report = {"status": "deferred", "why": str(exc)}
                    return FolderResult(folder, "bulk", f"deferred: {exc}")
                except LlmError as exc:
                    plan = fallback_plan(len(recs), str(exc)[:160])
            plans.append((recs, plan, str(sheet_path)))

        with self.session() as s:
            b = s.get(IntakeBatch, batch.id)
            for r in fresh:
                if not r.readable:
                    s.add(self._photo_row(r, batch.id, derived, item_id=None, position=None))
            for k, (recs, plan, sheet_path) in enumerate(plans, 1):
                for g, (name, idx) in enumerate(plan.groups):
                    res.items.append(self._bulk_item(s, b, name, [recs[i] for i in idx], derived, plan, sheet_path,
                                                     doubt=plan.doubtful.get(g)))
                for i, why in plan.excluded:
                    s.add(self._photo_row(recs[i], batch.id, derived, item_id=None, position=None,
                                          exclude=f"IA : {why}"))
                if plan.leftovers:
                    left = SheetPlan([], [], [], trusted=False, reasons=[*plan.reasons, "Photos à répartir à la main."])
                    res.items.append(self._bulk_item(s, b, f"à trier (planche {k})",
                                                     [recs[i] for i in plan.leftovers], derived, left, sheet_path))
            notes_warning = ["notes.txt ignoré en mode vrac : mettez-le dans un dossier d'article."] if scan.notes_text else []
            res.outcome = f"{len(res.items)} item(s) from {len(plans)} sheet(s)"
            b.report = self._report(scan, dups, outcome=res.outcome, items=res.items, sheets=[p[2] for p in plans],
                                    warnings=notes_warning, untrusted_sheets=[k for k, p in enumerate(plans, 1)
                                                                             if not p[1].trusted])
            res.detail = b.report
        return res

    def _bulk_item(self, s: Session, batch: IntakeBatch, name: str, recs: list[PhotoRecord],
                   derived: dict[str, tuple[Path, Path]], plan: SheetPlan, sheet: str, doubt: str | None = None) -> int:
        item = Item(batch_id=batch.id, folder=batch.source_path, label=name, state=State.DETECTED.value)
        s.add(item)
        s.flush()
        for pos, r in enumerate(recs):
            s.add(self._photo_row(r, batch.id, derived, item_id=item.id, position=pos))
        s.add(Event(item_id=item.id, kind="intake", detail={"batch": batch.id, "photos": len(recs), "sheet": sheet}))
        reasons = [*plan.reasons, *([doubt] if doubt else [])]
        if plan.trusted and not reasons:
            transition(s, item, State.GROUPED, detail={"mode": "bulk"})
        else:
            needs_review(s, item, reasons or ["Regroupement à vérifier."])
        return item.id
