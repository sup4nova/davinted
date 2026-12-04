"""One LLM call that must return JSON matching a pydantic schema, on a pluggable backend.

Backends:
- ``claude-cli``: Claude Code in print mode (``claude -p``) on the Claude subscription. No euro
  cost; each answer reports how much of the plan's 5-hour and 7-day windows is used, and calls
  stop above ``claude_cli.max_utilization`` so the plan is never drained.
- ``openai``: any OpenAI-compatible API (DeepSeek, Mistral, local...), costed in euros.

Guards run before every call: daily call cap, daily euro budget, usage-window threshold. Every
call, failed or not, produces a :class:`Usage` row. No automatic retry: the caller degrades.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

from pydantic import BaseModel, ValidationError

from ..config import LlmCfg, Secrets


class LlmError(RuntimeError):
    pass


class BudgetExceeded(LlmError):
    """No more LLM work today (or until a usage window resets). Callers defer, they do not degrade."""


class LlmOutputError(LlmError):
    """The model answered, but not with valid JSON for the schema."""


@dataclass
class Completion:
    text: str
    model: str
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    cost_eur: float = 0.0
    quota: dict[str, Any] | None = None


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
    quota: dict[str, Any] | None = None


@dataclass
class UsageToday:
    eur: float = 0.0
    calls: int = 0
    last_quota: dict[str, Any] | None = None  # most recent usage-window report
    extra: dict[str, Any] = field(default_factory=dict)


class Backend(Protocol):
    provider: str
    model: str

    def complete(self, function: str, system: str, user_text: str, images: Sequence[Path],
                 max_tokens: int) -> Completion: ...


# --- helpers ---------------------------------------------------------------------------------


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


def _b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode()


def quota_block(quota: dict[str, Any] | None, max_utilization: float, now: float) -> str | None:
    """A readable reason to stop, when a usage window is above the threshold and not yet reset."""
    if not quota:
        return None
    for name, w in (quota.get("windows") or {}).items():
        util, reset = w.get("utilization"), w.get("resets_at")
        if util is None or not reset or reset <= now:
            continue
        if util >= max_utilization or w.get("status") == "rejected":
            when = time.strftime("%d/%m %H:%M", time.localtime(reset))
            return f"forfait Claude : fenêtre {name} à {util:.0%} (seuil {max_utilization:.0%}), reprise le {when}"
    return None


# --- backends --------------------------------------------------------------------------------


class OpenAiBackend:
    def __init__(self, secrets: Secrets, cfg: LlmCfg, api: Any = None) -> None:
        if api is None:
            if not secrets.llm_api_key:
                raise LlmError("LLM_API_KEY is not set")
            from openai import OpenAI

            api = OpenAI(api_key=secrets.llm_api_key, base_url=secrets.llm_base_url, timeout=cfg.timeout_s,
                         max_retries=0)
        self.cfg = cfg
        self.api = api
        self.model = secrets.llm_model
        self.provider = urlparse(secrets.llm_base_url).hostname or "unknown"

    def complete(self, function: str, system: str, user_text: str, images: Sequence[Path],
                 max_tokens: int) -> Completion:
        content: list[dict[str, Any]] = [
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{_b64(p)}"}} for p in images]
        content.append({"type": "text", "text": user_text})
        resp = self.api.chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": content}],
            response_format={"type": "json_object"}, max_tokens=max_tokens, temperature=0.2,
        )
        c = Completion(text=(resp.choices[0].message.content or "") if resp.choices else "", model=self.model)
        u = getattr(resp, "usage", None)
        if u is not None:
            c.input_tokens = int(getattr(u, "prompt_tokens", 0) or 0)
            c.output_tokens = int(getattr(u, "completion_tokens", 0) or 0)
            details = getattr(u, "prompt_tokens_details", None)
            cached = getattr(details, "cached_tokens", None) if details else None
            if cached is None:  # DeepSeek reports its prefix cache hits separately
                cached = getattr(u, "prompt_cache_hit_tokens", 0)
            c.cached_tokens = int(cached or 0)
        c.cost_eur = cost_eur(self.cfg, c.input_tokens, c.cached_tokens, c.output_tokens)
        return c


Runner = Callable[[list[str], bytes, Path, float], tuple[int, bytes, bytes]]


def _run(cmd: list[str], stdin: bytes, cwd: Path, timeout: float) -> tuple[int, bytes, bytes]:
    p = subprocess.run(cmd, input=stdin, cwd=cwd, capture_output=True, timeout=timeout, env=os.environ.copy(), check=False)
    return p.returncode, p.stdout, p.stderr


class ClaudeCliBackend:
    """``claude -p`` with no tools, no MCP, no settings, no saved session, and our fixed system prompt.

    Images go inline in a stream-json user message, so the model never reads files.
    """

    provider = "claude-code"

    def __init__(self, cfg: LlmCfg, sandbox: Path, runner: Runner = _run) -> None:
        self.cfg = cfg
        self.cli = cfg.claude_cli
        self.model = self.cli.model
        self.sandbox = sandbox  # empty working directory: no project CLAUDE.md, nothing to read
        self.runner = runner

    def command(self, function: str, system: str) -> list[str]:
        return [self.cli.path, "-p", "--input-format", "stream-json", "--output-format", "stream-json",
                "--verbose", "--model", self.cli.model_for(function), "--tools", "", "--strict-mcp-config",
                "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
                "--system-prompt", system]

    @staticmethod
    def message(user_text: str, images: Sequence[Path]) -> bytes:
        content: list[dict[str, Any]] = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _b64(p)}}
            for p in images]
        content.append({"type": "text", "text": user_text})
        return (json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n").encode()

    def complete(self, function: str, system: str, user_text: str, images: Sequence[Path],
                 max_tokens: int) -> Completion:
        self.sandbox.mkdir(parents=True, exist_ok=True)
        try:
            code, out, err = self.runner(self.command(function, system), self.message(user_text, images),
                                         self.sandbox, self.cfg.timeout_s)
        except FileNotFoundError as exc:
            raise LlmError(f"claude introuvable ({self.cli.path}) : installez Claude Code ou réglez llm.claude_cli.path") from exc
        except subprocess.TimeoutExpired as exc:
            raise LlmError(f"claude -p n'a pas répondu en {self.cfg.timeout_s} s") from exc
        result: dict[str, Any] | None = None
        quota: dict[str, Any] | None = None
        for line in out.decode("utf-8", "replace").splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("type") == "rate_limit_event":
                quota = self.quota(ev.get("rate_limit_info") or {})
            elif ev.get("type") == "result":
                result = ev
        if result is None:
            tail = err.decode("utf-8", "replace").strip()[-300:]
            if "login" in tail.lower() or "auth" in tail.lower():
                raise LlmError("Claude Code n'est pas connecté : lancez `claude setup-token` et mettez le jeton "
                               "dans CLAUDE_CODE_OAUTH_TOKEN")
            raise LlmError(f"claude -p a échoué (code {code}) : {tail}")
        u = result.get("usage") or {}
        models = list((result.get("modelUsage") or {}).keys())
        c = Completion(
            text=str(result.get("result") or ""),
            model=models[0] if models else self.cli.model_for(function),
            input_tokens=int(u.get("input_tokens", 0)) + int(u.get("cache_creation_input_tokens", 0))
            + int(u.get("cache_read_input_tokens", 0)),
            cached_tokens=int(u.get("cache_read_input_tokens", 0)),
            output_tokens=int(u.get("output_tokens", 0)),
            cost_eur=0.0,  # paid by the subscription
            quota={**(quota or {}), "api_equivalent_usd": result.get("total_cost_usd")},
        )
        if result.get("is_error"):
            text = c.text[:200]
            blocked = quota_block(quota, 1.0, time.time()) or ("limit" in text.lower() and "usage" in text.lower())
            if blocked:
                raise BudgetExceeded(f"forfait Claude épuisé : {text}")
            raise LlmError(f"claude -p : {text or result.get('subtype')}")
        return c

    @staticmethod
    def quota(info: dict[str, Any]) -> dict[str, Any]:
        windows = {
            name: {"utilization": w.get("utilization"), "resets_at": w.get("resetsAt"), "status": w.get("status")}
            for name, w in (info.get("unifiedWindows") or {}).items()
        }
        return {"status": info.get("status"), "windows": windows}


# --- the client ------------------------------------------------------------------------------


class LlmClient:
    def __init__(self, cfg: LlmCfg, backend: Backend, *, usage_today: Callable[[], UsageToday],
                 record: Callable[[Usage], None]) -> None:
        self.cfg = cfg
        self.backend = backend
        self.usage_today = usage_today
        self.record = record

    @property
    def model(self) -> str:
        return self.backend.model

    def blocked(self) -> str | None:
        """Why no call can be made right now, or None."""
        today = self.usage_today()
        if self.cfg.daily_max_calls and today.calls >= self.cfg.daily_max_calls:
            return f"plafond de {self.cfg.daily_max_calls} appels LLM atteint aujourd'hui"
        if self.cfg.backend == "openai" and today.eur >= self.cfg.daily_budget_eur:
            return f"budget LLM du jour atteint ({today.eur:.3f} € sur {self.cfg.daily_budget_eur:.2f} €)"
        if self.cfg.backend == "claude-cli":
            return quota_block(today.last_quota, self.cfg.claude_cli.max_utilization, time.time())
        return None

    def json_call[M: BaseModel](self, function: str, system: str, user_text: str, schema: type[M], *,
                                images: Sequence[Path] = (), max_tokens: int = 1200) -> tuple[M, Usage]:
        """System prompt first and fixed (prefix cache), variable content last."""
        why = self.blocked()
        if why:
            raise BudgetExceeded(why)
        usage = Usage(function=function, provider=self.backend.provider, model=self.backend.model)
        try:
            c = self.backend.complete(function, system, user_text, images, max_tokens)
        except LlmError as exc:
            usage.error = str(exc)[:300]
            self.record(usage)
            raise
        except Exception as exc:  # provider/network errors all become LlmError
            usage.error = f"{type(exc).__name__}: {exc}"[:300]
            self.record(usage)
            raise LlmError(usage.error) from exc
        usage.model, usage.quota = c.model, c.quota
        usage.input_tokens, usage.cached_tokens, usage.output_tokens = c.input_tokens, c.cached_tokens, c.output_tokens
        usage.cost_eur = c.cost_eur
        try:
            out = parse_output(c.text, schema)
        except LlmOutputError as exc:
            usage.error = str(exc)[:300]
            self.record(usage)
            raise
        usage.ok = True
        self.record(usage)
        return out, usage


def make_backend(cfg: LlmCfg, secrets: Secrets, data_dir: Path) -> Backend:
    if cfg.backend == "claude-cli":
        return ClaudeCliBackend(cfg, data_dir / "llm-sandbox")
    return OpenAiBackend(secrets, cfg)
