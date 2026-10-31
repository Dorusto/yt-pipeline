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
    assert removed(["bun", "ok", "mergem"]) == ["ok"]
