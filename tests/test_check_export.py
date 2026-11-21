import json
import shutil
import subprocess

import pytest

import check_export

TICKS = 254016000000

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg or ffprobe is not installed",
)


def write_project(path, mark_in=None, mark_out=None, video_seconds=2.0, audio_seconds=2.0):
    """Write a synthetic .fcproj with one video clip and one audio clip in ticks."""
    project = {
        "format": "filmcraft-project",
        "schema_version": 1,
        "project": {
            "name": "Fixture",
            "settings": {},
            "items": {
                "1": {
                    "id": 1,
                    "name": "camera A.mp4",
                    "kind": {"Media": {"media": {"File": {"path": "/footage/camera A.mp4"}}}},
                },
                "10": {
                    "id": 10,
                    "name": "Main",
                    "kind": {
                        "Sequence": {
                            "settings": {"width": 1920, "height": 1080, "frame_rate": {"num": 25, "den": 1}},
                            "video_tracks": [
                                {
                                    "id": 11,
                                    "kind": "Video",
                                    "name": "Video 1",
                                    "items": [
                                        {
                                            "id": 12,
                                            "item": 1,
                                            "name": "camera A.mp4",
                                            "start": 0,
                                            "duration": int(round(video_seconds * TICKS)),
                                            "source_in": 0,
                                            "speed": 1.0,
                                            "reverse": False,
                                            "enabled": True,
                                        }
                                    ],
                                }
                            ],
                            "audio_tracks": [
                                {
                                    "id": 13,
                                    "kind": "Audio",
                                    "name": "Audio 1",
                                    "items": [
                                        {
                                            "id": 14,
                                            "item": 1,
                                            "name": "camera A.mp4",
                                            "start": 0,
                                            "duration": int(round(audio_seconds * TICKS)),
                                            "source_in": 0,
                                            "speed": 1.0,
                                            "reverse": False,
                                            "enabled": True,
                                        }
                                    ],
                                }
                            ],
                            "markers": [],
                            "caption_tracks": [],
                            "mark_in": mark_in,
                            "mark_out": mark_out,
                        }
                    },
                },
            },
            "next_id": 30,
        },
        "view": {},
    }
    path.write_text(json.dumps(project), encoding="utf-8")
    return path


def make_video(path, duration=2.0):
    """Write a tiny testsrc video with ffmpeg."""
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"testsrc=duration={duration}:size=64x64:rate=10",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


def run_tool(argv, capsys):
    rc = check_export.main(argv)
    captured = capsys.readouterr()
    summary = json.loads(captured.out) if captured.out.strip() else None
    return rc, summary, captured.err


def test_sequence_duration_uses_the_furthest_clip_end():
    sequence_item = {
        "kind": {
            "Sequence": {
                "video_tracks": [{"items": [{"start": TICKS, "duration": TICKS}]}],
                "audio_tracks": [{"items": [{"start": 0, "duration": 3 * TICKS}]}],
            }
        }
    }
    assert check_export.sequence_duration(sequence_item) == 3.0


def test_sequence_duration_counts_missing_fields_as_zero():
    sequence_item = {
        "kind": {
            "Sequence": {
                "video_tracks": [{"items": [{"start": TICKS}]}],
                "audio_tracks": [{"items": [{"duration": TICKS}]}],
            }
        }
    }
    assert check_export.sequence_duration(sequence_item) == 1.0


def test_no_in_out_range_passes():
    sequence_item = {"kind": {"Sequence": {"mark_in": None, "mark_out": None}}}
    check = check_export.check_in_out(sequence_item, 2.0)
    assert check["ok"] is True
    assert check["detail"] == "no In/Out range set"


def test_in_out_range_covering_the_sequence_passes():
    sequence_item = {"kind": {"Sequence": {"mark_in": 0, "mark_out": 2 * TICKS}}}
    assert check_export.check_in_out(sequence_item, 2.0)["ok"] is True


def test_in_out_range_starting_late_fails():
    sequence_item = {"kind": {"Sequence": {"mark_in": TICKS, "mark_out": 2 * TICKS}}}
    assert check_export.check_in_out(sequence_item, 2.0)["ok"] is False


def test_parse_mark_rejects_a_non_numeric_value():
    with pytest.raises(check_export.CheckExportError):
        check_export.parse_mark("soon", "mark_in")


@needs_ffmpeg
def test_all_checks_pass_on_a_matching_export(tmp_path, capsys):
    project = write_project(tmp_path / "proj.fcproj")
    video = make_video(tmp_path / "final.mp4")
    rc, summary, err = run_tool([str(project), str(video), "--json"], capsys)
    assert rc == 0
    assert summary["ok"] is True
    assert [check["name"] for check in summary["checks"]] == ["in_out_range", "duration", "decode"]
    assert all(check["ok"] for check in summary["checks"])
    assert summary["sequence"] == "Main"
    assert summary["sequence_duration_s"] == 2.0
    assert summary["video_duration_s"] == pytest.approx(2.0, abs=0.1)
    assert summary["wall_time_s"] >= 0
    assert summary["llm_cost_usd"] == 0.0
    assert err == ""


