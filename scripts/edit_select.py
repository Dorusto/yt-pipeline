#!/usr/bin/env python3
"""Turn a long Mode B rough cut into a shorter edit from a list of spoken spans.

The rough cut keeps everything that was said; a clip needs a chosen part of it, in
the order of the story. Each span names where it starts and ends by the words
spoken, or by seconds, and the output keeps only the rough cut's windows inside the
spans, in the order of the list, with the screen and camera pairs intact. No model
call: the choice is made by whoever writes the selection file.

A word-based span (from/to) is padded by --span-pad-in-s before the first word and
--span-pad-out-s after the last word, never past the neighbouring word and never
outside the clip; an in_s/out_s span and a raw span keep their exact times.

The kept length is compared with edit.target_minutes (min, max, hard_max) from
the config or --target-min / --target-max / --target-hard-max, and reported as
under, within, over or over_hard. It is advisory.

When any span carries a chapter, the tool writes chapters.json (validated against
schemas/chapters.schema.json) next to --out, or at --chapters-out: the first span
carrying a new title starts that chapter, and each chapter's start_s is the kept
length before it on the new timeline (after --min-piece-s drops). No chapter fields
means no chapters file.

Selection file (YAML):
  brief: what this edit is
  spans:
    - session: camera 2026-10-17 22-25-44   # the camera file stem
      at: "01:22"                           # optional: search from here (mm:ss or seconds)
      from: the words that open the span
      to: the words that close it
      label: optional note for the decisions list
      chapter: "Intro"                      # optional: starts a chapter at this span
      view: camera                          # optional: full-frame camera, no screen in this span
      raw: true                             # optional: keep the span uncut, ignoring the rough cut's removals
    - session: camera 2026-10-17 22-25-44
      in_s: 120.5
      out_s: 140.0

Examples:
  python scripts/edit_select.py edit.json selection.yaml --words-dir words/ --out clip.json
  python scripts/edit_select.py edit.json selection.yaml --words-dir words/ --out clip.json --dry-run --json

Exit codes: 0 done, 2 usage or input error (nothing written).
"""

import argparse
import copy
import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path

import common  # noqa: F401
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common.config import ConfigError, edit_target_minutes  # noqa: E402
from common.errors import report_error  # noqa: E402
from common.exit_codes import EXIT_OK, EXIT_USAGE  # noqa: E402
from common.jsonio import now_iso  # noqa: E402
from common.schema import SchemaError, validate_or_raise  # noqa: E402
from common.sessions import is_camera_slot  # noqa: E402
from common.summary import summary_fields  # noqa: E402

DEFAULT_MIN_PIECE_S = 0.3
DEFAULT_SPAN_PAD_IN_S = 0.25
DEFAULT_SPAN_PAD_OUT_S = 0.45
SCHEMA_VERSION = "0.1"
SEARCH_BACK_S = 5.0
TOOL = "scripts/edit_select.py"


class SelectError(Exception):
    """An input problem: nothing was written."""


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="Keep chosen spoken spans of a Mode B rough cut, in the order of the list.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("Selection file", 1)[1].join(["Selection file", ""]),
    )
    parser.add_argument("edit", help="the rough cut edit.json (read-only)")
    parser.add_argument("selection", help="the YAML list of spans")
    parser.add_argument("--words-dir", required=True, help="folder with <camera stem>_words.json files")
    parser.add_argument("--out", required=True, help="the edit.json to write")
    parser.add_argument(
        "--chapters-out",
        default=None,
        help="the chapters.json to write when the selection carries chapter fields (default: next to --out)",
    )
    parser.add_argument(
        "--min-piece-s",
        type=float,
        default=DEFAULT_MIN_PIECE_S,
        help=f"drop kept pieces shorter than this (default {DEFAULT_MIN_PIECE_S})",
    )
    parser.add_argument(
        "--span-pad-in-s",
        type=float,
        default=DEFAULT_SPAN_PAD_IN_S,
        help=f"seconds kept before a word-based span's first word (default {DEFAULT_SPAN_PAD_IN_S})",
    )
    parser.add_argument(
        "--span-pad-out-s",
        type=float,
        default=DEFAULT_SPAN_PAD_OUT_S,
        help=f"seconds kept after a word-based span's last word (default {DEFAULT_SPAN_PAD_OUT_S})",
    )
    parser.add_argument("--target-min", type=float, help="shortest wanted clip in minutes (default: edit.target_minutes.min in the config)")
    parser.add_argument("--target-max", type=float, help="longest wanted clip in minutes (default: edit.target_minutes.max)")
    parser.add_argument("--target-hard-max", type=float, help="longest the clip may run when material would be lost (default: edit.target_minutes.hard_max)")
    parser.add_argument("--dry-run", action="store_true", help="resolve the spans and write nothing")
    parser.add_argument("--json", action="store_true", help="print a machine-readable summary")
    return parser.parse_args(argv)


