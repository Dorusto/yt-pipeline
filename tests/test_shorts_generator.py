import io
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pysubs2
import pytest

import shorts_generator as sg
from common.exit_codes import EXIT_OK, EXIT_ATTENTION, EXIT_USAGE, EXIT_RUNTIME

CANDIDATES = {
    "schema_version": "0.1",
    "generated_at": "2026-10-21T00:00:00+00:00",
    "tool": "scripts/shorts_rank.py",
    "candidates": [
        {
            "rank": 1,
            "start_s": 1.5,
            "end_s": 25.0,
            "duration_s": 23.5,
            "score": 88.0,
            "hook": 90,
            "payoff": 86,
            "reason": "strong hook",
            "title": "Prima zi",
            "description": "Prima propozitie. A doua propozitie.",
            "chapter_start_s": None,
            "chapter_title": None,
        },
        {
            "rank": 2,
            "start_s": 30.0,
            "end_s": 55.0,
            "duration_s": 25.0,
            "score": 80.0,
            "hook": 82,
            "payoff": 78,
            "reason": "clear payoff",
            "title": "A doua zi",
            "description": "Prima propozitie. A doua propozitie.",
            "chapter_start_s": None,
            "chapter_title": None,
        },
    ],
}


def write_config(tmp_path, text):
    path = tmp_path / "shorts_config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def write_candidates(tmp_path, document=CANDIDATES):
    path = tmp_path / "shorts_candidates.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def write_srt(tmp_path):
    path = tmp_path / "Clip_RO.srt"
    path.write_text(
        "1\n00:00:00,000 --> 00:00:05,000\nunu doi trei\n\n"
        "2\n00:00:05,000 --> 00:00:10,000\npatru cinci\n\n",
        encoding="utf-8",
    )
    return path


def write_words_srt(tmp_path):
    path = tmp_path / "Clip_RO.srt"
    path.write_text(
        "1\n00:00:00,000 --> 00:00:05,000\nchezve bun trei\n\n"
        "2\n00:00:05,000 --> 00:00:10,000\npatru cinci\n\n",
        encoding="utf-8",
    )
    return path


def test_format_time_round_trips():
    assert sg.format_time(0.0) == "00:00:00.0"
    assert sg.format_time(12.5) == "00:00:12.5"
    assert sg.format_time(3661.25) == "01:01:01.2"
    assert sg.parse_time(sg.format_time(62.5)) == 62.5


def test_load_and_validate_config_skips_segments_when_not_required(monkeypatch, tmp_path):
    cfg = write_config(tmp_path, 'video: "Clip.mp4"\nsrt: "Clip_RO.srt"\n')
    monkeypatch.setattr(sg, "CONFIG_PATH", cfg)
    config = sg.load_and_validate_config(interactive=False, require_segments=False)
    assert config["video"] == "Clip.mp4"
    with pytest.raises(RuntimeError):
        sg.load_and_validate_config(interactive=False, require_segments=True)


def test_load_and_validate_config_still_demands_video_and_srt(monkeypatch, tmp_path):
    cfg = write_config(tmp_path, "segments:\n  - name: Hook\n    start: '00:00:00'\n    end: '00:00:10'\n")
    monkeypatch.setattr(sg, "CONFIG_PATH", cfg)
    with pytest.raises(RuntimeError):
        sg.load_and_validate_config(interactive=False, require_segments=False)


def test_load_candidates_segments(tmp_path):
    path = write_candidates(tmp_path)
    segments = sg.load_candidates_segments(str(path))
    assert segments == [
        {"name": "short1", "start": "00:00:01.5", "end": "00:00:25.0"},
        {"name": "short2", "start": "00:00:30.0", "end": "00:00:55.0"},
    ]


