#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apply the audio loudness recipe, in the editor or without one.

Three backends share one command:

- ``--video`` runs an ffmpeg two-pass ``loudnorm`` (I=-14 LUFS, TP=-1 dBTP,
  LRA 11 by default, the YouTube targets) on a video file, copying the video
  stream and re-encoding the audio as AAC 320k.
- ``--fcproj`` applies the voice recipe (Dialogue type, Clarity Dynamics
  medium, then Auto-Match loudness to -17 LUFS, and a hard limiter at -1.5 dB
  on the master bus) to the clips of one audio track through the headless
  ``filmcraft-cli``. The input project is never modified unless ``--in-place``
  is given; without it the tool works on a copy.
- ``--bridge`` runs the same steps on the sequence open in the running
  FilmCraft app. Nothing is saved; every step is undoable in the app. The
  control token is read by ``filmcraft-cli`` from ``FILMCRAFT_CONTROL_TOKEN``.

Both project backends end with a short test export of the mix and report its
integrated loudness and peaks. No model is called; ``llm_cost_usd`` is always
0.0.

Usage:
    python3 scripts/loudness.py --video VIDEO [--out FILE] [--json]
    python3 scripts/loudness.py --fcproj PROJECT.fcproj [--sequence NAME]
        [--track "Audio 1"] [--target-lufs -17] [--out FILE | --in-place]
        [--dry-run] [--json]
    python3 scripts/loudness.py --bridge HOST:PORT [--sequence NAME]
        [--track "Audio 1"] [--target-lufs -17] [--dry-run] [--json]
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from common.constants import TICKS_PER_SECOND
from common.exit_codes import EXIT_OK, EXIT_RUNTIME, EXIT_USAGE
from common.errors import report_error
from common.ffmpeg_tools import ffmpeg_path
from common.filmcraft import (
    FilmCraftError,
    find_sequences,
    format_command,
    load_project_json,
    parse_reply,
    resolve_cli,
    run_command,
    select_sequence,
    select_track,
)

DEFAULT_TARGET_I = -14.0
DEFAULT_TARGET_TP = -1.0
DEFAULT_TARGET_LRA = 11.0
DEFAULT_TARGET_LUFS = -17.0
DEFAULT_TRACK = "Audio 1"
DEFAULT_CLARITY_AMOUNT = 5
VIDEO_SUFFIXES = (".mp4", ".mov")
LOUDNORM_JSON = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.DOTALL)
LIMITER_EFFECT = "hard_limiter"
LIMITER_CEILING_DB = -1.5
MASTER_STRIP = "Mix"
VERIFY_SECONDS = 60.0
BRIDGE_ADDRESS = re.compile(r"^[\w.\-\[\]:]+:\d+$")
EBUR128_FIELDS = {
    "integrated_lufs": re.compile(r"Integrated loudness:\s+I:\s+(\S+) LUFS"),
    "peak_dbfs": re.compile(r"Sample peak:\s+Peak:\s+(\S+) dBFS"),
    "true_peak_dbtp": re.compile(r"True peak:\s+Peak:\s+(\S+) dBFS"),
}


class LoudnessError(Exception):
    """A user-facing error; ``code`` is the process exit code (EXIT_USAGE for user errors)."""

    def __init__(self, message, code=EXIT_USAGE):
        super().__init__(message)
        self.code = code


class LoudnessRuntimeError(LoudnessError):
    """A failure after the work started; exits with EXIT_RUNTIME."""

    def __init__(self, message):
        super().__init__(message, code=EXIT_RUNTIME)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="loudness.py",
        description=(
            "Apply the loudness recipe: an ffmpeg two-pass loudnorm on a video file, "
            "or the voice recipe on a FilmCraft project (a file or the open app) through filmcraft-cli."
        ),
        epilog=(
            "examples:\n"
            "  python3 scripts/loudness.py --video clip.mp4 --json\n"
            "  python3 scripts/loudness.py --fcproj project.fcproj --sequence Main --json\n"
            "  python3 scripts/loudness.py --fcproj project.fcproj --dry-run\n"
            "  python3 scripts/loudness.py --bridge 127.0.0.1:7878 --json\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--video", default=None, help="video file for the ffmpeg two-pass loudnorm backend")
    parser.add_argument("--fcproj", default=None, help="FilmCraft project for the in-editor backend")
    parser.add_argument("--bridge", default=None, help="HOST:PORT of the running FilmCraft app: apply to the open sequence, save nothing")
    parser.add_argument("--sequence", default=None, help="sequence name (required when the project has more than one)")
    parser.add_argument("--track", default=DEFAULT_TRACK, help=f"audio track name (default '{DEFAULT_TRACK}')")
    parser.add_argument("--target-i", type=float, default=DEFAULT_TARGET_I, help=f"loudnorm integrated target (default {DEFAULT_TARGET_I:g})")
    parser.add_argument("--target-tp", type=float, default=DEFAULT_TARGET_TP, help=f"loudnorm true-peak target (default {DEFAULT_TARGET_TP:g})")
    parser.add_argument("--target-lra", type=float, default=DEFAULT_TARGET_LRA, help=f"loudnorm LRA target (default {DEFAULT_TARGET_LRA:g})")
    parser.add_argument("--target-lufs", type=float, default=DEFAULT_TARGET_LUFS, help=f"Auto-Match target in LUFS (default {DEFAULT_TARGET_LUFS:g})")
    parser.add_argument("--out", default=None, help="output file (video backend) or project copy (fcproj backend)")
    parser.add_argument("--in-place", action="store_true", help="modify the input project (--fcproj only)")
    parser.add_argument("--dry-run", action="store_true", help="print the commands without changing anything (--fcproj works without filmcraft-cli; --bridge only reads the app)")
    parser.add_argument("--json", action="store_true", help="print a machine-readable summary")
    return parser


