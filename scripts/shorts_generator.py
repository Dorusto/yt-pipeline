#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Generates 9:16 Shorts / Reels from 1920x1080 videos.
Run from the shorts-generator folder — no arguments needed.

The picture is framed by one of two engines (``engine:`` or ``--engine``): ``builtin``
(reframe.py) or ``openshorts`` (its own container, see openshorts_setup.py). The
moments and the captions are the same with both.
"""

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import common  # noqa: F401
import pysubs2
import yaml

from common.brand import BrandError, load_brand, parse_hex_color, resolve_font
from common.language import clip_language
from common.corrections import (
    CORRECTIONS_EXAMPLE_FILE,
    CORRECTIONS_FILE,
    CorrectionsError,
    apply_corrections,
    default_corrections_file,
    load_corrections,
    resolve_corrections_file,
)
from common.ffmpeg_tools import available_video_encoders, pick_video_encoder, probe_duration, video_encode_args
from common.openshorts import OpenShortsError, frame_clips, version_in_use, words_after_cuts
from common.schema import SchemaError, validate_or_raise
from common.smooth_crop import smooth_positions
from common.summary import summary_fields
from common.timeline_words import (
    TimelineWordsError,
    timeline_words_from_file,
    word_in_window,
)
from common.exit_codes import EXIT_OK, EXIT_ATTENTION, EXIT_USAGE, EXIT_RUNTIME
from common.errors import report_error


class ShortsRuntimeError(RuntimeError):
    """Raised when a child step or its output fails after work started."""


class UsageError(RuntimeError):
    """A required flag is missing and the prompt that would ask for it has no TTY."""


CROP_W = 608
CROP_H = 1080
SRC_W = 1920
SRC_H = 1080
DEFAULT_FPS = 25.0
REFRAME_SCRIPT = Path(__file__).resolve().parent / "reframe.py"

SCRIPT_DIR = Path(__file__).parent
CONFIG_PATH = SCRIPT_DIR / "shorts_config.yaml"

PHRASE_END_CHARS = (".", "!", "?", "…")
PHRASE_GAP_S = 0.6
LINE_MAX_CHARS = 18
MIN_WORD_S = 0.08
CAPTION_MAX_LINES = 2
DEFAULT_SAFE_ZONE_FRAC = 0.33
DEFAULT_SCALE_ACTIVE_WORD = False

ENGINES = ("builtin", "openshorts")
DEFAULT_PRO = {"background": 1.0, "grade": False, "cut_pauses": True, "movement": True}
# Pro mode moves closer to the face, so the captions sit lower to stay under the chin.
PRO_SAFE_ZONE_FRAC = 0.2

LAYOUTS = ("face", "split")
DEFAULT_SPLIT = {
    "face_h_frac": 0.45,
    "face_cell_frac": 0.33,
    "screen_h_frac": 0.75,
    "screen_x_frac": 0.5,
    "screen_y_frac": 0.5,
}

YAML_TEMPLATE = """\
video: "MyVideo.mp4"
srt: "MyVideo_RO.srt"
# youtube_url: "https://youtu.be/..."

segments:
  - name: "Hook"
    start: "00:00:00"
    end: "00:00:56"