def test_load_candidates_segments_bad_file_raises(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text('{"candidates": []}', encoding="utf-8")
    with pytest.raises(RuntimeError):
        sg.load_candidates_segments(str(bad))


def test_main_with_candidates_uses_file_segments(monkeypatch, tmp_path, capsys):
    cfg = write_config(tmp_path, 'video: "Clip.mp4"\nsrt: "Clip_RO.srt"\n')
    monkeypatch.setattr(sg, "CONFIG_PATH", cfg)
    video = tmp_path / "Clip.mp4"
    video.write_bytes(b"")
    srt = write_srt(tmp_path)
    candidates = write_candidates(tmp_path)

    record = {
        "crop_w": 608,
        "crop_h": 1080,
        "points": [{"t_s": 0.0, "x": 656, "y": 0, "source": "face", "confidence": 0.9}],
    }
    monkeypatch.setattr(sg, "reframe_crop_path", lambda *args, **kwargs: record)
    renders = []

    def fake_render(video_path, crop_filter, start, end, ass_path, output_path, encoder=None, font_dir=None):
        renders.append((start, end, Path(output_path).name))
        return encoder or "libx264"

    monkeypatch.setattr(sg, "render_short", fake_render)

    code = sg.main([
        "--video", str(video), "--srt", str(srt), "--candidates", str(candidates),
        "--yes", "--json", "--encoder", "libx264",
    ])
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert [short["name"] for short in summary["shorts"]] == ["short1", "short2"]
    assert [short["start"] for short in summary["shorts"]] == ["00:00:01.5", "00:00:30.0"]
    assert renders == [(1.5, 25.0, "Short1-short1.mp4"), (30.0, 55.0, "Short2-short2.mp4")]


def test_main_bad_candidates_exit_2(monkeypatch, tmp_path, capsys):
    cfg = write_config(tmp_path, 'video: "Clip.mp4"\nsrt: "Clip_RO.srt"\n')
    monkeypatch.setattr(sg, "CONFIG_PATH", cfg)
    video = tmp_path / "Clip.mp4"
    video.write_bytes(b"")
    srt = write_srt(tmp_path)
    bad = tmp_path / "bad.json"
    bad.write_text('{"candidates": []}', encoding="utf-8")

    code = sg.main([
        "--video", str(video), "--srt", str(srt), "--candidates", str(bad),
        "--yes", "--encoder", "libx264",
    ])
    assert code == EXIT_USAGE
    captured = capsys.readouterr()
    assert "[error]" in captured.err
    assert "candidates" in captured.err


def write_words(tmp_path, words=None):
    path = tmp_path / "Clip_words.json"
    path.write_text(json.dumps(words or [
        {"word": "chezve", "start": 2.0, "end": 2.5},
        {"word": "bun", "start": 2.6, "end": 3.0},
        {"word": "prea", "start": 3.1, "end": 3.4},
    ]), encoding="utf-8")
    return path


def write_corrections(tmp_path, text="chezve|cezve\n"):
    path = tmp_path / "corrections.txt"
    path.write_text(text, encoding="utf-8")
    return path


def read_style_line(ass_path):
    for line in Path(ass_path).read_text(encoding="utf-8").splitlines():
        if line.startswith("Style: Default,"):
            return line
    raise AssertionError("no Default style line in the ASS")


def test_words_for_segment_uses_midpoint_and_shifts():
    words = [
        {"word": "before", "start": 0.0, "end": 0.4},
        {"word": "inside", "start": 1.0, "end": 1.4},
        {"word": "straddles", "start": 1.8, "end": 2.6},
        {"word": "after", "start": 3.0, "end": 3.4},
    ]
    selected = sg.words_for_segment(words, 1.0, 2.0)
    assert [word["word"] for word in selected] == ["inside"]
    assert selected[0]["start"] == 0.0
    assert selected[0]["end"] == pytest.approx(0.4)


def test_align_srt_words_keeps_the_srt_text_and_the_word_time():
    srt_segments = [{"text": "cezve bun", "start": 0.0, "end": 2.0}]
    timed_words = [
        {"word": "chezve", "start": 0.5, "end": 1.0},
        {"word": "bun", "start": 1.1, "end": 1.5},
    ]
    aligned = sg.align_srt_words(srt_segments, timed_words, 2.0)
    assert [word["word"] for word in aligned] == ["cezve", "bun"]
    assert (aligned[0]["start"], aligned[0]["end"]) == (0.5, 1.0)
    assert (aligned[1]["start"], aligned[1]["end"]) == (1.1, 1.5)


def test_align_srt_words_misheard_word_keeps_its_time_after_a_pause():
    srt_segments = [{"text": "unu cezve", "start": 0.0, "end": 3.0}]
    timed_words = [
        {"word": "unu", "start": 0.0, "end": 0.5},
        {"word": "chezve", "start": 2.5, "end": 3.0},
    ]
    aligned = sg.align_srt_words(srt_segments, timed_words, 3.0)
    assert [word["word"] for word in aligned] == ["unu", "cezve"]
    assert (aligned[1]["start"], aligned[1]["end"]) == (2.5, 3.0)


def test_align_srt_words_one_to_two_replacement_stays_in_span():
    srt_segments = [{"text": "cezve", "start": 0.0, "end": 3.0}]
    timed_words = [
        {"word": "chez", "start": 2.0, "end": 2.4},
        {"word": "ve", "start": 2.4, "end": 2.6},
    ]
    aligned = sg.align_srt_words(srt_segments, timed_words, 3.0)
    assert [word["word"] for word in aligned] == ["cezve"]
    assert (aligned[0]["start"], aligned[0]["end"]) == (2.0, 2.6)


def test_align_srt_words_two_to_one_replacement_stays_in_span():
    srt_segments = [{"text": "cez ve", "start": 0.0, "end": 3.0}]
    timed_words = [{"word": "chezve", "start": 2.0, "end": 2.6}]
    aligned = sg.align_srt_words(srt_segments, timed_words, 3.0)
    assert [word["word"] for word in aligned] == ["cez", "ve"]
    assert (aligned[0]["start"], aligned[0]["end"]) == (2.0, 2.3)
    assert (aligned[1]["start"], aligned[1]["end"]) == (2.3, 2.6)


def test_align_srt_words_drops_a_word_absent_from_the_srt():
    srt_segments = [{"text": "unu doi", "start": 0.0, "end": 2.0}]
    timed_words = [
        {"word": "unu", "start": 0.5, "end": 1.0},
        {"word": "prea", "start": 1.0, "end": 1.2},
        {"word": "doi", "start": 1.2, "end": 1.6},
    ]
    aligned = sg.align_srt_words(srt_segments, timed_words, 2.0)
    assert [word["word"] for word in aligned] == ["unu", "doi"]
    assert (aligned[1]["start"], aligned[1]["end"]) == (1.2, 1.6)


def test_align_srt_words_spreads_a_word_missing_from_the_words_file():
    srt_segments = [{"text": "unu lipsa doi", "start": 0.0, "end": 3.0}]
    timed_words = [
        {"word": "unu", "start": 0.5, "end": 1.0},
        {"word": "doi", "start": 2.0, "end": 2.5},
    ]
    aligned = sg.align_srt_words(srt_segments, timed_words, 3.0)
    assert [word["word"] for word in aligned] == ["unu", "lipsa", "doi"]
    assert (aligned[1]["start"], aligned[1]["end"]) == (1.0, 2.0)


def test_align_srt_words_keeps_times_monotonic():
    srt_segments = [{"text": "unu lipsa doi", "start": 0.0, "end": 3.0}]
    timed_words = [
        {"word": "unu", "start": 1.5, "end": 2.0},
        {"word": "doi", "start": 1.0, "end": 1.2},
    ]
    aligned = sg.align_srt_words(srt_segments, timed_words, 3.0)
    starts = [word["start"] for word in aligned]
    ends = [word["end"] for word in aligned]
    assert starts == sorted(starts)
    assert all(end >= start for start, end in zip(starts, ends))
    assert all(ends[index] <= starts[index + 1] for index in range(len(starts) - 1))


def test_align_srt_words_spreads_unmatched_runs_to_the_segment_bounds():
    srt_segments = [{"text": "unu doi trei", "start": 0.0, "end": 3.0}]
    timed_words = [{"word": "doi", "start": 1.0, "end": 1.5}]
    aligned = sg.align_srt_words(srt_segments, timed_words, 3.0)
    assert [word["word"] for word in aligned] == ["unu", "doi", "trei"]
    assert (aligned[0]["start"], aligned[0]["end"]) == (0.0, 1.0)
    assert (aligned[1]["start"], aligned[1]["end"]) == (1.0, 1.5)
    assert (aligned[2]["start"], aligned[2]["end"]) == (1.5, 3.0)


def test_align_srt_words_pairs_empty_tokens_by_position():
    srt_segments = [{"text": "unu - doi", "start": 0.0, "end": 3.0}]
    timed_words = [
        {"word": "unu", "start": 0.5, "end": 1.0},
        {"word": "-", "start": 2.0, "end": 2.2},
        {"word": "doi", "start": 2.2, "end": 2.6},
    ]
    aligned = sg.align_srt_words(srt_segments, timed_words, 3.0)
    assert [word["word"] for word in aligned] == ["unu", "-", "doi"]
    assert (aligned[1]["start"], aligned[1]["end"]) == (2.0, 2.2)


def timed(*items):
    return [{"word": word, "start": start, "end": end} for word, start, end in items]


def align_text(text, timed_words, duration):
    return sg.align_srt_words([{"text": text, "start": 0.0, "end": duration}], timed_words, duration)


def assert_ordered(aligned, duration):
    previous_end = 0.0
    for word in aligned:
        assert previous_end - 1e-9 <= word["start"] <= word["end"] <= duration + 1e-9
        previous_end = word["end"]


def lengths(aligned):
    return [word["end"] - word["start"] for word in aligned]


def test_align_srt_words_gives_a_missing_word_between_touching_words_a_minimum():
    words = timed(("că", 0.0, 0.3), ("o", 0.3, 0.5), ("idee", 0.5, 1.0))
    aligned = align_text("că e o idee", words, 1.0)
    assert [word["word"] for word in aligned] == ["că", "e", "o", "idee"]
    assert min(lengths(aligned)) >= 0.08 - 1e-9
    assert (aligned[0]["start"], aligned[0]["end"]) == (0.0, pytest.approx(0.22))
    assert (aligned[2]["start"], aligned[2]["end"]) == (0.3, 0.5)
    assert (aligned[3]["start"], aligned[3]["end"]) == (0.5, 1.0)
    assert_ordered(aligned, 1.0)


def test_align_srt_words_gives_two_missing_words_a_minimum_each():
    words = timed(("unu", 0.0, 0.3), ("doi", 0.3, 0.9))
    aligned = align_text("unu a b doi", words, 0.9)
    assert min(lengths(aligned)) >= 0.08 - 1e-9
    assert (aligned[0]["start"], aligned[0]["end"]) == (0.0, 0.3)
    assert aligned[3]["start"] == pytest.approx(0.46)
    assert_ordered(aligned, 0.9)


def test_align_srt_words_gives_a_missing_first_and_last_word_a_minimum():
    words = timed(("unu", 0.0, 0.5), ("doi", 0.5, 1.0))
    aligned = align_text("a unu doi b", words, 1.0)
    assert lengths(aligned) == pytest.approx([0.08, 0.42, 0.42, 0.08])
    assert_ordered(aligned, 1.0)


def test_align_srt_words_does_not_squeeze_a_short_neighbour():
    words = timed(("unu", 0.0, 0.12), ("doi", 0.12, 0.23), ("trei", 0.23, 0.6))
    aligned = align_text("unu doi x y trei", words, 0.6)
    assert min(lengths(aligned)) >= 0.08 - 1e-9
    assert (aligned[0]["start"], aligned[0]["end"]) == (0.0, 0.12)
    assert_ordered(aligned, 0.6)


def test_align_srt_words_takes_the_rest_from_further_words_when_neighbours_are_spent():
    words = timed(("unu", 0.0, 0.5), ("doi", 0.5, 0.59), ("trei", 0.59, 0.68))
    aligned = align_text("unu doi x trei", words, 0.68)
    assert min(lengths(aligned)) >= 0.08 - 1e-9
    assert_ordered(aligned, 0.68)


def test_align_srt_words_lengthens_a_zero_length_matched_word():
    words = timed(("unu", 0.0, 0.5), ("doi", 0.5, 0.5), ("trei", 0.5, 0.8))
    aligned = align_text("unu doi trei", words, 0.8)
    assert lengths(aligned) == pytest.approx([0.42, 0.08, 0.3])
    assert_ordered(aligned, 0.8)


@pytest.mark.parametrize("duration", [0.0, 0.1])
def test_align_srt_words_shares_a_too_short_segment_without_failing(duration):
    aligned = align_text("unu doi trei", timed(("unu", 0.0, duration)), duration)
    assert lengths(aligned) == pytest.approx([duration / 3] * 3)
    assert_ordered(aligned, duration)


def test_align_srt_words_without_timed_words_stays_ordered():
    aligned = align_text("unu doi", [], 1.0)
    assert min(lengths(aligned)) >= 0.08 - 1e-9
    assert_ordered(aligned, 1.0)


def test_generate_karaoke_ass_highlights_a_word_missing_from_the_words_file(tmp_path):
    words = timed(("că", 0.0, 0.3), ("o", 0.3, 0.5), ("idee", 0.5, 1.0))
    out = tmp_path / "karaoke.ass"
    sg.generate_karaoke_ass(align_text("că e o idee", words, 1.0), str(out))
    highlighted = [
        event for event in pysubs2.load(str(out)) if re.search(r"\{\\c[^}]*\}e\{", event.text)
    ]
    assert len(highlighted) == 1
    assert highlighted[0].end - highlighted[0].start >= 79


def test_split_phrases_on_punctuation_and_pause():
    words = [
        {"word": "Salut.", "start": 0.0, "end": 0.5},
        {"word": "Ce", "start": 0.5, "end": 0.7},
        {"word": "faci?", "start": 0.7, "end": 1.0},
        {"word": "unu", "start": 1.0, "end": 1.4},
        {"word": "doi", "start": 2.2, "end": 2.6},
    ]
    phrases = sg.split_phrases(words)
    assert [[word["word"] for word in phrase] for phrase in phrases] == [
        ["Salut."],
        ["Ce", "faci?"],
        ["unu"],
        ["doi"],
    ]


def test_pack_lines_respects_the_character_limit():
    phrase = [
        {"word": word, "start": index, "end": index + 0.5}
        for index, word in enumerate("unu doi trei patru cinci sase sapte opt noua zece".split())
    ]
    lines = sg.pack_lines(phrase)
    assert all(len(" ".join(word["word"] for word in line)) <= sg.LINE_MAX_CHARS for line in lines)
    assert [word["word"] for line in lines for word in line] == [word["word"] for word in phrase]


def test_pack_lines_gives_a_long_word_its_own_line():
    phrase = [
        {"word": "a" * 25, "start": 0.0, "end": 0.5},
        {"word": "b", "start": 0.5, "end": 0.7},
    ]
    lines = sg.pack_lines(phrase)
    assert lines[0] == [phrase[0]]
    assert lines[1] == [phrase[1]]


def test_caption_lines_caps_at_two_lines_and_splits_long_phrases():
    phrase = [
        {"word": word, "start": index, "end": index + 0.5}
        for index, word in enumerate("unu doi trei patru cinci sase sapte opt noua zece unsprezece doisprezece".split())
    ]
    captions = sg.caption_lines(phrase)
    assert all(len(caption) <= sg.CAPTION_MAX_LINES for caption in captions)
    assert len(captions) > 1
    assert [word["word"] for caption in captions for line in caption for word in line] == [
        word["word"] for word in phrase
    ]


def test_generate_karaoke_ass_merges_hyphenated_before_breaking(tmp_path):
    words = [
        {"word": "task", "start": 0.0, "end": 0.4},
        {"word": "-ul", "start": 0.4, "end": 0.6},
        {"word": "meu.", "start": 0.6, "end": 1.0},
    ]
    out = tmp_path / "k.ass"
    sg.generate_karaoke_ass(words, str(out))
    text = out.read_text(encoding="utf-8")
    assert "task-ul" in text
    assert "-ul" not in text.replace("task-ul", "")


def test_generate_karaoke_ass_style_comes_from_the_brand(tmp_path):
    brand, _ = sg.load_brand_kit()
    words = [{"word": "salut", "start": 0.0, "end": 0.5}]
    out = tmp_path / "k.ass"
    sg.generate_karaoke_ass(words, str(out), brand, safe_zone_frac=0.33)
    style = read_style_line(out)
    fields = style.split(",")
    assert fields[1] == brand["fonts"]["caption"]["family"]
    assert int(fields[2]) == round(brand["fonts"]["caption"]["size_px"] * 1080 / brand["canvas"]["height"])
    assert fields[3] == "&H00E6EBED"
    assert fields[5] == "&H0018120F"
    assert int(fields[21]) == round(1080 * 0.33)
    text = out.read_text(encoding="utf-8")
    assert "&H5AA2E8&" in text


def test_generate_karaoke_ass_marginv_follows_safe_zone(tmp_path):
    brand, _ = sg.load_brand_kit()
    words = [{"word": "salut", "start": 0.0, "end": 0.5}]
    out = tmp_path / "k.ass"
    sg.generate_karaoke_ass(words, str(out), brand, safe_zone_frac=0.5)
    assert int(read_style_line(out).split(",")[21]) == round(1080 * 0.5)


def test_generate_karaoke_ass_scale_active_word_only(tmp_path):
    brand, _ = sg.load_brand_kit()
    words = [
        {"word": "unu", "start": 0.0, "end": 0.5},
        {"word": "doi", "start": 0.5, "end": 1.0},
    ]
    out = tmp_path / "k.ass"
    sg.generate_karaoke_ass(words, str(out), brand, scale_active_word=True)
    text = out.read_text(encoding="utf-8")
    assert text.count(r"\fscx106\fscy106") == 2
    assert r"\fscx100\fscy100" in text


def test_missing_brand_font_is_a_hard_error(tmp_path):
    brand, _ = sg.load_brand_kit()
    brand["fonts"]["caption"]["path"] = "assets/fonts/DoesNotExist.ttf"
    brand_path = tmp_path / "brand.json"
    brand_path.write_text(json.dumps(brand), encoding="utf-8")
    loaded, loaded_path = sg.load_brand_kit(str(brand_path))
    with pytest.raises(RuntimeError) as excinfo:
        sg.resolve_caption_font_dir(loaded, loaded_path.parent)
    message = str(excinfo.value)
    assert "DoesNotExist.ttf" in message
    assert "fonts.caption" in message


def test_karaoke_settings_defaults_and_non_mapping():
    assert sg.karaoke_settings({}) == (0.33, False)
    assert sg.karaoke_settings({"karaoke": {"safe_zone_frac": 0.4, "scale_active_word": True}}) == (0.4, True)
    with pytest.raises(RuntimeError):
        sg.karaoke_settings({"karaoke": "nope"})


def test_render_short_adds_fontsdir_when_given(monkeypatch, tmp_path):
    calls = []

    def fake_run(cmd, check=True, **kwargs):
        calls.append(cmd)

    monkeypatch.setattr(sg.subprocess, "run", fake_run)
    sg.render_short(
        "v.mp4", sg.fixed_crop_filter(0), 0.0, 1.0, "a.ass", str(tmp_path / "o.mp4"),
        encoder="libx264", font_dir="/fonts",
    )
    vf = calls[0][calls[0].index("-vf") + 1]
    assert "ass=a.ass:fontsdir=/fonts" in vf


def test_render_short_without_font_dir_keeps_the_old_filter(monkeypatch, tmp_path):
    calls = []

    def fake_run(cmd, check=True, **kwargs):
        calls.append(cmd)

    monkeypatch.setattr(sg.subprocess, "run", fake_run)
    sg.render_short("v.mp4", sg.fixed_crop_filter(0), 0.0, 1.0, "a.ass", str(tmp_path / "o.mp4"), encoder="libx264")
    vf = calls[0][calls[0].index("-vf") + 1]
    assert "ass=a.ass" in vf
    assert "fontsdir" not in vf


def test_main_with_words_applies_corrections_and_reports_source(monkeypatch, tmp_path, capsys):
    cfg = write_config(tmp_path, 'video: "Clip.mp4"\nsrt: "Clip_RO.srt"\n')
    monkeypatch.setattr(sg, "CONFIG_PATH", cfg)
    video = tmp_path / "Clip.mp4"
    video.write_bytes(b"")
    srt = write_words_srt(tmp_path)
    words = write_words(tmp_path)
    corrections = write_corrections(tmp_path)
    candidates = write_candidates(tmp_path)

    record = {
        "crop_w": 608,
        "crop_h": 1080,
        "points": [{"t_s": 0.0, "x": 656, "y": 0, "source": "face", "confidence": 0.9}],
    }
    monkeypatch.setattr(sg, "reframe_crop_path", lambda *args, **kwargs: record)
    monkeypatch.setattr(sg, "render_short", lambda *args, **kwargs: "libx264")

    code = sg.main([
        "--video", str(video), "--srt", str(srt), "--candidates", str(candidates),
        "--words", str(words), "--corrections", str(corrections),
        "--yes", "--json", "--encoder", "libx264",
    ])
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["llm_cost_usd"] == 0.0
    assert "wall_time_s" in summary
    assert [short["words_source"] for short in summary["shorts"]] == ["words.json", "words.json"]

    ass = tmp_path / "auto" / "short1_karaoke.ass"
    text = ass.read_text(encoding="utf-8")
    assert "cezve" in text
    assert "chezve" not in text
    assert "prea" not in text
    subs = pysubs2.load(str(ass))
    assert subs[0].start == 500


def test_main_with_words_object_shape(monkeypatch, tmp_path, capsys):
    cfg = write_config(tmp_path, 'video: "Clip.mp4"\nsrt: "Clip_RO.srt"\n')
    monkeypatch.setattr(sg, "CONFIG_PATH", cfg)
    video = tmp_path / "Clip.mp4"
    video.write_bytes(b"")
    srt = write_srt(tmp_path)
    words = tmp_path / "Clip_words.json"
    words.write_text(json.dumps({
        "text": "unu doi",
        "segments": [
            {
                "start": 0.0,
                "end": 3.0,
                "text": "unu doi",
                "words": [
                    {"word": "unu", "start": 2.0, "end": 2.5},
                    {"word": "doi", "start": 2.6, "end": 3.0},
                ],
            },
        ],
        "language": "ro",
    }), encoding="utf-8")
    candidates = write_candidates(tmp_path)

    record = {
        "crop_w": 608,
        "crop_h": 1080,
        "points": [{"t_s": 0.0, "x": 656, "y": 0, "source": "face", "confidence": 0.9}],
    }
    monkeypatch.setattr(sg, "reframe_crop_path", lambda *args, **kwargs: record)
    monkeypatch.setattr(sg, "render_short", lambda *args, **kwargs: "libx264")

    code = sg.main([
        "--video", str(video), "--srt", str(srt), "--candidates", str(candidates),
        "--words", str(words), "--yes", "--json", "--encoder", "libx264",
    ])
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert [short["words_source"] for short in summary["shorts"]] == ["words.json", "words.json"]

    ass = tmp_path / "auto" / "short1_karaoke.ass"
    text = ass.read_text(encoding="utf-8")
    assert "unu" in text
    assert "doi" in text
    subs = pysubs2.load(str(ass))
    assert subs[0].start == 500


def test_main_without_words_reports_srt_source(monkeypatch, tmp_path, capsys):
    cfg = write_config(tmp_path, 'video: "Clip.mp4"\nsrt: "Clip_RO.srt"\n')
    monkeypatch.setattr(sg, "CONFIG_PATH", cfg)
    video = tmp_path / "Clip.mp4"
    video.write_bytes(b"")
    srt = write_srt(tmp_path)
    candidates = write_candidates(tmp_path)

    record = {
        "crop_w": 608,
        "crop_h": 1080,
        "points": [{"t_s": 0.0, "x": 656, "y": 0, "source": "face", "confidence": 0.9}],
    }
    monkeypatch.setattr(sg, "reframe_crop_path", lambda *args, **kwargs: record)
    monkeypatch.setattr(sg, "render_short", lambda *args, **kwargs: "libx264")

    code = sg.main([
        "--video", str(video), "--srt", str(srt), "--candidates", str(candidates),
        "--yes", "--json", "--encoder", "libx264",
    ])
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert [short["words_source"] for short in summary["shorts"]] == ["srt", "srt"]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
def test_end_to_end_with_and_without_words(monkeypatch, tmp_path):
    video = tmp_path / "Clip.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=25:duration=3",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(video),
        ],
        check=True, capture_output=True,
    )
    srt = write_srt(tmp_path)
    words = write_words(tmp_path)
    cfg = write_config(
        tmp_path,
        'video: "Clip.mp4"\nsrt: "Clip_RO.srt"\n'
        "segments:\n  - name: Hook\n    start: \"00:00:00\"\n    end: \"00:00:03\"\n    x_offset: 656\n",
    )
    monkeypatch.setattr(sg, "CONFIG_PATH", cfg)

    code = sg.main([
        "--video", str(video), "--srt", str(srt), "--words", str(words),
        "--yes", "--json", "--encoder", "libx264",
    ])
    assert code == 0
    ass = tmp_path / "auto" / "Hook_karaoke.ass"
    short = tmp_path / "shorts" / "Short1-Hook.mp4"
    assert ass.exists()
    assert short.exists()
    text = ass.read_text(encoding="utf-8")
    assert "Montserrat Black" in text
    assert "&H5AA2E8&" in text

    code = sg.main([
        "--video", str(video), "--srt", str(srt),
        "--yes", "--json", "--encoder", "libx264", "--overwrite",
    ])
    assert code == 0
    assert ass.exists()
    assert short.exists()


