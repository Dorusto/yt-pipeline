import json
import subprocess
from pathlib import Path

import pytest

import export_filmcraft as ef
import subs_from_edit as sfe
from common.filmcraft import cli_path

FIXTURES = Path(__file__).parent / "fixtures" / "filmcraft"
EDIT = FIXTURES / "edit.json"
PAIR = FIXTURES / "pair_edit.json"
PLAN = FIXTURES / "graphics_plan.json"
TICKS = 254016000000


needs_filmcraft = pytest.mark.skipif(cli_path() is None, reason="filmcraft-cli is not installed")


def make_overlay_dir(tmp_path, ids=("g1",)):
    directory = tmp_path / "overlays"
    directory.mkdir(exist_ok=True)
    for entry_id in ids:
        (directory / f"{entry_id}.mov").write_bytes(b"")
    return directory


def make_video(path, color_tags=False):
    command = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "color=c=black:s=64x36:r=25:d=0.2",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
    ]
    if color_tags:
        command += ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]
    command += ["-c:a", "aac", "-shortest", str(path)]
    subprocess.run(command, check=True)
    return path


def make_audio(path):
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "0.2",
        "-c:a", "aac", str(path),
    ], check=True)
    return path


def write_minimal_edit(tmp_path, media):
    document = json.loads(EDIT.read_text(encoding="utf-8"))
    document["sources"] = [
        {"file": "a.mp4", "path": str(media), "duration_s": 10.0, "media_type": "video"}
    ]
    document["video"] = [
        {"id": "w1", "clip": "a.mp4", "in_s": 0.0, "out_s": 2.0, "score": 0.9, "reason": "hold"}
    ]
    document["graphics"] = []
    path = tmp_path / "edit.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def run_export(tmp_path, capsys, edit=EDIT, extra=None, out_name="out.fcproj"):
    out = tmp_path / out_name
    argv = [str(edit), "--out", str(out), "--json"] + (extra or [])
    rc = ef.main(argv)
    captured = capsys.readouterr()
    summary = json.loads(captured.out) if captured.out.strip() else None
    return rc, out, summary, captured.err


def sequence_of(project):
    return next(value for value in project["project"]["items"].values() if "Sequence" in value["kind"])


def tracks_of(project):
    block = sequence_of(project)["kind"]["Sequence"]
    return {track["name"]: track for track in block["video_tracks"] + block["audio_tracks"]}


def markers_of(project):
    return sequence_of(project)["kind"]["Sequence"]["markers"]


def test_export_summary(tmp_path, capsys):
    overlays = make_overlay_dir(tmp_path)
    rc, out, summary, err = run_export(
        tmp_path, capsys, extra=["--graphics-dir", str(overlays), "--slot-markers"]
    )
    assert rc == 0
    assert summary["route"] == "json"
    assert summary["sequence"] == "Main"
    assert summary["tracks"] == ["Camera 1", "Screen 1", "Graphics 1", "Audio 1"]
    assert summary["slots_placed"] == 2
    assert summary["photos_placed"] == 1
    assert summary["overlays_placed"] == 1
    assert summary["markers"] == {"green": 3, "rose": 0, "mango": 1}
    assert summary["llm_cost_usd"] == 0.0
    assert summary["wall_time_s"] >= 0.0
    assert summary["output"] == str(out)
    assert len(summary["missing_media"]) == 3


def test_export_envelope_and_layout(tmp_path, capsys):
    overlays = make_overlay_dir(tmp_path)
    rc, out, summary, err = run_export(tmp_path, capsys, extra=["--graphics-dir", str(overlays)])
    assert rc == 0
    project = json.loads(out.read_text(encoding="utf-8"))
    assert project["format"] == "filmcraft.project"
    assert project["schema_version"] == ef.SCHEMA_VERSION
    assert project["view"]["active_sequence"] == sequence_of(project)["id"]
    tracks = tracks_of(project)
    assert [item["name"] for item in tracks["Camera 1"]["items"]] == ["camera A.mp4", "pic.jpg"]
    assert [item["name"] for item in tracks["Screen 1"]["items"]] == ["screen B.mp4"]
    assert [item["name"] for item in tracks["Audio 1"]["items"]] == ["camera A.mp4", "screen B.mp4"]
    assert [item["name"] for item in tracks["Graphics 1"]["items"]] == ["g1.mov"]
    camera = tracks["Camera 1"]["items"]
    assert camera[0]["start"] == 0 and camera[0]["duration"] == 2 * TICKS
    assert camera[0]["source_in"] == 1 * TICKS
    assert camera[1]["start"] == 2 * TICKS and camera[1]["duration"] == 3 * TICKS
    screen = tracks["Screen 1"]["items"][0]
    assert screen["start"] == 5 * TICKS and screen["source_in"] == 2 * TICKS
    overlay = tracks["Graphics 1"]["items"][0]
    assert overlay["start"] == 0 and overlay["duration"] == 2 * TICKS


