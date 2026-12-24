"""One ``backends`` line per role group picks the host agent, a local server or the API."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import openai
import pytest

import describe
import translate_srt
from common import llm, vision
from common.config import ConfigError, load_config, model_id_for
from test_describe import segment, write_quality, write_video

MODELS = {"translate": "cloud/translate", "vision": "cloud/vision", "metadata": "cloud/meta"}
ANSWER = json.dumps({"description": "a shot", "summary": "a shot", "tags": [], "interest": 50})


def make_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    clip = tmp_path / "clip_0001.mp4"
    write_video(clip)
    write_quality(workspace, "clip_0001", clip, [segment("s1", 0.0, 8.0, "hold")])
    return workspace


@pytest.fixture(autouse=True)
def no_keys_no_env(monkeypatch):
    for name in ("OPENROUTER_API_KEY", "YT_AGENT_ANSWERS", "YT_AGENT_COLLECT", "YT_SPEND_LEDGER", "LOCAL_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def server():
    """A fake OpenAI-compatible server: records each request, answers ``reply``."""
    state = {"requests": [], "reply": "[1] Hello", "status": 200}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["requests"].append(
                {"path": self.path, "auth": self.headers["Authorization"], "body": body}
            )
            payload = json.dumps(
                {
                    "id": "x",
                    "object": "chat.completion",
                    "created": 0,
                    "model": body["model"],
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": state["reply"]},
                        }
                    ],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
                }
            ).encode()
            self.send_response(state["status"])
            self.send_header("Content-Type", "application/json")
            self.send_header("x-should-retry", "false")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    state["url"] = f"http://127.0.0.1:{httpd.server_port}/v1"
    yield state
    httpd.shutdown()
    httpd.server_close()


def config_for(url, **backends):
    return {
        "models": dict(MODELS),
        "llm_budget_usd": 1.0,
        "llm_backend": "openrouter",
        "backends": backends,
        "local": {"base_url": url, "models": {"translation": "small", "vision": "eyes"}},
    }


def test_a_local_role_needs_no_key_and_costs_nothing(server, tmp_path):
    client = llm.make_client(config_for(server["url"], translation="local"), tmp_path / "spend.json")
    response = client.complete("translate", [{"role": "user", "content": "hi"}])
    assert (response.text, response.model, response.cost_usd) == ("[1] Hello", "small", 0.0)
    request = server["requests"][0]
    assert request["path"] == "/v1/chat/completions"
    assert request["auth"] == "Bearer local"
    entry = llm.read_ledger(tmp_path / "spend.json")["entries"][0]
    assert (entry["role"], entry["model"], entry["cost_usd"]) == ("translate", "small", 0.0)


def test_the_real_key_never_reaches_the_local_server(server, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "placeholder-key")
    client = llm.make_client(config_for(server["url"], translation="local"))
    client.complete("translate", [{"role": "user", "content": "hi"}])
    assert server["requests"][0]["auth"] == "Bearer local"


class FakeOpenAI:
    """Stands in for ``openai.OpenAI``: records the key it was built with, no network."""

    built = []
    error = None

    def __init__(self, api_key=None, base_url=None):
        self.built.append(api_key)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        if self.error:
            raise openai.OpenAIError(self.error)
        message = SimpleNamespace(content="Hello")
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)


@pytest.fixture
def fake_openai(monkeypatch):
    monkeypatch.setattr(FakeOpenAI, "built", [])
    monkeypatch.setattr(llm.openai, "OpenAI", FakeOpenAI)
    monkeypatch.setenv("OPENROUTER_API_KEY", "placeholder-key")
    return FakeOpenAI


def keyed_config():
    config = config_for("http://127.0.0.1:1/v1", translation="local")
    config["local"]["api_key_env"] = "LOCAL_KEY"
    return config


def translate(client):
    return client.complete("translate", [{"role": "user", "content": "hi"}])


def test_without_api_key_env_the_local_server_gets_the_placeholder(fake_openai):
    translate(llm.make_client(config_for("http://127.0.0.1:1/v1", translation="local")))
    assert fake_openai.built == ["local"]


def test_api_key_env_sends_the_key_and_keeps_it_out_of_the_ledger(fake_openai, monkeypatch, tmp_path):
    monkeypatch.setenv("LOCAL_KEY", "server-secret")
    translate(llm.make_client(keyed_config(), tmp_path / "spend.json"))
    assert fake_openai.built == ["server-secret"]
    assert "server-secret" not in (tmp_path / "spend.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("value", [None, ""])
def test_a_missing_key_variable_is_a_config_error_before_any_call(fake_openai, monkeypatch, value):
    if value is not None:
        monkeypatch.setenv("LOCAL_KEY", value)
    with pytest.raises(ConfigError, match="LOCAL_KEY"):
        translate(llm.make_client(keyed_config()))
    assert fake_openai.built == []


def test_a_server_error_that_repeats_the_key_is_masked(fake_openai, monkeypatch):
    monkeypatch.setenv("LOCAL_KEY", "server-secret")
    monkeypatch.setattr(fake_openai, "error", "bad key server-secret")
    with pytest.raises(llm.LLMError) as caught:
        translate(llm.make_client(keyed_config()))
    assert "server-secret" not in str(caught.value) and "***" in str(caught.value)
    assert caught.value.__suppress_context__


@pytest.mark.parametrize("value", ["sk-or-v1-pasted", "1KEY", "A B", "", 7])
def test_a_pasted_key_is_refused_and_not_repeated(tmp_path, value):
    path = tmp_path / "config.yaml"
    local = {"base_url": "http://127.0.0.1:1/v1", "api_key_env": value}
    path.write_text(
        json.dumps({"models": {"vision": "a"}, "llm_budget_usd": 1, "llm_backend": "openrouter", "local": local}),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="local.api_key_env") as caught:
        load_config(path)
    if value:
        assert str(value) not in str(caught.value)


def test_a_failing_local_server_never_falls_back_to_the_api(server, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "placeholder-key")
    server["status"] = 500
    monkeypatch.setattr(llm.OpenRouterClient, "_create", lambda *a, **k: pytest.fail("paid call"))
    client = llm.make_client(config_for(server["url"], translation="local"))
    with pytest.raises(llm.LLMError, match="local model server"):
        client.complete("translate", [{"role": "user", "content": "hi"}])


def test_an_unlisted_role_keeps_llm_backend_and_still_needs_its_key(server):
    client = llm.make_client(config_for(server["url"], translation="local"))
    with pytest.raises(ConfigError, match="OPENROUTER_API_KEY"):
        client.complete("metadata", [{"role": "user", "content": "hi"}])


def test_the_api_backend_still_requires_the_cost():
    config = config_for("http://127.0.0.1:1/v1", text="api")
    config["llm_backend"] = "mock"
    client = llm.make_client(config)
    target = llm.OpenRouterClient(config=config, client=object())
    client._targets["openrouter"] = target
    target._create = lambda *a, **k: {"usage": {}}
    with pytest.raises(llm.MissingUsageCost):
        client.complete("metadata", [{"role": "user", "content": "hi"}])


def test_without_backends_the_client_is_the_same_as_before():
    config = {"models": dict(MODELS), "llm_budget_usd": None, "llm_backend": "mock"}
    assert type(llm.make_client(config)) is llm.MockClient


def test_the_env_still_sends_every_role_to_the_agent(tmp_path, monkeypatch):
    monkeypatch.setenv(llm.AGENT_ANSWERS_ENV, str(tmp_path))
    client = llm.make_client(config_for("http://127.0.0.1:1/v1", translation="local"))
    assert isinstance(client, llm.AgentClient)


def test_an_agent_role_takes_the_folder_from_the_config(tmp_path):
    config = config_for("http://127.0.0.1:1/v1", translation="agent")
    with pytest.raises(ConfigError, match="agent.answers_dir"):
        llm.make_client(config).complete("translate", [{"role": "user", "content": "hi"}])
    config["agent"] = {"answers_dir": str(tmp_path)}
    with pytest.raises(llm.AgentAnswerNeeded):
        llm.make_client(config).complete("translate", [{"role": "user", "content": "hi"}])


@pytest.mark.parametrize(
    "extra, message",
    [
        ("backends: {translate: local}", "backends keys"),
        ("backends: {text: cloud}", "backends.text must be one of"),
        ("backends: {vision: local}", "local.base_url"),
    ],
)
def test_a_wrong_backends_block_is_refused(tmp_path, extra, message):
    path = tmp_path / "config.yaml"
    path.write_text(
        f"models: {{vision: a}}\nllm_budget_usd: 1\nllm_backend: openrouter\n{extra}\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match=message):
        load_config(path)


def test_translate_srt_runs_on_the_local_server(server, tmp_path, monkeypatch, capsys):
    srt = tmp_path / "clip.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nSalut\n", encoding="utf-8")
    config = config_for(server["url"], translation="local")
    monkeypatch.setattr(translate_srt, "_client", llm.make_client(config))
    monkeypatch.setattr("sys.argv", ["translate_srt.py", str(srt), "--json"])
    translate_srt.main()
    summary = json.loads(capsys.readouterr().out)
    assert summary["ok"] is True and summary["llm_cost_usd"] == 0.0
    assert "Hello" in (tmp_path / "clip_EN.srt").read_text(encoding="utf-8")


def test_describe_runs_on_the_local_server_with_the_local_model(server, tmp_path):
    workspace = make_workspace(tmp_path)
    server["reply"] = ANSWER
    summary, code = describe.run(
        workspace, config=config_for(server["url"], vision="local"), frame_mode="legacy"
    )
    assert code == 0 and summary["model"] == "eyes" and summary["llm_cost_usd"] == 0.0
    content = server["requests"][0]["body"]["messages"][0]["content"]
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_describe_hands_the_frames_to_the_agent_and_writes_after_the_answers(tmp_path, monkeypatch):
    workspace = make_workspace(tmp_path)
    answers = tmp_path / "answers"
    config = config_for("http://127.0.0.1:1/v1", vision="agent")
    config["agent"] = {"answers_dir": str(answers)}
    # Collect mode must not turn an image request into an empty result.
    monkeypatch.setenv(llm.AGENT_COLLECT_ENV, "1")
    with pytest.raises(llm.AgentAnswerNeeded):
        describe.run(workspace, config=config)
    assert not list((workspace / "describe").glob("*.json"))
    prompts = list(answers.glob("*.prompt.md"))
    assert prompts
    for prompt in prompts:
        text = prompt.read_text(encoding="utf-8")
        assert "base64" not in text
        names = [line.split(": ")[1].rstrip("]") for line in text.splitlines() if line.startswith("[image file")]
        assert names and all((answers / name).read_bytes()[:2] == b"\xff\xd8" for name in names)
        prompt.with_name(prompt.name.replace(".prompt.", ".answer.")).write_text(ANSWER, encoding="utf-8")
    summary, code = describe.run(workspace, config=config)
    assert code == 0 and summary["segments_described"] == len(prompts)


def test_the_backend_flag_of_describe_beats_the_config(tmp_path):
    workspace = make_workspace(tmp_path)
    summary, code = describe.run(
        workspace, config=config_for("http://127.0.0.1:1/v1", vision="local"), backend="mock"
    )
    assert code == 0 and summary["model"] == "cloud/vision"


def test_a_configured_mock_vision_stays_a_mock_with_the_agent_env(tmp_path, monkeypatch):
    monkeypatch.setenv(llm.AGENT_ANSWERS_ENV, str(tmp_path))
    model = vision.make_vision_model({"llm_backend": "mock"})
    assert isinstance(model, vision.MockVisionModel)


def test_the_model_id_follows_the_backend():
    config = config_for("http://127.0.0.1:1/v1", vision="local")
    assert model_id_for(config, "vision") == "eyes"
    assert model_id_for(config, "metadata") == "cloud/meta"
