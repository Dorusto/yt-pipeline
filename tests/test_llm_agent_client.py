import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from common import llm  # noqa: E402
from common.config import EXAMPLE_PATH, load_config  # noqa: E402

CONFIG = {"llm_backend": "openrouter", "llm_budget_usd": 1.0, "models": {"metadata": "some/model"}}
MESSAGES = [{"role": "user", "content": "Scrie un titlu."}]


def test_the_env_picks_the_agent_client_without_a_key(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv(llm.AGENT_ANSWERS_ENV, str(tmp_path))
    assert isinstance(llm.make_client(CONFIG), llm.AgentClient)


def test_a_prompt_stops_until_the_answer_exists(tmp_path):
    client = llm.AgentClient(tmp_path, config=CONFIG)
    with pytest.raises(llm.AgentAnswerNeeded) as stop:
        client.complete("metadata", MESSAGES)
    prompts = list(tmp_path.glob("*.prompt.md"))
    assert len(prompts) == 1 and str(prompts[0]) in str(stop.value)
    assert "Scrie un titlu." in prompts[0].read_text(encoding="utf-8")
    prompts[0].with_name(prompts[0].name.replace(".prompt.", ".answer.")).write_text("Titlul", encoding="utf-8")
    response = client.complete("metadata", MESSAGES)
    assert response.text == "Titlul"
    assert client.spent_usd == 0.0


def test_collect_writes_every_prompt_in_one_pass(tmp_path, monkeypatch):
    monkeypatch.setenv(llm.AGENT_COLLECT_ENV, "1")
    client = llm.AgentClient(tmp_path, config=CONFIG)
    client.complete("metadata", MESSAGES)
    client.complete("metadata", [{"role": "user", "content": "Alt prompt."}])
    assert len(list(tmp_path.glob("*.prompt.md"))) == 2


def test_without_a_config_the_agent_answers_in_the_default_folder(tmp_path, monkeypatch):
    for name in ("OPENROUTER_API_KEY", "YT_CONFIG", llm.AGENT_ANSWERS_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    client = llm.make_client(load_config(EXAMPLE_PATH))
    assert isinstance(client, llm.AgentClient)
    assert client.answers_dir == Path(llm.DEFAULT_ANSWERS_DIR).expanduser()
    with pytest.raises(llm.AgentAnswerNeeded, match="llm_backend: openrouter"):
        client.complete("metadata", MESSAGES)
    assert list((tmp_path / ".cache/yt-pipeline/agent_answers").glob("*.prompt.md"))


def test_a_config_that_names_openrouter_keeps_it(monkeypatch):
    monkeypatch.delenv(llm.AGENT_ANSWERS_ENV, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    assert isinstance(llm.make_client(CONFIG), llm.OpenRouterClient)