def normalise(token):
    """Lower-case a spoken word and drop its punctuation and diacritics."""
    decomposed = unicodedata.normalize("NFD", token.lower())
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return re.sub(r"[^\w]", "", plain)


def phrase_tokens(text):
    return [token for token in (normalise(part) for part in str(text).split()) if token]


def parse_time(value):
    """Return seconds from a number or an mm:ss / hh:mm:ss string."""
    if isinstance(value, (int, float)):
        return float(value)
    try:
        parts = [float(part) for part in str(value).split(":")]
    except ValueError as error:
        raise SelectError(f"bad time {value!r}") from error
    seconds = 0.0
    for part in parts:
        seconds = seconds * 60 + part
    return seconds


def load_words(words_dir, session):
    path = Path(words_dir) / f"{session}_words.json"
    if not path.is_file():
        raise SelectError(f"no word file for session {session!r}: {path}")
    document = json.loads(path.read_text(encoding="utf-8"))
    words = []
    for segment in document.get("segments", []):
        for word in segment.get("words", []):
            token = normalise(word["word"])
            if token:
                words.append({"token": token, "start": float(word["start"]), "end": float(word["end"])})
    return words


def find_phrase(words, tokens, after_s):
    """Return the word index range where the phrase starts at or after after_s.

    Letters are compared without the word breaks: Whisper can split a hyphenated
    word (``brain`` + ``-ul``) in a place the written phrase does not.
    """
    target = "".join(tokens)
    if not target:
        return None
    for index, word in enumerate(words):
        if word["start"] < after_s or not target.startswith(word["token"]):
            continue
        spoken = ""
        for last in range(index, len(words)):
            spoken += words[last]["token"]
            if spoken == target:
                return index, last
            if not target.startswith(spoken):
                break
    return None


def source_duration(document, session):
    """Return the session camera source's duration in seconds, or None."""
    for source in (document or {}).get("sources") or []:
        if Path(str(source.get("file", ""))).stem == session:
            value = source.get("duration_s")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return float(value)
            return None
    return None


def resolve_span(span, position, words_dir, cache, document, span_pad_in_s, span_pad_out_s):
    """Return (session, in_s, out_s) for one span of the selection."""
    label = f"span {position}"
    session = span.get("session")
    if not session:
        raise SelectError(f"{label}: no session")
    if "in_s" in span or "out_s" in span:
        in_s, out_s = parse_time(span.get("in_s", 0)), parse_time(span.get("out_s", 0))
    else:
        if not span.get("from") or not span.get("to"):
            raise SelectError(f"{label}: give from and to, or in_s and out_s")
        words = cache.setdefault(session, load_words(words_dir, session))
        after = max(0.0, parse_time(span.get("at", 0)) - SEARCH_BACK_S)
        opening = find_phrase(words, phrase_tokens(span["from"]), after)
        if opening is None:
            raise SelectError(f"{label}: words not found after {after:.0f} s: {span['from']!r}")
        closing = find_phrase(words, phrase_tokens(span["to"]), words[opening[0]]["start"])
        if closing is None:
            raise SelectError(f"{label}: closing words not found: {span['to']!r}")
        in_s, out_s = words[opening[0]]["start"], words[closing[1]]["end"]
        if not span.get("raw"):
            in_s = in_s - span_pad_in_s
            if opening[0] > 0:
                in_s = max(in_s, words[opening[0] - 1]["end"] + 0.05)
            in_s = max(0.0, in_s)
            out_s = out_s + span_pad_out_s
            if closing[1] + 1 < len(words):
                out_s = min(out_s, words[closing[1] + 1]["start"] - 0.05)
            duration = source_duration(document, session)
            if duration is not None:
                out_s = min(out_s, duration)
    if out_s <= in_s:
        raise SelectError(f"{label}: ends before it starts ({in_s:.2f} to {out_s:.2f})")
    return session, in_s, out_s


