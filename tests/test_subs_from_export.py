import json
from pathlib import Path

import pytest
import yaml

import subs_from_export as sfe

CONFIG = {
    "models": {"coder": "x"},
    "llm_budget_usd": 1.0,
    "llm_backend": "mock",
}

SEGMENTS = [
    {
        "id": 0,
        "start": 0.0,
        "end": 2.2,
        "text": "Astăzi mergem la munte.",
        "words": [
            {"word": "Astăzi", "start": 0.0, "end": 0.6, "probability": 0.9},
            {"word": "mergem", "start": 0.7, "end": 1.2, "probability": 0.9},
            {"word": "la", "start": 1.3, "end": 1.5, "probability": 0.9},
            {"word": "munte.", "start": 1.6, "end": 2.2, "probability": 0.9},
        ],
    },
    {
        "id": 1,
        "start": 3.0,
        "end": 3.5,
        "text": "Muzica",
        "words": [{"word": "Muzica", "start": 3.0, "end": 3.5, "probability": 0.9}],
    },
    {
        "id": 2,
        "start": 4.0,
        "end": 7.9,
        "text": "Vă mulțumim pentru vizionare Vă mulțumim pentru vizionare",
        "words": [
            {"word": "Vă", "start": 4.0, "end": 4.2, "probability": 0.9},
            {"word": "mulțumim", "start": 4.3, "end": 4.8, "probability": 0.9},
            {"word": "pentru", "start": 4.9, "end": 5.2, "probability": 0.9},
            {"word": "vizionare", "start": 5.3, "end": 5.9, "probability": 0.9},
            {"word": "Vă", "start": 6.0, "end": 6.2, "probability": 0.9},
            {"word": "mulțumim", "start": 6.3, "end": 6.8, "probability": 0.9},
            {"word": "pentru", "start": 6.9, "end": 7.2, "probability": 0.9},
            {"word": "vizionare", "start": 7.3, "end": 7.9, "probability": 0.9},
        ],
    },
    {
        "id": 3,
        "start": 8.0,
        "end": 10.3,
        "text": "Aici rămânem peste noapte.",
        "words": [
            {"word": "Aici", "start": 8.0, "end": 8.4, "probability": 0.9},
            {"word": "rămânem", "start": 8.5, "end": 9.1, "probability": 0.9},
            {"word": "peste", "start": 9.2, "end": 9.6, "probability": 0.9},
            {"word": "noapte.", "start": 9.7, "end": 10.3, "probability": 0.9},
        ],
    },
]

EXPECTED_WORDS = [
    {"word": "Astăzi", "start": 0.0, "end": 0.6},
    {"word": "mergem", "start": 0.7, "end": 1.2},
    {"word": "la", "start": 1.3, "end": 1.5},
    {"word": "munte.", "start": 1.6, "end": 2.2},
    {"word": "Aici", "start": 8.0, "end": 8.4},
    {"word": "rămânem", "start": 8.5, "end": 9.1},
    {"word": "noapte.", "start": 9.7, "end": 10.3},
]

EXPECTED_SRT = (
    "1\n00:00:00,000 --> 00:00:02,200\nAstăzi mergem la munte.\n\n"
    "2\n00:00:08,000 --> 00:00:10,300\nAici rămânem noapte.\n"
)


@pytest.fixture(autouse=True)
def synthetic_config(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(CONFIG), encoding="utf-8")
    monkeypatch.setenv("YT_CONFIG", str(path))
    return path


def write_result(path, segments=None):
    path.write_text(
        json.dumps({"text": "x", "language": "ro", "segments": segments or SEGMENTS}),
        encoding="utf-8",
    )
    return path


def run_tool(argv, capsys):
    rc = sfe.main(argv)
    captured = capsys.readouterr()
    summary = json.loads(captured.out) if captured.out.strip() else None
    return rc, summary, captured.err


def test_json_input_writes_the_kept_words(tmp_path, capsys):
    result = write_result(tmp_path / "export_words.json")
    out = tmp_path / "out"
    rc, summary, err = run_tool(
        [str(result), "--out-dir", str(out), "--drop-range", "9.0-10.0", "--json"], capsys
    )
    assert rc == 0
    assert err == ""
    assert summary["ok"] is True
    assert summary["source"] == "json"
    assert summary["segments"] == 4
    assert summary["segments_dropped"] == {"stock_phrase": 1, "loop": 1}
    assert summary["words_kept"] == 7
    assert summary["words_dropped"] == {"stock_phrase": 1, "loop": 8, "drop_range": 1}
    assert summary["cues"] == 2
    assert summary["llm_cost_usd"] == 0.0
    assert summary["wall_time_s"] >= 0.0
    assert Path(summary["outputs"]["srt"]) == out / "export_RO.srt"
    assert Path(summary["outputs"]["words_json"]) == out / "export_words.json"
    words = json.loads((out / "export_words.json").read_text(encoding="utf-8"))
    assert words == EXPECTED_WORDS
    assert (out / "export_RO.srt").read_text(encoding="utf-8") == EXPECTED_SRT


