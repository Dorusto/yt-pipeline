# SPDX-License-Identifier: AGPL-3.0-or-later
"""LLM client for OpenRouter with job-level spend tracking and a mock backend.

The backend is chosen per role by ``common.config.backend_for`` (``backends``,
else ``llm_backend``) and every model id comes from ``config.yaml``; nothing
here hard-codes a model. A role runs on OpenRouter, a local OpenAI-compatible
server, the host agent or the mock, and never moves to another one on failure.
Cloud calls go through the ``openai`` SDK pointed at OpenRouter, with the key read
from ``OPENROUTER_API_KEY``. The client accumulates the USD cost reported in
each response ``usage`` block and refuses further calls once the per-run
``llm_budget_usd`` is reached.

Spend is recorded in a per-project ledger file (``llm_spend.json`` in the
workspace) so the budget caps a whole job across separate processes, not just
one process. An OpenRouter response without ``usage.cost`` raises instead of
being counted as free.
"""

import base64
import hashlib
import json
import os
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from common.config import (
    AGENT_ANSWERS_ENV,
    ConfigError,
    backend_for,
    backend_group,
    load_config,
    model_for,
)
from common.constants import DEFAULT_BASE_URL
from common.jsonio import parse_model_json

import openai
from filelock import FileLock

LEDGER_NAME = "llm_spend.json"
AGENT_COLLECT_ENV = "YT_AGENT_COLLECT"
DEFAULT_ANSWERS_DIR = "~/.cache/yt-pipeline/agent_answers"


class LLMError(RuntimeError):
    """Base error for the LLM client."""


class BudgetExceeded(LLMError):
    """Raised before a call when the job budget is already spent."""


class MissingUsageCost(LLMError):
    """Raised when an OpenRouter response does not report its USD cost."""


class InvalidModelJSON(LLMError):
    """Raised when a model answer is empty or not valid JSON after one retry."""


@dataclass
class LLMResponse:
    """One completion and the cost it added to the run."""

    text: str
    model: str
    role: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    reasoning_tokens: int = 0


@dataclass
class JSONResponse:
    """A parsed model answer and the cost of every attempt that produced it."""

    data: object
    text: str
    model: str
    role: str
    cost_usd: float
    attempts: int


def reasoning_extra_body(effort):
    """The OpenRouter ``reasoning`` request body for an effort, or None.

    ``None`` sends nothing; ``off`` disables reasoning; any other value is the
    effort level (``low``/``medium``/``high``).
    """
    if effort is None:
        return None
    if effort == "off":
        return {"reasoning": {"enabled": False}}
    return {"reasoning": {"effort": effort}}


def resolve_ledger_path(ledger_path=None, config=None):
    """Pick the spend ledger file: explicit path, env, config, workspace or none."""
    if ledger_path is not None:
        return Path(ledger_path)
    from_env = os.environ.get("YT_SPEND_LEDGER")
    if from_env:
        return Path(from_env)
    if config is not None:
        from_config = config.get("spend_ledger")
        if from_config:
            return Path(from_config)
    workspace = os.environ.get("YT_WORKSPACE")
    if workspace:
        return Path(workspace) / LEDGER_NAME
    return None