"""


# ---------------------------------------------------------------------------
# Setup & validation
# ---------------------------------------------------------------------------

def load_and_validate_config(interactive: bool = True, require_segments: bool = True) -> dict:
    if not CONFIG_PATH.exists():
        if not interactive:
            raise RuntimeError(f"{CONFIG_PATH.name} not found; create it before running non-interactively")
        CONFIG_PATH.write_text(YAML_TEMPLATE)
        print(f"Created {CONFIG_PATH.name} from template.")
        print("Fill in your video/audio/srt filenames and segments, then run again.")
        sys.exit(EXIT_OK)

    config = yaml.safe_load(CONFIG_PATH.read_text())
    errors = []

    if not config.get("video") or config["video"] == "MyVideo.mp4":
        errors.append("  - 'video:' missing or not filled in")
    if not config.get("srt") or config["srt"] == "MyVideo_corrected.srt":
        errors.append("  - 'srt:' missing or not filled in")
    if require_segments and not config.get("segments"):
        errors.append("  - 'segments:' missing or empty")

    if errors:
        message = f"{CONFIG_PATH.name} is not complete:\n" + "\n".join(errors)
        if not interactive:
            raise RuntimeError(message)
        print(message)
        print("Fill it in and run again.")
        sys.exit(EXIT_OK)

    return config


def video_location(value: str) -> Path:
    """Absolute path of the video; a link to a file stays a link, so the outputs land beside it."""
    path = Path(value).expanduser()
    return path.parent.resolve() / path.name


def ask_video_path() -> Path:
    if not sys.stdin.isatty():
        raise UsageError("--video is required when stdin is not a terminal")
    print("\nPath to the video file:")
    print("  (e.g. <clip-folder>/Export/video/<clip>.mp4)")
    path = video_location(input("> ").strip())
    if not path.exists():
        print(f"File not found: {path}")
        sys.exit(EXIT_USAGE)
    return path


def find_file(base_path: Path, filename: str, subfolder: str, flag: str, interactive: bool = True) -> Path:
    """Look for filename in: same dir, parent/subfolder/, parent/; for a link, then around its target."""
    candidates = [
        candidate
        for base in dict.fromkeys((base_path, base_path.resolve()))
        for candidate in (
            base.parent / filename,
            base.parent.parent / subfolder / filename,
            base.parent.parent / filename,
        )
    ]
    for c in candidates:
        if c.exists():
            return c

    if not interactive:
        raise RuntimeError(f"could not find {filename} next to {base_path}")
    if not sys.stdin.isatty():
        raise UsageError(f"could not find {filename} next to {base_path}; pass {flag}")

    print(f"\nCould not find {filename} automatically.")
    print(f"Path to {filename}:")
    raw = input("> ").strip()
    path = Path(raw).expanduser().resolve()
    if not path.exists():
        print(f"File not found: {path}")
        sys.exit(EXIT_USAGE)
    return path


# ---------------------------------------------------------------------------
# Core
# ---------------------------------------------------------------------------

def parse_time(t: str) -> float:
    h, m, s = t.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def format_time(seconds: float) -> str:
    """Render timeline seconds as ``HH:MM:SS.d``, the shape ``parse_time`` reads."""
    total = max(0.0, float(seconds))
    hours = int(total // 3600)
    minutes = int((total % 3600) // 60)
    return f"{hours:02d}:{minutes:02d}:{total % 60:04.1f}"


def load_candidates_segments(path: str) -> list:
    """Read a shorts_candidates.json and turn its candidates into segment dicts."""
    try:
        document = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RuntimeError(f"candidates file not found: {path}")
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"candidates file is not valid JSON: {exc}")
    except OSError as exc:
        raise RuntimeError(f"cannot read candidates file '{path}': {exc}")
    try:
        validate_or_raise(document, "shorts_candidates")
    except SchemaError as exc:
        raise RuntimeError(f"invalid candidates file '{path}': {exc}")
    return [
        {
            "name": f"short{candidate['rank']}",
            "start": format_time(candidate["start_s"]),
            "end": format_time(candidate["end_s"]),
            **({"layout": candidate["layout"]} if candidate.get("layout") else {}),
        }
        for candidate in sorted(document["candidates"], key=lambda item: item["rank"])
    ]


def fixed_crop_filter(x_offset: int) -> str:
    return f"crop={CROP_W}:{CROP_H}:{x_offset}:0"


def escape_graph_path(value: str) -> str:
    """Escape a path twice: for the filter option, then for the filtergraph string."""
    option = re.sub(r"([\\':])", r"\\\1", value)
    return re.sub(r"([\\'\[\],;])", r"\\\1", option)


def moving_crop_filter(points, width, height, fps, start=0.0, duration=None, commands_path=None) -> str:
    """The crop filter that follows ``points``, smoothed to one position per frame.

    A still path gives a plain constant crop. A moving one writes a ``sendcmd``
    file to ``commands_path`` that sets ``crop@face`` whenever the pixel changes.
    The render seeks with ``-ss``, so command times are relative to ``start``.
    """
    xs, ys = smooth_positions(points, fps, start, duration)
    positions = [(int(round(x)), int(round(y))) for x, y in zip(xs, ys)]
    first_x, first_y = positions[0]
    commands = []
    for frame in range(1, len(positions)):
        changes = [
            f"crop@face {axis} {now}"
            for axis, now, before in zip("xy", positions[frame], positions[frame - 1])
            if now != before
        ]
        if changes:
            commands.append(f"{(frame - 0.5) / fps:.6f} {', '.join(changes)};")
    if not commands:
        return f"crop={width}:{height}:{first_x}:{first_y}"
    if commands_path is None:
        raise ShortsRuntimeError("a moving crop path needs a command file")
    Path(commands_path).write_text("\n".join(commands) + "\n", encoding="utf-8")
    return (
        f"sendcmd=f={escape_graph_path(Path(commands_path).as_posix())},"
        f"crop@face={width}:{height}:{first_x}:{first_y}:exact=1"
    )


def crop_filter_from_path(record, start=0.0, duration=None, commands_path=None) -> str:
    """Build the ffmpeg crop filter for a reframe crop path record."""
    points = record.get("points") or []
    if not points:
        raise ShortsRuntimeError("crop path has no points")
    crop_w = int(record["crop_w"])
    crop_h = int(record["crop_h"])
    if crop_w != CROP_W or crop_h != CROP_H:
        raise ShortsRuntimeError(f"crop path is {crop_w}x{crop_h}, expected {CROP_W}x{CROP_H}")
    fps = float(record.get("fps") or DEFAULT_FPS)
    return moving_crop_filter(points, crop_w, crop_h, fps, start, duration, commands_path)


def centre_crop_record() -> dict:
    """A still crop path record on the source centre, the split layout's fallback."""
    return {
        "crop_w": CROP_W,
        "crop_h": CROP_H,
        "points": [{"t_s": 0.0, "x": (SRC_W - CROP_W) // 2, "y": (SRC_H - CROP_H) // 2}],
    }


def split_filter_from_path(record, split, start=0.0, duration=None, commands_path=None) -> str:
    """Build the face-over-screen vstack filtergraph for a reframe crop path record."""
    points = record.get("points") or []
    if not points:
        raise ShortsRuntimeError("crop path has no points")
    face_cell_h = round(CROP_H * split["face_cell_frac"])
    screen_cell_h = CROP_H - face_cell_h
    face_h = round(SRC_H * split["face_h_frac"])
    face_w = round(face_h * CROP_W / face_cell_h)
    screen_h = round(SRC_H * split["screen_h_frac"])
    screen_w = round(screen_h * CROP_W / screen_cell_h)

    face_points = []
    for point in points:
        centre_x = float(point["x"]) + CROP_W / 2
        centre_y = float(point["y"]) + CROP_H / 2
        face_points.append({
            "t_s": point["t_s"],
            "x": min(max(centre_x - face_w / 2, 0), SRC_W - face_w),
            "y": min(max(centre_y - face_h / 2, 0), SRC_H - face_h),
        })
    fps = float(record.get("fps") or DEFAULT_FPS)
    face_crop = moving_crop_filter(face_points, face_w, face_h, fps, start, duration, commands_path)

    screen_x = min(max(SRC_W * split["screen_x_frac"] - screen_w / 2, 0), SRC_W - screen_w)
    screen_y = min(max(SRC_H * split["screen_y_frac"] - screen_h / 2, 0), SRC_H - screen_h)

    return (
        f"split=2[fa][sc];"
        f"[fa]{face_crop},scale={CROP_W}:{face_cell_h}[fc];"
        f"[sc]crop={screen_w}:{screen_h}:{screen_x:.2f}:{screen_y:.2f},scale={CROP_W}:{screen_cell_h}[sc2];"
        f"[fc][sc2]vstack"
    )


def reframe_crop_path(video_path: str, start: float, end: float, out_path) -> dict:
    """Run scripts/reframe.py for one segment and return its crop path record."""
    command = [
        sys.executable,
        str(REFRAME_SCRIPT),
        "--video",
        str(video_path),
        "--start",
        str(start),
        "--end",
        str(end),
        "--aspect",
        "9:16",
        "--out",
        str(out_path),
        "--force",
        "--json",
    ]
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        raise ShortsRuntimeError(f"reframe failed: {result.stderr.strip() or 'unknown error'}")
    return json.loads(Path(out_path).read_text(encoding="utf-8"))


def parse_srt_for_alignment(srt_path: str, start: float, end: float) -> list:
    """
    Parse corrected SRT and return WhisperX-format segments
    with timestamps relative to the segment start (0-based).
    """
    subs = pysubs2.load(srt_path)
    segments = []
    for event in subs:
        ev_start = event.start / 1000.0
        ev_end = event.end / 1000.0
        if ev_end <= start or ev_start >= end:
            continue

        text = event.plaintext.strip()

        # Entry straddles segment start — trim from first sentence boundary after proportional cut
        if ev_start < start:
            ws = text.split()
            fraction = (start - ev_start) / (ev_end - ev_start)
            n_est = int(len(ws) * fraction)
            cut = n_est
            for i in range(n_est, len(ws)):
                if ws[i].rstrip("\"'").endswith((".", "!", "?", "...")):
                    cut = i + 1
                    break
            text = " ".join(ws[cut:])
            if not text:
                continue

        # Entry straddles segment end — trim at sentence boundary near proportional cut
        if ev_end > end:
            ws = text.split()
            fraction = (end - max(ev_start, start)) / (ev_end - ev_start)
            n_est = int(len(ws) * fraction)  # floor — slightly under
            cut = n_est
            for i in range(n_est - 1, -1, -1):
                if ws[i].rstrip("\"'").endswith((".", "!", "?", "...")):
                    cut = i + 1
                    break
            text = " ".join(ws[:max(1, cut)])

        segments.append({
            "text": text,
            "start": max(0.0, ev_start - start),
            "end": min(end - start, ev_end - start),
        })
    return segments


def run_forced_alignment(audio_path: str, srt_path: str, start: float, end: float, tmpdir: str) -> list:
    """
    Extract audio segment, then use WhisperX forced alignment
    on the corrected SRT to get accurate word-level timestamps.
    Returns [{word, start, end}] with timestamps relative to segment start.
    """
    import torch
    import whisperx

    device = "cuda" if torch.cuda.is_available() else "cpu"

    seg_audio = str(Path(tmpdir) / "seg.wav")
    subprocess.run(
        ["ffmpeg", "-y", "-ss", str(start), "-to", str(end), "-i", audio_path, seg_audio],
        check=True, capture_output=True,
    )

    audio = whisperx.load_audio(seg_audio)
    segments = parse_srt_for_alignment(srt_path, start, end)

    if not segments:
        print("     [warn] no SRT entries found for this segment")
        return []

    model_a, metadata = whisperx.load_align_model(language_code=clip_language(), device=device)
    result = whisperx.align(segments, model_a, metadata, audio, device=device, return_char_alignments=False)

    return [
        {"word": w["word"].strip(), "start": round(w["start"], 3), "end": round(w["end"], 3)}
        for w in result.get("word_segments", [])
        if w.get("word", "").strip()
    ]


def merge_hyphenated(words: list) -> list:
    """Merge hyphenated fragments: ["task", "-ul"] → ["task-ul"]."""
    merged = []
    for w in words:
        if w["word"].startswith("-") and merged:
            prev = merged[-1]
            merged[-1] = {**prev, "word": prev["word"] + w["word"], "end": w["end"]}
        else:
            merged.append(dict(w))
    return merged


def load_brand_kit(path=None):
    """Load the brand kit, turning a missing or invalid kit into a user error."""
    try:
        return load_brand(path)
    except BrandError as exc:
        raise RuntimeError(str(exc))


def resolve_caption_font_dir(brand, brand_dir):
    """Return the caption font directory, or raise naming the path and the brand key."""
    try:
        return resolve_font(brand, brand_dir, "caption").parent
    except BrandError as exc:
        raise RuntimeError(str(exc))


def hex_to_ass_color(value):
    """Turn a ``#RRGGBB`` brand colour into a pysubs2 colour (ASS stores BGR)."""
    red, green, blue = parse_hex_color(value)
    return pysubs2.Color(red, green, blue, 0)


def hex_to_ass_tag(value):
    """Turn a ``#RRGGBB`` brand colour into an inline ASS ``&HBBGGRR&`` tag."""
    red, green, blue = parse_hex_color(value)
    return f"&H{blue:02X}{green:02X}{red:02X}&"


def caption_style(brand, safe_zone_frac):
    """Build the ASS caption style from the brand kit and the safe-zone fraction."""
    caption = brand["fonts"]["caption"]
    fontsize = round(caption["size_px"] * 1080 / brand["canvas"]["height"])
    return pysubs2.SSAStyle(
        fontname=caption["family"],
        fontsize=fontsize,
        primarycolor=hex_to_ass_color(brand["colors"]["ink"]),
        outlinecolor=hex_to_ass_color(brand["colors"]["night"]),
        outline=3,
        shadow=1,
        bold=True,
        alignment=2,
        marginv=round(1080 * safe_zone_frac),
    )


def split_phrases(words: list) -> list:
    """Split a merged word list into phrases on sentence ends and pauses over 0.6 s.

    Whisper often drops the full stop at the end of a cue, so a cue that starts
    with a capital letter starts a phrase too.
    """
    phrases = []
    current = []
    for word in words:
        new_cue = word.get("cue_start") and word["word"][:1].isupper()
        if current and (new_cue or word["start"] - current[-1]["end"] > PHRASE_GAP_S):
            phrases.append(current)
            current = []
        current.append(word)
        if word["word"].endswith(PHRASE_END_CHARS):
            phrases.append(current)
            current = []
    if current:
        phrases.append(current)
    return phrases


def pack_lines(phrase: list) -> list:
    """Greedily pack a phrase's words into lines of at most 18 characters."""
    lines = []
    current = []
    length = 0
    for word in phrase:
        text = word["word"]
        if len(text) > LINE_MAX_CHARS:
            if current:
                lines.append(current)
                current = []
                length = 0
            lines.append([word])
            continue
        added = len(text) if not current else len(text) + 1
        if current and length + added > LINE_MAX_CHARS:
            lines.append(current)
            current = [word]
            length = len(text)
        else:
            current.append(word)
            length += added
    if current:
        lines.append(current)
    return lines


def caption_lines(phrase: list) -> list:
    """Split a phrase into captions of at most two lines each."""
    lines = pack_lines(phrase)
    return [
        lines[index:index + CAPTION_MAX_LINES]
        for index in range(0, len(lines), CAPTION_MAX_LINES)
    ]


def words_for_segment(words: list, start: float, end: float) -> list:
    """Select the kept words of ``[start, end)`` (the shared midpoint rule) and shift them to segment time."""
    return [
        {
            "word": word["word"],
            "start": word["start"] - start,
            "end": word["end"] - start,
        }
        for word in words
        if word_in_window(word, start, end)
    ]


def enforce_min_word_duration(words: list, duration: float) -> list:
    """
    Give every word at least ``MIN_WORD_S``, keeping the times ordered inside ``[0, duration]``.

    A run of touching short words takes the free time around it first, then the
    spare time of the longer neighbour, then of the other one. Neighbours left
    with no spare time join the run, so time can come from further away. A
    segment too short for all its words is shared evenly.
    """
    fitted = []
    previous_end = 0.0
    for word in words:
        start = min(max(word["start"], previous_end), duration)
        previous_end = min(max(word["end"], start), duration)
        fitted.append({"word": word["word"], "start": start, "end": previous_end})

    def is_short(word):
        return word["end"] - word["start"] < MIN_WORD_S - 1e-9

    first = 0
    while first < len(fitted):
        if not is_short(fitted[first]):
            first += 1
            continue
        last = first
        while (
            last + 1 < len(fitted)
            and is_short(fitted[last + 1])
            and fitted[last + 1]["start"] - fitted[last]["end"] <= 1e-9
        ):
            last += 1
        low, high = first, last
        left, right = fitted[low]["start"], fitted[high]["end"]
        while True:
            before = fitted[low - 1] if low > 0 else None
            after = fitted[high + 1] if high + 1 < len(fitted) else None
            missing = (high - low + 1) * MIN_WORD_S - (right - left)

            take = max(min(missing, (after["start"] if after else duration) - right), 0.0)
            right += take
            missing -= take
            take = max(min(missing, left - (before["end"] if before else 0.0)), 0.0)
            left -= take
            missing -= take

            donors = [(word, edge) for word, edge in ((before, "end"), (after, "start")) if word]
            donors.sort(key=lambda donor: donor[0]["end"] - donor[0]["start"], reverse=True)
            for donor, edge in donors:
                spare = donor["end"] - donor["start"] - MIN_WORD_S
                take = max(min(missing, spare), 0.0)
                if not take:
                    continue
                missing -= take
                if edge == "end":
                    donor["end"] -= take
                    left = donor["end"]
                else:
                    donor["start"] += take
                    right = donor["start"]

            if missing <= 1e-9 or not (before or after):
                break
            if before:
                low -= 1
                left = before["start"]
            if after:
                high += 1
                right = after["end"]

        step = (right - left) / (high - low + 1)
        for offset, word in enumerate(fitted[low:high + 1]):
            word["start"] = left + offset * step
            word["end"] = right if low + offset == high else left + (offset + 1) * step
        first = high + 1
    return fitted


def align_srt_words(srt_segments: list, timed_words: list, duration: float) -> list:
    """Return the SRT tokens with the words file's times (the SRT text wins), none under ``MIN_WORD_S``."""
    srt_tokens = [token for segment in srt_segments for token in segment["text"].split()]
    word_tokens = [word["word"] for word in timed_words]

    def normalise(token):
        return "".join(ch for ch in token.lower() if ch.isalnum())

    srt_norm = [normalise(token) or f"\x00srt{index}" for index, token in enumerate(srt_tokens)]
    word_norm = [normalise(token) or f"\x00word{index}" for index, token in enumerate(word_tokens)]

    matcher = difflib.SequenceMatcher(None, srt_norm, word_norm, autojunk=False)
    opcodes = matcher.get_opcodes()

    aligned = []
    previous_end = 0.0
    for opcode_index, (tag, i1, i2, j1, j2) in enumerate(opcodes):
        if tag == "insert":
            continue
        if tag == "equal" or (tag == "replace" and i2 - i1 == j2 - j1):
            for offset in range(i2 - i1):
                word = timed_words[j1 + offset]
                start = max(float(word["start"]), previous_end)
                end = max(float(word["end"]), start)
                aligned.append({"word": srt_tokens[i1 + offset], "start": start, "end": end})
                previous_end = end
            continue
        if tag == "replace":
            left = max(float(timed_words[j1]["start"]), previous_end)
            right = max(float(timed_words[j2 - 1]["end"]), left)
        else:
            left = previous_end
            right = float(duration)
            for next_tag, _, _, next_j1, _ in opcodes[opcode_index + 1:]:
                if next_tag in ("equal", "replace"):
                    right = float(timed_words[next_j1]["start"])
                    break
            right = max(right, left)
        step = (right - left) / (i2 - i1)
        for offset in range(i2 - i1):
            aligned.append({
                "word": srt_tokens[i1 + offset],
                "start": left + offset * step,
                "end": left + (offset + 1) * step,
            })
        previous_end = right
    return enforce_min_word_duration(aligned, float(duration))


def karaoke_settings(config: dict):
    """Return ``(safe_zone_frac, scale_active_word)`` from the config's ``karaoke:`` mapping."""
    karaoke = config.get("karaoke")
    if karaoke is None:
        return DEFAULT_SAFE_ZONE_FRAC, DEFAULT_SCALE_ACTIVE_WORD
    if not isinstance(karaoke, dict):
        raise RuntimeError("'karaoke:' must be a mapping with safe_zone_frac and scale_active_word")
    return (
        karaoke.get("safe_zone_frac", DEFAULT_SAFE_ZONE_FRAC),
        karaoke.get("scale_active_word", DEFAULT_SCALE_ACTIVE_WORD),
    )


def split_settings(config: dict) -> dict:
    """Return the ``split:`` fractions, filling missing keys with the defaults."""
    split = config.get("split")
    if split is None:
        return dict(DEFAULT_SPLIT)
    if not isinstance(split, dict):
        raise RuntimeError(
            "'split:' must be a mapping with face_h_frac, face_cell_frac, screen_h_frac, "
            "screen_x_frac and screen_y_frac"
        )
    return {key: split.get(key, default) for key, default in DEFAULT_SPLIT.items()}


def resolve_layout(segment: dict, config: dict) -> str:
    """Resolve a segment's layout: segment, then top-level config, then the face default."""
    value = segment.get("layout") or config.get("layout") or "face"
    if value not in LAYOUTS:
        raise RuntimeError(f"unknown layout '{value}' (expected one of: {', '.join(LAYOUTS)})")
    return value


def generate_karaoke_ass(
    words: list,
    output_path: str,
    brand: dict | None = None,
    safe_zone_frac: float = DEFAULT_SAFE_ZONE_FRAC,
    scale_active_word: bool = DEFAULT_SCALE_ACTIVE_WORD,
) -> None:
    """Write the karaoke ASS: one event per active word, styled from the brand kit."""
    if brand is None:
        brand, _ = load_brand_kit()
    words = merge_hyphenated(words)

    subs = pysubs2.SSAFile()
    subs.info["PlayResX"] = "608"
    subs.info["PlayResY"] = "1080"
    subs.styles["Default"] = caption_style(brand, safe_zone_frac)

    active_tag = r"{\c" + hex_to_ass_tag(brand["colors"]["warm"]) + "}"
    reset_tag = r"{\c" + hex_to_ass_tag(brand["colors"]["ink"]) + "}"
    scale_tag = r"{\fscx106\fscy106}"
    reset_scale_tag = r"{\fscx100\fscy100}"

    for phrase in split_phrases(words):
        for caption in caption_lines(phrase):
            flat = [word for line in caption for word in line]
            for active_index, active in enumerate(flat):
                if active_index < len(flat) - 1:
                    end_ms = int(flat[active_index + 1]["start"] * 1000)
                else:
                    end_ms = int(active["end"] * 1000)
                line_texts = []
                index = 0
                for line in caption:
                    word_texts = []
                    for word in line:
                        if index == active_index:
                            prefix = active_tag + (scale_tag if scale_active_word else "")
                            suffix = (reset_scale_tag if scale_active_word else "") + reset_tag
                            word_texts.append(prefix + word["word"] + suffix)
                        else:
                            word_texts.append(word["word"])
                        index += 1
                    line_texts.append(" ".join(word_texts))
                subs.append(
                    pysubs2.SSAEvent(
                        start=pysubs2.make_time(ms=int(active["start"] * 1000)),
                        end=pysubs2.make_time(ms=end_ms),
                        text=r"\N".join(line_texts),
                    )
                )

    subs.save(output_path)


def words_from_srt_segments(segments: list) -> list:
    """
    Construiește o listă de cuvinte cu timpi estimați (interpolare uniformă
    în intervalul [start,end] al fiecărei linii SRT), fără WhisperX — sursa
    e direct textul .srt deja corectat, deci nu poate pierde cuvinte.
    Precizia per-cuvânt e aproximativă, nu sincronizată exact pe audio.
    """
    words = []
    for seg in segments:
        text = seg["text"].replace("\n", " ").replace("\r", " ")
        toks = text.split()
        if not toks:
            continue
        dur = seg["end"] - seg["start"]
        step = dur / len(toks)
        for i, tok in enumerate(toks):
            words.append({
                "word": tok,
                "start": seg["start"] + i * step,
                "end": seg["start"] + (i + 1) * step,
            })
    return words


def generate_plain_ass(
    segments: list,
    output_path: str,
    brand: dict | None = None,
    safe_zone_frac: float = DEFAULT_SAFE_ZONE_FRAC,
) -> None:
    """
    Fallback fără highlight per-cuvânt: text direct din .srt corectat (deja
    verificat de om), fără WhisperX. Nu poate pierde cuvinte, pentru că nu
    depinde de alinierea audio — doar de segmentele SRT deja parsate.
    Randare libass face wrap automat la PlayResX, nu tăiem noi liniile.
    """
    if brand is None:
        brand, _ = load_brand_kit()
    subs = pysubs2.SSAFile()
    subs.info["PlayResX"] = "608"
    subs.info["PlayResY"] = "1080"
    style = caption_style(brand, safe_zone_frac)
    style.marginl = 20
    style.marginr = 20
    subs.styles["Default"] = style
    for seg in segments:
        subs.append(
            pysubs2.SSAEvent(
                start=pysubs2.make_time(s=seg["start"]),
                end=pysubs2.make_time(s=seg["end"]),
                text=seg["text"].replace("\n", " ").replace("\r", " "),
            )
        )
    subs.save(output_path)


def mark_cue_starts(words: list, srt_segments: list) -> list:
    """Flag the words that open an SRT cue; ``words`` are the SRT tokens in order."""
    starts, position = set(), 0
    for segment in srt_segments:
        starts.add(position)
        position += len(segment["text"].split())
    if position != len(words):
        return words
    return [{**word, "cue_start": index in starts} for index, word in enumerate(words)]


def engine_settings(config: dict, engine: str | None = None):
    """Return ``(engine, pro)``; ``pro`` is None or the pro mode look."""
    engine = engine or config.get("engine") or "builtin"
    if engine not in ENGINES:
        raise RuntimeError(f"unknown engine '{engine}' (expected one of: {', '.join(ENGINES)})")
    pro = config.get("pro_mode")
    if not pro:
        return engine, None
    if pro is True:
        pro = {}
    if not isinstance(pro, dict) or set(pro) - set(DEFAULT_PRO):
        raise RuntimeError(
            "'pro_mode:' must be true, false or a mapping with background, grade, cut_pauses and movement"
        )
    pro = {**DEFAULT_PRO, **pro}
    background = pro["background"]
    if isinstance(background, bool) or not isinstance(background, (int, float)) or not 0 <= background <= 1:
        raise RuntimeError("'pro_mode.background' must be a number from 0 (black) to 1 (unchanged)")
    for key in ("grade", "cut_pauses", "movement"):
        if not isinstance(pro[key], bool):
            raise RuntimeError(f"'pro_mode.{key}' must be true or false")
    if engine != "openshorts":
        raise RuntimeError("'pro_mode:' needs 'engine: openshorts'")
    return engine, pro


def segment_engine(engine: str, layout: str, segment: dict) -> str:
    """The split layout and a manual ``x_offset`` are always framed by the builtin engine."""
    if engine == "openshorts" and (layout == "split" or "x_offset" in segment):
        return "builtin"
    return engine


def short_path(shorts_dir: Path, number: int, name: str) -> Path:
    return shorts_dir / f"Short{number}-{name}.mp4"


def existing_outputs(segments: list, config: dict, engine: str, shorts_dir: Path, auto_dir: Path) -> list:
    """The files a run over ``segments`` would write that are already there."""
    planned = []
    for number, segment in enumerate(segments, 1):
        name = segment["name"]
        layout = resolve_layout(segment, config)
        planned += [short_path(shorts_dir, number, name), auto_dir / f"{name}_karaoke.ass"]
        if segment_engine(engine, layout, segment) == "openshorts":
            work_dir = auto_dir / f"{name}_openshorts"
            planned += sorted(work_dir.iterdir()) if work_dir.is_dir() else []
        elif layout == "split" or "x_offset" not in segment:
            planned += [auto_dir / f"{name}_reframe.json", auto_dir / f"{name}_crop.cmd"]
    return [path for path in dict.fromkeys(planned) if os.path.lexists(path)]


def frame_with_openshorts(video_path, start, end, words, speech, pro, work_dir, encoder, version):
    """Cut one segment and let OpenShorts frame it; returns ``(framed file, result)``."""
    work_dir = Path(work_dir)
    work_dir.mkdir(exist_ok=True)
    source, framed = work_dir / "source.mp4", work_dir / "framed.mp4"
    framed.unlink(missing_ok=True)
    cut = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-ss", str(start), "-to", str(end), "-i", str(video_path),
         *video_encode_args(encoder, crf=16), "-c:a", "aac", "-b:a", "192k", str(source)],
        capture_output=True, text=True,
    )
    if cut.returncode != 0:
        raise ShortsRuntimeError(f"cannot cut the segment: {cut.stderr.strip()}")
    clip = {"source": source.name, "output": framed.name, "words": words, "speech": speech, "pro": pro}
    _, results = frame_clips([clip], work_dir, version)
    source.unlink()
    return framed, results[0]