def test_markers_carry_reasons(tmp_path, capsys):
    rc, out, summary, err = run_export(tmp_path, capsys, extra=["--slot-markers"])
    assert rc == 0
    markers = markers_of(json.loads(out.read_text(encoding="utf-8")))
    green = [marker for marker in markers if marker["color"] == "Green"]
    assert [marker["name"] for marker in green] == ["0071/s2", "0072/p1", "0073/s1"]
    assert green[0]["comment"] == "clean opening hold"
    assert green[0]["start"] == 0
    assert green[1]["start"] == 2 * TICKS
    assert green[2]["start"] == 5 * TICKS
    assert all(marker["kind"] == "Comment" and marker["duration"] == 0 for marker in markers)


def test_slot_markers_are_off_by_default(tmp_path, capsys):
    rc, out, summary, err = run_export(tmp_path, capsys)
    assert rc == 0
    assert summary["markers"] == {"green": 0, "rose": 0, "mango": 0}
    assert markers_of(json.loads(out.read_text(encoding="utf-8"))) == []


def test_slot_markers_flag_adds_the_green_markers(tmp_path, capsys):
    rc, out, summary, err = run_export(tmp_path, capsys, extra=["--slot-markers"])
    assert rc == 0
    assert summary["markers"] == {"green": 3, "rose": 0, "mango": 0}
    markers = markers_of(json.loads(out.read_text(encoding="utf-8")))
    green = [marker for marker in markers if marker["color"] == "Green"]
    assert [marker["name"] for marker in green] == ["0071/s2", "0072/p1", "0073/s1"]


def test_photo_item_is_still(tmp_path, capsys):
    rc, out, summary, err = run_export(tmp_path, capsys)
    assert rc == 0
    items = json.loads(out.read_text(encoding="utf-8"))["project"]["items"]
    photo = next(value for value in items.values() if value["name"] == "pic.jpg")
    assert photo["kind"]["Media"]["info"]["kind"] == "Still"
    assert photo["kind"]["Media"]["info"]["container"] == "Image"
    assert any("Ken Burns" in warning for warning in summary["warnings"])


def test_missing_media_is_a_warning_not_an_error(tmp_path, capsys):
    rc, out, summary, err = run_export(tmp_path, capsys)
    assert rc == 0
    assert out.is_file()
    assert summary["missing_media"] == [
        "/footage/camera/camera A.mp4",
        "/footage/screen/screen B.mp4",
        "/footage/photos/pic.jpg",
    ]
    assert any("missing media" in warning for warning in summary["warnings"])


def test_round_trip_words_and_srt_equal(tmp_path, capsys):
    rc, out, summary, err = run_export(tmp_path, capsys)
    assert rc == 0
    out_a = tmp_path / "a"
    out_b = tmp_path / "b"
    rc_a = sfe.main(["--from-edit", str(EDIT), "--words-dir", str(FIXTURES), "--out-dir", str(out_a), "--json"])
    rc_b = sfe.main(["--fcproj", str(out), "--sequence", "Main", "--words-dir", str(FIXTURES), "--out-dir", str(out_b), "--json"])
    assert rc_a == 0 and rc_b == 0
    words_a = json.loads((out_a / "edit_words.json").read_text(encoding="utf-8"))
    words_b = json.loads((out_b / "Main_words.json").read_text(encoding="utf-8"))
    assert words_a == words_b
    assert (out_a / "edit_RO.srt").read_text(encoding="utf-8") == (out_b / "Main_RO.srt").read_text(encoding="utf-8")


def test_speed_ramp_warns_and_marks_rose(tmp_path, capsys):
    edit = json.loads(EDIT.read_text(encoding="utf-8"))
    edit["video"][0]["speed"] = 1.2
    path = tmp_path / "edit.json"
    path.write_text(json.dumps(edit), encoding="utf-8")
    rc, out, summary, err = run_export(tmp_path, capsys, edit=path)
    assert rc == 0
    assert summary["markers"] == {"green": 0, "rose": 1, "mango": 0}
    assert any("speed 1.2" in warning for warning in summary["warnings"])
    rose = [marker for marker in markers_of(json.loads(out.read_text(encoding="utf-8"))) if marker["color"] == "Rose"]
    assert rose[0]["name"] == "redo 0071/s2"
    assert rose[0]["comment"] == "speed 1.2"