@needs_ffmpeg
def test_in_out_range_must_cover_the_sequence(tmp_path, capsys):
    project = write_project(tmp_path / "proj.fcproj", mark_in=0, mark_out=TICKS)
    video = make_video(tmp_path / "final.mp4")
    rc, summary, _ = run_tool([str(project), str(video), "--json"], capsys)
    assert rc == 1
    assert summary["ok"] is False
    by_name = {check["name"]: check for check in summary["checks"]}
    assert by_name["in_out_range"]["ok"] is False
    assert by_name["duration"]["ok"] is True
    assert by_name["decode"]["ok"] is True


@needs_ffmpeg
def test_duration_must_match_the_sequence(tmp_path, capsys):
    project = write_project(tmp_path / "proj.fcproj")
    video = make_video(tmp_path / "final.mp4", duration=3.0)
    rc, summary, _ = run_tool([str(project), str(video), "--json"], capsys)
    assert rc == 1
    by_name = {check["name"]: check for check in summary["checks"]}
    assert by_name["duration"]["ok"] is False
    assert by_name["in_out_range"]["ok"] is True


@needs_ffmpeg
def test_truncated_video_fails_decode(tmp_path, capsys):
    project = write_project(tmp_path / "proj.fcproj")
    video = make_video(tmp_path / "final.mp4")
    data = video.read_bytes()
    truncated = tmp_path / "truncated.mp4"
    truncated.write_bytes(data[: int(len(data) * 0.6)])
    rc, summary, _ = run_tool([str(project), str(truncated), "--json"], capsys)
    assert rc == 1
    by_name = {check["name"]: check for check in summary["checks"]}
    assert by_name["decode"]["ok"] is False
    assert by_name["decode"]["detail"]


@needs_ffmpeg
def test_human_mode_prints_one_line_per_check(tmp_path, capsys):
    project = write_project(tmp_path / "proj.fcproj")
    video = make_video(tmp_path / "final.mp4")
    rc = check_export.main([str(project), str(video)])
    captured = capsys.readouterr()
    assert rc == 0
    assert "[ok] in_out_range" in captured.out
    assert "[ok] duration" in captured.out
    assert "[ok] decode" in captured.out
    assert "all checks passed" in captured.out


@needs_ffmpeg
def test_human_mode_reports_failed_checks(tmp_path, capsys):
    project = write_project(tmp_path / "proj.fcproj", mark_in=0, mark_out=TICKS)
    video = make_video(tmp_path / "final.mp4")
    rc = check_export.main([str(project), str(video)])
    captured = capsys.readouterr()
    assert rc == 1
    assert "[fail] in_out_range" in captured.out
    assert "1 checks failed" in captured.out


def test_missing_project_is_a_usage_error(tmp_path, capsys):
    rc, summary, err = run_tool(
        [str(tmp_path / "nope.fcproj"), str(tmp_path / "nope.mp4"), "--json"], capsys
    )
    assert rc == 2
    assert summary["ok"] is False
    assert summary["exit_code"] == 2
    assert "not found" in err


def test_missing_video_is_a_usage_error(tmp_path, capsys):
    project = write_project(tmp_path / "proj.fcproj")
    rc, summary, err = run_tool([str(project), str(tmp_path / "nope.mp4"), "--json"], capsys)
    assert rc == 2
    assert summary["exit_code"] == 2
    assert "video not found" in err


def test_not_a_filmcraft_project_is_a_usage_error(tmp_path, capsys):
    path = tmp_path / "other.json"
    path.write_text(json.dumps({"hello": "world"}), encoding="utf-8")
    video = tmp_path / "final.mp4"
    video.write_bytes(b"not a video")
    rc, summary, err = run_tool([str(path), str(video), "--json"], capsys)
    assert rc == 2
    assert summary["exit_code"] == 2
    assert "not a FilmCraft project" in err


def test_unknown_sequence_lists_the_names(tmp_path, capsys):
    project = write_project(tmp_path / "proj.fcproj")
    video = tmp_path / "final.mp4"
    video.write_bytes(b"not a video")
    rc, _, err = run_tool([str(project), str(video), "--sequence", "Nope", "--json"], capsys)
    assert rc == 2
    assert "Nope" in err and "Main" in err


def test_missing_binary_is_a_runtime_error(tmp_path, capsys, monkeypatch):
    project = write_project(tmp_path / "proj.fcproj")
    video = tmp_path / "final.mp4"
    video.write_bytes(b"not a video")

    class NoBinaries:
        @staticmethod
        def which(name):
            return None

    monkeypatch.setattr(check_export, "shutil", NoBinaries)
    rc, summary, err = run_tool([str(project), str(video), "--json"], capsys)
    assert rc == 3
    assert summary["exit_code"] == 3
    assert "ffmpeg not found on PATH" in err
