#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Write the publishing sheet of the rendered Shorts.

Usage:
    python3 scripts/shorts_kit.py --candidates FILE --shorts-dir DIR \
        --main-url URL --start-date YYYY-MM-DD [--time HH:MM] [--every-days N] \
        [--metadata FILE] [--force] [--json]

``shorts_kit.py`` reads ``shorts_candidates.json`` and the Shorts that
``shorts_generator.py --candidates`` rendered, and writes
``<shorts dir>/shorts.md``: per Short the file name, the suggested publish date
and time, the Studio steps and copy-ready title, description, tags and pinned
comment. No model is called; ``llm_cost_usd`` is always 0.0.
"""

import argparse
import calendar
import json
import os
import re
import sys
import time
import unicodedata
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from common.errors import report_error
from common.exit_codes import EXIT_OK, EXIT_RUNTIME, EXIT_USAGE
from common.schema import SchemaError, validate_or_raise
from common.timeline_words import TimelineWordsError, load_json

SHEET_NAME = "shorts.md"
DEFAULT_TIME = "18:00"
DEFAULT_EVERY_DAYS = 2
FIXED_HASHTAG = "Shorts"
MAX_DERIVED_HASHTAGS = 4
TAGS_LINE_MAX = 500


class ShortsKitError(RuntimeError):
    """A user-facing error that exits with code 2 and writes nothing."""


def build_parser():
    parser = argparse.ArgumentParser(
        prog="shorts_kit.py",
        description=(
            "Write shorts.md next to the rendered Shorts: per Short the title, description "
            "with the main video link and hashtags, tags, pinned comment, suggested publish "
            "date and time, and the Studio steps."
        ),
        epilog=(
            "example:\n"
            "  python3 scripts/shorts_kit.py --candidates shorts_candidates.json \\\n"
            "    --shorts-dir shorts/ --main-url https://youtu.be/VIDEO_ID \\\n"
            "    --start-date 2027-01-30 --json\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--candidates", required=True, help="the shorts_candidates.json the Shorts were cut from")
    parser.add_argument("--shorts-dir", required=True, help="folder with the rendered Short<i>-short<rank>.mp4 files")
    parser.add_argument("--main-url", required=True, help="http(s) link to the main video")
    parser.add_argument("--start-date", required=True, help="publish date of the first Short (YYYY-MM-DD)")
    parser.add_argument("--time", default=DEFAULT_TIME, help=f"publish time, HH:MM (default {DEFAULT_TIME})")
    parser.add_argument(
        "--every-days",
        type=int,
        default=DEFAULT_EVERY_DAYS,
        help=f"days between two Shorts, at least 1 (default {DEFAULT_EVERY_DAYS})",
    )
    parser.add_argument(
        "--metadata",
        default=None,
        help="metadata.json of the main video: fallback hashtags and pinned comment, and the tags line",
    )
    parser.add_argument("--force", action="store_true", help="overwrite an existing shorts.md")
    parser.add_argument("--json", action="store_true", help="print a machine-readable summary")
    return parser


def check_url(value):
    """Return the main video link; raise unless it is a single http(s) URL."""
    try:
        parts = urlsplit(value)
    except ValueError:
        parts = None
    if (
        parts is None
        or parts.scheme not in ("http", "https")
        or not parts.netloc
        or any(char.isspace() for char in value)
    ):
        raise ShortsKitError(f"--main-url must be an http or https link, got '{value}'")
    return value


def publish_dates(start_date, every_days, count):
    """Return ``count`` publish dates, ``every_days`` apart, from ``start_date``."""
    if every_days < 1:
        raise ShortsKitError(f"--every-days must be at least 1, got {every_days}")
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", start_date):
            raise ValueError
        first = date.fromisoformat(start_date)
    except ValueError:
        raise ShortsKitError(f"--start-date must be a real date as YYYY-MM-DD, got '{start_date}'")
    try:
        return [first + timedelta(days=every_days * index) for index in range(count)]
    except OverflowError:
        raise ShortsKitError("--every-days puts a publish date out of range")


def publish_time(value):
    """Return the time as ``HH:MM``."""
    match = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", value)
    if not match:
        raise ShortsKitError(f"--time must be HH:MM (00:00-23:59), got '{value}'")
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def load_candidates(path):
    """Load and validate the candidates file; return its candidates in rank order."""
    document = load_json(Path(path).expanduser())
    try:
        validate_or_raise(document, "shorts_candidates")
    except SchemaError as exc:
        raise ShortsKitError(f"invalid candidates file '{path}': {exc}")
    return sorted(document["candidates"], key=lambda item: item["rank"])


def load_main_metadata(path):
    """Return the main video's metadata object, or an empty one when none was given."""
    if path is None:
        return {}
    data = load_json(Path(path).expanduser())
    if not isinstance(data, dict):
        raise ShortsKitError(f"invalid metadata file '{path}': not a JSON object")
    return data


def match_shorts(candidates, shorts_dir):
    """Return ``([(candidate, file)], warnings)`` for the candidates with a rendered file."""
    names = [path for path in shorts_dir.iterdir() if path.is_file()]
    matched = []
    warnings = []
    for candidate in candidates:
        rank = candidate["rank"]
        pattern = re.compile(rf"Short\d+-short{rank}\.mp4")
        files = sorted(
            (path for path in names if pattern.fullmatch(path.name)),
            key=lambda path: (path.stat().st_mtime, path.name),
        )
        if not files:
            warnings.append(f"candidate {rank}: no rendered file (Short<i>-short{rank}.mp4), left out")
            continue
        if len(files) > 1:
            warnings.append(f"candidate {rank}: {len(files)} rendered files, using the newest {files[-1].name}")
        matched.append((candidate, files[-1].name))
    return matched, warnings