def test_centred_slot_marks_rose(tmp_path, capsys):
    edit = json.loads(EDIT.read_text(encoding="utf-8"))
    edit["video"][0]["centred"] = True
    path = tmp_path / "edit.json"
    path.write_text(json.dumps(edit), encoding="utf-8")
    rc, out, summary, err = run_export(tmp_path, capsys, edit=path)
    assert rc == 0
    rose = [marker for marker in markers_of(json.loads(out.read_text(encoding="utf-8"))) if marker["color"] == "Rose"]
    assert rose[0]["name"] == "redo 0071/s2"
    assert rose[0]["comment"] == "centred cut"


def test_graphics_plan_places_approved_only(tmp_path, capsys):
    overlays = make_overlay_dir(tmp_path, ids=("g1", "g2"))
    rc, out, summary, err = run_export(
        tmp_path, capsys, extra=["--graphics-plan", str(PLAN), "--graphics-dir", str(overlays)]
    )
    assert rc == 0
    assert summary["overlays_placed"] == 1
    assert summary["markers"]["mango"] == 1
    tracks = tracks_of(json.loads(out.read_text(encoding="utf-8")))
    assert [item["name"] for item in tracks["Graphics 1"]["items"]] == ["g1.mov"]
    mango = [marker for marker in markers_of(json.loads(out.read_text(encoding="utf-8"))) if marker["color"] == "Mango"]
    assert mango[0]["name"] == "lower_third g1"
    assert mango[0]["comment"] == "introduce the host"
    assert mango[0]["start"] == int(round(0.5 * TICKS))


def test_missing_overlay_mov_is_skipped(tmp_path, capsys):
    overlays = tmp_path / "overlays"
    overlays.mkdir()
    rc, out, summary, err = run_export(tmp_path, capsys, extra=["--graphics-dir", str(overlays)])
    assert rc == 0
    assert summary["overlays_placed"] == 0
    assert any("g1.mov" in warning for warning in summary["warnings"])


def test_overlay_without_graphics_dir_is_skipped(tmp_path, capsys):
    rc, out, summary, err = run_export(tmp_path, capsys)
    assert rc == 0
    assert summary["overlays_placed"] == 0
    assert any("no --graphics-dir" in warning for warning in summary["warnings"])


def test_screen_override_moves_a_source(tmp_path, capsys):
    rc, out, summary, err = run_export(tmp_path, capsys, extra=["--screen", "camera A.mp4"])
    assert rc == 0
    tracks = tracks_of(json.loads(out.read_text(encoding="utf-8")))
    assert [item["name"] for item in tracks["Screen 1"]["items"]] == ["camera A.mp4", "screen B.mp4"]
    assert [item["name"] for item in tracks["Camera 1"]["items"]] == ["pic.jpg"]


def test_sequence_settings_flags(tmp_path, capsys):
    rc, out, summary, err = run_export(
        tmp_path, capsys, extra=["--sequence", "Cut", "--width", "1280", "--height", "720", "--fps", "30"]
    )
    assert rc == 0
    sequence = sequence_of(json.loads(out.read_text(encoding="utf-8")))
    assert sequence["name"] == "Cut"
    settings = sequence["kind"]["Sequence"]["settings"]
    assert settings["width"] == 1280 and settings["height"] == 720
    assert settings["frame_rate"] == {"num": 30, "den": 1}


def test_pair_slots_share_one_start(tmp_path, capsys):
    out = tmp_path / "pair.fcproj"
    rc = ef.main([str(PAIR), "--out", str(out), "--screen", "2026-10-17 22-25-44.mp4", "--slot-markers", "--json"])
    assert rc == 0
    project = json.loads(out.read_text(encoding="utf-8"))
    tracks = tracks_of(project)
    screen = tracks["Screen 1"]["items"]
    camera = tracks["Camera 1"]["items"]
    assert len(screen) == 1 and len(camera) == 1
    assert screen[0]["start"] == camera[0]["start"] == 0
    assert screen[0]["source_in"] == 1 * TICKS
    assert camera[0]["source_in"] == int(round(1.35 * TICKS))
    audio = tracks["Audio 1"]["items"]
    assert len(audio) == 1
    assert audio[0]["name"] == "camera 2026-10-17 22-25-44.mp4"
    assert audio[0]["source_in"] == int(round(1.35 * TICKS))
    markers = markers_of(project)
    assert len(markers) == 1
    assert markers[0]["comment"] == "start: session"
    assert markers[0]["color"] == "Green"


