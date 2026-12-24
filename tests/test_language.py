"""One language setting: the helper, the publish chain on an English clip and no Romanian left."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from common.config import ConfigError, load_config
from common.language import (
    clip_language,
    prompt_values,
    publish_languages,
    render_prompt,
    translation_languages,
)

ROOT = Path(__file__).resolve().parents[1]

ROMANIAN = re.compile(
    r"[ăâîșțşţĂÂÎȘȚŞŢ]|\b(utilizare|salvat|fisier|fisiere|segmente|pentru|eroare|atentie|gata|"
    r"corecturi|cuvinte|termeni|rezumat|muzica|titlu|descriere|este|sunt|nicio|daca|negasit|"
    r"traduc|engleza|romana|bucurie|calatorie)\b",
    re.IGNORECASE,
)

# The only places that may hold Romanian: the word lists, and two tools this
# change does not edit (examples in thumbnail.py, comments and log lines in
# shorts_generator.py).
ALLOWED = {
    "scripts/common/wordlists.py",
    "scripts/rough_cut_config_example.yaml",
    "scripts/thumbnail.py",
    "scripts/shorts_generator.py",
    "scripts/corrections.txt",
}


def write_config(tmp_path, language, mock_text=None):
    config = {
        "models": {"translate": "mock/model", "metadata": "mock/model"},
        "llm_budget_usd": 5.0,
        "llm_backend": "mock",
        "llm_mock_text": mock_text or "{}",
        "channel": {
            "github_url": "https://example.invalid/channel",
            "fixed": {"closing": {"ro": "Pe curând.", "en": "See you soon."}},
        },
    }
    if language is not None:
        config["language"] = language
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    return path


def test_defaults_are_a_romanian_clip_published_in_two_languages():
    assert clip_language(config={}) == "ro"
    assert publish_languages({}) == ["ro", "en"]
    assert translation_languages({}) == ["en"]


def test_an_english_clip_publishes_in_english_only():
    config = {"language": {"clip": "en"}}
    assert publish_languages(config) == ["en"]
    assert translation_languages(config) == []


def test_a_flag_beats_the_config():
    config = {"language": {"clip": "en"}}
    assert clip_language("fr", config) == "fr"
    assert clip_language("auto", config) == "en"
    assert clip_language(None, config) == "en"


@pytest.mark.parametrize(
    "language",
    [{"clips": "en"}, {"clip": False}, {"publish": []}, {"publish": ["en", "en"]},
     {"publish": ["ro", "en", "fr"]}, {"publish": "en"}],
)
def test_a_bad_language_setting_is_a_config_error(tmp_path, language):
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, language))


@pytest.mark.parametrize("path", sorted((ROOT / "prompts").glob("*.md")), ids=lambda p: p.name)
def test_prompts_for_an_english_clip_hold_no_romanian(path):
    values = prompt_values({"language": {"clip": "en"}})
    rendered = render_prompt(path.read_text(encoding="utf-8"), values)
    assert not ROMANIAN.search(rendered)
    assert "Romanian" not in rendered
    assert "{{" not in rendered


def test_no_romanian_outside_the_word_lists():
    found = []
    for folder in ("scripts", "prompts"):
        for path in sorted((ROOT / folder).rglob("*")):
            name = path.relative_to(ROOT).as_posix()
            if path.suffix not in (".py", ".md", ".yaml", ".txt") or name in ALLOWED:
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if ROMANIAN.search(line):
                    found.append(f"{name}:{number}: {line.strip()}")
    assert found == []


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_publish_chain_on_an_english_clip_writes_no_romanian(tmp_path):
    answer = {
        "titles": ["Title one", "Title two", "Title three"],
        "intro": {"en": "A short intro."},
        "github_line": None,
        "previous_line": None,
        "subscribe_line": {"en": "Subscribe for the next test."},
        "promo_lines": [],
        "chapters": [{"timestamp": "00:00:00", "title": "Introduction"}],
        "tags": ["test"],
        "pinned_comment": "What would you test next?",
    }
    config = write_config(tmp_path, {"clip": "en"}, {"metadata": json.dumps(answer)})
    media = tmp_path / "clip.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc", "-t", "4.2",
         "-c:a", "aac", str(media)],
        check=True,
    )
    context = tmp_path / "context.md"
    context.write_text("Angle: a test", encoding="utf-8")
    project = tmp_path / "project"
    argv = [
        sys.executable, "scripts/publish.py", "--project", str(project), "--context", str(context),
        "--media", str(media), "--transcribe-backend", "mock", "--kit", "--resume", "--json",
    ]
    result = subprocess.run(
        argv, capture_output=True, text=True, cwd=str(ROOT),
        env={**os.environ, "YT_CONFIG": str(config), "YT_AGENT_ANSWERS": ""},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    summary = json.loads(result.stdout)
    assert summary["outputs"]["srt_en"].endswith("project_EN.srt")
    assert not ROMANIAN.search(result.stdout + result.stderr)

    written = [path for path in project.rglob("*") if path.suffix in (".srt", ".md", ".json")]
    written += list((tmp_path / "kit").glob("*.*"))
    for path in written:
        if path.suffix != ".mp4":
            assert not ROMANIAN.search(path.read_text(encoding="utf-8")), path
    assert not list(tmp_path.rglob("*_RO.srt"))
    sheet = (tmp_path / "kit" / "studio.md").read_text(encoding="utf-8")
    assert "Video language: English." in sheet
    assert "Upload the subtitles EN" in sheet
    assert "Description (EN)" in sheet


class FakeClient:
    """Records the prompt and answers with a fixed text."""

    spent_usd = 0.0

    def __init__(self, data):
        self.data = data
        self.messages = []
        self.text = json.dumps(data)

    def complete_json(self, role, messages, **kwargs):
        self.messages.append(messages[0]["content"])
        return self

    complete = complete_json


def test_thumbnail_concepts_of_an_english_clip(tmp_path, monkeypatch):
    import thumbnail_concepts

    concept = {
        "name": "Joy", "pose": "hands raised", "emotion": "real joy",
        "text": {"title": "MY AI", "keyword": "AT HOME", "kicker": ""},
        "theme": "tech", "source": {"kind": "new_photo"},
    }
    client = FakeClient({"concepts": [concept, concept]})
    monkeypatch.setattr(thumbnail_concepts, "get_client", lambda: client)
    monkeypatch.setenv("YT_CONFIG", str(write_config(tmp_path, {"clip": "en"})))
    srt = tmp_path / "clip_EN.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:04,000\nHello there.\n", encoding="utf-8")
    context = tmp_path / "context.md"
    context.write_text("A test", encoding="utf-8")
    summary = thumbnail_concepts.run(srt, context, "My AI at home")
    sheet = Path(summary["outputs"]["markdown"]).read_text(encoding="utf-8")
    assert "Thumbnail concepts" in sheet and "Pose: hands raised" in sheet
    assert not ROMANIAN.search(sheet + client.messages[0])


def test_translate_between_any_two_languages(tmp_path, monkeypatch):
    import translate_srt

    client = FakeClient("unused")
    client.text = "[1] Bonjour"
    monkeypatch.setattr(translate_srt, "get_client", lambda: client)
    monkeypatch.setenv("YT_CONFIG", str(write_config(tmp_path, {"clip": "en"})))
    srt = tmp_path / "clip_EN.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:04,000\nHello\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["translate_srt.py", str(srt), "--to", "fr"])
    translate_srt.main()
    assert "Bonjour" in (tmp_path / "clip_EN_FR.srt").read_text(encoding="utf-8")
    assert "English subtitle lines to French" in client.messages[0]


def test_a_language_without_a_filler_list_cuts_no_filler_and_says_so(tmp_path, monkeypatch):
    import rough_cut

    monkeypatch.setenv("YT_CONFIG", str(write_config(tmp_path, {"clip": "fr"})))
    config = rough_cut.load_cut_config()
    assert config["language"] == "fr"
    assert not any(config["fillers"].values())


def test_each_language_has_its_corrections_file(tmp_path):
    from common.corrections import default_corrections_file

    base = tmp_path / "corrections.txt"
    assert default_corrections_file("ro", base) == base
    assert default_corrections_file("en", base) == tmp_path / "corrections_en.txt"
