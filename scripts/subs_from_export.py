#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build a Romanian .srt and a timeline word list from an exported audio file.

The tool transcribes the export itself (or reads an existing Whisper result JSON),
drops stock phrases, looping segments and every word inside the given ranges, then
packs the kept words into cues with the shared subtitle helpers. No model service
is called; ``llm_cost_usd`` is always 0.0.

Usage:
    python3 scripts/subs_from_export.py INPUT [--out-dir DIR] [--name NAME]
    python3 scripts/subs_from_export.py result.json --drop-range 12-14 --json
"""

import argparse
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

from common.config import ConfigError, load_config
from common.errors import report_error
from common.exit_codes import EXIT_OK, EXIT_USAGE, EXIT_RUNTIME
from common.subs import attach_hyphen_suffixes, build_cues, build_srt
from common.summary import summary_fields
from common.text import normalise_text, read_text
from common.timeline_words import word_in_window
from common.transcriber import (
    BACKENDS,
    TranscriberUsageError,
    TranscribeRuntimeError,
    extract_audio,
    make_transcriber,
)

DEFAULT_STOCK_PHRASES = (
    "muzica",
    "music",
    "subtitrare",
    "subtitrari",
    "subtitles",
    "subtitle",
    "multumim pentru vizionare",
    "va multumim pentru vizionare",
    "multumit pentru vizionare",
    "sa va multumim pentru vizionare",
    "thanks for watching",
    "thank you for watching",
    "subscribe",
    "aboneaza-te",
    "nu uita sa te abonezi",
    "like and subscribe",
    "like si subscribe",
    "da un like",
    "apasa pe clopotel",
)
DROP_RANGE_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)-([0-9]+(?:\.[0-9]+)?)$")
LOOP_MIN_WORDS = 4
LOOP_SHARE = 0.5
LOOP_NGRAM_SIZES = (1, 2, 3)


class SubsExportError(Exception):
    """A user-facing error that exits with code 2 and writes nothing."""


class SubsExportRuntimeError(Exception):
    """A failure after the work started; exits with EXIT_RUNTIME."""


def parse_drop_range(value):
    """Parse ``START-END`` seconds; a bad value is a usage error naming the flag."""
    match = DROP_RANGE_RE.match(value.strip())
    if match is None:
        raise SubsExportError(f"bad --drop-range '{value}': expected START-END seconds")
    start, end = float(match.group(1)), float(match.group(2))
    if start >= end:
        raise SubsExportError(f"bad --drop-range '{value}': START must be below END")
    return start, end


def parse_drop_ranges(values):
    """Parse every ``--drop-range`` value into ``(start, end)`` pairs."""
    return [parse_drop_range(value) for value in values or []]


def stock_phrase_tokens(phrases):
    """Normalise every phrase into its word list, longest first."""
    tokens = []
    for phrase in phrases:
        words = normalise_text(phrase).split()
        if words:
            tokens.append(words)
    tokens.sort(key=lambda words: (-len(words), words))
    return tokens


def load_stock_phrases(path):
    """The built-in phrases plus ``subs.stock_phrases`` plus the file's lines."""
    phrases = list(DEFAULT_STOCK_PHRASES)
    try:
        data = load_config()
    except ConfigError as exc:
        raise SubsExportError(str(exc))
    section = data.get("subs")
    if isinstance(section, dict):
        phrases.extend(section.get("stock_phrases") or [])
    if path:
        text = read_text(path, "--stock-phrases", error=SubsExportError)
        for line in text.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                phrases.append(stripped)
    return stock_phrase_tokens(phrases)


def is_loop(normalised):
    """True when the share of repeated word n-grams reaches the loop threshold."""
    if len(normalised) < LOOP_MIN_WORDS:
        return False
    best = 0.0
    for size in LOOP_NGRAM_SIZES:
        grams = [
            tuple(normalised[index:index + size])
            for index in range(len(normalised) - size + 1)
        ]
        if not grams:
            continue
        share = (len(grams) - len(set(grams))) / len(grams)
        best = max(best, share)
    return best >= LOOP_SHARE