SPLIT_RE = re.compile(
    r"^split=2\[fa\]\[sc\];"
    r"\[fa\]crop=(\d+):(\d+):(.+?):(.+?),scale=608:(\d+)\[fc\];"
    r"\[sc\]crop=(\d+):(\d+):([\d.]+):([\d.]+),scale=608:(\d+)\[sc2\];"
    r"\[fc\]\[sc2\]vstack$"
)


def split_parts(filter_str):
    match = SPLIT_RE.match(filter_str)
    assert match, filter_str
    return match.groups()


def make_clip(tmp_path):
    video = tmp_path / "Clip.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=25:duration=3",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(video),
        ],
        check=True, capture_output=True,
    )
    return video


def test_resolve_layout_priority_and_default():
    assert sg.resolve_layout({"layout": "split"}, {"layout": "face"}) == "split"
    assert sg.resolve_layout({}, {"layout": "split"}) == "split"
    assert sg.resolve_layout({}, {}) == "face"
    with pytest.raises(RuntimeError) as excinfo:
        sg.resolve_layout({"layout": "bogus"}, {})
    assert "bogus" in str(excinfo.value)


def test_split_settings_defaults_and_non_mapping():
    assert sg.split_settings({}) == sg.DEFAULT_SPLIT
    merged = sg.split_settings({"split": {"face_cell_frac": 0.5}})
    assert merged["face_cell_frac"] == 0.5
    assert merged["face_h_frac"] == sg.DEFAULT_SPLIT["face_h_frac"]
    with pytest.raises(RuntimeError):
        sg.split_settings({"split": "nope"})


