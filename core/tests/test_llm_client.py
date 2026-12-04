import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from autolister.config import LlmCfg, Secrets
from autolister.llm.client import (
    BudgetExceeded,
    ClaudeCliBackend,
    LlmClient,
    LlmError,
    LlmOutputError,
    OpenAiBackend,
    UsageToday,
    cost_eur,
    first_json_object,
    quota_block,
)
from autolister.llm.schemas import GroupOutput

GOOD = '```json\n{"items": [{"photos": [1, 2], "name": "jean"}], "excluded": []}\n``` voilà'


class FakeApi:
    def __init__(self, content="", usage=None, exc=None):
        self.calls, self.content, self.usage, self.exc = [], content, usage, exc
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls.append(kw)
        if self.exc:
            raise self.exc
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.content))], usage=self.usage)


def openai_client(api, today=None, **cfg):
    records = []
    c = LlmCfg(backend="openai", **cfg)
    backend = OpenAiBackend(Secrets(llm_base_url="https://api.deepseek.com", llm_model="deepseek-flash"), c, api)
    return LlmClient(c, backend, usage_today=lambda: today or UsageToday(), record=records.append), records


def test_openai_valid_answer_is_parsed_and_costed(tmp_path):
    usage = SimpleNamespace(prompt_tokens=1000, completion_tokens=100, prompt_tokens_details=None, prompt_cache_hit_tokens=600)
    api = FakeApi(GOOD, usage)
    c, rec = openai_client(api)
    img = tmp_path / "s.jpg"
    img.write_bytes(b"\xff\xd8fake")
    out, u = c.json_call("group", "SYSTEM", "user json", GroupOutput, images=[img])
    assert out.items[0].photos == [1, 2]
    assert (u.input_tokens, u.cached_tokens, u.output_tokens, u.ok) == (1000, 600, 100, True)
    assert u.cost_eur == pytest.approx(cost_eur(LlmCfg(), 1000, 600, 100)) and rec == [u]
    msgs = api.calls[0]["messages"]
    assert msgs[0] == {"role": "system", "content": "SYSTEM"} and msgs[1]["content"][-1]["text"] == "user json"


def test_invalid_answer_and_extra_fields_are_failures():
    for bad in ('{"items": [{"photos": [], "name": "x"}]}', '{"items": [], "comment": "hi"}'):
        c, rec = openai_client(FakeApi(bad))
        with pytest.raises(LlmOutputError):
            c.json_call("group", "S", "u", GroupOutput)
        assert rec[0].ok is False and rec[0].error


def test_openai_budget_and_call_cap_block_before_calling():
    api = FakeApi(GOOD)
    c, rec = openai_client(api, UsageToday(eur=1.0, calls=3), daily_budget_eur=1.0)
    with pytest.raises(BudgetExceeded):
        c.json_call("group", "S", "u", GroupOutput)
    c, _ = openai_client(api, UsageToday(calls=5), daily_max_calls=5)
    with pytest.raises(BudgetExceeded):
        c.json_call("group", "S", "u", GroupOutput)
    assert api.calls == [] and rec == []


def test_provider_error_is_recorded():
    c, rec = openai_client(FakeApi(exc=TimeoutError("slow")))
    with pytest.raises(LlmError):
        c.json_call("group", "S", "u", GroupOutput)
    assert rec[0].ok is False and "TimeoutError" in rec[0].error


def test_first_json_object_skips_noise():
    assert first_json_object('x {bad} {"a": {"b": 1}} {"c": 2}') == {"a": {"b": 1}}
    with pytest.raises(LlmOutputError):
        first_json_object("no json")


def test_secrets_never_print():
    assert "k" not in repr(Secrets(llm_api_key="k"))


# --- claude-cli ---------------------------------------------------------------------------------

RESET = int(time.time()) + 3600


def cli_output(result="", *, five=0.27, week=0.17, is_error=False):
    lines = [
        {"type": "system", "subtype": "init"},
        {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "unifiedWindows": {
            "five_hour": {"utilization": five, "resetsAt": RESET, "status": "allowed"},
            "seven_day": {"utilization": week, "resetsAt": RESET + 99999, "status": "allowed"}}}},
        {"type": "result", "subtype": "success", "is_error": is_error, "result": result, "total_cost_usd": 0.001,
         "usage": {"input_tokens": 2, "cache_creation_input_tokens": 3000, "cache_read_input_tokens": 400,
                   "output_tokens": 500}, "modelUsage": {"claude-haiku-5-5": {}}},
    ]
    return "\n".join(json.dumps(x) for x in lines).encode()