def format_number(value):
    """Format a float as an integer when it is whole, else as-is."""
    number = float(value)
    return str(int(number)) if number.is_integer() else str(number)


def parse_loudnorm_json(text):
    """Extract the loudnorm measurement object ffmpeg prints to stderr."""
    match = LOUDNORM_JSON.search(text or "")
    if not match:
        raise LoudnessRuntimeError("ffmpeg did not print loudnorm measurements")
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise LoudnessRuntimeError(f"could not parse loudnorm measurements: {exc}")


def video_output_path(video, out):
    """Return the output path: ``--out`` when given, else ``<stem>_loud`` with the input's suffix."""
    if out:
        return Path(out).expanduser()
    suffix = video.suffix if video.suffix.lower() in VIDEO_SUFFIXES else ".mp4"
    return video.with_name(video.stem + "_loud" + suffix)


def measure_video(video, target_i, target_tp, target_lra):
    """Run loudnorm pass 1 and return the measured values."""
    filter_spec = f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:print_format=json"
    command = [ffmpeg_path(), "-hide_banner", "-i", str(video), "-af", filter_spec, "-f", "null", "-"]
    try:
        result = subprocess.run(command, capture_output=True, text=True)
    except OSError as exc:
        raise LoudnessRuntimeError(f"could not run ffmpeg: {exc}")
    if result.returncode != 0:
        tail = (result.stderr or "").strip().splitlines()
        raise LoudnessRuntimeError(f"ffmpeg loudnorm pass 1 failed: {tail[-1] if tail else 'unknown error'}")
    return parse_loudnorm_json(result.stderr)


def encode_video(video, out_path, measured, target_i, target_tp, target_lra):
    """Run loudnorm pass 2 with the measured values, copying the video stream."""
    filter_spec = (
        f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}"
        f":measured_I={measured['input_i']}:measured_TP={measured['input_tp']}"
        f":measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}"
        f":offset={measured.get('target_offset', 0.0)}:linear=true:print_format=summary"
    )
    command = [
        ffmpeg_path(),
        "-y",
        "-hide_banner",
        "-i",
        str(video),
        "-af",
        filter_spec,
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        "320k",
        str(out_path),
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True)
    except OSError as exc:
        raise LoudnessRuntimeError(f"could not run ffmpeg: {exc}")
    if result.returncode != 0:
        tail = (result.stderr or "").strip().splitlines()
        raise LoudnessRuntimeError(f"ffmpeg loudnorm pass 2 failed: {tail[-1] if tail else 'unknown error'}")


def run_video(video_path, out_path, target_i, target_tp, target_lra):
    """Run the ffmpeg two-pass loudnorm backend and return the summary."""
    started = time.monotonic()
    video = Path(video_path).expanduser()
    if not video.is_file():
        raise LoudnessError(f"video not found: {video}")
    out = video_output_path(video, out_path)
    if out.resolve() == video.resolve():
        raise LoudnessError(f"refusing to overwrite the input video: {video}")
    measured = measure_video(video, target_i, target_tp, target_lra)
    out.parent.mkdir(parents=True, exist_ok=True)
    encode_video(video, out, measured, target_i, target_tp, target_lra)
    return {
        "output": str(out),
        "backend": "ffmpeg",
        "measured": {
            "input_i": float(measured["input_i"]),
            "input_tp": float(measured["input_tp"]),
            "input_lra": float(measured["input_lra"]),
            "input_thresh": float(measured["input_thresh"]),
        },
        "target": {"i": target_i, "tp": target_tp, "lra": target_lra},
        "wall_time_s": round(time.monotonic() - started, 3),
        "llm_cost_usd": 0.0,
    }


