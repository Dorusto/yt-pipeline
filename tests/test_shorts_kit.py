import json
import os

import pytest

import shorts_kit
from common.exit_codes import EXIT_OK, EXIT_USAGE

URL = "https://example.com/watch?v=abc"


def candidate(rank, **extra):
    return {
        "rank": rank,
        "start_s": 60.0 * rank,
        "end_s": 60.0 * rank + 30.0,
        "duration_s": 30.0,
        "score": 50,
        "hook": 50,
        "payoff": 50,
        "reason": "ok",
        "title": f"Titlu {rank}",
        "description": f"Prima {rank}. A doua {rank}.",
        **extra,
    }


def full(rank):
    return candidate(rank, hashtags=["grădină", "roșii"], pinned_comment=f"Întrebarea {rank}?")


def setup(tmp_path, candidates, files, metadata=None):
    path = tmp_path / "shorts_candidates.json"
    path.write_text(
        json.dumps({"schema_version": "0.2", "generated_at": "x", "tool": "t", "candidates": candidates}),
        encoding="utf-8",
    )
    shorts = tmp_path / "shorts"
    shorts.mkdir()
    for name in files:
        (shorts / name).write_bytes(b"x")
    argv = [
        "--candidates", str(path), "--shorts-dir", str(shorts),
        "--main-url", URL, "--start-date", "2027-01-30",
    ]
    if metadata is not None:
        meta = tmp_path / "metadata.json"
        meta.write_text(json.dumps(metadata), encoding="utf-8")
        argv += ["--metadata", str(meta)]
    return argv, shorts / "shorts.md"


def test_sheet_has_all_fields_and_dates_cross_the_month(tmp_path):
    argv, sheet = setup(tmp_path, [full(2), full(1)], ["Short1-short1.mp4", "Short2-short2.mp4"])
    assert shorts_kit.main(argv) == EXIT_OK
    text = sheet.read_text(encoding="utf-8")
    assert f"Main video: {URL}" in text
    assert text.count("time zone set in YouTube Studio") == 1
    first = text.index("## Short1-short1.mp4 — Saturday 2027-01-30, 18:00")
    second = text.index("## Short2-short2.mp4 — Monday 2027-02-01, 18:00")
    assert first < second
    assert "Title:\n\n```\nTitlu 1\n```" in text
    assert f"```\nPrima 1. A doua 1.\n\n{URL}\n\n#Shorts #grădină #roșii\n```" in text
    assert "Tags:\n\n```\ngrădină, roșii\n```" in text
    assert "Pinned comment:\n\n```\nÎntrebarea 1?\n```" in text
    for step in ("Upload `Short1-short1.mp4`", "not made for kids", "video language",
                 "Related video", "Content ID", "Schedule for", "pin it"):
        assert step in text
    assert list(sheet.parent.glob("*.tmp")) == []


def test_rank_1_does_not_match_short10(tmp_path, capsys):
    argv, sheet = setup(tmp_path, [full(1), full(10)], ["Short1-short10.mp4"])
    assert shorts_kit.main(argv + ["--json"]) == EXIT_OK
    summary = json.loads(capsys.readouterr().out)
    assert [item["file"] for item in summary["shorts"]] == ["Short1-short10.mp4"]
    assert summary["shorts"][0]["title"] == "Titlu 10"
    assert any(warning.startswith("candidate 1: no rendered file") for warning in summary["warnings"])
    assert "Titlu 1\n" not in sheet.read_text(encoding="utf-8")


def test_newest_of_two_files_for_one_rank(tmp_path, capsys):
    argv, sheet = setup(tmp_path, [full(1)], ["Short1-short1.mp4", "Short2-short1.mp4"])
    os.utime(sheet.parent / "Short1-short1.mp4", (1, 1))
    assert shorts_kit.main(argv + ["--json"]) == EXIT_OK
    summary = json.loads(capsys.readouterr().out)
    assert summary["shorts"][0]["file"] == "Short2-short1.mp4"
    assert len(summary["warnings"]) == 1