def test_pair_marker_is_rose_when_a_member_is_flagged(tmp_path, capsys):
    edit = json.loads(PAIR.read_text(encoding="utf-8"))
    edit["video"][1]["centred"] = True
    path = tmp_path / "pair.json"
    path.write_text(json.dumps(edit), encoding="utf-8")
    out = tmp_path / "pair.fcproj"
    rc = ef.main([str(path), "--out", str(out), "--screen", "2026-10-17 22-25-44.mp4", "--json"])
    assert rc == 0
    markers = markers_of(json.loads(out.read_text(encoding="utf-8")))
    assert len(markers) == 1
    assert markers[0]["color"] == "Rose"
    assert markers[0]["comment"] == "centred cut"


def test_camera_video_and_audio_share_a_link(tmp_path, capsys):
    out = tmp_path / "pair.fcproj"
    rc = ef.main([str(PAIR), "--out", str(out), "--screen", "2026-10-17 22-25-44.mp4", "--json"])
    assert rc == 0
    tracks = tracks_of(json.loads(out.read_text(encoding="utf-8")))
    camera = tracks["Camera 1"]["items"][0]
    audio = tracks["Audio 1"]["items"][0]
    screen = tracks["Screen 1"]["items"][0]
    assert camera["link"] is not None
    assert camera["link"] == audio["link"]
    assert screen["link"] is None


def test_phone_camera_slots_are_linked_without_a_screen(tmp_path, capsys):
    names = ["IMG_20261101_120000.mp4", "IMG_20261101_120500.mp4", "IMG_20261101_121000.mp4"]
    document = json.loads(EDIT.read_text(encoding="utf-8"))
    document["sources"] = [
        {"file": name, "path": str(make_video(tmp_path / name)), "duration_s": 10.0, "media_type": "video"}
        for name in names
    ]
    document["video"] = [
        {"id": f"w{index}", "clip": name, "in_s": 0.0, "out_s": 2.0, "score": 0.9, "reason": "hold"}
        for index, name in enumerate(names, start=1)
    ]
    document["graphics"] = []
    path = tmp_path / "edit.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    out = tmp_path / "out.fcproj"
    rc = ef.main([str(path), "--out", str(out), "--json"])
    assert rc == 0
    tracks = tracks_of(json.loads(out.read_text(encoding="utf-8")))
    camera = tracks["Camera 1"]["items"]
    audio = tracks["Audio 1"]["items"]
    assert [item["name"] for item in camera] == names
    assert [item["name"] for item in audio] == names
    assert len(camera) == len(audio) == len(names)
    for video_clip, audio_clip in zip(camera, audio):
        assert video_clip["link"] is not None
        assert video_clip["link"] == audio_clip["link"]


def test_every_clip_carries_a_link_key(tmp_path, capsys):
    overlays = make_overlay_dir(tmp_path)
    rc, out, summary, err = run_export(tmp_path, capsys, extra=["--graphics-dir", str(overlays)])
    assert rc == 0
    tracks = tracks_of(json.loads(out.read_text(encoding="utf-8")))
    clips = [clip for track in tracks.values() for clip in track["items"]]
    assert clips
    for clip in clips:
        assert "link" in clip
        assert clip["link"] is None or isinstance(clip["link"], int)


def test_link_ids_are_unique_per_pair():
    document = {
        "video": [
            {"id": "w1", "clip": "a.mp4", "in_s": 0.0, "out_s": 2.0},
            {"id": "w2", "clip": "a.mp4", "in_s": 2.0, "out_s": 4.0},
        ],
        "sources": [{"file": "a.mp4", "path": "a.mp4", "duration_s": 10.0}],
    }
    options = {"sequence": "Main", "width": 1920, "height": 1080, "fps": 25.0, "screen": [],
               "graphics_plan": None, "graphics_dir": None}
    project, _summary = ef.build_project(document, options)
    tracks = tracks_of(project)
    camera = tracks["Camera 1"]["items"]
    audio = tracks["Audio 1"]["items"]
    assert len(camera) == 2 and len(audio) == 2
    assert camera[0]["link"] == audio[0]["link"] is not None
    assert camera[1]["link"] == audio[1]["link"] is not None
    assert camera[0]["link"] != camera[1]["link"]


def test_unique_ids_clip_starts_unchanged(tmp_path, capsys):
    rc, out, summary, err = run_export(tmp_path, capsys)
    assert rc == 0
    tracks = tracks_of(json.loads(out.read_text(encoding="utf-8")))
    assert [item["start"] for item in tracks["Camera 1"]["items"]] == [0, 2 * TICKS]
    assert [item["start"] for item in tracks["Screen 1"]["items"]] == [5 * TICKS]
    assert [item["start"] for item in tracks["Audio 1"]["items"]] == [0, 5 * TICKS]