def voice_clips(track, track_name, id_key):
    """Return the enabled timeline clips on the track; ``id_key`` names the timeline clip id."""
    clips = [
        {"id": clip[id_key], "start": clip.get("start", 0), "duration": clip.get("duration", 0)}
        for clip in track.get("items") or []
        if clip.get("enabled", True) and clip.get(id_key) is not None
    ]
    if not clips:
        raise LoudnessError(f"no enabled clip on track '{track_name}'")
    return clips


def exec_command(cli, command_id, params, suffix):
    """Build one ``filmcraft-cli exec`` line; string values go bare, the rest as JSON."""
    args = [
        f"{key}={value}" if isinstance(value, str) else f"{key}={json.dumps(value, separators=(',', ':'))}"
        for key, value in params.items()
    ]
    return [cli, "exec", command_id, *args, *suffix]


def build_commands(cli, suffix, clips, target_lufs):
    """Build the voice commands: type, dynamics, then Auto-Match (it must measure after dynamics)."""
    dynamics = {
        "clarity.enabled": True,
        "clarity.dynamics.on": True,
        "clarity.dynamics.amount": DEFAULT_CLARITY_AMOUNT,
    }
    target = float(target_lufs)
    target = int(target) if target.is_integer() else target
    steps = [
        ("essentialSound.setType", {"type": "dialogue", "clips": clips}),
        ("essentialSound.set", {"values": dynamics, "clips": clips}),
        ("essentialSound.autoMatch", {"target": target, "clips": clips}),
    ]
    return [(command_id, exec_command(cli, command_id, params, suffix)) for command_id, params in steps]


def find_limiter(mixer):
    """Return the hard limiter insert already on the master bus, or None."""
    for strip in (mixer or {}).get("strips") or []:
        if strip.get("ref") != MASTER_STRIP:
            continue
        for insert in strip.get("inserts") or []:
            if insert.get("effect") == LIMITER_EFFECT:
                return insert
    return None


def limiter_settings_command(cli, suffix, slot):
    params = {"strip": MASTER_STRIP, "slot": slot, "enabled": True, "params": {"max": LIMITER_CEILING_DB}}
    return exec_command(cli, "mixer.setInsert", params, suffix)


def limiter_add_command(cli, suffix):
    return exec_command(cli, "mixer.addInsert", {"strip": MASTER_STRIP, "effect": LIMITER_EFFECT}, suffix)


def limiter_state(insert):
    """``added`` when there is no limiter, ``updated`` when its settings differ, else ``unchanged``."""
    if insert is None:
        return "added"
    ceiling = (insert.get("params") or {}).get("max")
    if insert.get("enabled", True) and ceiling is not None and abs(ceiling - LIMITER_CEILING_DB) < 0.001:
        return "unchanged"
    return "updated"


def run_step(command, label):
    return parse_reply(run_command(command, label), label)


def apply_recipe(cli, write_suffix, read_suffix, clips, target_lufs, applied):
    """Run the recipe; append every changing command to ``applied`` as it succeeds."""
    matched = []
    for command_id, command in build_commands(cli, write_suffix, clips, target_lufs):
        reply = run_step(command, command_id)
        applied.append(command)
        if command_id == "essentialSound.autoMatch":
            matched = [
                {
                    "clip": entry.get("clip"),
                    "measured_lufs": entry.get("measuredLufs"),
                    "target_lufs": entry.get("targetLufs"),
                    "match_gain": entry.get("gainDb"),
                }
                for entry in (reply or {}).get("clips") or []
            ]
    insert = find_limiter(run_step(exec_command(cli, "mixer.inspect", {}, read_suffix), "mixer.inspect"))
    state = limiter_state(insert)
    if state == "added":
        command = limiter_add_command(cli, write_suffix)
        reply = run_step(command, "mixer.addInsert")
        applied.append(command)
        insert = {"slot": (reply or {}).get("slot", 0)}
    if state != "unchanged":
        command = limiter_settings_command(cli, write_suffix, insert["slot"])
        run_step(command, "mixer.setInsert")
        applied.append(command)
    return matched, state


def parse_ebur128(text):
    """Read integrated loudness and peaks from the ffmpeg ebur128 summary; silence reads as None."""
    summary = (text or "").rpartition("Summary:")[2]
    values = {}
    for key, pattern in EBUR128_FIELDS.items():
        match = pattern.search(summary)
        if not match:
            raise LoudnessRuntimeError("ffmpeg did not print the loudness summary")
        values[key] = None if "inf" in match.group(1) else float(match.group(1))
    return values


