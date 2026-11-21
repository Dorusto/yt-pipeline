import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import rough_cut  # noqa: E402


def removed(texts):
    words = [{"text": text, "start": float(i), "end": i + 0.5} for i, text in enumerate(texts)]
    return [item["detail"] for item in rough_cut.filler_removals(words, rough_cut.load_cut_config())]


def test_ok_inside_a_sentence_stays():
    assert removed(["nu", "e", "ok", "pentru", "mine"]) == []


def test_a_standalone_ok_goes():
    words = [
        {"text": "bun", "start": 0.0, "end": 0.5},
        {"text": "ok", "start": 1.2, "end": 1.7},
        {"text": "mergem", "start": 2.4, "end": 2.9},
    ]
    assert [item["detail"] for item in rough_cut.filler_removals(words, rough_cut.load_cut_config())] == ["ok"]