def is_stock_phrase(normalised, phrases):
    """True when whole-word phrase matches cover every normalised word."""
    if not normalised:
        return False
    covered = [False] * len(normalised)
    for index in range(len(normalised)):
        if covered[index]:
            continue
        for phrase in phrases:
            end = index + len(phrase)
            if normalised[index:end] == phrase:
                for position in range(index, end):
                    covered[position] = True
                break
        else:
            return False
    return True


def words_of_segment(segment, path):
    """Return ``[{word, start, end}]`` for one Whisper segment."""
    if not isinstance(segment, dict):
        raise SubsExportError(f"'{path}': a segment is not an object")
    words = []
    for item in segment.get("words") or []:
        try:
            start = float(item["start"])
            end = float(item["end"])
        except (KeyError, TypeError, ValueError):
            raise SubsExportError(f"'{path}': a word entry has no numeric start/end")
        words.append({"word": str(item.get("word", "")), "start": start, "end": end})
    return words


def process_segments(segments, phrases, drop_ranges, path):
    """Drop loop and stock-phrase segments, then the words inside the ranges."""
    placements = []
    segments_dropped = {"stock_phrase": 0, "loop": 0}
    words_dropped = {"stock_phrase": 0, "loop": 0, "drop_range": 0}
    for segment in segments:
        words = words_of_segment(segment, path)
        if not words:
            continue
        normalised = [normalise_text(word["word"]) for word in words]
        if is_loop(normalised):
            segments_dropped["loop"] += 1
            words_dropped["loop"] += len(words)
            continue
        if is_stock_phrase(normalised, phrases):
            segments_dropped["stock_phrase"] += 1
            words_dropped["stock_phrase"] += len(words)
            continue
        for word in words:
            if any(word_in_window(word, start, end) for start, end in drop_ranges):
                words_dropped["drop_range"] += 1
            else:
                placements.append(word)
    return placements, segments_dropped, words_dropped


