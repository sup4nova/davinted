from types import SimpleNamespace

import pytest

from autolister.config import LlmCfg, Secrets
from autolister.llm.client import BudgetExceeded, LlmClient, LlmError, LlmOutputError, cost_eur, first_json_object
from autolister.llm.schemas import GroupOutput


class FakeApi:
    def __init__(self, content="", usage=None, exc=None):
        self.calls = []
        self.content, self.usage, self.exc = content, usage, exc
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls.append(kw)
        if self.exc:
            raise self.exc
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.content))],
                               usage=self.usage)


def client(api, spent=0.0, budget=1.0):
    records = []
    c = LlmClient(Secrets(llm_api_key="k", llm_base_url="https://api.deepseek.com", llm_model="deepseek-flash"),
                  LlmCfg(daily_budget_eur=budget), spent_today=lambda: spent, record=records.append, transport=api)
    return c, records


GOOD = '```json\n{"items": [{"photos": [1, 2], "name": "jean"}], "excluded": []}\n``` voilà'


def test_valid_answer_is_parsed_and_costed(tmp_path):
    usage = SimpleNamespace(prompt_tokens=1000, completion_tokens=100, prompt_tokens_details=None,
                            prompt_cache_hit_tokens=600)
    api = FakeApi(GOOD, usage)
    c, rec = client(api)
    img = tmp_path / "s.jpg"
    img.write_bytes(b"\xff\xd8fake")
    out, u = c.json_call("group", "SYSTEM", "user json", GroupOutput, images=[img])
    assert out.items[0].photos == [1, 2]
    assert (u.input_tokens, u.cached_tokens, u.output_tokens, u.ok) == (1000, 600, 100, True)
    assert u.cost_eur == pytest.approx(cost_eur(LlmCfg(), 1000, 600, 100))
    assert rec == [u] and u.provider == "api.deepseek.com"
    msgs = api.calls[0]["messages"]
    assert msgs[0] == {"role": "system", "content": "SYSTEM"}  # fixed prefix first
    assert msgs[1]["content"][-1]["text"] == "user json"   # variable part last
    assert msgs[1]["content"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_invalid_answer_is_recorded_as_failure():
    c, rec = client(FakeApi('{"items": [{"photos": [], "name": "x"}]}'))
    with pytest.raises(LlmOutputError):
        c.json_call("group", "S", "u", GroupOutput)
    assert rec[0].ok is False and rec[0].error


def test_extra_fields_are_refused():
    c, _ = client(FakeApi('{"items": [], "comment": "hi"}'))
    with pytest.raises(LlmOutputError):
        c.json_call("group", "S", "u", GroupOutput)


def test_budget_blocks_before_calling():
    api = FakeApi(GOOD)
    c, rec = client(api, spent=1.0, budget=1.0)
    with pytest.raises(BudgetExceeded):
        c.json_call("group", "S", "u", GroupOutput)
    assert api.calls == [] and rec == []


def test_provider_error_is_recorded():
    c, rec = client(FakeApi(exc=TimeoutError("slow")))
    with pytest.raises(LlmError):
        c.json_call("group", "S", "u", GroupOutput)
    assert rec[0].ok is False and "TimeoutError" in rec[0].error


def test_first_json_object_skips_noise():
    assert first_json_object('x {bad} {"a": {"b": 1}} {"c": 2}') == {"a": {"b": 1}}
    with pytest.raises(LlmOutputError):
        first_json_object("no json")


def test_secrets_never_print():
    assert "k" not in repr(Secrets(llm_api_key="k"))
