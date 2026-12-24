#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Analyse an .srt file and write:
  - YouTube chapters
  - <name>_video_metadata.txt: title, description, tags for the main upload
  - shorts/: cut video files (1:1) with a metadata .txt ready for upload

The texts and the file labels are in the main publish language
(language.publish in the config).

Usage:
    python3 analyze_srt.py subtitles.srt video.mp4
    python3 analyze_srt.py subtitles.srt video.mp4 --select 1,3,5 --json

Needs OPENROUTER_API_KEY in the environment (or a backend that needs no key).
Needs: pip install openai
"""

import contextlib
import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path

import common  # noqa: F401
import yaml

from common.cli import handle_help
from common.config import ConfigError
from common.language import labels, language_name, publish_languages
from common.wordlists import word_list
from common.llm import LLMError, make_client
from common.summary import summary_fields
from common.exit_codes import EXIT_OK, EXIT_ATTENTION, EXIT_USAGE, EXIT_RUNTIME
from common.errors import report_error

BATCH_CHARS = 80000


class AnalysisError(RuntimeError):
    """A usage or input problem in analyze_srt (exit 2)."""

_client = None


def get_client():
    global _client
    if _client is None:
        _client = make_client()
    return _client


def parse_srt(path):
    with open(path, encoding="utf-8") as f:
        content = f.read()
    blocks = re.split(r"\n\n+", content.strip())
    segments = []
    for block in blocks:
        lines = block.strip().splitlines()
        if len(lines) >= 3:
            start = lines[1].split(" --> ")[0].split(",")[0]
            segments.append({
                "start": start,
                "text": " ".join(lines[2:]),
            })
    return segments


def format_transcript(segments):
    return "\n".join(f"[{s['start']}] {s['text']}" for s in segments)


def output_language():
    """The language of every text and file label this tool writes."""
    return publish_languages()[0]


def analyze_with_deepseek(transcript_text):
    code = output_language()
    language = language_name(code)
    weak_openers = (word_list(code, "examples") or word_list("en", "examples"))["ex_weak_openers"]
    prompt = f"""You are an expert YouTube video editor specialised in viral Shorts and SEO.

Analyse the transcript and return a JSON with three keys: "video", "chapters", "shorts".
Write every text value in natural {language}.

MAIN VIDEO RULES:
- title: clickbait but accurate, at most 70 characters, the keyword first
- description: 3 hook lines (what the viewer gains), do NOT put the chapters here
- tags: 8-10 relevant tags, the first one = the main keyword

CHAPTER RULES:
- Mark real topic changes, not every pause
- The first chapter is always "00:00:00 Intro"
- Short, descriptive titles (at most 40 characters)

SHORTS RULES — STRICT CRITERIA:
- Length: 45–90 seconds (check the difference between start and end)
- START: at the beginning of a complete sentence, never in the middle of a word
- END: after a clear conclusion or a natural pause
- Content: a single topic, self-contained, needs no earlier context
- Hook: the first sentence — a strong statement or a question, NOT {weak_openers}
- For each short: title, short description (2 lines), 5 tags, 3 hashtags
- score: a number from 1 to 10 — viral potential (hook + clarity + uniqueness)
- reason: 1 short sentence on why it is worth cutting

Return ALL the segments that meet the criteria, ranked by score, highest first.
Return ONLY valid JSON, no text outside the JSON.

TRANSCRIPT (format [HH:MM:SS] text):
{transcript_text}

RESPONSE FORMAT:
{{
  "video": {{
    "title": "Main video title",
    "description": "Hook line 1\\nHook line 2\\nHook line 3",
    "tags": ["tag1", "tag2", "tag3"]
  }},
  "chapters": [
    {{"timestamp": "00:00:00", "title": "Chapter title"}}
  ],
  "shorts": [
    {{
      "start": "00:05:23",
      "end": "00:06:45",
      "score": 9,
      "reason": "A demo no other tool can do — a clear wow moment",
      "title": "Catchy Short title (max 60 chars)",
      "hook": "Exact first sentence of the segment",
      "description": "Short description line 1\\nShort description line 2",
      "tags": ["tag1", "tag2", "tag3", "tag4", "tag5"],
      "hashtags": "#Shorts #hashtag1 #hashtag2"
    }}
  ]
}}"""

    response = get_client().complete(
        "analyze",
        [{"role": "user", "content": prompt}],
        temperature=0.3,
    )
    raw = response.text.strip()
    raw = re.sub(r"^```(?:json)?\n?", "", raw)
    raw = re.sub(r"\n?```$", "", raw)
    return json.loads(raw)


def make_output_dir(video_file):
    return Path(video_file).expanduser().resolve().parent


def parse_time_secs(t):
    t = t.replace(",", ".")
    h, m, s = t.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def extract_segment_transcript(srt_path, start_str, end_str):
    start = parse_time_secs(start_str)
    end = parse_time_secs(end_str)
    with open(srt_path, encoding="utf-8") as f:
        content = f.read()
    blocks = re.split(r"\n\n+", content.strip())
    lines_out = []
    for block in blocks:
        lines = block.strip().splitlines()
        if len(lines) < 3:
            continue
        ts = lines[1].split(" --> ")
        ev_start = parse_time_secs(ts[0].strip())
        ev_end = parse_time_secs(ts[1].strip())
        if ev_end <= start or ev_start >= end:
            continue
        lines_out.append(" ".join(lines[2:]))
    return " ".join(lines_out)


def analyze_short_with_deepseek(transcript, segment_name, start, end):
    language = language_name(output_language())
    prompt = f"""You are a YouTube editor expert in viral Shorts.