def load_result(path):
    """Read a Whisper result JSON and return its segment list."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        raise SubsExportError(f"cannot read '{path}': file not found")
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise SubsExportError(f"cannot read '{path}': not valid JSON ({exc})")
    except OSError as exc:
        raise SubsExportError(f"cannot read '{path}': {exc}")
    if not isinstance(data, dict) or not isinstance(data.get("segments"), list):
        raise SubsExportError(f"'{path}' is not a Whisper result JSON (no segments list)")
    return data["segments"]


def transcribe_media(input_path, backend, model, language):
    """Transcribe a media file with the shared backend; return ``(result, source)``."""
    try:
        transcriber = make_transcriber(backend, model, language)
    except (ConfigError, TranscriberUsageError) as exc:
        raise SubsExportError(str(exc))
    except TranscribeRuntimeError as exc:
        raise SubsExportRuntimeError(str(exc))
    try:
        if backend == "whisper":
            with tempfile.TemporaryDirectory(prefix="subs_from_export_") as temporary_dir:
                extracted = Path(temporary_dir) / "audio.wav"
                extract_audio(input_path, extracted)
                result = transcriber.transcribe(
                    extracted, language, condition_on_previous_text=False
                )
        else:
            result = transcriber.transcribe(input_path, language)
    except TranscribeRuntimeError as exc:
        raise SubsExportRuntimeError(str(exc))
    return result, transcriber.name


def default_name(input_path):
    """The output stem: the input stem without a trailing ``_words``."""
    stem = input_path.stem
    if stem.endswith("_words"):
        stem = stem[: -len("_words")]
    return stem


def run(input_path, out_dir=None, name=None, drop_ranges=None, stock_phrases_file=None,
        backend="whisper", model=None, language="ro"):
    """Build the SRT and the flat word list; return the summary."""
    started = time.monotonic()
    if backend not in BACKENDS:
        raise SubsExportError(f"unknown --backend '{backend}'; use one of {', '.join(BACKENDS)}")
    ranges = parse_drop_ranges(drop_ranges)

    input_path = Path(input_path).expanduser()
    if not input_path.is_file():
        raise SubsExportError(f"input file not found: {input_path}")
    if not os.access(input_path, os.R_OK):
        raise SubsExportError(f"input file is not readable: {input_path}")

    out_path = Path(out_dir).expanduser() if out_dir else input_path.parent
    output_name = name or default_name(input_path)
    srt_path = out_path / f"{output_name}_RO.srt"
    words_path = out_path / f"{output_name}_words.json"
    for output in (srt_path, words_path):
        if output.resolve() == input_path.resolve():
            raise SubsExportError(
                f"the output '{output.resolve()}' would overwrite the input file; "
                "pass --out-dir or --name to write elsewhere"
            )

    phrases = load_stock_phrases(stock_phrases_file)

    if input_path.suffix.lower() == ".json":
        segments = load_result(input_path)
        source = "json"
    else:
        result, source = transcribe_media(input_path, backend, model, language)
        segments = result.get("segments") or []

    placements, segments_dropped, words_dropped = process_segments(
        segments, phrases, ranges, input_path
    )
    placements = attach_hyphen_suffixes(placements)
    cues = build_cues(placements)

    out_path.mkdir(parents=True, exist_ok=True)
    srt_path.write_text(build_srt(cues), encoding="utf-8")
    flat = [{key: item[key] for key in ("word", "start", "end")} for item in placements]
    words_path.write_text(json.dumps(flat, ensure_ascii=False), encoding="utf-8")

    return {
        "outputs": {"srt": str(srt_path), "words_json": str(words_path)},
        "input": str(input_path),
        "source": source,
        "segments": len(segments),
        "segments_dropped": segments_dropped,
        "words_kept": len(placements),
        "words_dropped": words_dropped,
        "cues": len(cues),
        **summary_fields(started, 0.0),
    }


def build_parser():
    parser = argparse.ArgumentParser(
        prog="subs_from_export.py",
        description=(
            "Build a Romanian .srt and a timeline word list from an exported audio file "
            "or an existing Whisper result JSON, dropping stock phrases, looping segments "
            "and every word inside the given ranges."
        ),
        epilog=(
            "examples:\n"
            "  python3 scripts/subs_from_export.py clip.mp4 --out-dir out/ --json\n"
            "  python3 scripts/subs_from_export.py result.json --drop-range 12.5-14 --json\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("input", help="media file to transcribe or a Whisper result JSON")
    parser.add_argument(
        "--out-dir", default=None, help="output folder (default: the input file's parent)"
    )
    parser.add_argument(
        "--name", default=None,
        help="output stem (default: the input stem without a trailing _words)",
    )
    parser.add_argument(
        "--drop-range", action="append", default=None, metavar="START-END",
        help="drop every word whose midpoint is in [START, END) seconds; repeatable",
    )
    parser.add_argument(
        "--stock-phrases", default=None, metavar="FILE",
        help="extra stock phrases, one per line (blank lines and # lines are ignored)",
    )
    parser.add_argument(
        "--backend", default="whisper", metavar="{whisper,mock}",
        help="whisper (real model) or mock (deterministic, offline); default: whisper",
    )
    parser.add_argument(
        "--model", default=None,
        help="Whisper model id (default: the transcribe.model setting)",
    )
    parser.add_argument(
        "--language", default="ro", help="Whisper language code (default: ro)"
    )
    parser.add_argument("--json", action="store_true", help="print a machine-readable summary")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        summary = run(
            args.input,
            out_dir=args.out_dir,
            name=args.name,
            drop_ranges=args.drop_range,
            stock_phrases_file=args.stock_phrases,
            backend=args.backend,
            model=args.model,
            language=args.language,
        )
    except SubsExportError as exc:
        return report_error(exc, EXIT_USAGE, args.json)
    except SubsExportRuntimeError as exc:
        return report_error(exc, EXIT_RUNTIME, args.json)

    if args.json:
        print(json.dumps({"ok": True, **summary}))
    else:
        print(
            f"written: {summary['outputs']['srt']} and {summary['outputs']['words_json']} "
            f"({summary['words_kept']} words, {summary['cues']} cues)"
        )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
