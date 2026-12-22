#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Put the screen capture back under a Mode B cut the owner edited on the camera track.

During the review pause the owner deletes everything on ``Screen 1`` and edits only
``Camera 1``. This tool reads that saved project (read-only) and writes a new
project where every camera clip has its screen clip again: same start, same
length, and the screen source read from the camera position plus the session's
``sync_offset_s`` from ``sessions.yaml``. It never overwrites the project it reads.

Usage:
    python3 scripts/place_screen.py PROJECT.fcproj --out PROJECT_SCREEN.fcproj
        [--sessions sessions.yaml] [--sequence NAME] [--skip CAMERA_STEM ...]
        [--dry-run] [--json]

``--skip`` names a camera file stem (e.g. ``camera 2026-11-01 20-39-13``) whose
clips stay camera-only, for talking-head passages. A session with no screen file
stays camera-only too. No model is called; ``llm_cost_usd`` is always 0.0.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

import common  # noqa: F401
import yaml

from common.constants import CAMERA_TRACK, SCREEN_TRACK, TICKS_PER_SECOND
from common.errors import report_error
from common.exit_codes import EXIT_OK, EXIT_USAGE
from common.filmcraft import FilmCraftError, load_project_json, select_sequence, sequence_block
from common.summary import summary_fields


class PlaceScreenError(Exception):
    """A user-facing input problem: nothing is written."""


def build_parser():
    parser = argparse.ArgumentParser(
        prog="place_screen.py",
        description="Place the screen capture under every clip of the camera track of an edited Mode B project.",
        epilog=(
            "examples:\n"
            "  python3 scripts/place_screen.py project.fcproj --out project_screen.fcproj --dry-run\n"
            "  python3 scripts/place_screen.py project.fcproj --out project_screen.fcproj "
            "--skip 'camera 2026-11-01 20-39-13' --json\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("project", help="the edited FilmCraft project (read-only)")
    parser.add_argument("--out", required=True, help="the project to write (must not be the input)")
    parser.add_argument("--sessions", default=None, help="sessions.yaml of the Mode B run (default: next to the project)")
    parser.add_argument("--sequence", default=None, help="sequence name (required when the project has more than one)")
    parser.add_argument("--skip", action="append", default=[], help="camera file stem that stays camera-only (repeatable)")
    parser.add_argument("--dry-run", action="store_true", help="plan the screen clips and write nothing")
    parser.add_argument("--json", action="store_true", help="print a machine-readable summary")
    return parser


def load_session_map(path):
    """Return ``{camera file name: (screen file name, offset seconds)}`` from sessions.yaml."""
    try:
        document = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as error:
        raise PlaceScreenError(f"cannot read sessions file '{path}': {error}")
    mapping = {}
    for session in document.get("sessions") or []:
        camera, screen = session.get("camera"), session.get("screen")
        if not camera or not screen:
            continue
        mapping[Path(camera).name] = (Path(screen).name, float(session.get("sync_offset_s") or 0.0))
    if not mapping:
        raise PlaceScreenError(f"no paired camera and screen in '{path}'")
    return mapping


def media_by_name(items):
    """Return ``{file name: (item id, duration ticks)}`` for the project's media items."""
    found = {}
    for key, value in items.items():
        media = (value.get("kind") or {}).get("Media")
        if media:
            found[value.get("name")] = (int(key), int((media.get("info") or {}).get("duration") or 0))
    return found


def screen_clip_for(camera_clip, screen_item, screen_name, screen_duration, offset_s, clip_id):
    """The screen clip under ``camera_clip``, trimmed to the screen file's range, or None."""
    shift = round(offset_s * TICKS_PER_SECOND)
    start = int(camera_clip["start"])
    duration = int(camera_clip["duration"])
    source_in = int(camera_clip["source_in"]) + shift
    if source_in < 0:
        start, duration, source_in = start - source_in, duration + source_in, 0
    if screen_duration and source_in + duration > screen_duration:
        duration = screen_duration - source_in
    if duration <= 0:
        return None
    clip = dict(camera_clip)
    clip.update({"id": clip_id, "item": screen_item, "name": screen_name, "start": start, "duration": duration, "source_in": source_in})
    clip["effects"] = []
    clip.pop("markers", None)
    return clip


def place(project_path, sessions_path, sequence_name, skip):
    """Return ``(project data, summary fields)`` with the screen clips added."""
    data = load_project_json(project_path)
    block = data.get("project")
    if not isinstance(block, dict) or not isinstance(block.get("items"), dict):
        raise PlaceScreenError(f"'{project_path}' is not a FilmCraft project (no project.items)")
    sequence_name, sequence_item = select_sequence(block["items"], sequence_name)
    tracks = {track.get("name"): track for track in sequence_block(sequence_item).get("video_tracks") or []}
    for name in (CAMERA_TRACK, SCREEN_TRACK):
        if name not in tracks:
            raise PlaceScreenError(f"the sequence has no '{name}' track (found: {', '.join(sorted(map(str, tracks)))})")
    if tracks[SCREEN_TRACK].get("items"):
        raise PlaceScreenError(f"'{SCREEN_TRACK}' is not empty: delete its clips first, this tool only fills an empty track")
    sessions = load_session_map(sessions_path)
    media = media_by_name(block["items"])
    next_id = int(block["next_id"])
    skipped = {Path(stem).stem for stem in skip}
    placed, camera_only, warnings = [], 0, []
    for clip in sorted(tracks[CAMERA_TRACK].get("items") or [], key=lambda entry: entry["start"]):
        name = clip.get("name")
        stem = Path(name or "").stem
        if stem in skipped or name not in sessions:
            camera_only += 1
            continue
        screen_name, offset_s = sessions[name]
        if screen_name not in media:
            warnings.append(f"screen file '{screen_name}' is not in the project: clip at {clip['start']} stays camera-only")
            camera_only += 1
            continue
        if float(clip.get("speed") or 1.0) != 1.0:
            warnings.append(f"clip '{name}' at {clip['start']} has a speed change: the screen clip is not retimed")
        screen_item, screen_duration = media[screen_name]
        made = screen_clip_for(clip, screen_item, screen_name, screen_duration, offset_s, next_id)
        if made is None:
            camera_only += 1
            continue
        next_id += 1
        placed.append(made)
    tracks[SCREEN_TRACK]["items"] = placed
    block["next_id"] = next_id
    fields = {"sequence": sequence_name, "screen_clips": len(placed), "camera_only_clips": camera_only, "warnings": warnings}
    return data, fields


def write_project(data, out):
    """Write the project JSON atomically."""
    target = Path(out).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(target.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, target)


def run(args):
    started = time.monotonic()
    project = Path(args.project).expanduser()
    out = Path(args.out).expanduser()
    if out.resolve() == project.resolve():
        raise PlaceScreenError("--out must not be the input project: the edited cut is never overwritten")
    sessions = args.sessions or project.parent / "sessions.yaml"
    data, fields = place(project, sessions, args.sequence, args.skip)
    if not args.dry_run:
        write_project(data, out)
    summary = {"ok": True, "output": None if args.dry_run else str(out), **fields}
    summary.update(summary_fields(started, 0.0))
    return summary


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        summary = run(args)
    except (PlaceScreenError, OSError) as error:
        return report_error(error, EXIT_USAGE, args.json)
    except FilmCraftError as error:
        return report_error(error, error.code, args.json)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False))
    else:
        target = summary["output"] or "nothing written (dry run)"
        print(f"{summary['screen_clips']} screen clips, {summary['camera_only_clips']} camera-only: {target}")
        for warning in summary["warnings"]:
            print(f"warning: {warning}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
