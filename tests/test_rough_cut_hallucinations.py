import json
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import rough_cut as rc  # noqa: E402


def word(text, start, end):
    return {"text": text, "start": start, "end": end}


def segment(index, text, words, no_speech_prob=None, avg_logprob=None):
    return {
        "index": index,
        "text": text,
        "no_speech_prob": no_speech_prob,
        "avg_logprob": avg_logprob,
        "words": words,
    }


def removals(segments, config=None):
    return rc.hallucination_removals(segments, config or rc.load_cut_config(), [], "cam.mp4")


def test_normalise_text_drops_diacritics_and_punctuation():
    assert rc.normalise_text("Să vă mulțumim pentru vizionare!") == "sa va multumim pentru vizionare"


def test_stock_phrase_is_dropped():
    spans = removals([segment(0, "Muzica", [word("Muzica", 1.0, 1.5)])])
    assert spans == [{"start": 1.0, "end": 1.5, "kind": "hallucination", "detail": "muzica"}]


def test_other_script_is_dropped():
    spans = removals([segment(0, "привет", [word("привет", 2.0, 2.5)])])
    assert [span["detail"] for span in spans] == ["other script"]


def test_no_speech_metadata_is_dropped():
    spans = removals([
        segment(0, "ceva", [word("ceva", 3.0, 3.5)], no_speech_prob=0.9, avg_logprob=-1.5),
    ])
    assert [span["detail"] for span in spans] == ["no speech"]


def test_real_speech_is_kept():
    segments = [
        segment(0, "Bună ziua tuturor.", [
            word("Bună", 0.0, 0.4), word("ziua", 0.5, 0.9), word("tuturor.", 1.0, 1.4),
        ]),
        segment(1, "îmi place muzica", [
            word("îmi", 2.0, 2.3), word("place", 2.4, 2.7), word("muzica", 2.8, 3.2),
        ]),
        segment(2, "ceva", [word("ceva", 4.0, 4.5)], no_speech_prob=0.1, avg_logprob=-1.5),
        segment(3, "altceva", [word("altceva", 5.0, 5.5)]),
    ]
    assert removals(segments) == []


def test_segment_without_words_is_skipped():
    assert removals([segment(0, "Muzica", [])]) == []


def test_custom_hallucination_list_is_used():
    config = rc.load_cut_config()
    config["hallucinations"] = ["Pauză de publicitate"]
    spans = removals([
        segment(0, "Pauză de publicitate!", [
            word("Pauză", 0.0, 0.5), word("de", 0.6, 0.8), word("publicitate!", 0.9, 1.3),
        ]),
    ], config)
    assert [span["detail"] for span in spans] == ["pauza de publicitate"]


def test_load_segments_reads_metadata_and_words(tmp_path):
    path = tmp_path / "words.json"
    path.write_text(json.dumps({"segments": [
        {"id": 0, "text": "Muzica", "no_speech_prob": 0.9, "avg_logprob": -1.5,
         "words": [{"word": "Muzica", "start": 1.0, "end": 1.5}]},
        {"id": 1, "text": "", "words": []},
    ]}), encoding="utf-8")
    segments = rc.load_segments(path)
    assert segments[0] == {
        "index": 0,
        "text": "Muzica",
        "no_speech_prob": 0.9,
        "avg_logprob": -1.5,
        "words": [{"text": "Muzica", "start": 1.0, "end": 1.5}],
    }
    assert segments[1]["index"] == 1
    assert segments[1]["no_speech_prob"] is None
    assert segments[1]["avg_logprob"] is None
    assert segments[1]["words"] == []


def test_load_words_is_flat_and_sorted(tmp_path):
    path = tmp_path / "words.json"
    path.write_text(json.dumps({"segments": [
        {"text": "b", "words": [{"word": "b", "start": 2.0, "end": 2.5}]},
        {"text": "a", "words": [{"word": "a", "start": 1.0, "end": 1.5}]},
    ]}), encoding="utf-8")
    assert rc.load_words(path) == [
        {"text": "a", "start": 1.0, "end": 1.5},
        {"text": "b", "start": 2.0, "end": 2.5},
    ]