def test_rerun_replaces_output(tmp_path, capsys):
    rc1, out, summary1, err1 = run_export(tmp_path, capsys)
    first = out.read_text(encoding="utf-8")
    rc2, out2, summary2, err2 = run_export(tmp_path, capsys)
    assert rc1 == 0 and rc2 == 0
    assert out.read_text(encoding="utf-8") == first


def write_chapters(tmp_path, chapters, schema_version="0.1"):
    path = tmp_path / "chapters.json"
    path.write_text(
        json.dumps({
            "schema_version": schema_version,
            "generated_at": "2026-10-21T00:00:00+00:00",
            "tool": "scripts/chapters.py",
            "chapters": chapters,
        }),
        encoding="utf-8",
    )
    return path


def test_chapters_place_section_markers(tmp_path, capsys):
    chapters = write_chapters(tmp_path, [
        {"start_s": 0.0, "title": "Intro", "summary": "Start."},
        {"start_s": 2.5, "title": "Demo", "summary": "Demo."},
    ])
    rc, out, summary, err = run_export(tmp_path, capsys, extra=["--chapters", str(chapters)])
    assert rc == 0
    assert summary["markers"]["sections"] == 2
    markers = markers_of(json.loads(out.read_text(encoding="utf-8")))
    sections = [marker for marker in markers if marker["name"] in ("Intro", "Demo")]
    assert [marker["name"] for marker in sections] == ["Intro", "Demo"]
    assert all(marker["color"] == "Green" for marker in sections)
    assert sections[0]["start"] == 0
    assert sections[1]["start"] == int(round(2.5 * TICKS))
    assert sections[0]["comment"] == "Start."
    assert sections[1]["comment"] == "Demo."


def test_minimal_chapters_file_is_accepted(tmp_path, capsys):
    path = tmp_path / "chapters.json"
    path.write_text(json.dumps({
        "schema_version": "0.1",
        "tool": "hand",
        "chapters": [
            {"start_s": 0.0, "title": "Intro"},
            {"start_s": 2.5, "title": "Demo"},
        ],
    }), encoding="utf-8")
    rc, out, summary, err = run_export(tmp_path, capsys, extra=["--chapters", str(path)])
    assert rc == 0
    assert summary["markers"]["sections"] == 2
    markers = markers_of(json.loads(out.read_text(encoding="utf-8")))
    sections = [marker for marker in markers if marker["name"] in ("Intro", "Demo")]
    assert [marker["name"] for marker in sections] == ["Intro", "Demo"]
    assert all(marker["comment"] == "" for marker in sections)


def test_numeric_schema_version_chapters_load(tmp_path, capsys):
    chapters = write_chapters(tmp_path, [
        {"start_s": 0.0, "title": "Intro"},
        {"start_s": 2.5, "title": "Demo"},
    ], schema_version=1)
    rc, out, summary, err = run_export(tmp_path, capsys, extra=["--chapters", str(chapters)])
    assert rc == 0
    assert summary["markers"]["sections"] == 2
    markers = markers_of(json.loads(out.read_text(encoding="utf-8")))
    sections = [marker for marker in markers if marker["name"] in ("Intro", "Demo")]
    assert [marker["name"] for marker in sections] == ["Intro", "Demo"]


def test_chapter_markers_stay_on_by_default(tmp_path, capsys):
    chapters = write_chapters(tmp_path, [
        {"start_s": 0.0, "title": "Intro", "summary": "Start."},
        {"start_s": 2.5, "title": "Demo", "summary": "Demo."},
    ])
    rc, out, summary, err = run_export(tmp_path, capsys, extra=["--chapters", str(chapters)])
    assert rc == 0
    assert summary["markers"]["sections"] == 2
    assert summary["markers"]["green"] == 2


def test_without_chapters_no_sections_key(tmp_path, capsys):
    rc, out, summary, err = run_export(tmp_path, capsys)
    assert rc == 0
    assert "sections" not in summary["markers"]


def test_bad_chapters_is_exit_2(tmp_path, capsys):
    bad = tmp_path / "bad_chapters.json"
    bad.write_text('{"chapters": []}', encoding="utf-8")
    rc = ef.main([str(EDIT), "--out", str(tmp_path / "o.fcproj"), "--chapters", str(bad), "--json"])
    assert rc == 2
    assert "chapters" in capsys.readouterr().err


def write_shorts_candidates(tmp_path, candidates):
    path = tmp_path / "shorts_candidates.json"
    path.write_text(
        json.dumps({
            "schema_version": "0.1",
            "generated_at": "2026-10-21T00:00:00+00:00",
            "tool": "scripts/shorts_rank.py",
            "candidates": candidates,
        }),
        encoding="utf-8",
    )
    return path