def verify_mix(cli, read_suffix, clips):
    """Export a short piece of the mix to a temporary WAV and measure it."""
    start = min(clip["start"] for clip in clips) / TICKS_PER_SECOND
    end = max(clip["start"] + clip["duration"] for clip in clips) / TICKS_PER_SECOND
    end = min(end, start + VERIFY_SECONDS)
    with tempfile.TemporaryDirectory(prefix="loudness-verify-") as folder:
        wav = Path(folder) / "mix.wav"
        params = {
            "path": str(wav),
            "format": "wav",
            "range": "custom",
            "startSeconds": round(start, 3),
            "endSeconds": round(end, 3),
            "wait": True,
        }
        run_step(exec_command(cli, "file.exportMedia", params, read_suffix), "file.exportMedia")
        if not wav.is_file():
            raise LoudnessRuntimeError("the test export wrote no file")
        command = [ffmpeg_path(), "-hide_banner", "-nostats", "-i", str(wav), "-af", "ebur128=peak=sample+true", "-f", "null", "-"]
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode != 0:
            raise LoudnessRuntimeError("ffmpeg could not read the test export")
    return {**parse_ebur128(result.stderr), "start_s": round(start, 3), "end_s": round(end, 3)}


def project_summary(name, track_name, clips, target_lufs, commands, started, **extra):
    return {
        "backend": "filmcraft",
        "sequence": name,
        "track": track_name,
        "clips": [clip["id"] for clip in clips],
        "target_lufs": target_lufs,
        "limiter_ceiling_db": LIMITER_CEILING_DB,
        "commands": [format_command(command) for command in commands],
        "wall_time_s": round(time.monotonic() - started, 3),
        "llm_cost_usd": 0.0,
        **extra,
    }


def planned_commands(cli, suffix, clips, target_lufs, insert):
    """The command lines a dry run prints; without a limiter reading one is added."""
    commands = [command for _, command in build_commands(cli, suffix, [clip["id"] for clip in clips], target_lufs)]
    state = limiter_state(insert)
    if state == "added":
        commands.append(limiter_add_command(cli, suffix))
    if state != "unchanged":
        commands.append(limiter_settings_command(cli, suffix, insert["slot"] if insert else 0))
    return commands


def run_fcproj(project_path, sequence_name, track_name, target_lufs, out_path, in_place, dry_run):
    """Apply the voice recipe to a project file and return the summary."""
    started = time.monotonic()
    project = Path(project_path).expanduser()
    if not project.is_file():
        raise LoudnessError(f"project not found: {project}")
    data = load_project_json(project)
    items = (data.get("project") or {}).get("items")
    if not isinstance(items, dict):
        raise LoudnessError(f"'{project}' is not a FilmCraft project (no project.items)")
    name, sequence_item = select_sequence(items, sequence_name)
    track = select_track(sequence_item, track_name, "audio_tracks")
    clips = voice_clips(track, track_name, "id")

    if in_place:
        target = project
    else:
        target = Path(out_path).expanduser() if out_path else project.with_name(project.stem + "_loudness.fcproj")

    cli = resolve_cli(required=not dry_run)
    write_suffix = ["--project", str(target), "--save", "--compact"]
    read_suffix = ["--project", str(target), "--compact"]
    # The mixer and the export act on the active sequence, so open the chosen one first.
    opening = []
    if len(find_sequences(items)) > 1:
        opening.append(exec_command(cli, "sequence.open", {"item": sequence_item.get("id")}, write_suffix))

    if dry_run:
        commands = opening + planned_commands(cli, write_suffix, clips, target_lufs, None)
        return project_summary(
            name, track_name, clips, target_lufs, commands, started,
            output=str(target), measured=None, verify=None, limiter=None, dry_run=True,
        )

    if not in_place:
        shutil.copy2(project, target)

    for command in opening:
        run_step(command, "sequence.open")
    applied = []
    matched, state = apply_recipe(cli, write_suffix, read_suffix, [clip["id"] for clip in clips], target_lufs, applied)
    verify = verify_mix(cli, read_suffix, clips)
    return project_summary(
        name, track_name, clips, target_lufs, opening + applied, started,
        output=str(target), measured=matched, verify=verify, limiter=state, dry_run=False,
    )


def undo_hint(steps):
    if not steps:
        return "nothing was changed"
    return f"nothing was saved; to undo, press Ctrl+Z {steps} time(s) in FilmCraft (Edit > Undo)"


