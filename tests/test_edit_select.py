import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import edit_select  # noqa: E402
from common.schema import validate_or_raise  # noqa: E402

CAMERA = "camera 2026-01-01 10-00-00"
SCREEN = "2026-01-01 10-00-00.mp4"
PHONE = "IMG_20260101_100000"


def make_inputs(tmp_path):
    words = [("Bună", 1.0, 1.4), ("ziua,", 1.5, 1.9), ("acesta", 2.0, 2.4), ("e", 2.5, 2.6), ("un", 2.7, 2.8),
             ("test.", 2.9, 3.3), ("Altă", 10.0, 10.4), ("frază", 10.5, 10.9), ("aici.", 11.0, 11.4)]
    words_dir = tmp_path / "words"
    words_dir.mkdir()
    (words_dir / f"{CAMERA}_words.json").write_text(json.dumps(
        {"segments": [{"words": [{"word": w, "start": a, "end": b} for w, a, b in words]}]}), encoding="utf-8")
    windows = [("w1", 1.0, 3.3), ("w2", 5.0, 5.1), ("w3", 10.0, 11.4)]
    video = []
    for wid, a, b in windows:
        video.append({"id": wid, "clip": SCREEN, "in_s": a - 0.2, "out_s": b - 0.2})
        video.append({"id": wid, "clip": f"{CAMERA}.mp4", "in_s": a, "out_s": b})
    edit = {"schema_version": "0.1", "generated_at": "x", "brief": {"text": "rough"}, "video": video, "decisions": [],
            "sources": [{"file": SCREEN}, {"file": f"{CAMERA}.mp4"}, {"file": "other.mp4"}]}
    edit_path = tmp_path / "edit.json"
    edit_path.write_text(json.dumps(edit), encoding="utf-8")
    return edit_path, words_dir


def make_phone_inputs(tmp_path):
    words = [("Bună", 1.0, 1.4), ("ziua,", 1.5, 1.9), ("acesta", 2.0, 2.4), ("e", 2.5, 2.6), ("un", 2.7, 2.8),
             ("test.", 2.9, 3.3), ("Altă", 10.0, 10.4), ("frază", 10.5, 10.9), ("aici.", 11.0, 11.4)]
    words_dir = tmp_path / "words"
    words_dir.mkdir()
    (words_dir / f"{PHONE}_words.json").write_text(json.dumps(
        {"segments": [{"words": [{"word": w, "start": a, "end": b} for w, a, b in words]}]}), encoding="utf-8")
    windows = [("w1", 1.0, 3.3), ("w2", 5.0, 5.1), ("w3", 10.0, 11.4)]
    video = [{"id": wid, "clip": f"{PHONE}.mp4", "in_s": a, "out_s": b} for wid, a, b in windows]
    edit = {"schema_version": "0.1", "generated_at": "x", "brief": {"text": "rough"}, "video": video, "decisions": [],
            "sources": [{"file": f"{PHONE}.mp4"}]}
    edit_path = tmp_path / "edit.json"
    edit_path.write_text(json.dumps(edit), encoding="utf-8")
    return edit_path, words_dir


def run(tmp_path, spans, extra=()):
    edit_path, words_dir = make_inputs(tmp_path)
    selection = tmp_path / "selection.yaml"
    selection.write_text(json.dumps({"brief": "clip", "spans": spans}), encoding="utf-8")
    out = tmp_path / "out.json"
    code = edit_select.main([str(edit_path), str(selection), "--words-dir", str(words_dir), "--out", str(out), *extra])
    return code, out


def test_spans_keep_the_list_order_and_the_pairs(tmp_path):
    code, out = run(tmp_path, [
        {"session": CAMERA, "from": "alta fraza", "to": "aici"},
        {"session": CAMERA, "from": "acesta e", "to": "test"},
    ])
    assert code == 0
    video = json.loads(out.read_text(encoding="utf-8"))["video"]
    assert [slot["clip"] for slot in video] == [SCREEN, f"{CAMERA}.mp4"] * 2
    assert video[1]["in_s"] == 10.0 and video[3]["in_s"] == 1.95 and video[3]["out_s"] == 3.3
    assert video[2]["in_s"] == pytest.approx(1.75)
    assert video[0]["id"] == video[1]["id"] != video[2]["id"]