def test_load_candidates_segments_passes_layout(tmp_path):
    document = json.loads(json.dumps(CANDIDATES))
    document["candidates"][0]["layout"] = "split"
    path = write_candidates(tmp_path, document)
    segments = sg.load_candidates_segments(str(path))
    assert segments[0]["layout"] == "split"
    assert "layout" not in segments[1]


def test_split_filter_from_path_geometry():
    record = {"crop_w": 608, "crop_h": 1080, "points": [{"t_s": 0.0, "x": 656, "y": 0}]}
    split = sg.split_settings({})
    filter_str = sg.split_filter_from_path(record, split)
    w1, h1, x1, y1, face_cell, w2, h2, x2, y2, screen_cell = split_parts(filter_str)
    assert int(face_cell) == round(1080 * split["face_cell_frac"])
    assert int(screen_cell) == 1080 - int(face_cell)
    assert int(h1) == round(1080 * split["face_h_frac"])
    assert int(h2) == round(1080 * split["screen_h_frac"])
    assert abs(int(w1) / int(h1) - 608 / int(face_cell)) < 0.01
    assert abs(int(w2) / int(h2) - 608 / int(screen_cell)) < 0.01
    assert float(x1) == 656 + 304 - int(w1) / 2
    assert float(y1) == 0 + 540 - int(h1) / 2
    assert float(x2) == 1920 * split["screen_x_frac"] - int(w2) / 2
    assert float(y2) == 1080 * split["screen_y_frac"] - int(h2) / 2
    assert filter_str.endswith("vstack")