def shorts_candidate(rank, start_s, score, reason):
    return {
        "rank": rank,
        "start_s": start_s,
        "end_s": start_s + 25.0,
        "duration_s": 25.0,
        "score": score,
        "hook": score,
        "payoff": score,
        "reason": reason,
        "title": f"Titlu {rank}",
        "description": "Prima propozitie. A doua propozitie.",
        "chapter_start_s": None,
        "chapter_title": None,
    }


def test_shorts_candidates_place_mango_markers(tmp_path, capsys):
    candidates = write_shorts_candidates(tmp_path, [
        shorts_candidate(1, 1.5, 88.0, "strong hook"),
        shorts_candidate(2, 30.0, 80.0, "clear payoff"),
        shorts_candidate(3, 60.0, 75.0, "nice close"),
        shorts_candidate(4, 90.0, 60.0, "ok"),
    ])
    rc, out, summary, err = run_export(tmp_path, capsys, extra=["--shorts-candidates", str(candidates)])
    assert rc == 0
    assert summary["markers"]["shorts"] == 3
    markers = markers_of(json.loads(out.read_text(encoding="utf-8")))
    shorts = [marker for marker in markers if marker["name"].startswith("short ")]
    assert [marker["name"] for marker in shorts] == ["short 1", "short 2", "short 3"]
    assert all(marker["color"] == "Mango" for marker in shorts)
    assert shorts[0]["comment"] == "score 88.0: strong hook"
    assert shorts[0]["start"] == int(round(1.5 * TICKS))
    assert shorts[2]["start"] == int(round(60.0 * TICKS))


def test_without_shorts_candidates_no_shorts_key(tmp_path, capsys):
    rc, out, summary, err = run_export(tmp_path, capsys)
    assert rc == 0
    assert "shorts" not in summary["markers"]


def test_bad_shorts_candidates_is_exit_2(tmp_path, capsys):
    bad = tmp_path / "bad_shorts.json"
    bad.write_text('{"candidates": []}', encoding="utf-8")
    rc = ef.main([str(EDIT), "--out", str(tmp_path / "o.fcproj"), "--shorts-candidates", str(bad), "--json"])
    assert rc == 2
    assert "shorts" in capsys.readouterr().err


def test_missing_edit_is_exit_2(tmp_path, capsys):
    rc = ef.main([str(tmp_path / "nope.json"), "--out", str(tmp_path / "o.fcproj"), "--json"])
    assert rc == 2
    assert "not found" in capsys.readouterr().err


def test_invalid_edit_is_exit_2(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text('{"schema_version": "0.1"}', encoding="utf-8")
    rc = ef.main([str(bad), "--out", str(tmp_path / "o.fcproj"), "--json"])
    assert rc == 2
    err = capsys.readouterr().err
    assert str(bad) in err


def test_out_refuses_a_source_file(tmp_path, capsys):
    rc = ef.main([str(EDIT), "--out", "/footage/camera/camera A.mp4", "--json"])
    assert rc == 2
    assert "overwrite a source" in capsys.readouterr().err


def test_out_refuses_a_directory(tmp_path, capsys):
    rc = ef.main([str(EDIT), "--out", str(tmp_path), "--json"])
    assert rc == 2
    assert "directory" in capsys.readouterr().err


@needs_filmcraft
def test_headless_open(tmp_path, capsys, monkeypatch):
    overlays = make_overlay_dir(tmp_path)
    rc, out, summary, err = run_export(
        tmp_path, capsys, extra=["--graphics-dir", str(overlays), "--slot-markers"]
    )
    assert rc == 0
    project = subprocess.run(
        [cli_path(), "inspect", "project", "--project", str(out)],
        capture_output=True, text=True,
    )
    assert project.stdout.strip().startswith("{"), project.stdout + project.stderr
    data = json.loads(project.stdout)
    assert data["name"] == "Main"
    assert data["activeSequence"] is not None
    sequence = subprocess.run(
        [cli_path(), "inspect", "sequence", "--project", str(out)],
        capture_output=True, text=True,
    )
    assert sequence.stdout.strip().startswith("{"), sequence.stdout + sequence.stderr
    block = json.loads(sequence.stdout)
    assert [track["name"] for track in block["video"]] == ["Camera 1", "Screen 1", "Graphics 1"]
    assert [track["name"] for track in block["audio"]] == ["Audio 1"]
    assert [marker["color"] for marker in block["markers"]] == ["Green", "Green", "Green", "Mango"]

    video = make_video(tmp_path / "clip.mp4")
    edit = write_minimal_edit(tmp_path, video)
    fallback = tmp_path / "fallback.fcproj"
    monkeypatch.setattr(ef, "resolve_cli", lambda required=True: str(tmp_path / "missing-cli"))
    rc = ef.main([str(edit), "--out", str(fallback), "--json"])
    assert rc == 0
    capsys.readouterr()
    fallback_project = subprocess.run(
        [cli_path(), "inspect", "project", "--project", str(fallback)],
        capture_output=True, text=True,
    )
    assert fallback_project.stdout.strip().startswith("{"), fallback_project.stdout + fallback_project.stderr
    assert json.loads(fallback_project.stdout)["name"] == "Main"


def test_media_item_takes_the_stream_facts_from_the_probe(tmp_path, monkeypatch):
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"x")
    monkeypatch.setattr(ef, "probed_info", lambda path: {"video": {"width": 1920}, "duration": 7, "name": "other"})
    item = ef.make_media_item(1, "clip.mp4", media, "Movie", 5, "MPEG-4")
    info = item["kind"]["Media"]["info"]
    assert info["video"] == {"width": 1920}
    assert info["duration"] == 7
    assert info["name"] == "clip.mp4"