def render_short(
    video_path: str, crop_filter: str, start: float, end: float,
    ass_path: str, output_path: str, encoder: str | None = None, font_dir=None,
) -> str:
    encoder = encoder or pick_video_encoder()
    ass_filter = f"ass={ass_path}"
    if font_dir:
        ass_filter += f":fontsdir={font_dir}"

    def command(enc: str) -> list:
        return [
            "ffmpeg", "-y",
            "-ss", str(start), "-to", str(end), "-i", video_path,
            "-vf", f"{crop_filter},{ass_filter}",
            *video_encode_args(enc),
            "-c:a", "aac", "-b:a", "192k",
            output_path,
        ]

    try:
        subprocess.run(command(encoder), check=True)
    except subprocess.CalledProcessError:
        if encoder != "libx264" and "libx264" in available_video_encoders():
            print(f"     [warn] {encoder} render failed, retrying with libx264")
            encoder = "libx264"
            subprocess.run(command(encoder), check=True)
        else:
            raise
    return encoder


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Generate 9:16 Shorts with karaoke subtitles.")
    parser.add_argument("--video", type=str, default=None)
    parser.add_argument("--audio", type=str, default=None)
    parser.add_argument("--srt", type=str, default=None)
    parser.add_argument("--encoder", type=str, default=None,
                        help="force a video encoder (default: auto, h264_nvenc with an NVIDIA GPU, h264_videotoolbox on macOS, else libx264)")
    parser.add_argument("--yes", action="store_true",
                        help="never prompt; fail instead when a file or config entry is missing")
    parser.add_argument("--skip-alignment", action="store_true",
                        help="Use existing _words.json instead of re-running alignment")
    parser.add_argument("--candidates", type=str, default=None,
                        help="shorts_candidates.json; use its candidates as the segments instead of shorts_config.yaml")
    parser.add_argument("--words", type=str, default=None,
                        help="timeline _words.json (subs_from_edit.py output) or a Whisper result object; real word times instead of SRT interpolation")
    parser.add_argument("--corrections", type=str, default=None,
                        help="wrong|correct corrections file applied to --words text (default: scripts/corrections.txt)")
    parser.add_argument("--brand", type=str, default=None,
                        help="brand kit JSON (default: brand.json at the repo root)")
    parser.add_argument("--engine", choices=ENGINES, default=None,
                        help="what frames the picture (default: engine in shorts_config.yaml, else builtin)")
    parser.add_argument("--engine-version", default=None,
                        help="OpenShorts version to use: candidate or a built commit (default: the one in use)")
    parser.add_argument("--overwrite", action="store_true",
                        help="replace the Shorts and side files of an earlier run; without it such a run writes nothing")
    parser.add_argument("--json", action="store_true", help="print a machine-readable summary")
    return parser