def test_split_filter_clamps_face_window_inside_the_frame():
    split = sg.split_settings({})
    left = sg.split_filter_from_path(
        {"crop_w": 608, "crop_h": 1080, "points": [{"t_s": 0.0, "x": 0, "y": 0}]}, split
    )
    _, _, x1, y1, _, _, _, _, _, _ = split_parts(left)
    assert float(x1) >= 0
    assert float(y1) >= 0
    right = sg.split_filter_from_path(
        {"crop_w": 608, "crop_h": 1080, "points": [{"t_s": 0.0, "x": 1312, "y": 1080}]}, split
    )
    w1, h1, x1, y1, _, _, _, _, _, _ = split_parts(right)
    assert float(x1) + int(w1) <= 1920
    assert float(y1) + int(h1) <= 1080


def test_split_filter_screen_window_follows_fractions():
    split = sg.split_settings({"split": {"screen_x_frac": 0.25, "screen_y_frac": 0.6}})
    filter_str = sg.split_filter_from_path(
        {"crop_w": 608, "crop_h": 1080, "points": [{"t_s": 0.0, "x": 656, "y": 0}]}, split
    )
    _, _, _, _, _, w2, h2, x2, y2, _ = split_parts(filter_str)
    assert float(x2) == 1920 * 0.25 - int(w2) / 2
    assert float(y2) == 1080 * 0.6 - int(h2) / 2


