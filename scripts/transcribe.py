#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Transcribe a media file in one Whisper run and write a raw ``.srt`` plus a word JSON.

The word JSON is the Whisper result shape (``segments[].words[]`` with ``word``,
``start``, ``end``), exactly what ``subs_from_edit.py --words-dir`` reads. This
is the fallback transcription step when no edit project or word JSONs exist yet.

Usage:
    python3 transcribe.py INPUT --out-dir DIR [--name NAME] [--model MODEL]
    python3 transcribe.py INPUT --backend mock --out-dir DIR --json

Whisper runs with ``condition_on_previous_text=False`` by default, so a bad
first window cannot poison the rest; ``--condition-on-previous-text`` or
``transcribe.condition_on_previous_text`` restores it. After the run the audible
stretches (ffmpeg silencedetect) are compared with the stretches that carry real
words; an audible gap longer than ``transcribe.coverage_min_gap_s`` (20 s by
default) is re-transcribed in small windows and the gaps that stay empty are
reported in ``coverage_gaps`` and ``warnings``. The mock backend has no real
audio, so it reports no coverage gaps.

The ``whisper`` (and ``torch``) imports happen lazily inside the whisper backend
only, so the tool runs and the test suite passes with neither installed. The mock
backend is deterministic and offline. No model service is called; ``llm_cost_usd``
is always 0.0.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from common.language import clip_language
from common.config import ConfigError, load_config
from common.coverage import (
    STOCK_PHRASES,
    audible_ranges,
    coverage_gaps,
    parse_silencedetect,
    real_word_ranges,
)
from common.exit_codes import EXIT_OK, EXIT_ATTENTION, EXIT_USAGE, EXIT_RUNTIME
from common.errors import report_error
from common.ffmpeg_tools import probe_duration
from common.transcriber import (
    BACKENDS,
    CPU_ENGLISH_MODEL,
    CPU_NON_ENGLISH_MODEL,
    EXTRACTION_RATE,
    GPU_MODEL,
    MISSING_WHISPER,
    MOCK_MODEL,
    MOCK_TEXT,
    MOCK_WORD_TIMES,
    WHISPER_MODEL_ENV,
    MockTranscriber,
    Transcriber,
    TranscriberUsageError,
    TranscribeRuntimeError,
    WhisperTranscriber,
    _cuda_available,
    default_model,
    extract_audio,
    ffmpeg_binary,
    make_transcriber,
    resolve_model,
)


class TranscribeError(Exception):
    """A user-facing error that exits with code 2 and writes nothing."""


COVERAGE_MIN_GAP_S = 20.0
COVERAGE_WINDOW_S = 30.0
COVERAGE_SILENCE_DB = -30.0
COVERAGE_SILENCE_MIN_S = 0.5


def format_timestamp(seconds):
    total_ms = max(0, int(round(float(seconds) * 1000)))
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def build_segment_srt(result):
    """Build a standard SRT from the Whisper result segments."""
    blocks = []
    for index, segment in enumerate(result.get("segments") or [], 1):
        start = format_timestamp(segment.get("start", 0.0))
        end = format_timestamp(segment.get("end", 0.0))
        text = str(segment.get("text", "")).strip()
        blocks.append(f"{index}\n{start} --> {end}\n{text}")
    if not blocks:
        return ""
    return "\n\n".join(blocks) + "\n"


def count_words(result):
    return sum(len(segment.get("words") or []) for segment in result.get("segments") or [])


def resolve_output_stem(input_path, name):
    return name or input_path.stem


def resolve_condition_on_previous_text(cli_flag=False, config=None):
    """--condition-on-previous-text, else transcribe.condition_on_previous_text, else False."""
    if cli_flag:
        return True
    data = config if config is not None else load_config()
    section = data.get("transcribe")
    if isinstance(section, dict):
        value = section.get("condition_on_previous_text")
        if value is not None:
            return bool(value)
    return False


def resolve_coverage_min_gap_s(cli_value=None, config=None):
    """--coverage-min-gap-s, else transcribe.coverage_min_gap_s, else 20.0."""
    if cli_value is not None:
        return float(cli_value)
    data = config if config is not None else load_config()
    section = data.get("transcribe")
    if isinstance(section, dict):
        value = section.get("coverage_min_gap_s")
        if value is not None:
            return float(value)
    return COVERAGE_MIN_GAP_S


def silencedetect_ranges(media_path, duration):
    """Run ffmpeg silencedetect on the media; return the silence ranges."""
    command = [
        ffmpeg_binary(),
        "-hide_banner",
        "-nostdin",
        "-i",
        str(media_path),
        "-af",
        f"silencedetect=noise={COVERAGE_SILENCE_DB:g}dB:d={COVERAGE_SILENCE_MIN_S:g}",
        "-f",
        "null",
        "-",
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True)
    except OSError as exc:
        raise TranscribeRuntimeError(f"could not run ffmpeg: {exc}")
    if result.returncode != 0:
        raise TranscribeRuntimeError(f"ffmpeg silencedetect failed on {media_path}")
    return parse_silencedetect(result.stderr, duration)