def read_ledger(path):
    """Load a spend ledger, or return an empty one when the file does not exist."""
    path = Path(path)
    if not path.exists():
        return {"total_usd": 0.0, "entries": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LLMError(f"spend ledger {path} is unreadable: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise LLMError(f"spend ledger {path} must be an object with an entries list")
    entries = data["entries"]
    total = 0.0
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("cost_usd"), (int, float)):
            raise LLMError(f"spend ledger {path} has an entry without a numeric cost_usd")
        total += float(entry["cost_usd"])
    return {"total_usd": round(total, 8), "entries": entries}


def write_ledger(path, entries):
    """Write the spend ledger atomically with the running total recomputed."""
    path = Path(path)
    total = round(sum(float(entry["cost_usd"]) for entry in entries), 8)
    payload = json.dumps({"total_usd": total, "entries": entries}, indent=2)
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(payload + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        raise LLMError(f"could not write spend ledger {path}: {exc}") from exc


@contextmanager
def ledger_lock(path):
    """Hold an exclusive cross-process lock on a sidecar lock file for one ledger."""
    path = Path(path)
    lock = path.with_name(path.name + ".lock")
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise LLMError(f"could not open spend ledger lock {lock}: {exc}") from exc
    try:
        with FileLock(str(lock)):
            yield
    except OSError as exc:
        raise LLMError(f"could not lock spend ledger {lock}: {exc}") from exc


def _value(source, name, default=None):
    if source is None:
        return default
    if isinstance(source, Mapping):
        return source.get(name, default)
    return getattr(source, name, default)


def _text_of(response):
    return response.choices[0].message.content


class LLMClient:
    """Base client: budget accounting, ledger and role-to-model resolution."""

    require_cost = False

    def __init__(self, budget_usd=None, config=None, ledger_path=None):
        self.budget_usd = budget_usd
        self.config = config
        self.ledger_path = resolve_ledger_path(ledger_path, config)
        self.spent_usd = 0.0
        self._entries = []
        if self.ledger_path is not None:
            ledger = read_ledger(self.ledger_path)
            self._entries = ledger["entries"]
            self.spent_usd = ledger["total_usd"]

    @property
    def remaining_usd(self):
        """Budget left for the job, or ``None`` when there is no cap."""
        if self.budget_usd is None:
            return None
        return max(0.0, self.budget_usd - self.spent_usd)

    def complete(self, role, messages, model=None, **kwargs):
        """Run one completion, charge its cost and return the response."""
        self._check_budget()
        target = self._target(role)
        resolved = model if model is not None else target._resolve(role)
        response = target._create(resolved, messages, **kwargs)
        prompt_tokens, completion_tokens, reasoning_tokens, cost_usd = target._usage_of(response)
        self._record(
            role=role,
            model=resolved,
            cost_usd=cost_usd,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            reasoning_tokens=reasoning_tokens,
        )
        return LLMResponse(
            text=_text_of(response),
            model=resolved,
            role=role,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=cost_usd,
            reasoning_tokens=reasoning_tokens,
        )

    def complete_json(self, role, messages, model=None, **kwargs):
        """Run a completion and parse its answer as JSON, retrying once on empty/non-JSON.

        Both attempts are charged to the budget. Returns a ``JSONResponse`` whose
        ``cost_usd`` is the sum of the attempts and whose ``data`` is the parsed
        answer. Raises ``InvalidModelJSON`` when the second answer is still empty
        or not valid JSON.
        """
        last_error = None
        total_cost = 0.0
        for attempt in range(1, 3):
            response = self.complete(role, messages, model=model, **kwargs)
            total_cost += float(response.cost_usd)
            try:
                data = parse_model_json(response.text or "")
            except ValueError as exc:
                last_error = exc
                continue
            return JSONResponse(
                data=data,
                text=response.text,
                model=response.model,
                role=response.role,
                cost_usd=round(total_cost, 8),
                attempts=attempt,
            )
        raise InvalidModelJSON(
            f"model response is empty or not valid JSON after one retry: {last_error}"
        )

    def _usage_of(self, response):
        usage = _value(response, "usage")
        prompt_tokens = _value(usage, "prompt_tokens", 0) or 0
        completion_tokens = _value(usage, "completion_tokens", 0) or 0
        details = _value(usage, "completion_tokens_details")
        reasoning_tokens = _value(details, "reasoning_tokens", 0) or 0
        cost = _value(usage, "cost")
        if cost is None:
            if self.require_cost:
                raise MissingUsageCost(
                    "OpenRouter response has no usage.cost; refusing to treat the call "
                    "as free (set usage.cost or use the mock backend for offline runs)"
                )
            cost_usd = 0.0
        else:
            cost_usd = float(cost)
        return int(prompt_tokens), int(completion_tokens), int(reasoning_tokens), cost_usd

    def _entry(self, role, model, cost_usd, prompt_tokens, completion_tokens, reasoning_tokens=0):
        return {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "role": role,
            "model": model,
            "cost_usd": round(float(cost_usd), 8),
            "prompt_tokens": int(prompt_tokens),
            "completion_tokens": int(completion_tokens),
            "reasoning_tokens": int(reasoning_tokens),
        }

    def _record(self, role, model, cost_usd, prompt_tokens, completion_tokens, reasoning_tokens=0):
        entry = self._entry(role, model, cost_usd, prompt_tokens, completion_tokens, reasoning_tokens)
        if self.ledger_path is None:
            self._entries.append(entry)
            self.spent_usd = round(self.spent_usd + float(cost_usd), 8)
            return
        with ledger_lock(self.ledger_path):
            ledger = read_ledger(self.ledger_path)
            entries = ledger["entries"] + [entry]
            write_ledger(self.ledger_path, entries)
            self._entries = entries
            self.spent_usd = round(ledger["total_usd"] + float(cost_usd), 8)

    def _check_budget(self):
        if self.budget_usd is None:
            return
        if self.ledger_path is not None:
            with ledger_lock(self.ledger_path):
                ledger = read_ledger(self.ledger_path)
            self._entries = ledger["entries"]
            self.spent_usd = ledger["total_usd"]
        if self.spent_usd >= self.budget_usd:
            ledger_note = (
                f"; spend ledger {self.ledger_path}" if self.ledger_path is not None else ""
            )
            raise BudgetExceeded(
                f"LLM budget reached: spent ${self.spent_usd:.2f} of "
                f"${self.budget_usd:.2f} (llm_budget_usd); refusing further calls"
                f"{ledger_note}"
            )

    def _target(self, role):
        """The client that sends this role's call; the budget and ledger stay here."""
        return self

    def _resolve(self, role):
        if self.config is None:
            return role
        return model_for(self.config, role)

    def _create(self, model, messages, **kwargs):
        raise NotImplementedError


class OpenRouterClient(LLMClient):
    """LLM client backed by the OpenRouter chat completions API."""

    require_cost = True

    def __init__(
        self,
        budget_usd=None,
        config=None,
        api_key=None,
        base_url=DEFAULT_BASE_URL,
        client=None,
        ledger_path=None,
    ):
        super().__init__(budget_usd=budget_usd, config=config, ledger_path=ledger_path)
        self.base_url = base_url
        if client is not None:
            self._client = client
        else:
            if api_key is None:
                api_key = os.environ.get("OPENROUTER_API_KEY")
            if not api_key:
                raise ConfigError("OPENROUTER_API_KEY is not set")
            self._client = openai.OpenAI(api_key=api_key, base_url=base_url)

    def _create(self, model, messages, **kwargs):
        return self._client.chat.completions.create(
            model=model, messages=messages, **kwargs
        )


class MockClient(LLMClient):
    """Offline client returning canned text and a fixed cost per call."""

    def __init__(
        self,
        budget_usd=None,
        config=None,
        cost_per_call=0.0,
        text="mock response",
        texts=None,
        ledger_path=None,
    ):
        super().__init__(budget_usd=budget_usd, config=config, ledger_path=ledger_path)
        self.cost_per_call = cost_per_call
        self._default_text = text
        self.text = text
        self.texts = dict(texts or {})

    def _target(self, role):
        """Pick the canned text for ``role`` (``texts[role]``, else the default)."""
        self.text = self.texts.get(role, self._default_text)
        return self

    def _create(self, model, messages, **kwargs):
        usage = SimpleNamespace(
            prompt_tokens=0, completion_tokens=0, cost=self.cost_per_call
        )
        message = SimpleNamespace(content=self.text)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)


class LocalClient(LLMClient):
    """A local OpenAI-compatible server (Ollama, vLLM, llama.cpp): cost 0.

    A server that asks for a key gets it from the environment variable named in
    ``local.api_key_env``.
    """

    def __init__(self, budget_usd=None, config=None, ledger_path=None):
        super().__init__(budget_usd=budget_usd, config=config, ledger_path=ledger_path)
        local = (config or {}).get("local") or {}
        self.base_url = local.get("base_url")
        if not self.base_url:
            raise ConfigError("local.base_url is not set")
        # The SDK insists on a key; a placeholder keeps the real one off the local server.
        self._key = None
        key_env = local.get("api_key_env")
        if key_env:
            self._key = os.environ.get(key_env)
            if not self._key:
                raise ConfigError(f"local.api_key_env names {key_env}, which is not set")
        self._client = openai.OpenAI(api_key=self._key or "local", base_url=self.base_url)

    def _resolve(self, role):
        group = backend_group(role)
        model = ((self.config.get("local") or {}).get("models") or {}).get(group)
        if not model:
            raise ConfigError(f"local.models.{group} is not set")
        return model

    def _create(self, model, messages, **kwargs):
        try:
            return self._client.chat.completions.create(model=model, messages=messages, **kwargs)
        except openai.OpenAIError as exc:
            message = f"local model server {self.base_url} failed ({model}): {exc}"
            if self._key and self._key in message:
                # A server may repeat the key it refused; the chained error would print it too.
                raise LLMError(message.replace(self._key, "***")) from None
            raise LLMError(message) from exc

    def _usage_of(self, response):
        prompt_tokens, completion_tokens, reasoning_tokens, _ = super()._usage_of(response)
        return prompt_tokens, completion_tokens, reasoning_tokens, 0.0


class AgentAnswerNeeded(LLMError):
    """The host agent has not answered this prompt yet: the prompt file is on disk."""


class AgentClient(LLMClient):
    """Hand each prompt to the agent running the tool, with no API key and no spend.

    A prompt is written to ``<dir>/<key>.prompt.md`` and the tool stops with an
    error naming it. The agent writes its answer to ``<dir>/<key>.answer.md`` and
    runs the same command again; the same prompt then finds the answer. Images in
    a message are written next to the prompt, which names their files.
    """

    def __init__(self, answers_dir, budget_usd=None, config=None, ledger_path=None):
        super().__init__(budget_usd=budget_usd, config=config, ledger_path=ledger_path)
        self.answers_dir = Path(answers_dir)

    def _create(self, model, messages, **kwargs):
        images = {}
        text = "\n\n".join(
            f"# {message['role']}\n\n{_prompt_text(message['content'], images)}"
            for message in messages
        )
        key = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        self.answers_dir.mkdir(parents=True, exist_ok=True)
        answer = self.answers_dir / f"{key}.answer.md"
        if not answer.is_file():
            prompt = self.answers_dir / f"{key}.prompt.md"
            for name, payload in images.items():
                (self.answers_dir / name).write_bytes(payload)
            prompt.write_text(text, encoding="utf-8")
            # An empty answer to an image request would be saved as a result, so it always stops.
            if os.environ.get(AGENT_COLLECT_ENV) and not images:
                # One pass writes every prompt of a tool that calls in batches; the output of this pass is thrown away.
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content=""))],
                    usage=SimpleNamespace(prompt_tokens=0, completion_tokens=0, cost=0.0),
                )
            raise AgentAnswerNeeded(
                f"agent answer needed: read {prompt}, write {answer}, run again "
                "(no agent here? set llm_backend: openrouter in config.yaml)"
            )
        usage = SimpleNamespace(prompt_tokens=0, completion_tokens=0, cost=0.0)
        message = SimpleNamespace(content=answer.read_text(encoding="utf-8"))
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)