def main(argv=None) -> int:
    started = time.monotonic()
    args, _ = build_parser().parse_known_args(argv)
    interactive = not args.yes

    def log(message=""):
        if not args.json:
            print(message)

    log("=== Shorts Generator ===")

    try:
        config = load_and_validate_config(interactive=interactive, require_segments=args.candidates is None)

        if args.video:
            video_path = video_location(args.video)
            if not video_path.exists():
                raise RuntimeError(f"file not found: {video_path}")
        elif interactive:
            video_path = ask_video_path()
        else:
            raise RuntimeError("--video is required with --yes")

        if args.audio:
            audio_path = Path(args.audio).expanduser().resolve()
        elif config.get("audio") and config["audio"] not in ("MyVideo.mp3",):
            audio_path = find_file(video_path, config["audio"], "audio", "--audio", interactive=interactive)
        else:
            audio_path = video_path

        srt_path = (
            Path(args.srt).expanduser().resolve()
            if args.srt
            else find_file(video_path, config["srt"], "subtitles", "--srt", interactive=interactive)
        )

        encoder = args.encoder or os.environ.get("YT_VIDEO_ENCODER") or pick_video_encoder()
        segments = load_candidates_segments(args.candidates) if args.candidates else config["segments"]
        safe_zone_frac, scale_active_word = karaoke_settings(config)
        split = split_settings(config)
        engine, pro = engine_settings(config, args.engine)
        for segment in segments:
            resolve_layout(segment, config)
        out_dir = video_path.parent
        shorts_dir = out_dir / "shorts"
        auto_dir = out_dir / "auto"
        existing = [] if args.overwrite else existing_outputs(segments, config, engine, shorts_dir, auto_dir)
        if existing:
            listed = "".join(f"\n  {path}" for path in existing)
            return report_error(
                f"these files already exist, nothing was written:{listed}\nAdd --overwrite to replace them.",
                EXIT_USAGE, args.json, existing_files=[str(path) for path in existing], **summary_fields(started),
            )
        engine_version = version_in_use(args.engine_version) if engine == "openshorts" else None
        pro_safe_zone = (config.get("karaoke") or {}).get("safe_zone_frac", PRO_SAFE_ZONE_FRAC)
        brand, brand_path = load_brand_kit(args.brand)
        font_dir = resolve_caption_font_dir(brand, brand_path.parent)

        timeline_words = None
        corrections = []
        if args.words:
            timeline_words = timeline_words_from_file(args.words)
            corrections_path = resolve_corrections_file(
                args.corrections or default_corrections_file(clip_language(), CORRECTIONS_FILE),
                CORRECTIONS_EXAMPLE_FILE
            )
            corrections = load_corrections(corrections_path) if corrections_path else []
    except UsageError as exc:
        return report_error(exc, EXIT_USAGE, args.json, **summary_fields(started))
    except ShortsRuntimeError as exc:
        return report_error(exc, EXIT_RUNTIME, args.json, **summary_fields(started))
    except (RuntimeError, TimelineWordsError, CorrectionsError) as exc:
        return report_error(exc, EXIT_USAGE, args.json, **summary_fields(started))

    shorts_dir.mkdir(exist_ok=True)
    auto_dir.mkdir(exist_ok=True)

    log(f"\nVideo:   {video_path}")
    log(f"Audio:   {audio_path}")
    log(f"SRT:     {srt_path}")
    log(f"Output:  {shorts_dir}")
    log(f"Encoder: {encoder}")

    results = []
    for i, seg in enumerate(segments, 1):
        name = seg["name"]
        start = parse_time(seg["start"])
        end = parse_time(seg["end"])

        log(f"\n[{i}/{len(segments)}] {name}  ({seg['start']} → {seg['end']})")

        layout = resolve_layout(seg, config)
        seg_engine = segment_engine(engine, layout, seg)
        if seg_engine != engine:
            log("  → split layout or manual x_offset: framed by the builtin engine")

        if seg_engine == "openshorts":
            crop_filter = "null"
            crop_path_file = None
            x_offset = None
        elif layout == "split":
            if "x_offset" in seg:
                log("  → [warn] x_offset ignored in split layout")
            log("  → reframe (subject tracking, split layout)...")
            crop_path_file = auto_dir / f"{name}_reframe.json"
            try:
                record = reframe_crop_path(str(video_path), start, end, crop_path_file)
                crop_filter = split_filter_from_path(
                    record, split, start, end - start, auto_dir / f"{name}_crop.cmd"
                )
                log(f"     crop path → {crop_path_file.name} ({len(record['points'])} points, split)")
                x_offset = None
            except (RuntimeError, ValueError, json.JSONDecodeError) as exc:
                log(f"     [warn] {exc} — using centre crop")
                crop_filter = split_filter_from_path(centre_crop_record(), split, start)
                crop_path_file = None
                x_offset = None
        elif "x_offset" in seg:
            x_offset = int(seg["x_offset"])
            log(f"  → manual x_offset = {x_offset}px (from config)")
            crop_filter = fixed_crop_filter(x_offset)
            crop_path_file = None
        else:
            log("  → reframe (subject tracking)...")
            crop_path_file = auto_dir / f"{name}_reframe.json"
            try:
                record = reframe_crop_path(str(video_path), start, end, crop_path_file)
                crop_filter = crop_filter_from_path(
                    record, start, end - start, auto_dir / f"{name}_crop.cmd"
                )
                moving = "sendcmd=" in crop_filter
                log(
                    f"     crop path → {crop_path_file.name} "
                    f"({len(record['points'])} points, {'moving' if moving else 'fixed'})"
                )
                x_offset = None
            except (RuntimeError, ValueError, json.JSONDecodeError) as exc:
                log(f"     [warn] {exc} — using centre crop")
                crop_filter = fixed_crop_filter((SRC_W - CROP_W) // 2)
                crop_path_file = None
                x_offset = (SRC_W - CROP_W) // 2

        if timeline_words is not None:
            log("  → cuvinte din timeline _words.json (timpi reali)...")
            srt_segments = parse_srt_for_alignment(str(srt_path), start, end)
            timed_words = words_for_segment(timeline_words, start, end)
            speech = timed_words
            if any(segment["text"].split() for segment in srt_segments):
                words = mark_cue_starts(align_srt_words(srt_segments, timed_words, end - start), srt_segments)
                log(f"     {len(words)} cuvinte (text din .srt corectat, timpi din _words.json)")
            else:
                words = timed_words
                log(f"     {len(words)} cuvinte (timpi din _words.json)")
            words = merge_hyphenated(words)
            words = [
                {**word, "word": apply_corrections(word["word"], corrections)}
                for word in words
            ]
            words_source = "words.json"
        else:
            log("  → cuvinte din .srt corectat (fără WhisperX — nu pierde cuvinte)...")
            srt_segments = parse_srt_for_alignment(str(srt_path), start, end)
            words = mark_cue_starts(words_from_srt_segments(srt_segments), srt_segments)
            words_source = "srt"
            speech = []  # interpolated times say nothing about where a word is
            log(f"     {len(words)} cuvinte (timing interpolat, nu aliniat pe audio)")

        source, cut_start, cut_end, caption_bottom, framing = str(video_path), start, end, safe_zone_frac, {}
        if seg_engine == "openshorts":
            log(f"  → openshorts {engine_version[:12]}{' (pro mode)' if pro else ''}...")
            work_dir = auto_dir / f"{name}_openshorts"
            try:
                framed, framing = frame_with_openshorts(
                    video_path, start, end, words, speech, pro, work_dir, encoder, engine_version
                )
            except (OpenShortsError, ShortsRuntimeError) as exc:
                return report_error(exc, EXIT_RUNTIME, args.json, **summary_fields(started))
            if framing.get("note"):
                log(f"     [warn] no pro mode: {framing['note']}")
            words = words_after_cuts(words, framing["keep"])
            source, cut_start, cut_end = str(framed), 0, probe_duration(framed)
            if framing["pro"] and pro["movement"]:
                caption_bottom = pro_safe_zone

        ass_path = auto_dir / f"{name}_karaoke.ass"
        generate_karaoke_ass(words, str(ass_path), brand, caption_bottom, scale_active_word)
        log(f"     ASS generat → {ass_path.name}")

        output = short_path(shorts_dir, i, name)
        log(f"  → render → {output.name}")
        used_encoder = render_short(
            source, crop_filter, cut_start, cut_end, str(ass_path), str(output), encoder, font_dir=font_dir
        )
        log(f"  ✓ {output}")
        results.append({
            "name": name,
            "start": seg["start"],
            "end": seg["end"],
            "layout": layout,
            "engine": seg_engine,
            "engine_version": engine_version if seg_engine == "openshorts" else None,
            "pro_mode": bool(framing.get("pro")),
            "x_offset": x_offset,
            "crop_path": str(crop_path_file) if crop_path_file else None,
            "words": len(words),
            "words_source": words_source,
            "output": str(output),
            "encoder": used_encoder,
        })

    log(f"\nDone! {len(segments)} short(s) in {shorts_dir}")

    if args.json:
        print(json.dumps({
            "ok": True,
            "shorts": results,
            "output_dir": str(shorts_dir),
            **summary_fields(started),
        }))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
