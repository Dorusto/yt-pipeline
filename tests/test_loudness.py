import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

import loudness
from common.exit_codes import EXIT_OK, EXIT_RUNTIME, EXIT_USAGE

TICKS = 254016000000

# A fake filmcraft-cli that behaves like the app: it keeps the master inserts
# between calls, answers Auto-Match and writes a real WAV on a test export.
STUB = """#!/usr/bin/env python3
import json
import math
import os
import struct
import sys
import wave

args = sys.argv[1:]
log = os.environ["STUB_LOG"]
with open(log, "a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\\n")

state_path = log + ".mixer"
inserts = []
if os.path.exists(state_path):
    with open(state_path, encoding="utf-8") as handle:
        inserts = json.load(handle)


def param(name):
    for arg in args:
        if arg.startswith(name + "="):
            value = arg[len(name) + 1:]
            try:
                return json.loads(value)
            except ValueError:
                return value


command = args[1] if args[0] == "exec" else args[-2] + " " + args[-1]
if command == os.environ.get("STUB_FAIL"):
    sys.exit("boom")
reply = None
if command == "inspect sequence":
    second = 254016000000
    reply = {"name": "Main", "audio": [{"name": "Audio 1", "items": [
        {"clip": 9, "item": 8, "start": 0, "duration": 2 * second, "enabled": True},
        {"clip": 11, "item": 8, "start": 2 * second, "duration": second, "enabled": False},
    ]}]}
elif command == "essentialSound.autoMatch":
    reply = {"clips": [{"clip": clip, "measuredLufs": -30.0, "targetLufs": param("target"), "gainDb": 13.0}
                       for clip in param("clips")]}
elif command == "mixer.inspect":
    reply = {"strips": [{"ref": "A1", "inserts": []}, {"ref": "Mix", "inserts": inserts}]}
elif command == "mixer.addInsert":
    inserts.append({"slot": len(inserts), "effect": param("effect"), "enabled": True, "params": {"max": -0.1}})
    reply = {"slot": len(inserts) - 1}
elif command == "mixer.setInsert":
    inserts[param("slot")].update({"enabled": param("enabled"), "params": param("params")})
elif command == "file.exportMedia":
    with wave.open(param("path"), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(48000)
        out.writeframes(b"".join(
            struct.pack("<h", int(8000 * math.sin(2 * math.pi * 997 * n / 48000))) for n in range(96000)))
with open(state_path, "w", encoding="utf-8") as handle:
    json.dump(inserts, handle)
print(json.dumps(reply))
"""


def make_clip(path, duration=2.0):
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size=320x180:rate=25:duration={duration}",
            "-f",
            "lavfi",
            "-i",
            f"sine=f=440:duration={duration}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


def probe_video(path):
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name,width,height",
            "-of",
            "json",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)["streams"][0]