def _prompt_text(content, images):
    """A message's content as prompt text; inline images go into ``images`` by file name."""
    if isinstance(content, str):
        return content
    lines = []
    for part in content:
        if part.get("type") != "image_url":
            lines.append(part.get("text", ""))
            continue
        header, _, data = part["image_url"]["url"].partition(",")
        payload = base64.b64decode(data)
        suffix = "png" if "png" in header else "jpg"
        name = f"{hashlib.sha256(payload).hexdigest()[:16]}.{suffix}"
        images[name] = payload
        lines.append(f"[image file next to this prompt, open it: {name}]")
    return "\n\n".join(lines)


class RoutedClient(LLMClient):
    """One budget and ledger over the backends that ``backends`` names per role."""

    def __init__(self, budget_usd=None, config=None, ledger_path=None):
        super().__init__(budget_usd=budget_usd, config=config, ledger_path=ledger_path)
        self._targets = {}

    def _target(self, role):
        backend = backend_for(self.config, role)
        if backend not in self._targets:
            self._targets[backend] = _client_for(backend, self.config, None, self.ledger_path)
        return self._targets[backend]._target(role)


def _client_for(backend, config, budget_usd, ledger_path):
    """The client of one backend name."""
    if backend == "agent":
        answers_dir = os.environ.get(AGENT_ANSWERS_ENV) or (config.get("agent") or {}).get("answers_dir")
        answers_dir = answers_dir or DEFAULT_ANSWERS_DIR
        return AgentClient(
            Path(answers_dir).expanduser(), budget_usd=budget_usd, config=config, ledger_path=ledger_path
        )
    if backend == "local":
        return LocalClient(budget_usd=budget_usd, config=config, ledger_path=ledger_path)
    if backend == "mock":
        mock_text = config.get("llm_mock_text")
        text = mock_text if isinstance(mock_text, str) else "mock response"
        texts = mock_text if isinstance(mock_text, dict) else None
        return MockClient(
            budget_usd=budget_usd, config=config, ledger_path=ledger_path, text=text, texts=texts
        )
    if backend == "openrouter":
        return OpenRouterClient(budget_usd=budget_usd, config=config, ledger_path=ledger_path)
    raise LLMError(f"unknown llm_backend '{backend}'")


def make_client(config=None, ledger_path=None):
    """Build the client for the config: per role with ``backends``, else one backend."""
    if config is None:
        config = load_config()
    budget = config.get("llm_budget_usd")
    if config.get("backends") and not os.environ.get(AGENT_ANSWERS_ENV):
        return RoutedClient(budget_usd=budget, config=config, ledger_path=ledger_path)
    # Without ``backends`` every role resolves the same way, so any role name will do.
    return _client_for(backend_for(config, "text"), config, budget, ledger_path)