def test_main_split_ignores_x_offset(monkeypatch, tmp_path, capsys):
    cfg = write_config(
        tmp_path,
        'video: "Clip.mp4"\nsrt: "Clip_RO.srt"\n'
        "segments:\n  - name: Hook\n    start: \"00:00:00\"\n    end: \"00:00:03\"\n"
        "    x_offset: 800\n    layout: split\n",
    )
    monkeypatch.setattr(sg, "CONFIG_PATH", cfg)
    video = tmp_path / "Clip.mp4"
    video.write_bytes(b"")
    srt = write_srt(tmp_path)
    record = {"crop_w": 608, "crop_h": 1080, "points": [{"t_s": 0.0, "x": 656, "y": 0}]}
    monkeypatch.setattr(sg, "reframe_crop_path", lambda *args, **kwargs: record)
    filters = []

    def fake_render(video_path, crop_filter, *args, **kwargs):
        filters.append(crop_filter)
        return "libx264"

    monkeypatch.setattr(sg, "render_short", fake_render)

    code = sg.main(["--video", str(video), "--srt", str(srt), "--yes", "--encoder", "libx264"])
    assert code == 0
    assert filters[0].startswith("split=2")
    assert "x_offset ignored in split layout" in capsys.readouterr().out


def test_main_bad_layout_exit_2(monkeypatch, tmp_path, capsys):
    cfg = write_config(
        tmp_path,
        'video: "Clip.mp4"\nsrt: "Clip_RO.srt"\nlayout: bogus\n'
        "segments:\n  - name: Hook\n    start: \"00:00:00\"\n    end: \"00:00:03\"\n    x_offset: 656\n",
    )
    monkeypatch.setattr(sg, "CONFIG_PATH", cfg)
    video = tmp_path / "Clip.mp4"
    video.write_bytes(b"")
    srt = write_srt(tmp_path)

    code = sg.main(["--video", str(video), "--srt", str(srt), "--yes", "--encoder", "libx264"])
    assert code == EXIT_USAGE
    assert "bogus" in capsys.readouterr().err


