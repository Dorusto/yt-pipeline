#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check a finished export before upload: In/Out range, duration and decode.

Reads a FilmCraft project (read-only) and the exported video, then reports three
checks: the sequence In/Out marks cover the whole sequence, the video duration
matches the sequence duration within 0.5 s, and the file decodes without errors.
No model is called; ``llm_cost_usd`` is always 0.0.

Usage:
    python3 scripts/check_export.py PROJECT.fcproj VIDEO [--sequence NAME] [--json]

Exit codes: 0 all checks pass, 1 a check failed, 2 usage or input error,
3 ffmpeg or ffprobe missing from PATH.
"""

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from common.constants import TICKS_PER_SECOND
from common.errors import report_error
from common.exit_codes import EXIT_OK, EXIT_ATTENTION, EXIT_USAGE, EXIT_RUNTIME
from common.ffmpeg_tools import ffmpeg_path, probe_duration
from common.filmcraft import (
    FilmCraftError,
    load_project_json,
    select_sequence,
    sequence_block,
)
from common.summary import summary_fields

CHECK_TOLERANCE_S = 0.5
DETAIL_MAX_CHARS = 200


class CheckExportError(Exception):
    """An input problem: nothing ran."""


class CheckExportRuntimeError(Exception):
    """A failure after the work started; exits with EXIT_RUNTIME."""


def build_parser():
    parser = argparse.ArgumentParser(
        prog="check_export.py",
        description=(
            "Check a finished export before upload: the sequence In/Out marks cover "
            "the whole sequence, the video duration matches the sequence duration and "
            "the file decodes without errors."
        ),
        epilog=(
            "examples:\n"
            "  python3 scripts/check_export.py project.fcproj final.mp4 --json\n"
            "  python3 scripts/check_export.py project.fcproj final.mp4 --sequence Main\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("project", help="FilmCraft project file (JSON, read-only)")
    parser.add_argument("video", help="the exported video file")
    parser.add_argument(
        "--sequence",
        default=None,
        help="sequence name (required when the project has more than one)",
    )
    parser.add_argument("--json", action="store_true", help="print a machine-readable summary")
    return parser


def _ticks(value):
    """A tick count from a project value; a missing or non-numeric value counts as 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return value


def sequence_duration(sequence_item):
    """The sequence length in seconds: the furthest clip end over every video and audio track."""
    block = sequence_block(sequence_item)
    end_ticks = 0
    for track_key in ("video_tracks", "audio_tracks"):
        for track in block.get(track_key) or []:
            for clip in track.get("items") or []:
                end_ticks = max(end_ticks, _ticks(clip.get("start")) + _ticks(clip.get("duration")))
    return end_ticks / TICKS_PER_SECOND


def parse_mark(value, field):
    """Return a sequence mark in seconds, or None when unset; raise on a non-numeric value."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CheckExportError(f"sequence {field} must be a number of ticks or null, got {value!r}")
    return float(value) / TICKS_PER_SECOND


def check_in_out(sequence_item, duration_s):
    """The In/Out check: a set range must cover the whole sequence within 0.5 s."""
    block = sequence_block(sequence_item)
    mark_in = parse_mark(block.get("mark_in"), "mark_in")
    mark_out = parse_mark(block.get("mark_out"), "mark_out")
    if mark_in is None and mark_out is None:
        return {"name": "in_out_range", "ok": True, "detail": "no In/Out range set"}
    ok = (mark_in is None or mark_in <= CHECK_TOLERANCE_S) and (
        mark_out is None or mark_out >= duration_s - CHECK_TOLERANCE_S
    )
    start = "none" if mark_in is None else f"{mark_in:.3f}"
    end = "none" if mark_out is None else f"{mark_out:.3f}"
    detail = f"In/Out {start} to {end} s, sequence {duration_s:.3f} s"
    return {"name": "in_out_range", "ok": ok, "detail": detail}


def check_duration(video_duration, duration_s):
    """The duration check: the video against the sequence, tolerance 0.5 s."""
    if video_duration is None:
        return {"name": "duration", "ok": False, "detail": "ffprobe could not read the video"}
    ok = abs(video_duration - duration_s) <= CHECK_TOLERANCE_S
    detail = (
        f"video {video_duration:.3f} s, sequence {duration_s:.3f} s, "
        f"tolerance {CHECK_TOLERANCE_S:.1f} s"
    )
    return {"name": "duration", "ok": ok, "detail": detail}


def check_decode(video):
    """The decode check: a full ffmpeg decode must print no error and exit 0."""
    try:
        result = subprocess.run(
            [ffmpeg_path(), "-v", "error", "-i", str(video), "-f", "null", "-"],
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        raise CheckExportRuntimeError(f"could not run ffmpeg: {exc}")
    stderr = (result.stderr or "").strip()
    if result.returncode != 0 or stderr:
        first = stderr.splitlines()[0][:DETAIL_MAX_CHARS] if stderr else f"ffmpeg exited {result.returncode}"
        return {"name": "decode", "ok": False, "detail": first}
    return {"name": "decode", "ok": True, "detail": "no decode errors"}


def require_binaries():
    """Raise when ffmpeg or ffprobe is missing from PATH."""
    for name in ("ffmpeg", "ffprobe"):
        if shutil.which(name) is None:
            raise CheckExportRuntimeError(f"{name} not found on PATH")


def run(args):
    """Run the three checks and return the summary."""
    started = time.monotonic()
    project_path = Path(args.project).expanduser()
    video_path = Path(args.video).expanduser()
    data = load_project_json(project_path)
    project_block = data.get("project") if isinstance(data, dict) else None
    if not isinstance(project_block, dict) or not isinstance(project_block.get("items"), dict):
        raise CheckExportError(f"'{project_path}' is not a FilmCraft project (no project.items)")
    name, sequence_item = select_sequence(project_block["items"], args.sequence)
    if not video_path.is_file():
        raise CheckExportError(f"video not found: {video_path}")
    try:
        with open(video_path, "rb"):
            pass
    except OSError as exc:
        raise CheckExportError(f"cannot read video '{video_path}': {exc}")
    require_binaries()
    duration_s = sequence_duration(sequence_item)
    video_duration = probe_duration(video_path)
    checks = [
        check_in_out(sequence_item, duration_s),
        check_duration(video_duration, duration_s),
        check_decode(video_path),
    ]
    return {
        "ok": all(check["ok"] for check in checks),
        "project": str(project_path),
        "video": str(video_path),
        "sequence": name,
        "sequence_duration_s": round(duration_s, 3),
        "video_duration_s": None if video_duration is None else round(video_duration, 3),
        "checks": checks,
        **summary_fields(started, 0.0),
    }


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        summary = run(args)
    except CheckExportError as exc:
        return report_error(exc, EXIT_USAGE, args.json)
    except CheckExportRuntimeError as exc:
        return report_error(exc, EXIT_RUNTIME, args.json)
    except FilmCraftError as exc:
        return report_error(exc, exc.code, args.json)

    if args.json:
        print(json.dumps(summary))
    else:
        for check in summary["checks"]:
            mark = "[ok]" if check["ok"] else "[fail]"
            print(f"{mark} {check['name']}: {check['detail']}")
        failed = sum(1 for check in summary["checks"] if not check["ok"])
        print("all checks passed" if not failed else f"{failed} checks failed")
    return EXIT_OK if summary["ok"] else EXIT_ATTENTION


if __name__ == "__main__":
    sys.exit(main())