def test_phone_clips_without_a_screen_resolve_as_camera_sessions(tmp_path, capsys):
    edit_path, words_dir = make_phone_inputs(tmp_path)
    selection = tmp_path / "selection.yaml"
    selection.write_text(json.dumps({"brief": "clip", "spans": [
        {"session": PHONE, "from": "acesta e", "to": "test"},
    ]}), encoding="utf-8")
    out = tmp_path / "out.json"
    code = edit_select.main([str(edit_path), str(selection), "--words-dir", str(words_dir), "--out", str(out)])
    assert code == 0
    assert "not in the edit" not in capsys.readouterr().err
    video = json.loads(out.read_text(encoding="utf-8"))["video"]
    assert [slot["clip"] for slot in video] == [f"{PHONE}.mp4"]
    assert video[0]["in_s"] == 1.95 and video[0]["out_s"] == 3.3


def test_span_pads_are_applied_and_limited_by_the_neighbours(tmp_path):
    code, out = run(tmp_path, [{"session": CAMERA, "from": "acesta e", "to": "test"}])
    assert code == 0
    decisions = json.loads(out.read_text(encoding="utf-8"))["decisions"]
    assert decisions[0]["window_in_s"] == 1.95
    assert decisions[0]["window_out_s"] == 3.75


def test_span_pads_stop_at_the_next_word(tmp_path):
    words = [("acesta", 2.0, 2.4), ("e", 2.5, 2.6), ("test.", 2.9, 3.3), ("Altă", 3.4, 3.8)]
    words_dir = tmp_path / "words"
    words_dir.mkdir()
    (words_dir / f"{CAMERA}_words.json").write_text(json.dumps(
        {"segments": [{"words": [{"word": w, "start": a, "end": b} for w, a, b in words]}]}), encoding="utf-8")
    document = {"sources": [{"file": f"{CAMERA}.mp4"}]}
    session, _, out_s = edit_select.resolve_span(
        {"session": CAMERA, "from": "acesta e", "to": "test"}, 1, words_dir, {}, document,
        edit_select.DEFAULT_SPAN_PAD_IN_S, edit_select.DEFAULT_SPAN_PAD_OUT_S)
    assert session == CAMERA
    assert out_s == 3.35


def test_span_pad_stops_at_the_neighbour_and_keeps_the_full_pad_otherwise(tmp_path):
    document = {"sources": [{"file": f"{CAMERA}.mp4"}]}
    close_dir = tmp_path / "close"
    close_dir.mkdir()
    close = [("acesta", 2.0, 2.4), ("e", 2.5, 2.6), ("test.", 2.9, 3.3), ("Altă", 3.5, 3.9)]
    (close_dir / f"{CAMERA}_words.json").write_text(json.dumps(
        {"segments": [{"words": [{"word": w, "start": a, "end": b} for w, a, b in close]}]}), encoding="utf-8")
    _, _, out_s = edit_select.resolve_span(
        {"session": CAMERA, "from": "acesta e", "to": "test"}, 1, close_dir, {}, document,
        edit_select.DEFAULT_SPAN_PAD_IN_S, edit_select.DEFAULT_SPAN_PAD_OUT_S)
    assert out_s == 3.45
    distant_dir = tmp_path / "distant"
    distant_dir.mkdir()
    distant = [("acesta", 2.0, 2.4), ("e", 2.5, 2.6), ("test.", 2.9, 3.3), ("Altă", 10.0, 10.4)]
    (distant_dir / f"{CAMERA}_words.json").write_text(json.dumps(
        {"segments": [{"words": [{"word": w, "start": a, "end": b} for w, a, b in distant]}]}), encoding="utf-8")
    _, _, out_s = edit_select.resolve_span(
        {"session": CAMERA, "from": "acesta e", "to": "test"}, 1, distant_dir, {}, document,
        edit_select.DEFAULT_SPAN_PAD_IN_S, edit_select.DEFAULT_SPAN_PAD_OUT_S)
    assert out_s == 3.75