def write_stub(tmp_path):
    stub = tmp_path / "filmcraft-cli"
    stub.write_text(STUB, encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return stub


def write_project(path, clips):
    audio_items = []
    for index, (item_id, enabled) in enumerate(clips):
        audio_items.append(
            {
                "id": 20 + index,
                "item": item_id,
                "name": f"clip {index}",
                "start": index * TICKS,
                "duration": TICKS,
                "source_in": 0,
                "speed": 1.0,
                "reverse": False,
                "enabled": enabled,
                "markers": [],
            }
        )
    project = {
        "format": "filmcraft-project",
        "schema_version": 1,
        "project": {
            "name": "Fixture",
            "settings": {},
            "items": {
                "1": {"id": 1, "name": "a.mp4", "kind": {"Media": {"media": {"File": {"path": "/a.mp4"}}}}},
                "2": {"id": 2, "name": "b.mp4", "kind": {"Media": {"media": {"File": {"path": "/b.mp4"}}}}},
                "10": {
                    "id": 10,
                    "name": "Main",
                    "kind": {
                        "Sequence": {
                            "settings": {"width": 1920, "height": 1080, "frame_rate": {"num": 25, "den": 1}},
                            "video_tracks": [{"id": 11, "kind": "Video", "name": "Video 1", "items": []}],
                            "audio_tracks": [{"id": 12, "kind": "Audio", "name": "Audio 1", "items": audio_items}],
                            "markers": [],
                            "caption_tracks": [],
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


def read_log(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_video_backend_writes_output(tmp_path, capsys):
    clip = make_clip(tmp_path / "clip.mp4")
    rc = loudness.main(["--video", str(clip), "--json"])
    assert rc == EXIT_OK
    summary = json.loads(capsys.readouterr().out)
    assert summary["backend"] == "ffmpeg"
    assert summary["output"] == str(tmp_path / "clip_loud.mp4")
    assert Path(summary["output"]).is_file()
    assert summary["target"] == {"i": -14.0, "tp": -1.0, "lra": 11.0}
    for key in ("input_i", "input_tp", "input_lra", "input_thresh"):
        assert isinstance(summary["measured"][key], float)
    assert summary["llm_cost_usd"] == 0.0
    assert summary["wall_time_s"] >= 0.0


def test_video_backend_copies_video_stream(tmp_path, capsys):
    clip = make_clip(tmp_path / "clip.mp4")
    before = probe_video(clip)
    rc = loudness.main(["--video", str(clip), "--json"])
    assert rc == EXIT_OK
    capsys.readouterr()
    after = probe_video(tmp_path / "clip_loud.mp4")
    assert after["codec_name"] == before["codec_name"]
    assert after["width"] == before["width"]
    assert after["height"] == before["height"]


def test_video_backend_refuses_input_overwrite(tmp_path, capsys):
    clip = make_clip(tmp_path / "clip.mp4")
    rc = loudness.main(["--video", str(clip), "--out", str(clip), "--json"])
    assert rc == EXIT_USAGE
    assert "refusing to overwrite" in capsys.readouterr().err


def test_video_backend_missing_file(tmp_path, capsys):
    rc = loudness.main(["--video", str(tmp_path / "nope.mp4"), "--json"])
    assert rc == EXIT_USAGE
    assert "not found" in capsys.readouterr().err


@pytest.fixture
def stub_log(tmp_path, monkeypatch):
    log = tmp_path / "stub.log"
    monkeypatch.setenv("FILMCRAFT_CLI", str(write_stub(tmp_path)))
    monkeypatch.setenv("STUB_LOG", str(log))
    return log


def ran(log):
    """The command ids the fake CLI received, in order."""
    return [entry[1] if entry[0] == "exec" else " ".join(entry[-2:]) for entry in read_log(log)]


def run_json(capsys, argv):
    rc = loudness.main([*argv, "--json"])
    assert rc == EXIT_OK
    return json.loads(capsys.readouterr().out)


RECIPE = [
    "essentialSound.setType",
    "essentialSound.set",
    "essentialSound.autoMatch",
    "mixer.inspect",
    "mixer.addInsert",
    "mixer.setInsert",
    "file.exportMedia",
]


def test_fcproj_runs_the_recipe_on_a_copy(tmp_path, capsys, stub_log):
    project = write_project(tmp_path / "proj.fcproj", [(1, True), (2, True), (2, False)])
    original = project.read_bytes()

    summary = run_json(capsys, ["--fcproj", str(project)])

    assert ran(stub_log) == RECIPE
    assert summary["clips"] == [20, 21]  # timeline clip ids, not project item ids
    assert summary["target_lufs"] == -17.0
    assert summary["limiter"] == "added"
    assert summary["measured"][0] == {"clip": 20, "measured_lufs": -30.0, "target_lufs": -17, "match_gain": 13.0}
    assert summary["verify"]["end_s"] == 2.0
    assert summary["verify"]["peak_dbfs"] == pytest.approx(-12.2, abs=0.2)
    assert summary["verify"]["integrated_lufs"] < -10
    copy = tmp_path / "proj_loudness.fcproj"
    assert project.read_bytes() == original and copy.is_file()

    entries = read_log(stub_log)
    set_type, set_values, auto_match = entries[:3]
    assert {"type=dialogue", "clips=[20,21]"} <= set(set_type)
    assert any('"clarity.dynamics.on":true' in arg for arg in set_values)
    assert "target=-17" in auto_match
    assert 'params={"max":-1.5}' in entries[5]
    for entry in entries:
        assert entry[entry.index("--project") + 1] == str(copy)
        assert ("--save" in entry) == (entry[1] not in ("mixer.inspect", "file.exportMedia"))


def test_fcproj_second_run_keeps_one_limiter(tmp_path, capsys, stub_log):
    project = write_project(tmp_path / "proj.fcproj", [(1, True)])
    argv = ["--fcproj", str(project), "--in-place", "--target-lufs", "-16"]
    run_json(capsys, argv)

    summary = run_json(capsys, argv)

    assert summary["limiter"] == "unchanged"
    assert ran(stub_log).count("mixer.addInsert") == 1
    assert ran(stub_log).count("mixer.setInsert") == 1
    assert "target=-16" in read_log(stub_log)[-3]


def test_fcproj_opens_the_chosen_sequence(tmp_path, capsys, stub_log):
    project = write_project(tmp_path / "proj.fcproj", [(1, True)])
    data = json.loads(project.read_text(encoding="utf-8"))
    main = data["project"]["items"]["10"]
    data["project"]["items"]["13"] = {**main, "id": 13, "name": "Other"}
    project.write_text(json.dumps(data), encoding="utf-8")

    run_json(capsys, ["--fcproj", str(project), "--sequence", "Main"])

    assert ran(stub_log)[0] == "sequence.open"
    assert "item=10" in read_log(stub_log)[0]


def test_fcproj_dry_run_does_not_invoke_stub(tmp_path, capsys, stub_log):
    project = write_project(tmp_path / "proj.fcproj", [(1, True), (2, True)])

    summary = run_json(capsys, ["--fcproj", str(project), "--dry-run"])

    assert summary["dry_run"] is True
    assert summary["measured"] is None and summary["verify"] is None
    assert [command.split()[2] for command in summary["commands"]] == [
        step for step in RECIPE if step not in ("mixer.inspect", "file.exportMedia")
    ]
    assert not stub_log.exists()
    assert not (tmp_path / "proj_loudness.fcproj").exists()


BRIDGE = "127.0.0.1:7878"


def test_bridge_runs_the_recipe_without_saving(capsys, stub_log, monkeypatch):
    monkeypatch.setenv("FILMCRAFT_CONTROL_TOKEN", "f" * 64)

    rc = loudness.main(["--bridge", BRIDGE, "--json"])
    output = capsys.readouterr()
    summary = json.loads(output.out)

    assert rc == EXIT_OK
    assert ran(stub_log) == ["inspect sequence", *RECIPE]
    assert summary["clips"] == [9]
    assert summary["output"] is None
    assert summary["undo_steps"] == 5
    assert summary["limiter"] == "added"
    for entry in read_log(stub_log):
        assert entry[entry.index("--bridge") + 1] == BRIDGE
        assert "--save" not in entry and "--project" not in entry
    assert "f" * 64 not in output.out + output.err + stub_log.read_text(encoding="utf-8")

    summary = run_json(capsys, ["--bridge", BRIDGE])
    assert summary["limiter"] == "unchanged"
    assert summary["undo_steps"] == 3


def test_bridge_prints_how_to_undo(capsys, stub_log):
    assert loudness.main(["--bridge", BRIDGE]) == EXIT_OK
    out = capsys.readouterr().out
    assert "nothing was saved" in out and "Ctrl+Z 5 time(s)" in out


def test_bridge_dry_run_only_reads(capsys, stub_log):
    summary = run_json(capsys, ["--bridge", BRIDGE, "--dry-run"])
    assert ran(stub_log) == ["inspect sequence", "mixer.inspect"]
    assert summary["limiter"] == "added"
    assert len(summary["commands"]) == 5


def test_bridge_failure_says_what_to_undo(capsys, stub_log, monkeypatch):
    monkeypatch.setenv("STUB_FAIL", "mixer.addInsert")
    rc = loudness.main(["--bridge", BRIDGE, "--json"])
    assert rc == EXIT_RUNTIME
    err = capsys.readouterr().err
    assert "3 step(s) applied" in err and "Ctrl+Z 3 time(s)" in err


@pytest.mark.parametrize(
    "extra, message",
    [
        (["--sequence", "Other"], "not the one open"),
        (["--track", "Nope"], "Audio 1"),
        (["--out", "x.fcproj"], "nothing is saved"),
        (["--in-place"], "nothing is saved"),
        (["--fcproj", "x.fcproj"], "exactly one"),
    ],
)
def test_bridge_usage_errors_change_nothing(capsys, stub_log, extra, message):
    rc = loudness.main(["--bridge", BRIDGE, *extra, "--json"])
    assert rc == EXIT_USAGE
    assert message in capsys.readouterr().err
    assert set(ran(stub_log) if stub_log.exists() else []) <= {"inspect sequence"}


def test_bridge_address_needs_a_port(capsys, stub_log):
    assert loudness.main(["--bridge", "localhost", "--json"]) == EXIT_USAGE
    assert "HOST:PORT" in capsys.readouterr().err


def test_fcproj_missing_binary(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("FILMCRAFT_CLI", raising=False)
    monkeypatch.setenv("PATH", "")
    project = write_project(tmp_path / "proj.fcproj", [(1, True)])
    rc = loudness.main(["--fcproj", str(project), "--json"])
    assert rc == EXIT_RUNTIME
    err = capsys.readouterr().err
    assert "FILMCRAFT_CLI" in err and "filmcraft-cli" in err


def test_fcproj_dry_run_without_binary(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("FILMCRAFT_CLI", raising=False)
    monkeypatch.setenv("PATH", "")
    project = write_project(tmp_path / "proj.fcproj", [(1, True)])
    rc = loudness.main(["--fcproj", str(project), "--dry-run", "--json"])
    assert rc == EXIT_OK
    summary = json.loads(capsys.readouterr().out)
    assert summary["dry_run"] is True
    assert len(summary["commands"]) == 5
    assert "filmcraft-cli" in summary["commands"][0]


def test_fcproj_unknown_track(tmp_path, capsys, monkeypatch):
    stub = write_stub(tmp_path)
    monkeypatch.setenv("FILMCRAFT_CLI", str(stub))
    monkeypatch.setenv("STUB_LOG", str(tmp_path / "stub.log"))
    project = write_project(tmp_path / "proj.fcproj", [(1, True)])
    rc = loudness.main(["--fcproj", str(project), "--track", "Nope", "--json"])
    assert rc == EXIT_USAGE
    err = capsys.readouterr().err
    assert "Nope" in err and "Audio 1" in err


def test_fcproj_no_enabled_clip(tmp_path, capsys, monkeypatch):
    stub = write_stub(tmp_path)
    monkeypatch.setenv("FILMCRAFT_CLI", str(stub))
    monkeypatch.setenv("STUB_LOG", str(tmp_path / "stub.log"))
    project = write_project(tmp_path / "proj.fcproj", [(1, False)])
    rc = loudness.main(["--fcproj", str(project), "--json"])
    assert rc == EXIT_USAGE
    assert "no enabled clip" in capsys.readouterr().err


def test_fcproj_cli_failure_exits_one(tmp_path, capsys, monkeypatch):
    failing = tmp_path / "filmcraft-cli"
    failing.write_text("#!/bin/sh\necho 'boom' >&2\nexit 3\n", encoding="utf-8")
    failing.chmod(failing.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    monkeypatch.setenv("FILMCRAFT_CLI", str(failing))
    project = write_project(tmp_path / "proj.fcproj", [(1, True)])
    rc = loudness.main(["--fcproj", str(project), "--json"])
    assert rc == EXIT_RUNTIME
    err = capsys.readouterr().err
    assert "essentialSound.setType" in err and "boom" in err


def test_both_backends_is_an_error(tmp_path, capsys):
    rc = loudness.main(["--video", "a.mp4", "--fcproj", "b.fcproj", "--json"])
    assert rc == EXIT_USAGE
    assert "exactly one" in capsys.readouterr().err


def test_neither_backend_is_an_error(capsys):
    rc = loudness.main(["--json"])
    assert rc == EXIT_USAGE
    assert "exactly one" in capsys.readouterr().err


def test_out_and_in_place_are_mutually_exclusive(tmp_path, capsys):
    rc = loudness.main(["--fcproj", "b.fcproj", "--out", "c.fcproj", "--in-place", "--json"])
    assert rc == EXIT_USAGE
    assert "mutually exclusive" in capsys.readouterr().err