def pair_windows(document):
    """Return the rough cut's windows per camera stem: [(camera_slot, screen_slot or None)]."""
    by_id = {}
    for slot in document["video"]:
        by_id.setdefault(slot["id"], []).append(slot)
    windows = {}
    for slots in by_id.values():
        camera = next((slot for slot in slots if is_camera_slot(slot, document)), None)
        if camera is None:
            continue
        screen = next((slot for slot in slots if slot is not camera and not is_camera_slot(slot, document)), None)
        windows.setdefault(Path(camera["clip"]).stem, []).append((camera, screen))
    for pairs in windows.values():
        pairs.sort(key=lambda pair: pair[0]["in_s"])
    return windows


def offset_screen(screen, camera, in_s, out_s):
    """The screen slot for an uncut camera span, with the pair's sync offset."""
    if screen is None:
        return None
    offset = screen["in_s"] - camera["in_s"]
    return dict(screen, in_s=in_s + offset, out_s=out_s + offset)


def clipped_slot(slot, slot_id, in_s, out_s, reason):
    piece = copy.deepcopy(slot)
    piece.update({"id": slot_id, "in_s": in_s, "out_s": out_s, "reason": reason})
    return piece


def select(document, spans, words_dir, min_piece_s, span_pad_in_s, span_pad_out_s):
    """Return (video, decisions, rows, chapters) for the spans, in the order of the list."""
    windows = pair_windows(document)
    cache = {}
    video, decisions, rows, chapters = [], [], [], []
    kept_before = 0.0
    current_chapter = None
    for position, span in enumerate(spans, 1):
        chapter = span.get("chapter")
        if chapter is not None:
            if not isinstance(chapter, str) or not chapter.strip():
                raise SelectError(f"span {position}: chapter must be a non-empty string")
            chapter = chapter.strip()
            if chapter != current_chapter:
                chapters.append({"start_s": round(kept_before, 3), "title": chapter})
                current_chapter = chapter
        session, in_s, out_s = resolve_span(span, position, words_dir, cache, document, span_pad_in_s, span_pad_out_s)
        if session not in windows:
            raise SelectError(f"span {position}: session {session!r} is not in the edit")
        label = span.get("label") or f"span {position}"
        pieces = 0
        kept = 0.0
        pairs = windows[session]
        if span.get("raw"):
            camera, screen = pairs[len(pairs) // 2]
            pairs = [(dict(camera, in_s=in_s, out_s=out_s), offset_screen(screen, camera, in_s, out_s))]
        for camera, screen in pairs:
            start, end = max(camera["in_s"], in_s), min(camera["out_s"], out_s)
            if end - start < min_piece_s:
                continue
            pieces += 1
            kept += end - start
            slot_id = f"s{position:03d}p{pieces:03d}"
            if screen is not None and span.get("view") != "camera":
                offset = screen["in_s"] - camera["in_s"]
                video.append(clipped_slot(screen, slot_id, start + offset, end + offset, label))
            video.append(clipped_slot(camera, slot_id, start, end, label))
        if not pieces:
            raise SelectError(f"span {position}: nothing of the rough cut is left inside {in_s:.2f} to {out_s:.2f}")
        decisions.append(
            {
                "id": f"s{position:03d}",
                "status": "used",
                "reason": label,
                "slot": None,
                "score": None,
                "clip": f"{session}.mp4",
                "window_in_s": in_s,
                "window_out_s": out_s,
            }
        )
        rows.append(
            {"span": position, "session": session, "in_s": round(in_s, 2), "out_s": round(out_s, 2), "pieces": pieces, "kept_s": round(kept, 2), "label": label}
        )
        kept_before += kept
    return video, decisions, rows, chapters


def length_check(total_s, target):
    """Compare the kept length with the wanted one. Advisory: it never stops the run."""
    low, high, hard = target["min"], target["max"], target["hard_max"]
    if low is None and high is None and hard is None:
        return None
    minutes = total_s / 60
    ceiling = hard if hard is not None else high
    if low is not None and minutes < low:
        status = "under"
    elif high is not None and minutes > high:
        status = "over_hard" if ceiling is not None and minutes > ceiling else "over"
    else:
        status = "within"
    return {"status": status, "minutes": round(minutes, 2), **{key: value for key, value in target.items() if value is not None}}


def run(args):
    started = time.monotonic()
    document = json.loads(Path(args.edit).read_text(encoding="utf-8"))
    selection = yaml.safe_load(Path(args.selection).read_text(encoding="utf-8")) or {}
    spans = selection.get("spans")
    if not spans:
        raise SelectError(f"no spans in {args.selection}")
    video, decisions, rows, chapters = select(document, spans, args.words_dir, args.min_piece_s, args.span_pad_in_s, args.span_pad_out_s)
    used = {slot["clip"] for slot in video}
    result = copy.deepcopy(document)
    result["video"] = video
    result["decisions"] = decisions
    result["sources"] = [source for source in document["sources"] if source["file"] in used]
    result["tool"] = TOOL
    result.setdefault("brief", {})["text"] = selection.get("brief") or result["brief"].get("text")
    total = sum(row["kept_s"] for row in rows)
    result["brief"]["target_duration_s"] = round(total, 2)
    result["brief"]["order"] = None
    check = length_check(total, edit_target_minutes(args.target_min, args.target_max, args.target_hard_max))
    chapters_path = None
    chapters_document = None
    if chapters:
        chapters_path = Path(args.chapters_out) if args.chapters_out else Path(args.out).parent / "chapters.json"
        chapters_document = {
            "schema_version": SCHEMA_VERSION,
            "generated_at": now_iso(),
            "tool": TOOL,
            "chapters": chapters,
        }
        try:
            validate_or_raise(chapters_document, "chapters")
        except SchemaError as exc:
            raise SelectError(f"chapters do not match the schema: {exc}")
    summary = {
        "ok": True,
        "output": None if args.dry_run else args.out,
        "spans": rows,
        "duration_s": round(total, 2),
        "slots": len(video),
        "length": check,
        "chapters": chapters or None,
        "chapters_out": None if chapters_path is None or args.dry_run else str(chapters_path),
    }
    if not args.dry_run:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        temp = out.with_suffix(out.suffix + ".tmp")
        temp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, out)
        if chapters_document is not None:
            chapters_path.parent.mkdir(parents=True, exist_ok=True)
            temp = chapters_path.with_suffix(chapters_path.suffix + ".tmp")
            temp.write_text(json.dumps(chapters_document, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp, chapters_path)
    summary.update(summary_fields(started, 0.0))
    return summary


def main(argv=None):
    args = parse_args(argv)
    try:
        summary = run(args)
    except (SelectError, ConfigError, OSError, ValueError, yaml.YAMLError) as error:
        return report_error(error, EXIT_USAGE, args.json)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False))
    else:
        for row in summary["spans"]:
            print(f"{row['span']:3d} {row['in_s']:8.2f}-{row['out_s']:8.2f} {row['kept_s']:7.2f}s {row['label']}")
        print(f"total {summary['duration_s']:.1f} s in {summary['slots']} slots")
        if summary["chapters"]:
            for chapter in summary["chapters"]:
                print(f"chapter {chapter['start_s']:8.2f} {chapter['title']}")
            if summary["chapters_out"]:
                print(f"chapters: {len(summary['chapters'])} -> {summary['chapters_out']}")
            else:
                print(f"chapters: {len(summary['chapters'])} (dry run)")
        check = summary["length"]
        if check:
            wanted = f"{check.get('min', '-')}-{check.get('max', '-')} min"
            print(f"length {check['minutes']} min, wanted {wanted}: {check['status']}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