def test_dropped_words_are_not_in_the_outputs(tmp_path, capsys):
    result = write_result(tmp_path / "result.json")
    out = tmp_path / "out"
    rc, _, _ = run_tool(
        [str(result), "--out-dir", str(out), "--drop-range", "9.0-10.0", "--json"], capsys
    )
    assert rc == 0
    words = json.loads((out / "result_words.json").read_text(encoding="utf-8"))
    kept = [word["word"] for word in words]
    assert "Muzica" not in kept
    assert "mulțumim" not in kept
    assert "peste" not in kept
    srt = (out / "result_RO.srt").read_text(encoding="utf-8")
    assert "Muzica" not in srt
    assert "mulțumim" not in srt
    assert "peste" not in srt


def test_mock_backend_writes_outputs(tmp_path, capsys):
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"stand-in media for the mock backend")
    out = tmp_path / "out"
    rc, summary, _ = run_tool(
        [str(media), "--backend", "mock", "--out-dir", str(out), "--json"], capsys
    )
    assert rc == 0
    assert summary["source"] == "mock"
    assert summary["segments"] == 1
    assert summary["words_kept"] == 8
    assert summary["words_dropped"] == {"stock_phrase": 0, "loop": 0, "drop_range": 0}
    assert (out / "clip_RO.srt").is_file()
    assert (out / "clip_words.json").is_file()


def test_stock_phrases_file_drops_a_matching_segment(tmp_path, capsys):
    segments = [
        {
            "id": 0,
            "start": 0.0,
            "end": 1.5,
            "text": "Ne vedem curând",
            "words": [
                {"word": "Ne", "start": 0.0, "end": 0.3, "probability": 0.9},
                {"word": "vedem", "start": 0.4, "end": 0.9, "probability": 0.9},
                {"word": "curând", "start": 1.0, "end": 1.5, "probability": 0.9},
            ],
        },
        {
            "id": 1,
            "start": 2.0,
            "end": 3.0,
            "text": "Pe mâine",
            "words": [
                {"word": "Pe", "start": 2.0, "end": 2.3, "probability": 0.9},
                {"word": "mâine", "start": 2.4, "end": 3.0, "probability": 0.9},
            ],
        },
    ]
    result = write_result(tmp_path / "result.json", segments)
    phrases = tmp_path / "phrases.txt"
    phrases.write_text("# extra\n\nNe vedem curând\n", encoding="utf-8")
    out = tmp_path / "out"
    rc, summary, _ = run_tool(
        [str(result), "--stock-phrases", str(phrases), "--out-dir", str(out), "--json"], capsys
    )
    assert rc == 0
    assert summary["segments_dropped"] == {"stock_phrase": 1, "loop": 0}
    assert summary["words_dropped"]["stock_phrase"] == 3
    words = json.loads((out / "result_words.json").read_text(encoding="utf-8"))
    assert [word["word"] for word in words] == ["Pe", "mâine"]


def test_config_stock_phrases_drop_a_matching_segment(tmp_path, capsys, monkeypatch):
    config_path = tmp_path / "config.yaml"
    data = dict(CONFIG)
    data["subs"] = {"stock_phrases": ["Pe mâine"]}
    config_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    monkeypatch.setenv("YT_CONFIG", str(config_path))
    segments = [
        {
            "id": 0,
            "start": 0.0,
            "end": 1.0,
            "text": "Pe mâine",
            "words": [
                {"word": "Pe", "start": 0.0, "end": 0.3, "probability": 0.9},
                {"word": "mâine", "start": 0.4, "end": 1.0, "probability": 0.9},
            ],
        },
    ]
    result = write_result(tmp_path / "result.json", segments)
    rc, summary, _ = run_tool(
        [str(result), "--out-dir", str(tmp_path / "out"), "--json"], capsys
    )
    assert rc == 0
    assert summary["segments_dropped"] == {"stock_phrase": 1, "loop": 0}
    assert summary["words_kept"] == 0


@pytest.mark.parametrize("value", ["12-12", "abc"])
def test_bad_drop_range_is_a_usage_error(tmp_path, capsys, value):
    result = write_result(tmp_path / "result.json")
    rc, summary, err = run_tool(
        [str(result), "--drop-range", value, "--out-dir", str(tmp_path / "out"), "--json"],
        capsys,
    )
    assert rc == 2
    assert summary["ok"] is False
    assert summary["exit_code"] == 2
    assert "--drop-range" in err
    assert not (tmp_path / "out").exists()