def test_main_drops_hallucination_end_to_end(tmp_path, capsys):
    words_path = tmp_path / "words.json"
    words_path.write_text(json.dumps({"segments": [
        {
            "id": 0, "start": 0.0, "end": 1.4, "text": "Bună ziua tuturor.",
            "no_speech_prob": 0.01, "avg_logprob": -0.2,
            "words": [
                {"word": "Bună", "start": 0.0, "end": 0.4},
                {"word": "ziua", "start": 0.5, "end": 0.9},
                {"word": "tuturor.", "start": 1.0, "end": 1.4},
            ],
        },
        {
            "id": 1, "start": 5.0, "end": 5.6, "text": "Muzica",
            "no_speech_prob": 0.9, "avg_logprob": -1.5,
            "words": [{"word": "Muzica", "start": 5.0, "end": 5.6}],
        },
    ]}), encoding="utf-8")
    sessions_path = tmp_path / "sessions.yaml"
    sessions_path.write_text(yaml.safe_dump({"sessions": [
        {"camera": "/rec/cam.mp4", "words": str(words_path)}
    ]}), encoding="utf-8")
    out = tmp_path / "edit.json"
    code = rc.main([str(sessions_path), "--out", str(out), "--json"])
    captured = capsys.readouterr()
    assert code == 0
    summary = json.loads(captured.out)
    assert summary["cuts"]["hallucination"] == 1
    assert any("dropped 1 hallucination segment(s)" in warning for warning in summary["warnings"])
    edit = json.loads(out.read_text(encoding="utf-8"))
    rejected = [decision for decision in edit["decisions"] if decision["status"] == "rejected"]
    assert any(decision["reason"] == "hallucination 'muzica'" for decision in rejected)
    for slot in edit["video"]:
        assert not (slot["in_s"] <= 5.0 and slot["out_s"] >= 5.6)


def test_pause_handles_are_computed_on_the_words_that_survive_the_other_cuts(tmp_path, capsys):
    words_path = tmp_path / "words.json"
    words_path.write_text(json.dumps({"segments": [
        {
            "id": 0, "start": 0.0, "end": 4.9, "text": "Bună lume Salut nou",
            "no_speech_prob": 0.01, "avg_logprob": -0.2,
            "words": [
                {"word": "Bună", "start": 0.0, "end": 0.4},
                {"word": "lume", "start": 0.5, "end": 0.9},
                {"word": "Salut", "start": 4.0, "end": 4.4},
                {"word": "nou", "start": 4.5, "end": 4.9},
            ],
        },
        {
            "id": 1, "start": 2.0, "end": 2.5, "text": "Muzica",
            "no_speech_prob": 0.9, "avg_logprob": -1.5,
            "words": [{"word": "Muzica", "start": 2.0, "end": 2.5}],
        },
    ]}), encoding="utf-8")
    sessions_path = tmp_path / "sessions.yaml"
    sessions_path.write_text(yaml.safe_dump({"sessions": [
        {"camera": "/rec/cam.mp4", "words": str(words_path)}
    ]}), encoding="utf-8")
    out = tmp_path / "edit.json"
    code = rc.main([str(sessions_path), "--out", str(out), "--json"])
    captured = capsys.readouterr()
    assert code == 0
    summary = json.loads(captured.out)
    assert summary["cuts"]["hallucination"] == 1
    edit = json.loads(out.read_text(encoding="utf-8"))
    windows = [(slot["in_s"], slot["out_s"]) for slot in edit["video"]]
    assert windows == [(0.0, 1.2), (3.7, 5.2)]
    kept = [(0.0, 0.4), (0.5, 0.9), (4.0, 4.4), (4.5, 4.9)]
    for start, end in windows:
        if end - start < 0.3:
            assert any(
                start <= (word_start + word_end) / 2 < end
                for word_start, word_end in kept
            ), f"window ({start}, {end}) has no kept word"