def test_span_pad_flags_override_the_defaults(tmp_path):
    code, out = run(tmp_path, [{"session": CAMERA, "from": "acesta e", "to": "test"}],
                    extra=["--span-pad-in-s", "0", "--span-pad-out-s", "0"])
    assert code == 0
    decisions = json.loads(out.read_text(encoding="utf-8"))["decisions"]
    assert decisions[0]["window_in_s"] == 2.0
    assert decisions[0]["window_out_s"] == 3.3


def test_span_pad_never_leaves_the_clip(tmp_path):
    words = [("Bună", 0.1, 0.5), ("ziua", 0.6, 1.0), ("test.", 3.0, 3.4)]
    words_dir = tmp_path / "words"
    words_dir.mkdir()
    (words_dir / f"{CAMERA}_words.json").write_text(json.dumps(
        {"segments": [{"words": [{"word": w, "start": a, "end": b} for w, a, b in words]}]}), encoding="utf-8")
    document = {"sources": [{"file": f"{CAMERA}.mp4", "duration_s": 3.5}]}
    _, in_s, _ = edit_select.resolve_span(
        {"session": CAMERA, "from": "buna", "to": "ziua"}, 1, words_dir, {}, document,
        edit_select.DEFAULT_SPAN_PAD_IN_S, edit_select.DEFAULT_SPAN_PAD_OUT_S)
    assert in_s == 0.0
    _, _, out_s = edit_select.resolve_span(
        {"session": CAMERA, "from": "test", "to": "test"}, 2, words_dir, {}, document,
        edit_select.DEFAULT_SPAN_PAD_IN_S, edit_select.DEFAULT_SPAN_PAD_OUT_S)
    assert out_s == 3.5


def test_short_pieces_and_unused_sources_are_dropped(tmp_path):
    code, out = run(tmp_path, [{"session": CAMERA, "in_s": 0, "out_s": 20}])
    assert code == 0
    document = json.loads(out.read_text(encoding="utf-8"))
    assert {slot["id"] for slot in document["video"]} == {"s001p001", "s001p002"}
    assert {source["file"] for source in document["sources"]} == {SCREEN, f"{CAMERA}.mp4"}


def test_words_not_found_write_nothing(tmp_path, capsys):
    code, out = run(tmp_path, [{"session": CAMERA, "from": "nu exista", "to": "test"}])
    assert code == 2
    assert not out.exists()
    assert "nu exista" in capsys.readouterr().err


def test_at_skips_an_earlier_take(tmp_path):
    code, out = run(tmp_path, [{"session": CAMERA, "at": "00:20", "from": "alta", "to": "aici"}])
    assert code == 2
    assert not out.exists()


def test_a_hyphenated_word_split_by_whisper_still_matches():
    words = [{"token": token, "start": float(i), "end": i + 0.5} for i, token in enumerate(["tot", "brain", "ul", "meu"])]
    tokens = edit_select.phrase_tokens("tot brain-ul meu")
    assert edit_select.find_phrase(words, tokens, 0.0) == (0, 3)


def test_view_camera_leaves_the_screen_out_of_the_span(tmp_path):
    code, out = run(tmp_path, [{"session": CAMERA, "view": "camera", "from": "acesta e", "to": "test"}])
    assert code == 0
    video = json.loads(out.read_text(encoding="utf-8"))["video"]
    assert [slot["clip"] for slot in video] == [f"{CAMERA}.mp4"]


def test_raw_keeps_what_the_rough_cut_removed(tmp_path):
    code, out = run(tmp_path, [{"session": CAMERA, "raw": True, "in_s": 2.0, "out_s": 11.0}])
    assert code == 0
    video = json.loads(out.read_text(encoding="utf-8"))["video"]
    assert [(slot["in_s"], slot["out_s"]) for slot in video] == [
        (pytest.approx(1.8), pytest.approx(10.8)),
        (pytest.approx(2.0), pytest.approx(11.0)),
    ]


def test_length_check_reports_under_within_and_over():
    target = {"min": 10.0, "max": 15.0, "hard_max": 18.0}
    assert edit_select.length_check(5 * 60, target)["status"] == "under"
    assert edit_select.length_check(12 * 60, target)["status"] == "within"
    assert edit_select.length_check(16 * 60, target)["status"] == "over"
    assert edit_select.length_check(19 * 60, target)["status"] == "over_hard"


def test_length_check_is_off_without_a_target():
    assert edit_select.length_check(600, {"min": None, "max": None, "hard_max": None}) is None


