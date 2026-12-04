"""Bulk mode: one LLM call per contact sheet, then a strict coverage check.

The answer must place every photo of the sheet exactly once (in an item or excluded with a
reason). Otherwise nothing from that sheet is trusted blindly: its items go to NEEDS_REVIEW and
the photos the model lost or used twice go into a separate "à trier" item.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..llm.client import LlmClient, Usage
from ..llm.prompts import GROUP_SYSTEM
from ..llm.schemas import GroupOutput


@dataclass
class Coverage:
    n: int
    missing: list[int] = field(default_factory=list)
    duplicated: list[int] = field(default_factory=list)
    out_of_range: list[int] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.missing or self.duplicated or self.out_of_range)

    def describe(self) -> str:
        parts = []
        if self.missing:
            parts.append(f"photos oubliées : {self.missing}")
        if self.duplicated:
            parts.append(f"photos placées deux fois : {self.duplicated}")
        if self.out_of_range:
            parts.append(f"numéros inexistants : {self.out_of_range}")
        return "; ".join(parts) or "couverture complète"


def check_coverage(n: int, out: GroupOutput) -> Coverage:
    seen: dict[int, int] = {}
    for num in [p for it in out.items for p in it.photos] + [e.photo for e in out.excluded]:
        seen[num] = seen.get(num, 0) + 1
    return Coverage(
        n=n,
        missing=[i for i in range(1, n + 1) if i not in seen],
        duplicated=sorted(i for i, c in seen.items() if c > 1 and 1 <= i <= n),
        out_of_range=sorted(i for i in seen if not 1 <= i <= n),
    )


@dataclass
class SheetPlan:
    """What to create from one sheet. Indexes are 0-based positions in the sheet."""

    groups: list[tuple[str, list[int]]]          # (name, photo indexes)
    excluded: list[tuple[int, str]]              # (photo index, reason)
    leftovers: list[int]                         # photos to put in an "à trier" item
    trusted: bool                                # False: every item from this sheet needs review
    reasons: list[str]                           # sheet-wide, shown on every item of the sheet
    doubtful: dict[int, str] = field(default_factory=dict)  # group position -> why only that item needs review


def plan_from_output(n: int, out: GroupOutput) -> SheetPlan:
    cov = check_coverage(n, out)
    bad = set(cov.duplicated) | set(cov.out_of_range)
    groups: list[tuple[str, list[int]]] = []
    position: dict[int, int] = {}  # 1-based index in the model's answer -> index in `groups`
    for k, it in enumerate(out.items, 1):
        idx = [p - 1 for p in it.photos if p not in bad and 1 <= p <= n]
        if idx:
            position[k] = len(groups)
            groups.append((it.name.strip(), list(dict.fromkeys(idx))))
    excluded = [(e.photo - 1, e.reason.strip()) for e in out.excluded if e.photo not in bad and 1 <= e.photo <= n]
    leftovers = sorted({p - 1 for p in cov.missing} | {p - 1 for p in cov.duplicated})
    reasons = [] if cov.ok else [f"Regroupement IA incomplet ({cov.describe()})."]
    doubtful: dict[int, str] = {}
    for a, b in out.unsure:
        for mine, other in ((a, b), (b, a)):
            if mine in position and other in position:
                doubtful[position[mine]] = f"L'IA hésite : cet article pourrait être le même que « {out.items[other - 1].name} »."
    return SheetPlan(groups, excluded, leftovers, trusted=cov.ok, reasons=reasons, doubtful=doubtful)


def fallback_plan(n: int, why: str) -> SheetPlan:
    """No usable LLM answer: everything goes to one item for manual sorting."""
    return SheetPlan([], [], list(range(n)), trusted=False, reasons=[f"Regroupement IA indisponible : {why}"])


def group_sheet(llm: LlmClient, sheet: Path, n: int) -> tuple[GroupOutput, Usage]:
    user = f"The contact sheet has {n} photos, numbered 1 to {n}. Group them. Answer in json."
    return llm.json_call("group", GROUP_SYSTEM, user, GroupOutput, images=[sheet], max_tokens=300 + 40 * n)