def cli_client(tmp_path, out, today=None, code=0, err=b"", **cfg):
    seen = {}

    def runner(cmd, stdin, cwd, timeout):
        seen.update(cmd=cmd, stdin=stdin, cwd=cwd)
        return code, out, err

    c = LlmCfg(**cfg)
    records = []
    client = LlmClient(c, ClaudeCliBackend(c, tmp_path / "sandbox", runner), usage_today=lambda: today or UsageToday(),
                       record=records.append)
    return client, records, seen


def test_claude_cli_call_is_locked_down_and_parsed(tmp_path):
    img = tmp_path / "s.jpg"
    img.write_bytes(b"\xff\xd8fake")
    client, _rec, seen = cli_client(tmp_path, cli_output(GOOD))
    out, u = client.json_call("group", "FIXED SYSTEM", "go", GroupOutput, images=[img])
    cmd = seen["cmd"]
    assert out.items[0].photos == [1, 2] and u.ok and u.cost_eur == 0
    assert cmd[cmd.index("--tools") + 1] == "" and "--strict-mcp-config" in cmd and "--no-session-persistence" in cmd
    assert cmd[cmd.index("--setting-sources") + 1] == "" and cmd[cmd.index("--system-prompt") + 1] == "FIXED SYSTEM"
    assert cmd[cmd.index("--model") + 1] == "haiku"  # per-function override for grouping
    msg = json.loads(seen["stdin"])
    assert [p["type"] for p in msg["message"]["content"]] == ["image", "text"]
    assert seen["cwd"] == tmp_path / "sandbox" and (tmp_path / "sandbox").is_dir()
    assert (u.input_tokens, u.cached_tokens, u.output_tokens) == (3402, 400, 500) and u.model == "claude-haiku-5-5"
    assert u.quota["windows"]["five_hour"]["utilization"] == 0.27 and u.quota["api_equivalent_usd"] == 0.001


def test_claude_cli_describe_uses_default_model(tmp_path):
    client, _, seen = cli_client(tmp_path, cli_output(GOOD))
    client.json_call("describe", "S", "u", GroupOutput)
    assert seen["cmd"][seen["cmd"].index("--model") + 1] == "sonnet"


def test_plan_usage_above_threshold_stops_calls(tmp_path):
    quota = {"windows": {"five_hour": {"utilization": 0.75, "resets_at": RESET, "status": "allowed"}}}
    client, rec, seen = cli_client(tmp_path, cli_output(GOOD), UsageToday(last_quota=quota))
    with pytest.raises(BudgetExceeded, match="five_hour"):
        client.json_call("group", "S", "u", GroupOutput)
    assert seen == {} and rec == []


def test_quota_block_ignores_windows_already_reset():
    assert quota_block({"windows": {"five_hour": {"utilization": 0.99, "resets_at": 100, "status": "allowed"}}}, 0.7, 200) is None
    assert quota_block({"windows": {"x": {"utilization": 0.1, "resets_at": 300, "status": "rejected"}}}, 0.7, 200)
    assert quota_block(None, 0.7, 0) is None


def test_claude_cli_errors(tmp_path):
    client, rec, _ = cli_client(tmp_path, b"", code=1, err=b"Please run /login")
    with pytest.raises(LlmError, match="setup-token"):
        client.json_call("group", "S", "u", GroupOutput)
    assert rec[0].ok is False
    client, _, _ = cli_client(tmp_path, cli_output("You've hit your usage limit", is_error=True))
    with pytest.raises(BudgetExceeded):
        client.json_call("group", "S", "u", GroupOutput)
    client, _, _ = cli_client(tmp_path, cli_output("not json at all"))
    with pytest.raises(LlmOutputError):
        client.json_call("group", "S", "u", GroupOutput)


def test_missing_binary_is_explained(tmp_path):
    def runner(*_):
        raise FileNotFoundError

    c = LlmCfg()
    client = LlmClient(c, ClaudeCliBackend(c, Path(tmp_path), runner), usage_today=UsageToday, record=lambda u: None)
    with pytest.raises(LlmError, match="introuvable"):
        client.json_call("group", "S", "u", GroupOutput)