Write the metadata of a YouTube Short from the transcript below.
Segment name: {segment_name} ({start} → {end})
Write every text value in natural {language}.

Return ONLY valid JSON:
{{
  "title": "catchy title, at most 60 characters",
  "description": "line 1 hook\\nline 2 context or call to action",
  "tags": ["tag1", "tag2", "tag3", "tag4", "tag5"],
  "hashtags": "#Shorts #hashtag1 #hashtag2"
}}

TRANSCRIPT:
{transcript}"""

    response = get_client().complete(
        "analyze",
        [{"role": "user", "content": prompt}],
        temperature=0.3,
    )
    raw = response.text.strip()
    raw = re.sub(r"^```(?:json)?\n?", "", raw)
    raw = re.sub(r"\n?```$", "", raw)
    return json.loads(raw)


def generate_shorts_metadata(srt_file, config_path, shorts_dir, youtube_url):
    with open(config_path, encoding="utf-8") as f:
        config = yaml.safe_load(f)
    segments = config.get("segments", [])
    words = labels(output_language())
    if youtube_url is None:
        youtube_url = words["main_link"]
    if youtube_url == words["main_link"] and config.get("youtube_url"):
        youtube_url = config["youtube_url"]
    shorts_dir = Path(shorts_dir)
    shorts_dir.mkdir(parents=True, exist_ok=True)
    for i, seg in enumerate(segments, 1):
        name = seg["name"]
        start = seg["start"]
        end = seg["end"]
        print(f"  [{i}/{len(segments)}] {name}  ({start} → {end})")
        transcript = extract_segment_transcript(srt_file, start, end)
        meta = analyze_short_with_deepseek(transcript, name, start, end)
        tags_text = ", ".join(meta.get("tags", []))
        content = f"""=== {words['title_block']} ===
{meta.get('title', '')}

=== {words['description_block']} ===
{meta.get('description', '')}

{words['full_clip']}: {youtube_url}

{meta.get('hashtags', '#Shorts')}

=== {words['tags_block']} ===
{tags_text}

=== {words['interval_block']} ===
{start} → {end}
"""
        out = shorts_dir / f"{name}_metadata.txt"
        with open(out, "w", encoding="utf-8") as f:
            f.write(content)
        print(f"     ✓ {out.name}")
        print(f"     Title: {meta.get('title', '—')}")


def save_video_metadata(result, chapters, out_dir, basename):
    video = result.get("video", {})
    chapters_text = "\n".join(f"{ch['timestamp']} {ch['title']}" for ch in chapters)
    tags_text = ", ".join(video.get("tags", []))

    words = labels(output_language())
    content = f"""=== {words['title_block']} ===
{video.get('title', '')}

=== {words['description_block']} ===
{video.get('description', '')}

{chapters_text}

=== {words['tags_block']} ===
{tags_text}
"""
    out = Path(out_dir) / f"{basename}_video_metadata.txt"
    with open(out, "w", encoding="utf-8") as f:
        f.write(content)
    return out


def save_short_metadata(short, index, output_path, youtube_url):
    tags_text = ", ".join(short.get("tags", []))
    words = labels(output_language())
    youtube_url = youtube_url or words["main_link"]
    content = f"""=== {words['title_block']} ===
{short.get('title', '')}

=== {words['description_block']} ===
{short.get('description', '')}

{words['full_clip']}: {youtube_url}

{short.get('hashtags', '#Shorts')}

=== {words['tags_block']} ===
{tags_text}

