import json
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import export_filmcraft as ef  # noqa: E402
import place_screen  # noqa: E402

TICKS = 254016000000
CAMERA = "camera 2026-01-01 10-00-00.mp4"
SCREEN = "2026-01-01 10-00-00.mp4"


def make_project(tmp_path, windows=((10.0, 14.0), (20.0, 23.0)), session_stem="camera 2026-01-01 10-00-00"):
    camera = tmp_path / CAMERA
    screen = tmp_path / SCREEN
    camera.write_bytes(b"x")
    screen.write_bytes(b"x")
    video = [{"id": f"w{index}", "clip": CAMERA, "in_s": a, "out_s": b} for index, (a, b) in enumerate(windows)]
    document = {
        "video": video,
        "sources": [
            {"file": CAMERA, "path": str(camera), "duration_s": 100.0},
            {"file": SCREEN, "path": str(screen), "duration_s": 100.0},
        ],
    }
    options = {"sequence": "Main", "width": 1920, "height": 1080, "fps": 25.0, "screen": [SCREEN],
               "graphics_plan": None, "graphics_dir": None, "allow_minimal_media": True}
    project, _summary = ef.build_project(document, options)
    path = tmp_path / "project.fcproj"
    path.write_text(json.dumps(project), encoding="utf-8")
    sessions = tmp_path / "sessions.yaml"
    sessions.write_text(yaml.safe_dump({"sessions": [{"camera": str(camera), "screen": str(screen), "sync_offset_s": -0.16}]}),
                        encoding="utf-8")
    return path, sessions


def tracks_of(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    sequence = next(v for v in data["project"]["items"].values() if "Sequence" in v["kind"])
    return data, {track["name"]: track for track in sequence["kind"]["Sequence"]["video_tracks"]}


def run_tool(tmp_path, *extra):
    path, sessions = make_project(tmp_path)
    data, tracks = tracks_of(path)
    tracks["Screen 1"]["items"] = []  # the owner deleted the screen track
    path.write_text(json.dumps(data), encoding="utf-8")
    out = tmp_path / "placed.fcproj"
    rc = place_screen.main([str(path), "--out", str(out), "--sessions", str(sessions), "--json", *extra])
    return rc, out, path


def test_every_camera_clip_gets_its_screen_clip_with_the_sync_offset(tmp_path, capsys):
    rc, out, _path = run_tool(tmp_path)
    summary = json.loads(capsys.readouterr().out)
    assert rc == 0 and summary["screen_clips"] == 2 and summary["camera_only_clips"] == 0
    _data, tracks = tracks_of(out)
    cameras = sorted(tracks["Camera 1"]["items"], key=lambda clip: clip["start"])
    screens = sorted(tracks["Screen 1"]["items"], key=lambda clip: clip["start"])
    assert [c["start"] for c in cameras] == [s["start"] for s in screens]
    assert [c["duration"] for c in cameras] == [s["duration"] for s in screens]
    for camera, screen in zip(cameras, screens):
        assert screen["source_in"] == camera["source_in"] + round(-0.16 * TICKS)
        assert screen["name"] == SCREEN


def test_ids_stay_unique_and_next_id_moves_on(tmp_path):
    _rc, out, path = run_tool(tmp_path)
    data, tracks = tracks_of(out)
    ids = [clip["id"] for track in tracks.values() for clip in track["items"]]
    assert len(ids) == len(set(ids))
    assert data["project"]["next_id"] > max(ids)


def test_skip_keeps_a_session_camera_only(tmp_path, capsys):
    rc, out, _path = run_tool(tmp_path, "--skip", "camera 2026-01-01 10-00-00")
    summary = json.loads(capsys.readouterr().out)
    assert rc == 0 and summary["screen_clips"] == 0 and summary["camera_only_clips"] == 2


def test_the_input_project_is_never_overwritten(tmp_path, capsys):
    path, sessions = make_project(tmp_path)
    rc = place_screen.main([str(path), "--out", str(path), "--sessions", str(sessions), "--json"])
    assert rc == 2
    assert "never overwritten" in capsys.readouterr().err


def test_a_screen_track_that_is_not_empty_is_refused(tmp_path, capsys):
    path, sessions = make_project(tmp_path)
    data, tracks = tracks_of(path)
    tracks["Screen 1"]["items"] = [dict(tracks["Camera 1"]["items"][0])]
    path.write_text(json.dumps(data), encoding="utf-8")
    rc = place_screen.main([str(path), "--out", str(tmp_path / "x.fcproj"), "--sessions", str(sessions), "--json"])
    assert rc == 2 and not (tmp_path / "x.fcproj").exists()


def test_a_clip_before_the_screen_starts_is_trimmed(tmp_path):
    clip = {"id": 1, "item": 5, "name": "c", "label": "Iris", "start": 100, "duration": 10 * TICKS, "source_in": 40,
            "speed": 1.0, "enabled": True, "effects": []}
    made = place_screen.screen_clip_for(clip, 9, "s.mp4", 10**14, -0.16, 77)
    assert made["source_in"] == 0
    assert made["start"] + made["duration"] == 100 + 10 * TICKS
    assert made["item"] == 9 and made["id"] == 77 and made["name"] == "s.mp4"


def test_dry_run_writes_nothing(tmp_path, capsys):
    rc, out, _path = run_tool(tmp_path, "--dry-run")
    assert rc == 0 and not out.exists()