def test_main_candidate_layout_is_used(monkeypatch, tmp_path, capsys):
    cfg = write_config(tmp_path, 'video: "Clip.mp4"\nsrt: "Clip_RO.srt"\n')
    monkeypatch.setattr(sg, "CONFIG_PATH", cfg)
    video = tmp_path / "Clip.mp4"
    video.write_bytes(b"")
    srt = write_srt(tmp_path)
    document = json.loads(json.dumps(CANDIDATES))
    document["candidates"][0]["layout"] = "split"
    candidates = write_candidates(tmp_path, document)
    record = {"crop_w": 608, "crop_h": 1080, "points": [{"t_s": 0.0, "x": 656, "y": 0}]}
    monkeypatch.setattr(sg, "reframe_crop_path", lambda *args, **kwargs: record)
    monkeypatch.setattr(sg, "render_short", lambda *args, **kwargs: "libx264")

    code = sg.main([
        "--video", str(video), "--srt", str(srt), "--candidates", str(candidates),
        "--yes", "--json", "--encoder", "libx264",
    ])
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert [short["layout"] for short in summary["shorts"]] == ["split", "face"]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
def test_main_split_layout_renders_608x1080(monkeypatch, tmp_path, capsys):
    video = make_clip(tmp_path)
    srt = write_srt(tmp_path)
    cfg = write_config(
        tmp_path,
        'video: "Clip.mp4"\nsrt: "Clip_RO.srt"\nlayout: split\n'
        "segments:\n  - name: Hook\n    start: \"00:00:00\"\n    end: \"00:00:03\"\n",
    )
    monkeypatch.setattr(sg, "CONFIG_PATH", cfg)
    record = {"crop_w": 608, "crop_h": 1080, "points": [{"t_s": 0.0, "x": 656, "y": 0}]}
    monkeypatch.setattr(sg, "reframe_crop_path", lambda *args, **kwargs: record)

    code = sg.main(["--video", str(video), "--srt", str(srt), "--yes", "--json", "--encoder", "libx264"])
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["shorts"][0]["layout"] == "split"
    short = tmp_path / "shorts" / "Short1-Hook.mp4"
    assert short.exists()
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
         "-of", "csv=p=0", str(short)],
        capture_output=True, text=True, check=True,
    )
    assert probe.stdout.strip() == "608,1080"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
def test_main_face_layout_is_unchanged(monkeypatch, tmp_path, capsys):
    video = make_clip(tmp_path)
    srt = write_srt(tmp_path)
    cfg = write_config(
        tmp_path,
        'video: "Clip.mp4"\nsrt: "Clip_RO.srt"\n'
        "segments:\n  - name: Hook\n    start: \"00:00:00\"\n    end: \"00:00:03\"\n    x_offset: 656\n",
    )
    monkeypatch.setattr(sg, "CONFIG_PATH", cfg)

    code = sg.main(["--video", str(video), "--srt", str(srt), "--yes", "--json", "--encoder", "libx264"])
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["shorts"][0]["layout"] == "face"
    short = tmp_path / "shorts" / "Short1-Hook.mp4"
    assert short.exists()
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
         "-of", "csv=p=0", str(short)],
        capture_output=True, text=True, check=True,
    )
    assert probe.stdout.strip() == "608,1080"