def to_hashtag(tag):
    """Turn a tag into a hashtag body: letters, digits and diacritics, multi-word camel-cased."""
    text = unicodedata.normalize("NFC", tag)
    words = "".join(
        char if char.isalnum() or unicodedata.category(char).startswith("M") else " "
        for char in text
    ).split()
    if len(words) > 1:
        words = [word[0].upper() + word[1:] for word in words]
    return "".join(words)


def text_list(value):
    """The string entries of a metadata list, or an empty list."""
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def hashtags_for(candidate, metadata):
    """Return the topic hashtag bodies of one Short, without ``Shorts`` and duplicates."""
    source = candidate.get("hashtags") or text_list(metadata.get("tags"))
    seen = {FIXED_HASHTAG.casefold()}
    found = []
    for tag in source:
        body = to_hashtag(tag)
        if body and body.casefold() not in seen:
            seen.add(body.casefold())
            found.append(body)
    return found[:MAX_DERIVED_HASHTAGS]


def tags_line_for(metadata, hashtags):
    """The comma-separated tags: the main video's tags, else the Short's hashtag words."""
    tags = text_list(metadata.get("tags")) or hashtags
    kept = []
    for tag in tags:
        if len(", ".join(kept + [tag])) > TAGS_LINE_MAX:
            break
        kept.append(tag)
    return ", ".join(kept)


def fenced_block(label, text):
    """A labelled copy-ready block whose fence is longer than any backtick run inside it."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return [f"{label}:", "", fence, text, fence, ""]


def short_section(candidate, file_name, day, clock, main_url, metadata):
    """Return ``(lines, warnings)`` for one Short of the sheet."""
    rank = candidate["rank"]
    warnings = []
    hashtags = hashtags_for(candidate, metadata)
    if not hashtags:
        warnings.append(f"candidate {rank}: no hashtags in the candidates or metadata, only #{FIXED_HASHTAG} written")
    hashtag_line = " ".join(f"#{body}" for body in [FIXED_HASHTAG] + hashtags)
    description = f"{candidate['description']}\n\n{main_url}\n\n{hashtag_line}"
    lines = [
        f"## {file_name} — {calendar.day_name[day.weekday()]} {day.isoformat()}, {clock}",
        "",
        f"- [ ] Upload `{file_name}`",
        "- [ ] Paste the title and the description",
        "- [ ] Audience: not made for kids",
        "- [ ] Set the video language",
        "- [ ] Set Related video to the main video",
        "- [ ] Check copyright / Content ID",
        f"- [ ] Schedule for {day.isoformat()}, {clock}",
        "- [ ] After publishing, post the pinned comment and pin it",
        "",
    ]
    lines += fenced_block("Title", candidate["title"])
    lines += fenced_block("Description", description)
    tags_line = tags_line_for(metadata, hashtags)
    if tags_line:
        lines += fenced_block("Tags", tags_line)
    comment = candidate.get("pinned_comment")
    if not comment:
        fallback = metadata.get("pinned_comment")
        comment = fallback.strip() if isinstance(fallback, str) else ""
    if comment:
        lines += fenced_block("Pinned comment", comment)
    else:
        lines += ["Pinned comment:", "", "Write the pinned comment by hand.", ""]
        warnings.append(f"candidate {rank}: no pinned comment, write it by hand")
    return lines, warnings


def write_sheet(path, text):
    """Write the sheet atomically, leaving no temporary file behind."""
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def build_sheet(args):
    """Check the inputs and return ``(path, text, shorts, warnings)``."""
    main_url = check_url(args.main_url)
    clock = publish_time(args.time)
    publish_dates(args.start_date, args.every_days, 1)
    shorts_dir = Path(args.shorts_dir).expanduser().resolve()
    if not shorts_dir.is_dir():
        raise ShortsKitError(f"--shorts-dir is not a folder: {shorts_dir}")
    path = shorts_dir / SHEET_NAME
    if path.exists() and not args.force:
        raise ShortsKitError(f"{path} already exists; use --force to overwrite it")
    candidates = load_candidates(args.candidates)
    metadata = load_main_metadata(args.metadata)
    matched, warnings = match_shorts(candidates, shorts_dir)
    if not matched:
        raise ShortsKitError(
            f"no rendered Short matches a candidate in {shorts_dir} (expected Short<i>-short<rank>.mp4)"
        )
    lines = [
        "# Shorts publishing sheet",
        "",
        f"Main video: {main_url}",
        "",
        "Publish times are in the time zone set in YouTube Studio.",
        "",
    ]
    shorts = []
    days = publish_dates(args.start_date, args.every_days, len(matched))
    for (candidate, file_name), day in zip(matched, days):
        section, notes = short_section(candidate, file_name, day, clock, main_url, metadata)
        lines += section
        warnings += notes
        shorts.append({
            "file": file_name,
            "title": candidate["title"],
            "publish_at": f"{day.isoformat()}T{clock}",
        })
    return path, "\n".join(lines), shorts, warnings


def main(argv=None):
    args = build_parser().parse_args(argv)
    started = time.monotonic()
    try:
        path, text, shorts, warnings = build_sheet(args)
        write_sheet(path, text)
    except (ShortsKitError, TimelineWordsError) as exc:
        return report_error(exc, EXIT_USAGE, args.json)
    except OSError as exc:
        return report_error(f"could not write the sheet: {exc}", EXIT_RUNTIME, args.json)

    if args.json:
        print(json.dumps({
            "ok": True,
            "output": str(path),
            "shorts": shorts,
            "warnings": warnings,
            "wall_time_s": round(time.monotonic() - started, 3),
            "llm_cost_usd": 0.0,
        }))
    else:
        print(f"written: {path} ({len(shorts)} Shorts)")
        for warning in warnings:
            print(f"warning: {warning}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