def test_media_item_without_a_probe_stays_minimal(tmp_path, monkeypatch):
    monkeypatch.setattr(ef, "probed_info", lambda path: None)
    item = ef.make_media_item(1, "clip.mp4", tmp_path / "clip.mp4", "Movie", 5, "MPEG-4")
    assert item["kind"]["Media"]["info"]["duration"] == 5


def test_neighbouring_clips_never_overlap_by_a_tick():
    video = []
    for index in range(400):
        length = 0.31 + (index % 7) * 0.1234567
        video.append({"id": f"w{index}", "clip": "a.mp4", "in_s": float(index), "out_s": index + length})
    document = {"video": video, "sources": [{"file": "a.mp4", "path": "a.mp4", "duration_s": 1000.0}]}
    options = {"sequence": "Main", "width": 1920, "height": 1080, "fps": 25.0, "screen": [],
               "graphics_plan": None, "graphics_dir": None}
    project, _summary = ef.build_project(document, options)
    tracks = tracks_of(project)
    items = sorted(tracks["Screen 1"]["items"] or tracks["Camera 1"]["items"], key=lambda item: item["start"])
    assert len(items) == 400
    assert all(first["start"] + first["duration"] <= second["start"] for first, second in zip(items, items[1:]))


def test_missing_probe_warns_that_the_project_would_render_black(tmp_path, monkeypatch):
    media = tmp_path / "a.mp4"
    media.write_bytes(b"x")
    monkeypatch.setattr(ef, "probed_info", lambda path: None)
    document = {"video": [{"id": "w1", "clip": "a.mp4", "in_s": 0.0, "out_s": 2.0}],
                "sources": [{"file": "a.mp4", "path": str(media), "duration_s": 10.0}]}
    options = {"sequence": "Main", "width": 1920, "height": 1080, "fps": 25.0, "screen": [],
               "graphics_plan": None, "graphics_dir": None}
    with pytest.raises(ef.ExportError):
        ef.build_project(document, options)
    options["allow_minimal_media"] = True
    _project, summary = ef.build_project(document, options)
    black = [warning for warning in summary["warnings"] if "FILMCRAFT_CLI" in warning and "black" in warning]
    assert len(black) == 1


def test_ffprobe_info_reads_the_stream_facts(tmp_path, monkeypatch):
    video = make_video(tmp_path / "clip.mp4")
    monkeypatch.setattr(ef, "resolve_cli", lambda required=True: str(tmp_path / "missing-cli"))
    info = ef.probed_info(video)
    assert info["video"]["width"] == 64
    assert info["video"]["height"] == 36
    assert info["video"]["frame_rate"] == {"num": 25, "den": 1}
    assert info["video"]["par"] == [1, 1]
    assert info["video"]["codec"] == "H.264"
    assert info["video"]["color"] == {"matrix": "Bt601", "transfer": "Bt709", "primaries": "Bt709", "range": "Limited"}
    assert len(info["audio_streams"]) == 1
    assert info["container"] == "MPEG-4"
    assert info["duration"] > 0


def test_ffprobe_info_maps_reported_color_tags(tmp_path):
    video = make_video(tmp_path / "tagged.mp4", color_tags=True)
    info = ef.ffprobe_info(video)
    assert info["video"]["color"] == {"matrix": "Bt709", "transfer": "Bt709", "primaries": "Bt709", "range": "Limited"}


def test_ffprobe_info_reads_an_audio_only_file(tmp_path):
    audio = make_audio(tmp_path / "audio_only.m4a")
    info = ef.ffprobe_info(audio)
    assert "video" not in info
    assert info["audio_streams"] == [
        {"sample_rate": 48000, "channels": 2, "codec": "AAC", "bits_per_sample": None}
    ]
    assert info["container"] == "MPEG-4"
    assert info["duration"] > 0