def extract_window(media_path, start_s, end_s, out_path):
    """Extract ``[start_s, end_s)`` to a mono 16 kHz wav with ffmpeg."""
    command = [
        ffmpeg_binary(),
        "-y",
        "-v",
        "error",
        "-nostdin",
        "-ss",
        f"{float(start_s):g}",
        "-t",
        f"{float(end_s) - float(start_s):g}",
        "-i",
        str(media_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-f",
        "wav",
        str(out_path),
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True)
    except OSError as exc:
        raise TranscribeRuntimeError(f"could not run ffmpeg: {exc}")
    if result.returncode != 0:
        raise TranscribeRuntimeError(
            f"ffmpeg could not extract {float(start_s):.1f}-{float(end_s):.1f} s from {media_path}"
        )
    return Path(out_path)


def _numeric_value(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _segment_bounds(segment):
    start = segment.get("start")
    end = segment.get("end")
    words = segment.get("words") or []
    if not _numeric_value(start) and words:
        start = words[0].get("start")
    if not _numeric_value(end) and words:
        end = words[-1].get("end")
    if not _numeric_value(start) or not _numeric_value(end):
        return None
    return float(start), float(end)


def _inside_gap(segment, gap_start, gap_end):
    bounds = _segment_bounds(segment)
    if bounds is None:
        return False
    start, end = bounds
    return gap_start - 1e-9 <= start and end <= gap_end + 1e-9


def _offset_segment(segment, offset):
    if _numeric_value(segment.get("start")):
        segment["start"] = float(segment["start"]) + offset
    if _numeric_value(segment.get("end")):
        segment["end"] = float(segment["end"]) + offset
    for word in segment.get("words") or []:
        if _numeric_value(word.get("start")):
            word["start"] = float(word["start"]) + offset
        if _numeric_value(word.get("end")):
            word["end"] = float(word["end"]) + offset


def fill_coverage_gaps(result, transcriber, language, audible, media_path, *,
                       min_gap_s=COVERAGE_MIN_GAP_S, window_s=COVERAGE_WINDOW_S,
                       phrases=None, extract=None):
    """Re-transcribe audible stretches with no real words; return ``(result, gaps)``."""
    phrases = list(STOCK_PHRASES) if phrases is None else list(phrases)
    extract = extract_window if extract is None else extract
    gaps = coverage_gaps(
        audible, real_word_ranges(result.get("segments") or [], phrases), min_gap_s
    )
    with tempfile.TemporaryDirectory(prefix="coverage_") as temporary_dir:
        for gap_index, (gap_start, gap_end) in enumerate(gaps):
            result["segments"] = [
                segment
                for segment in result.get("segments") or []
                if not _inside_gap(segment, gap_start, gap_end)
            ]
            cursor = gap_start
            window_index = 0
            while cursor < gap_end:
                window_end = min(cursor + window_s, gap_end)
                window_path = Path(temporary_dir) / f"gap{gap_index}_window{window_index}.wav"
                window_index += 1
                try:
                    extract(media_path, cursor, window_end, window_path)
                    window_result = transcriber.transcribe(
                        window_path, language, condition_on_previous_text=False
                    )
                except TranscribeRuntimeError:
                    cursor = window_end
                    continue
                for segment in window_result.get("segments") or []:
                    _offset_segment(segment, cursor)
                    result["segments"].append(segment)
                cursor = window_end
    result["segments"].sort(
        key=lambda segment: (
            segment.get("start") if _numeric_value(segment.get("start")) else 0.0,
            segment.get("end") if _numeric_value(segment.get("end")) else 0.0,
        )
    )
    for index, segment in enumerate(result["segments"]):
        segment["id"] = index
    result["text"] = " ".join(
        str(segment.get("text", "")).strip() for segment in result["segments"]
    ).strip()
    remaining = coverage_gaps(
        audible, real_word_ranges(result["segments"], phrases), min_gap_s
    )
    reported = []
    for gap_start, gap_end in gaps:
        filled = not any(
            remaining_start < gap_end and remaining_end > gap_start
            for remaining_start, remaining_end in remaining
        )
        reported.append({"start_s": float(gap_start), "end_s": float(gap_end), "filled": filled})
    return result, reported


def run(input_path, out_dir=None, name=None, model=None, language=None, backend="whisper",
        condition_on_previous_text=False, coverage_min_gap_s=None):
    """Transcribe ``input_path`` and write ``<name>.srt`` and ``<name>_words.json``."""
    started = time.monotonic()
    if backend not in BACKENDS:
        raise TranscribeError(f"unknown --backend '{backend}'; use one of {', '.join(BACKENDS)}")

    input_path = Path(input_path).expanduser()
    if not input_path.is_file():
        raise TranscribeError(f"input file not found: {input_path}")
    if not os.access(input_path, os.R_OK):
        raise TranscribeError(f"input file is not readable: {input_path}")

    try:
        if language is None:
            language = clip_language()
        transcriber = make_transcriber(backend, model, language)
        conditioning = resolve_condition_on_previous_text(condition_on_previous_text)
        min_gap = resolve_coverage_min_gap_s(coverage_min_gap_s)
    except (ConfigError, TranscriberUsageError) as exc:
        raise TranscribeError(str(exc))
    if min_gap <= 0:
        raise TranscribeError("coverage_min_gap_s must be a positive number")
    out_path = Path(out_dir).expanduser() if out_dir else input_path.parent
    output_name = resolve_output_stem(input_path, name)

    if backend == "whisper":
        with tempfile.TemporaryDirectory(prefix="transcribe_") as temporary_dir:
            extracted = Path(temporary_dir) / "audio.wav"
            extract_audio(input_path, extracted)
            result = transcriber.transcribe(
                extracted, language, condition_on_previous_text=conditioning
            )
            duration = probe_duration(extracted)
            silences = silencedetect_ranges(extracted, duration)
            audible = audible_ranges(silences, duration)
            result, gaps = fill_coverage_gaps(
                result, transcriber, language, audible, extracted, min_gap_s=min_gap
            )
    else:
        result = transcriber.transcribe(
            input_path, language, condition_on_previous_text=conditioning
        )
        gaps = []

    srt_path = out_path / f"{output_name}.srt"
    words_path = out_path / f"{output_name}_words.json"
    out_path.mkdir(parents=True, exist_ok=True)
    srt_path.write_text(build_segment_srt(result), encoding="utf-8")
    words_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    detected_language = result.get("language") or (None if language in (None, "auto") else language) or "auto"
    return {
        "outputs": {"srt": str(srt_path), "words_json": str(words_path)},
        "backend": transcriber.name,
        "model": transcriber.model_name,
        "device": transcriber.device,
        "language": detected_language,
        "segments": len(result.get("segments") or []),
        "words": count_words(result),
        "coverage_gaps": gaps,
        "warnings": [
            f"coverage gap not filled: {gap['start_s']:.1f}-{gap['end_s']:.1f} s"
            for gap in gaps
            if not gap["filled"]
        ],
        "wall_time_s": round(time.monotonic() - started, 3),
        "llm_cost_usd": 0.0,
    }


def build_parser():
    parser = argparse.ArgumentParser(
        prog="transcribe.py",
        description=(
            "Transcribe a media file in one Whisper run and write a raw .srt plus a "
            "Whisper word JSON for subs_from_edit.py."
        ),
        epilog=(
            "example:\n"
            "  python3 scripts/transcribe.py clip.mp4 --out-dir out/ --json\n"
            "  python3 scripts/transcribe.py clip.mp4 --backend mock --out-dir out/\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("input", help="audio or video file to transcribe (read-only)")
    parser.add_argument("--out-dir", default=None, help="output folder (default: the input file's parent)")
    parser.add_argument("--name", default=None, help="output stem (default: the input file stem)")
    parser.add_argument(
        "--model",
        default=None,
        help=(
            "Whisper model id (default: "
            f"{GPU_MODEL} with a CUDA GPU, else {CPU_NON_ENGLISH_MODEL} on CPU for a "
            f"non-English language (including auto or no language), {CPU_ENGLISH_MODEL} "
            f"only for an explicit en; or {WHISPER_MODEL_ENV}, or "
            "transcribe.model in the config)"
        ),
    )
    parser.add_argument(
        "--language",
        default=None,
        help="Whisper language code; 'auto' lets Whisper detect (default: language.clip, else ro)",
    )
    parser.add_argument(
        "--backend",
        default="whisper",
        metavar="{whisper,mock}",
        help="whisper (real model) or mock (deterministic, offline); default: whisper",
    )
    parser.add_argument(
        "--condition-on-previous-text",
        action="store_true",
        help=(
            "restore Whisper's condition_on_previous_text (default off; "
            "transcribe.condition_on_previous_text in the config restores it)"
        ),
    )
    parser.add_argument(
        "--coverage-min-gap-s",
        type=float,
        default=None,
        help=(
            "audible stretch with no real words longer than this is re-transcribed "
            "(default: 20.0; transcribe.coverage_min_gap_s in the config)"
        ),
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
            model=args.model,
            language=args.language,
            backend=args.backend,
            condition_on_previous_text=args.condition_on_previous_text,
            coverage_min_gap_s=args.coverage_min_gap_s,
        )
    except TranscribeRuntimeError as exc:
        return report_error(exc, EXIT_RUNTIME, args.json)
    except TranscribeError as exc:
        return report_error(exc, EXIT_USAGE, args.json)

    if args.json:
        print(json.dumps(summary))
    else:
        print(
            f"written: {summary['outputs']['srt']} and {summary['outputs']['words_json']} "
            f"({summary['segments']} segments, {summary['words']} words)"
        )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