def run_bridge(address, sequence_name, track_name, target_lufs, dry_run):
    """Apply the voice recipe to the sequence open in the running app, without saving."""
    started = time.monotonic()
    if not BRIDGE_ADDRESS.match(address):
        raise LoudnessError(f"--bridge needs HOST:PORT, got '{address}'")
    cli = resolve_cli()
    suffix = ["--bridge", address, "--compact"]
    reply = run_step([cli, *suffix, "inspect", "sequence"], "inspect sequence")
    sequence = (reply or {}).get("sequence", reply) or {}
    name = sequence.get("name")
    if not name:
        raise LoudnessError("no sequence is open in FilmCraft")
    if sequence_name and sequence_name != name:
        raise LoudnessError(f"sequence '{sequence_name}' is not the one open in FilmCraft ('{name}'): open it in the app first")
    tracks = {track.get("name"): track for track in sequence.get("audio") or []}
    if track_name not in tracks:
        found = ", ".join(sorted(str(key) for key in tracks)) or "none"
        raise LoudnessError(f"unknown track '{track_name}' (tracks found: {found})")
    clips = voice_clips(tracks[track_name], track_name, "clip")

    if dry_run:
        insert = find_limiter(run_step(exec_command(cli, "mixer.inspect", {}, suffix), "mixer.inspect"))
        return project_summary(
            name, track_name, clips, target_lufs, planned_commands(cli, suffix, clips, target_lufs, insert), started,
            output=None, bridge=address, measured=None, verify=None, limiter=limiter_state(insert),
            undo_steps=0, dry_run=True,
        )

    applied = []
    try:
        matched, state = apply_recipe(cli, suffix, suffix, [clip["id"] for clip in clips], target_lufs, applied)
        verify = verify_mix(cli, suffix, clips)
    except (LoudnessError, FilmCraftError) as exc:
        raise LoudnessRuntimeError(f"{exc}\n{len(applied)} step(s) applied before the failure: {undo_hint(len(applied))}")
    return project_summary(
        name, track_name, clips, target_lufs, applied, started,
        output=None, bridge=address, measured=matched, verify=verify, limiter=state,
        undo_steps=len(applied), dry_run=False,
    )


def print_summary(summary):
    if summary["backend"] == "ffmpeg":
        measured = summary["measured"]
        target = summary["target"]
        print(f"measured: I={measured['input_i']} LUFS, TP={measured['input_tp']} dBTP, LRA={measured['input_lra']} LU")
        print(f"target: I={target['i']} LUFS, TP={target['tp']} dBTP, LRA={target['lra']} LU")
        print(f"written: {summary['output']}")
        return
    if summary.get("dry_run"):
        for command in summary["commands"]:
            print(command)
        return
    for entry in summary["measured"]:
        print(
            f"clip {entry['clip']}: measured {entry['measured_lufs']} LUFS, "
            f"target {entry['target_lufs']} LUFS, gain {entry['match_gain']} dB"
        )
    print(f"master limiter ({summary['limiter_ceiling_db']} dB): {summary['limiter']}")
    verify = summary["verify"]
    print(
        f"test export {verify['start_s']}-{verify['end_s']} s: {verify['integrated_lufs']} LUFS integrated, "
        f"peak {verify['peak_dbfs']} dBFS, true peak {verify['true_peak_dbtp']} dBTP"
    )
    if summary.get("bridge"):
        print(undo_hint(summary["undo_steps"]))
    else:
        print(f"written: {summary['output']}")


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if sum(bool(value) for value in (args.video, args.fcproj, args.bridge)) != 1:
            raise LoudnessError("exactly one of --video, --fcproj and --bridge is required")
        if args.bridge:
            if args.out or args.in_place:
                raise LoudnessError("--out and --in-place do not apply to --bridge: nothing is saved")
            summary = run_bridge(args.bridge, args.sequence, args.track, args.target_lufs, args.dry_run)
        elif args.video:
            if args.in_place:
                raise LoudnessError("--in-place is only valid with --fcproj")
            if args.dry_run:
                raise LoudnessError("--dry-run is only valid with --fcproj")
            summary = run_video(args.video, args.out, args.target_i, args.target_tp, args.target_lra)
        else:
            if args.out and args.in_place:
                raise LoudnessError("--out and --in-place are mutually exclusive")
            summary = run_fcproj(
                args.fcproj,
                args.sequence,
                args.track,
                args.target_lufs,
                args.out,
                args.in_place,
                args.dry_run,
            )
    except (LoudnessError, FilmCraftError) as exc:
        return report_error(exc, exc.code, args.json)

    if args.json:
        print(json.dumps(summary))
    else:
        print_summary(summary)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