=== {words['interval_block']} ===
{short['start']} → {short['end']}
"""
    output_path = Path(output_path)
    meta_path = output_path.with_name(output_path.stem + "_metadata.txt")
    with open(meta_path, "w", encoding="utf-8") as f:
        f.write(content)


def cut_shorts(selected, video_file, youtube_url, out_dir):
    shorts_dir = Path(out_dir) / "shorts"
    shorts_dir.mkdir(parents=True, exist_ok=True)

    for i, s in enumerate(selected, 1):
        title_ascii = ''.join(
            c for c in unicodedata.normalize('NFD', s["title"])
            if unicodedata.category(c) != 'Mn'
        )
        safe_title = re.sub(r"[^\w\-]", "_", title_ascii)[:40]
        output = shorts_dir / f"short_{i:02d}_{safe_title}.mp4"
        cmd = (
            f'ffmpeg -y -i "{video_file}" -ss {s["start"]} -to {s["end"]} '
            f'-vf "crop=min(iw\\,ih):min(iw\\,ih),scale=1080:1080" '
            f'-c:v libx264 -crf 23 -preset ultrafast -c:a aac '
            f'"{output}"'
        )
        print(f"\n  Cutting short {i}/{len(selected)}: {s['start']} → {s['end']}")
        ret = os.system(cmd)
        if ret == 0:
            save_short_metadata(s, i, output, youtube_url)
            print(f"  ✓ Saved: {output}")
        else:
            print(f"  ✗ Error on short {i}")

    return shorts_dir


def parse_selection(raw, shorts):
    raw = raw.strip().lower()
    if raw == "none" or raw == "":
        return []
    if raw == "all":
        return shorts
    indices = []
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            idx = int(part) - 1
            if 0 <= idx < len(shorts):
                indices.append(idx)
    return [shorts[i] for i in indices]


def ask_selection(shorts, choice=None):
    if choice is None:
        print("\nWhich ones to cut? (e.g. 1,3,5 | all | none): ", end="")
        choice = input()
    return parse_selection(choice, shorts)


def spent_usd():
    return _client.spent_usd if _client is not None else 0.0


def parse_args(argv):
    positionals = []
    shorts_config_path = None
    select = None
    json_out = False
    i = 0
    while i < len(argv):
        token = argv[i]
        if token == "--json":
            json_out = True
            i += 1
        elif token == "--select" and i + 1 < len(argv):
            select = argv[i + 1]
            i += 2
        elif token == "--shorts-config" and i + 1 < len(argv):
            shorts_config_path = Path(argv[i + 1]).expanduser().resolve()
            i += 2
        elif not token.startswith("--"):
            positionals.append(token)
            i += 1
        else:
            i += 1
    return positionals, shorts_config_path, select, json_out


def run_analysis(srt_file, video_file, youtube_url, shorts_config_path, select, started):
    out_dir = make_output_dir(video_file)
    shorts_dir = out_dir / "shorts"

    try:
        # --- Metadata per short from the config ---
        if shorts_config_path:
            print(f"\nWriting metadata per short from {shorts_config_path}...")
            generate_shorts_metadata(srt_file, shorts_config_path, shorts_dir, youtube_url)
            print(f"\nShorts metadata saved in: {shorts_dir}/")
            print(f"LLM cost: ${get_client().spent_usd:.4f}")
            return {
                "ok": True,
                "mode": "shorts-config",
                "output_dir": str(shorts_dir),
                **summary_fields(started, spent_usd()),
            }, EXIT_OK

        basename = srt_file.stem

        print(f"Parsing {srt_file}...")
        segments = parse_srt(srt_file)
        print(f"  {len(segments)} segments found")

        transcript = format_transcript(segments)
        if len(transcript) > BATCH_CHARS:
            print(f"  Long transcript ({len(transcript)} chars) — sending the first {BATCH_CHARS} chars")
            transcript = transcript[:BATCH_CHARS]

        print("Sending to the model for analysis...")
        result = analyze_with_deepseek(transcript)

        # --- Main video metadata ---
        chapters = result.get("chapters", [])
        meta_file = save_video_metadata(result, chapters, out_dir, basename)
        print("\n" + "=" * 50)
        print(f"VIDEO METADATA → {meta_file}")
        print("=" * 50)
        video = result.get("video", {})
        print(f"Title : {video.get('title', '—')}")
        chapters_text = "\n".join(f"{ch['timestamp']} {ch['title']}" for ch in chapters)
        print(f"\nChapters:\n{chapters_text}")

        # --- Shorts candidates: print ranked and save ---
        shorts = result.get("shorts", [])
        shorts_sorted = sorted(shorts, key=lambda x: x.get("score", 0), reverse=True)

        print(f"\n{'=' * 50}")
        print(f"SHORTS CANDIDATES ({len(shorts_sorted)} found, ranked by potential)")
        print("=" * 50)
        words = labels(output_language())
        lines = []
        for i, s in enumerate(shorts_sorted, 1):
            print(f"\n[{i}] ★{s.get('score', '?')}/10  {s['start']} → {s['end']}")
            print(f"    {s['title']}")
            print(f"    Hook   : {s.get('hook', '—')}")
            print(f"    Reason : {s.get('reason', '—')}")
            lines.append(f"[{i}] ★{s.get('score', '?')}/10  {s['start']} → {s['end']}")
            lines.append(f"    {s['title']}")
            lines.append(f"    {words['hook']:<7}: {s.get('hook', '—')}")
            lines.append(f"    {words['reason']:<7}: {s.get('reason', '—')}")
            lines.append("")

        candidates_file = out_dir / f"{basename}_shorts_candidates.txt"
        with open(candidates_file, "w", encoding="utf-8") as f:
            f.write(f"{words['candidates_heading']} — {basename}\n")
            f.write("=" * 50 + "\n\n")
            f.write("\n".join(lines))
        print(f"\nCandidates saved → {candidates_file.name}")

        if select is None and not sys.stdin.isatty():
            raise AnalysisError(
                "--select is required when stdin is not a terminal (1,3,5 | all | none)"
            )

        # --- Confirm the cuts ---
        try:
            selected = ask_selection(shorts_sorted, select)
        except EOFError:
            print("Non-interactive — nothing cut. Done.")
            print(f"LLM cost: ${get_client().spent_usd:.4f}")
            return {
                "ok": True,
                "mode": "metadata",
                "video_metadata": str(meta_file),
                "shorts_candidates": str(candidates_file),
                "candidates": len(shorts_sorted),
                "selected": 0,
                **summary_fields(started, spent_usd()),
            }, EXIT_OK
        if not selected:
            print("Nothing cut. Done.")
            print(f"LLM cost: ${get_client().spent_usd:.4f}")
            return {
                "ok": True,
                "mode": "metadata",
                "video_metadata": str(meta_file),
                "shorts_candidates": str(candidates_file),
                "candidates": len(shorts_sorted),
                "selected": 0,
                **summary_fields(started, spent_usd()),
            }, EXIT_OK

        print(f"\n{'=' * 50}")
        print(f"CUTTING {len(selected)} SHORTS")
        print("=" * 50)
        cut_shorts(selected, video_file, youtube_url, out_dir)
        print(f"\nShorts saved in: {out_dir}/shorts/")
        print(f"LLM cost: ${get_client().spent_usd:.4f}")
        return {
            "ok": True,
            "mode": "metadata",
            "video_metadata": str(meta_file),
            "shorts_candidates": str(candidates_file),
            "candidates": len(shorts_sorted),
            "selected": len(selected),
            "output_dir": str(shorts_dir),
            **summary_fields(started, spent_usd()),
        }, EXIT_OK
    except ConfigError as exc:
        raise AnalysisError(str(exc)) from exc
    except LLMError:
        raise


def main():
    started = time.monotonic()
    handle_help(["Usage: python3 analyze_srt.py subtitles.srt video.mp4 [youtube_url] [--shorts-config config.yaml] [--select 1,3,5|all|none] [--json]"])
    positionals, shorts_config_path, select, json_out = parse_args(sys.argv[1:])
    if len(positionals) < 2:
        print(
            "Usage: python3 analyze_srt.py subtitles.srt video.mp4 [youtube_url] "
            "[--shorts-config config.yaml] [--select 1,3,5|all|none] [--json]"
        )
        sys.exit(EXIT_USAGE)

    srt_file = Path(positionals[0]).expanduser().resolve()
    video_file = Path(positionals[1]).expanduser().resolve()
    youtube_url = positionals[2] if len(positionals) > 2 else None

    for label, path in [("SRT", srt_file), ("Video", video_file)]:
        if not path.exists():
            print(f"[error] {label} not found: {path}")
            print("Use absolute paths (e.g. <clip-folder>/Export/subtitles/<clip>_EN.srt)")
            sys.exit(EXIT_USAGE)

    try:
        if json_out:
            with contextlib.redirect_stdout(sys.stderr):
                summary, code = run_analysis(
                    srt_file, video_file, youtube_url, shorts_config_path, select, started
                )
        else:
            summary, code = run_analysis(
                srt_file, video_file, youtube_url, shorts_config_path, select, started
            )
    except (AnalysisError, ConfigError) as exc:
        sys.exit(report_error(exc, EXIT_USAGE, json_out, **summary_fields(started, spent_usd())))
    except LLMError as exc:
        sys.exit(report_error(exc, EXIT_RUNTIME, json_out, **summary_fields(started, spent_usd())))

    if json_out:
        print(json.dumps(summary))
    if code:
        sys.exit(code)


if __name__ == "__main__":
    main()
