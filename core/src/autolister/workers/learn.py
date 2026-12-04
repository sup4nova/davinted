"""learn: condense the gaps between the AI's proposals and the human's choices into learnings.md.

One LLM call for the whole backlog. The file is what ``prepare`` reads (at most ``learnings_max``
lines) so the same correction is not needed twice.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from ..config import Settings
from ..db import session as db_session
from ..llm.client import LlmClient
from ..llm.prompts import LEARN_SYSTEM
from ..llm.schemas import LearnOutput
from ..models import DecisionTrace
from .prepare import read_learnings

BATCH = 200


def write_atomic(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text("# Learnings (rewritten by `autolister learn`)\n\n" + "\n".join(f"- {x}" for x in lines) + "\n",
                   encoding="utf-8")
    tmp.replace(path)


def run_learn(cfg: Settings, llm: LlmClient, *, session: Callable = db_session) -> str:
    with session() as s:
        rows = list(s.scalars(select(DecisionTrace).where(DecisionTrace.learned_at.is_(None))
                              .order_by(DecisionTrace.id).limit(BATCH)))
        if not rows:
            return "rien à apprendre"
        gaps = [{"field": r.field, "ai": r.ai_value, "human": r.human_value} for r in rows]
        ids = [r.id for r in rows]
    current = read_learnings(cfg.paths.learnings, 1000)
    text = ("Règles actuelles :\n" + ("\n".join(f"- {x}" for x in current) or "(aucune)")
            + "\n\nÉcarts à intégrer :\n" + json.dumps(gaps, ensure_ascii=False))
    out, _ = llm.json_call("learn", LEARN_SYSTEM, text, LearnOutput, max_tokens=1500)
    lines = [x.strip() for x in out.learnings if x.strip()][: max(cfg.prepare.learnings_max, 1)]
    write_atomic(cfg.paths.learnings, lines)
    with session() as s:
        for r in s.scalars(select(DecisionTrace).where(DecisionTrace.id.in_(ids))):
            r.learned_at = datetime.now(UTC)
    return f"{len(lines)} règle(s) pour {len(ids)} écart(s)"