def test_target_minutes_read_from_config_and_cli_wins():
    from common.config import edit_target_minutes

    config = {"edit": {"target_minutes": {"min": 10, "max": 15, "hard_max": 18}}}
    assert edit_target_minutes(config=config) == {"min": 10.0, "max": 15.0, "hard_max": 18.0}
    assert edit_target_minutes(cli_max=12, config=config)["max"] == 12.0
    assert edit_target_minutes(config={}) == {"min": None, "max": None, "hard_max": None}


@pytest.mark.parametrize(
    "value",
    [{"min": 20, "max": 15}, {"max": 15, "hard_max": 12}, {"max": -1}, {"unknown": 3}, "ten", {"max": True}],
)
def test_target_minutes_validation_rejects_bad_values(value):
    from common.config import ConfigError, _validate_target_minutes

    with pytest.raises(ConfigError):
        _validate_target_minutes(value)


def test_chapters_written_from_span_fields(tmp_path, capsys):
    code, out = run(tmp_path, [
        {"session": CAMERA, "from": "Bună ziua", "to": "test.", "chapter": "Intro"},
        {"session": CAMERA, "from": "Altă frază", "to": "aici.", "chapter": "Demo"},
    ], extra=["--json"])
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["chapters_out"] == str(out.parent / "chapters.json")
    assert [chapter["title"] for chapter in summary["chapters"]] == ["Intro", "Demo"]
    document = json.loads((out.parent / "chapters.json").read_text(encoding="utf-8"))
    validate_or_raise(document, "chapters")
    assert document["tool"] == "scripts/edit_select.py"
    assert document["chapters"][0]["start_s"] == 0.0
    assert document["chapters"][1]["start_s"] == pytest.approx(2.3)


def test_same_chapter_title_is_one_chapter(tmp_path):
    code, out = run(tmp_path, [
        {"session": CAMERA, "from": "Bună ziua", "to": "test.", "chapter": "Intro"},
        {"session": CAMERA, "from": "Altă frază", "to": "aici.", "chapter": "Intro"},
    ])
    assert code == 0
    document = json.loads((out.parent / "chapters.json").read_text(encoding="utf-8"))
    assert document["chapters"] == [{"start_s": 0.0, "title": "Intro"}]


def test_chapter_on_a_later_span_starts_there(tmp_path):
    code, out = run(tmp_path, [
        {"session": CAMERA, "from": "Bună ziua", "to": "test."},
        {"session": CAMERA, "from": "Altă frază", "to": "aici.", "chapter": "Demo"},
    ])
    assert code == 0
    document = json.loads((out.parent / "chapters.json").read_text(encoding="utf-8"))
    assert document["chapters"][0]["title"] == "Demo"
    assert document["chapters"][0]["start_s"] == pytest.approx(2.3)


def test_no_chapter_fields_no_chapters_file(tmp_path, capsys):
    code, out = run(tmp_path, [{"session": CAMERA, "from": "Bună ziua", "to": "test."}],
                    extra=["--json"])
    assert code == 0
    assert not (out.parent / "chapters.json").exists()
    summary = json.loads(capsys.readouterr().out)
    assert summary["chapters"] is None and summary["chapters_out"] is None


def test_chapters_out_flag(tmp_path):
    target = tmp_path / "elsewhere" / "chapters.json"
    code, out = run(tmp_path, [{"session": CAMERA, "from": "Bună ziua", "to": "test.", "chapter": "Intro"}],
                    extra=["--chapters-out", str(target)])
    assert code == 0
    assert target.is_file()
    assert not (out.parent / "chapters.json").exists()


def test_chapter_title_too_long_is_exit_2(tmp_path):
    code, out = run(tmp_path, [{"session": CAMERA, "from": "Bună ziua", "to": "test.", "chapter": "x" * 41}])
    assert code == 2
    assert not out.exists()
    assert not (out.parent / "chapters.json").exists()


def test_dry_run_writes_no_chapters(tmp_path):
    code, out = run(tmp_path, [{"session": CAMERA, "from": "Bună ziua", "to": "test.", "chapter": "Intro"}],
                    extra=["--dry-run"])
    assert code == 0
    assert not out.exists()
    assert not (out.parent / "chapters.json").exists()