def test_no_matching_file_exit_2(tmp_path):
    argv, sheet = setup(tmp_path, [full(1)], ["Short1-short10.mp4", "Short1-short1.mp4.bak"])
    assert shorts_kit.main(argv) == EXIT_USAGE
    assert not sheet.exists()


def test_fallback_to_metadata(tmp_path, capsys):
    metadata = {
        "tags": ["shorts", "home garden", "Home  Garden!", "compost", "sfaturi de grădină", "soil", "extra"],
        "pinned_comment": "Main question?",
    }
    argv, sheet = setup(tmp_path, [candidate(1)], ["Short1-short1.mp4"], metadata)
    assert shorts_kit.main(argv + ["--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["warnings"] == []
    text = sheet.read_text(encoding="utf-8")
    assert "#Shorts #HomeGarden #compost #SfaturiDeGrădină #soil\n" in text
    assert "```\nMain question?\n```" in text
    assert ", ".join(metadata["tags"]) in text


def test_no_metadata_and_no_fields(tmp_path, capsys):
    argv, sheet = setup(tmp_path, [candidate(1)], ["Short1-short1.mp4"])
    assert shorts_kit.main(argv) == EXIT_OK
    text = sheet.read_text(encoding="utf-8")
    assert f"{URL}\n\n#Shorts\n```" in text
    assert "Write the pinned comment by hand." in text
    assert "Tags:" not in text
    out = capsys.readouterr().out
    assert "warning: candidate 1: no hashtags" in out
    assert "warning: candidate 1: no pinned comment" in out


def test_no_overwrite_without_force(tmp_path, capsys):
    argv, sheet = setup(tmp_path, [full(1)], ["Short1-short1.mp4"])
    sheet.write_text("edited by hand", encoding="utf-8")
    assert shorts_kit.main(argv + ["--json"]) == EXIT_USAGE
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert sheet.read_text(encoding="utf-8") == "edited by hand"
    assert shorts_kit.main(argv + ["--force"]) == EXIT_OK
    assert sheet.read_text(encoding="utf-8").startswith("# Shorts publishing sheet")


@pytest.mark.parametrize("extra", [
    ["--start-date", "2027-02-30"],
    ["--start-date", "20270130"],
    ["--start-date", "9999-12-31"],
    ["--time", "24:00"],
    ["--time", "18h"],
    ["--main-url", "ftp://example.com/x"],
    ["--main-url", "example.com/x"],
    ["--main-url", "https://"],
    ["--every-days", "0"],
])
def test_bad_arguments_exit_2(tmp_path, extra):
    argv, sheet = setup(tmp_path, [full(1), full(2)], ["Short1-short1.mp4", "Short2-short2.mp4"])
    assert shorts_kit.main(argv + extra) == EXIT_USAGE
    assert not sheet.exists()


def test_bad_input_files_exit_2(tmp_path):
    argv, sheet = setup(tmp_path, [full(1)], ["Short1-short1.mp4"])
    assert shorts_kit.main(argv + ["--metadata", str(tmp_path / "none.json")]) == EXIT_USAGE
    assert shorts_kit.main(argv + ["--candidates", str(tmp_path / "none.json")]) == EXIT_USAGE
    assert shorts_kit.main(argv + ["--shorts-dir", str(tmp_path / "none")]) == EXIT_USAGE
    assert not sheet.exists()


def test_json_summary(tmp_path, capsys):
    argv, sheet = setup(tmp_path, [full(1), full(2)], ["Short1-short1.mp4", "Short2-short2.mp4"])
    assert shorts_kit.main(argv + ["--time", "9:05", "--every-days", "3", "--json"]) == EXIT_OK
    summary = json.loads(capsys.readouterr().out)
    assert summary["ok"] is True
    assert summary["output"] == str(sheet)
    assert summary["shorts"] == [
        {"file": "Short1-short1.mp4", "title": "Titlu 1", "publish_at": "2027-01-30T09:05"},
        {"file": "Short2-short2.mp4", "title": "Titlu 2", "publish_at": "2027-02-02T09:05"},
    ]
    assert summary["warnings"] == []
    assert summary["llm_cost_usd"] == 0.0
    assert "wall_time_s" in summary
