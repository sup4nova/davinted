from pathlib import Path

import pytest
from pydantic import ValidationError

from autolister.config import Settings, load_settings

EXAMPLE = Path(__file__).resolve().parents[2] / "config.example.yaml"


def test_example_config_is_valid_and_matches_defaults():
    s = load_settings(EXAMPLE)
    d = Settings()
    assert s.publish == d.publish and s.intake == d.intake and s.prepare == d.prepare and s.llm == d.llm


def test_typos_are_refused(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("publish:\n  daily_qota: 5\n")
    with pytest.raises(ValidationError):
        load_settings(p)


def test_active_hours_format():
    with pytest.raises(ValidationError):
        Settings.model_validate({"publish": {"active_hours": "9h-21h"}})
    a, b = Settings().publish.window()
    assert (a.hour, b.hour) == (9, 21)


def test_default_backend_is_the_subscription():
    c = Settings().llm
    assert c.backend == "claude-cli" and c.claude_cli.model_for("group") == "haiku" and c.claude_cli.model_for("describe") == "sonnet"