def test_ask_video_path_without_a_tty_is_a_usage_error(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    with pytest.raises(sg.UsageError) as excinfo:
        sg.ask_video_path()
    assert "--video" in str(excinfo.value)


def test_find_file_without_a_tty_names_the_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    base = tmp_path / "video" / "clip.mp4"
    base.parent.mkdir()
    base.write_bytes(b"x")
    with pytest.raises(sg.UsageError) as excinfo:
        sg.find_file(base, "missing.wav", "audio", "--audio")
    assert "--audio" in str(excinfo.value)


def test_main_without_video_and_no_tty_exits_2(monkeypatch, tmp_path, capsys):
    cfg = write_config(
        tmp_path,
        "video: Real.mp4\n"
        "srt: Real.srt\n"
        "segments:\n"
        "  - name: Hook\n"
        "    start: '00:00:00'\n"
        "    end: '00:00:10'\n",
    )
    monkeypatch.setattr(sg, "CONFIG_PATH", cfg)
    monkeypatch.setattr(sys, "stdin", io.StringIO())

    code = sg.main(["--json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert "--video" in payload["error"]
    assert payload["wall_time_s"] >= 0.0
    assert payload["llm_cost_usd"] == 0.0


def overwrite_setup(monkeypatch, tmp_path, extra=""):
    cfg = write_config(
        tmp_path,
        'video: "Clip.mp4"\nsrt: "Clip_RO.srt"\n' + extra +
        "segments:\n  - name: Hook\n    start: '00:00:00'\n    end: '00:00:03'\n"
        "  - name: Two\n    start: '00:00:03'\n    end: '00:00:06'\n",
    )
    monkeypatch.setattr(sg, "CONFIG_PATH", cfg)
    record = {"crop_w": 608, "crop_h": 1080, "points": [{"t_s": 0.0, "x": 656, "y": 0}]}
    runs = []

    def fake_reframe(video_path, start, end, out_path):
        runs.append("reframe")
        Path(out_path).write_text(f"reframe {len(runs)}", encoding="utf-8")
        return record

    def fake_render(video_path, crop_filter, start, end, ass_path, output_path, encoder=None, font_dir=None):
        runs.append("render")
        Path(output_path).write_text(f"render {len(runs)}", encoding="utf-8")
        return "libx264"

    monkeypatch.setattr(sg, "reframe_crop_path", fake_reframe)
    monkeypatch.setattr(sg, "render_short", fake_render)
    return runs


def run_shorts(video, *extra):
    return sg.main(["--video", str(video), "--yes", "--encoder", "libx264", *extra])


def snapshot(folder):
    return {
        str(path): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(folder.rglob("*")) if path.is_file()
    }


def test_a_second_run_writes_nothing_and_names_the_files(monkeypatch, tmp_path, capsys):
    runs = overwrite_setup(monkeypatch, tmp_path)
    video = tmp_path / "Clip.mp4"
    video.write_bytes(b"")
    write_srt(tmp_path)
    assert run_shorts(video) == EXIT_OK
    before, ran = snapshot(tmp_path), len(runs)
    capsys.readouterr()

    assert run_shorts(video) == EXIT_USAGE
    assert snapshot(tmp_path) == before and len(runs) == ran
    error = capsys.readouterr().err
    assert "--overwrite" in error
    for name in ("Short1-Hook.mp4", "Short2-Two.mp4", "Hook_karaoke.ass", "Two_reframe.json"):
        assert name in error

    assert run_shorts(video, "--skip-alignment") == EXIT_USAGE
    assert snapshot(tmp_path) == before


def test_overwrite_replaces_the_files(monkeypatch, tmp_path):
    overwrite_setup(monkeypatch, tmp_path)
    video = tmp_path / "Clip.mp4"
    video.write_bytes(b"")
    write_srt(tmp_path)
    assert run_shorts(video) == EXIT_OK
    short = tmp_path / "shorts" / "Short1-Hook.mp4"
    first = short.read_text(encoding="utf-8")
    assert run_shorts(video, "--overwrite") == EXIT_OK
    assert short.read_text(encoding="utf-8") != first


def test_one_existing_side_file_stops_the_whole_run(monkeypatch, tmp_path, capsys):
    runs = overwrite_setup(monkeypatch, tmp_path)
    video = tmp_path / "Clip.mp4"
    video.write_bytes(b"")
    write_srt(tmp_path)
    (tmp_path / "auto").mkdir()
    (tmp_path / "auto" / "Two_karaoke.ass").write_text("kept", encoding="utf-8")

    assert run_shorts(video, "--json") == EXIT_USAGE
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False and payload["exit_code"] == EXIT_USAGE
    assert payload["existing_files"] == [str(tmp_path / "auto" / "Two_karaoke.ass")]
    assert "--overwrite" in payload["error"]
    assert payload["llm_cost_usd"] == 0.0 and "wall_time_s" in payload
    assert not runs and not (tmp_path / "shorts").exists()


def test_existing_openshorts_work_files_stop_before_docker(monkeypatch, tmp_path, capsys):
    overwrite_setup(monkeypatch, tmp_path, extra="engine: openshorts\n")
    monkeypatch.setattr(sg, "version_in_use", lambda *args: pytest.fail("docker was asked"))
    video = tmp_path / "Clip.mp4"
    video.write_bytes(b"")
    write_srt(tmp_path)
    work = tmp_path / "auto" / "Hook_openshorts"
    work.mkdir(parents=True)
    (work / "framed.mp4").write_bytes(b"old")

    assert run_shorts(video) == EXIT_USAGE
    assert "framed.mp4" in capsys.readouterr().err
    assert (work / "framed.mp4").read_bytes() == b"old"


def test_a_linked_video_gets_its_shorts_beside_the_link(monkeypatch, tmp_path):
    overwrite_setup(monkeypatch, tmp_path)
    real, trial = tmp_path / "real", tmp_path / "trial"
    real.mkdir()
    trial.mkdir()
    (real / "Clip.mp4").write_bytes(b"")
    write_srt(real)
    (trial / "Clip.mp4").symlink_to(real / "Clip.mp4")
    assert run_shorts(real / "Clip.mp4") == EXIT_OK
    before = snapshot(real)

    assert run_shorts(trial / "Clip.mp4") == EXIT_OK
    assert (trial / "shorts" / "Short1-Hook.mp4").is_file()
    assert (trial / "auto" / "Hook_karaoke.ass").is_file()
    assert snapshot(real) == before


def test_the_srt_beside_the_link_wins_over_the_one_beside_its_target(tmp_path):
    real, trial = tmp_path / "a" / "real", tmp_path / "b" / "trial"
    real.mkdir(parents=True)
    trial.mkdir(parents=True)
    (real / "Clip.mp4").write_bytes(b"")
    link = trial / "Clip.mp4"
    link.symlink_to(real / "Clip.mp4")
    (real / "Clip_RO.srt").write_text("real", encoding="utf-8")
    assert sg.find_file(link, "Clip_RO.srt", "subtitles", "--srt", interactive=False) == real / "Clip_RO.srt"
    (trial / "Clip_RO.srt").write_text("trial", encoding="utf-8")
    assert sg.find_file(link, "Clip_RO.srt", "subtitles", "--srt", interactive=False) == trial / "Clip_RO.srt"