def test_probed_info_falls_back_when_the_cli_has_no_video_facts(tmp_path, monkeypatch):
    video = make_video(tmp_path / "clip.mp4")
    cli = tmp_path / "filmcraft-cli"
    cli.write_text("#!/usr/bin/env python3\nprint('{\"name\": \"x\"}')\n", encoding="utf-8")
    cli.chmod(0o755)
    monkeypatch.setattr(ef, "resolve_cli", lambda required=True: str(cli))
    info = ef.probed_info(video)
    assert info["video"]["width"] == 64


def test_probed_info_accepts_a_cli_audio_only_answer(tmp_path, monkeypatch):
    audio = make_audio(tmp_path / "audio_only.m4a")
    cli = tmp_path / "filmcraft-cli"
    cli.write_text(
        "#!/usr/bin/env python3\nprint('{\"audio_streams\": [{\"sample_rate\": 48000}]}')\n",
        encoding="utf-8",
    )
    cli.chmod(0o755)
    monkeypatch.setattr(ef, "resolve_cli", lambda required=True: str(cli))
    info = ef.probed_info(audio)
    assert "video" not in info
    assert info["audio_streams"] == [{"sample_rate": 48000}]


def test_main_without_facts_is_exit_2_and_writes_nothing(tmp_path, capsys, monkeypatch):
    media = tmp_path / "a.mp4"
    media.write_bytes(b"x")
    monkeypatch.setattr(ef, "probed_info", lambda path: None)
    edit = write_minimal_edit(tmp_path, media)
    out = tmp_path / "out.fcproj"
    rc = ef.main([str(edit), "--out", str(out), "--json"])
    assert rc == 2
    assert not out.exists()
    assert "FILMCRAFT_CLI" in capsys.readouterr().err


def test_allow_minimal_media_writes_the_project(tmp_path, capsys, monkeypatch):
    media = tmp_path / "a.mp4"
    media.write_bytes(b"x")
    monkeypatch.setattr(ef, "probed_info", lambda path: None)
    edit = write_minimal_edit(tmp_path, media)
    out = tmp_path / "out.fcproj"
    rc = ef.main([str(edit), "--out", str(out), "--allow-minimal-media", "--json"])
    assert rc == 0
    assert out.is_file()
    summary = json.loads(capsys.readouterr().out)
    black = [warning for warning in summary["warnings"] if "black" in warning]
    assert len(black) == 1


def test_audio_only_source_is_exported_with_its_audio_facts(tmp_path, capsys):
    audio = make_audio(tmp_path / "audio_only.m4a")
    edit = write_minimal_edit(tmp_path, audio)
    out = tmp_path / "out.fcproj"
    rc = ef.main([str(edit), "--out", str(out), "--json"])
    assert rc == 0
    assert out.is_file()
    summary = json.loads(capsys.readouterr().out)
    assert summary["slots_placed"] == 1
    assert summary["warnings"] == []
    items = json.loads(out.read_text(encoding="utf-8"))["project"]["items"]
    media = next(value for value in items.values() if value["name"] == "a.mp4")
    info = media["kind"]["Media"]["info"]
    assert "video" not in info
    assert info["audio_streams"][0]["sample_rate"] == 48000
    assert info["audio_streams"][0]["channels"] == 2


def test_a_probe_with_video_facts_adds_no_warning(tmp_path, monkeypatch):
    media = tmp_path / "a.mp4"
    media.write_bytes(b"x")
    monkeypatch.setattr(ef, "probed_info", lambda path: {"video": {"width": 1920}})
    document = {"video": [{"id": "w1", "clip": "a.mp4", "in_s": 0.0, "out_s": 2.0}],
                "sources": [{"file": "a.mp4", "path": str(media), "duration_s": 10.0}]}
    options = {"sequence": "Main", "width": 1920, "height": 1080, "fps": 25.0, "screen": [],
               "graphics_plan": None, "graphics_dir": None}
    _project, summary = ef.build_project(document, options)
    assert summary["warnings"] == []


def test_graphics_track_is_the_last_video_track_so_it_stays_in_front():
    options = {"sequence": "Main", "width": 1920, "height": 1080, "fps": 25.0, "screen": [],
               "graphics_plan": None, "graphics_dir": None}
    document = {"video": [{"id": "w1", "clip": "a.mp4", "in_s": 0.0, "out_s": 2.0}],
                "sources": [{"file": "a.mp4", "path": "a.mp4", "duration_s": 10.0}]}
    project, _summary = ef.build_project(document, options)
    block = sequence_of(project)["kind"]["Sequence"]
    assert [track["name"] for track in block["video_tracks"]][-1] == "Graphics 1"
