"""One OpenAI-compatible chat call that must return JSON matching a pydantic schema.

Every call, failed or not, produces a :class:`Usage` (tokens and euros) for ``llm_usage``.
Calls are refused once today's spend reached the daily budget. No automatic retry: a bad
answer is reported and the caller degrades (usually to NEEDS_REVIEW).
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlparse

from pydantic import BaseModel, ValidationError

from ..config import LlmCfg, Secrets

T = TypeVar("T", bound=BaseModel)


class LlmError(RuntimeError):
    pass


class BudgetExceeded(LlmError):
    pass


class LlmOutputError(LlmError):
    """The model answered, but not with valid JSON for the schema."""


@dataclass
class Usage:
    function: str
    provider: str
    model: str
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    cost_eur: float = 0.0
    ok: bool = False
    error: str | None = None


def cost_eur(cfg: LlmCfg, input_tokens: int, cached_tokens: int, output_tokens: int) -> float:
    p = cfg.price_eur_per_mtok
    fresh = max(0, input_tokens - cached_tokens)
    return (fresh * p.input + cached_tokens * p.cached_input + output_tokens * p.output) / 1_000_000


def first_json_object(text: str) -> dict[str, Any]:
    """The first complete {...} in ``text`` (models sometimes add fences or prose)."""
    dec = json.JSONDecoder()
    i = text.find("{")
    while i != -1:
        try:
            obj, _ = dec.raw_decode(text, i)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
        i = text.find("{", i + 1)
    raise LlmOutputError("no JSON object in the answer")


def parse_output[M: BaseModel](text: str, schema: type[M]) -> M:
    try:
        return schema.model_validate(first_json_object(text))
    except ValidationError as exc:
        raise LlmOutputError(f"answer does not match {schema.__name__}: {exc.error_count()} error(s)") from exc


def image_part(path: Path) -> dict[str, Any]:
    b64 = base64.b64encode(path.read_bytes()).decode()
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}


class LlmClient:
    def __init__(self, secrets: Secrets, cfg: LlmCfg, *, spent_today: Callable[[], float],
                 record: Callable[[Usage], None], transport: Any = None) -> None:
        if not secrets.llm_api_key and transport is None:
            raise LlmError("LLM_API_KEY is not set")
        self.cfg = cfg
        self.model = secrets.llm_model
        self.provider = urlparse(secrets.llm_base_url).hostname or "unknown"
        self.spent_today = spent_today
        self.record = record
        if transport is None:
            from openai import OpenAI

            transport = OpenAI(api_key=secrets.llm_api_key, base_url=secrets.llm_base_url, timeout=cfg.timeout_s,
                               max_retries=0)
        self._api = transport

    def json_call(self, function: str, system: str, user_text: str, schema: type[T], *,
                  images: Sequence[Path] = (), max_tokens: int = 1200) -> tuple[T, Usage]:
        """System prompt first and fixed (prefix cache), variable content last."""
        spent = self.spent_today()
        if spent >= self.cfg.daily_budget_eur:
            raise BudgetExceeded(f"daily LLM budget reached ({spent:.3f} € of {self.cfg.daily_budget_eur:.2f} €)")
        content: list[dict[str, Any]] = [image_part(p) for p in images]
        content.append({"type": "text", "text": user_text})
        usage = Usage(function=function, provider=self.provider, model=self.model)
        try:
            resp = self._api.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": content}],
                response_format={"type": "json_object"},
                max_tokens=max_tokens,
                temperature=0.2,
            )
        except Exception as exc:  # provider/network errors all become LlmError
            usage.error = f"{type(exc).__name__}: {exc}"[:300]
            self.record(usage)
            raise LlmError(usage.error) from exc
        u = getattr(resp, "usage", None)
        if u is not None:
            usage.input_tokens = int(getattr(u, "prompt_tokens", 0) or 0)
            usage.output_tokens = int(getattr(u, "completion_tokens", 0) or 0)
            details = getattr(u, "prompt_tokens_details", None)
            cached = getattr(details, "cached_tokens", None) if details else None
            if cached is None:  # DeepSeek reports its prefix cache hits separately
                cached = getattr(u, "prompt_cache_hit_tokens", 0)
            usage.cached_tokens = int(cached or 0)
        usage.cost_eur = cost_eur(self.cfg, usage.input_tokens, usage.cached_tokens, usage.output_tokens)
        text = (resp.choices[0].message.content or "") if resp.choices else ""
        try:
            out = parse_output(text, schema)
        except LlmOutputError as exc:
            usage.error = str(exc)[:300]
            self.record(usage)
            raise
        usage.ok = True
        self.record(usage)
        return out, usage