def test_missing_input_is_a_usage_error(tmp_path, capsys):
    rc, summary, err = run_tool(
        [str(tmp_path / "nope.json"), "--out-dir", str(tmp_path / "out"), "--json"], capsys
    )
    assert rc == 2
    assert summary["exit_code"] == 2
    assert "nope.json" in err
    assert not (tmp_path / "out").exists()


def test_invalid_json_is_a_usage_error(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text("not json", encoding="utf-8")
    rc, summary, err = run_tool([str(bad), "--json"], capsys)
    assert rc == 2
    assert summary["exit_code"] == 2
    assert "not valid JSON" in err


def test_json_without_segments_is_a_usage_error(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"text": "x"}), encoding="utf-8")
    rc, summary, err = run_tool([str(bad), "--json"], capsys)
    assert rc == 2
    assert summary["exit_code"] == 2
    assert "segments" in err


def test_unknown_backend_is_a_usage_error(tmp_path, capsys):
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"x")
    rc, summary, err = run_tool(
        [str(media), "--backend", "bogus", "--out-dir", str(tmp_path / "out"), "--json"], capsys
    )
    assert rc == 2
    assert summary["exit_code"] == 2
    assert "bogus" in err and "mock" in err


def test_missing_stock_phrases_file_is_a_usage_error(tmp_path, capsys):
    result = write_result(tmp_path / "result.json")
    rc, summary, err = run_tool(
        [str(result), "--stock-phrases", str(tmp_path / "nope.txt"), "--json"], capsys
    )
    assert rc == 2
    assert summary["exit_code"] == 2
    assert "--stock-phrases" in err


def test_loop_share_uses_the_highest_of_the_three_sizes():
    repeated = ["va", "multumim", "pentru", "vizionare"] * 2
    assert sfe.is_loop(repeated) is True
    assert sfe.is_loop(["unu", "doi", "trei"]) is False
    assert sfe.is_loop(["unu", "doi", "trei", "patru"]) is False


def test_stock_phrase_covers_every_word_or_the_segment_is_kept():
    phrases = sfe.stock_phrase_tokens(["muzica", "nu uita sa te abonezi"])
    assert sfe.is_stock_phrase(["muzica"], phrases) is True
    assert sfe.is_stock_phrase(["nu", "uita", "sa", "te", "abonezi"], phrases) is True
    assert sfe.is_stock_phrase(
        ["nu", "uita", "sa", "te", "abonezi", "daca", "iti", "place"], phrases
    ) is False


def test_a_repeated_stock_phrase_is_reported_as_a_loop(tmp_path, capsys):
    segments = [
        {
            "id": 0,
            "start": 0.0,
            "end": 3.5,
            "text": "Muzica Muzica Muzica Muzica",
            "words": [
                {"word": "Muzica", "start": 0.0, "end": 0.5, "probability": 0.9},
                {"word": "Muzica", "start": 1.0, "end": 1.5, "probability": 0.9},
                {"word": "Muzica", "start": 2.0, "end": 2.5, "probability": 0.9},
                {"word": "Muzica", "start": 3.0, "end": 3.5, "probability": 0.9},
            ],
        },
    ]
    result = write_result(tmp_path / "result.json", segments)
    rc, summary, _ = run_tool(
        [str(result), "--out-dir", str(tmp_path / "out"), "--json"], capsys
    )
    assert rc == 0
    assert summary["segments_dropped"] == {"stock_phrase": 0, "loop": 1}
    assert summary["words_dropped"]["loop"] == 4


def test_name_overrides_the_input_stem(tmp_path, capsys):
    result = write_result(tmp_path / "result.json")
    out = tmp_path / "out"
    rc, _, _ = run_tool(
        [str(result), "--out-dir", str(out), "--name", "final", "--json"], capsys
    )
    assert rc == 0
    assert (out / "final_RO.srt").is_file()
    assert (out / "final_words.json").is_file()


def test_out_dir_defaults_to_the_input_parent(tmp_path, capsys):
    result = write_result(tmp_path / "result.json")
    rc, summary, _ = run_tool([str(result), "--json"], capsys)
    assert rc == 0
    assert Path(summary["outputs"]["srt"]) == tmp_path / "result_RO.srt"
    assert Path(summary["outputs"]["words_json"]) == tmp_path / "result_words.json"


def test_output_onto_the_input_is_refused(tmp_path, capsys):
    result = write_result(tmp_path / "clip_words.json")
    before = result.read_bytes()
    rc, summary, err = run_tool([str(result), "--json"], capsys)
    assert rc == 2
    assert summary["exit_code"] == 2
    assert "--out-dir" in err or "--name" in err
    assert result.read_bytes() == before


def test_human_mode_prints_one_written_line(tmp_path, capsys):
    result = write_result(tmp_path / "result.json")
    rc = sfe.main([str(result), "--out-dir", str(tmp_path / "out")])
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.out.startswith("written: ")
    assert captured.out.count("\n") == 1
