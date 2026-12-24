#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Write a narrative summary per day from a folder of raw .srt transcripts
(action/drone footage, e.g. DJI_YYYYMMDDHHMMSS_NNN_D.srt).

Files are grouped by the date in their name and joined in time order per day;
a model writes a full summary of each day — not filtered for any edit, just
everything that was told, as a memory aid for the author. The summary is in the
main publish language (language.publish in the config).

Usage:
    python3 daily_summary_srt.py transcripts_raw/ [output.md]
    python3 daily_summary_srt.py transcripts_raw/ [output.md] --json

Needs OPENROUTER_API_KEY in the environment (or a backend that needs no key).
Needs: pip install openai
"""

import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

from common.cli import handle_help
from common.config import ConfigError
from common.language import labels, language_name, publish_languages
from common.llm import LLMError, make_client
from common.summary import summary_fields
from common.exit_codes import EXIT_ATTENTION, EXIT_USAGE, EXIT_RUNTIME
from common.errors import report_error

BATCH_CHARS = 80000
DATE_PATTERN = re.compile(r"(\d{4})(\d{2})(\d{2})(\d{6})")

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
    lines_out = []
    for block in blocks:
        lines = block.strip().splitlines()
        if len(lines) >= 3:
            lines_out.append(" ".join(lines[2:]))
    return " ".join(lines_out)


def group_by_day(srt_dir):
    srt_dir = Path(srt_dir)
    files = [p for p in srt_dir.iterdir() if p.suffix.lower() == ".srt"]
    days = defaultdict(list)
    skipped = []
    for path in sorted(files):
        m = DATE_PATTERN.search(path.name)
        if not m:
            skipped.append(path.name)
            continue
        date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        timestamp = m.group(1) + m.group(2) + m.group(3) + m.group(4)
        days[date].append((timestamp, path))
    for date in days:
        days[date].sort(key=lambda x: x[0])
    return dict(sorted(days.items())), skipped


def summarize_day(date, transcript_text):
    language = language_name(publish_languages()[0])
    prompt = f"""You are an editor who helps someone rebuild the memories of a trip from the raw transcript of their spoken vlogs (dictated on the go, with hesitations and stumbles).

Write a narrative summary, in {language}, of the day {date}, from the transcript below.

RULES:
- Goal: rebuilding the memory — include ALL the concrete details worth keeping (places visited, distances, people met and what they talked about, decisions taken, incidents, thoughts and emotions expressed), not only the moments that are "shareable" in a video edit.
- Do NOT filter by YouTube content potential — this is a personal summary, not an edit plan.
- Clean the stumbles and hesitations out of the transcript, but do NOT paraphrase the important lines — quote them exactly, in quotation marks, where the wording is strong or meaningful.
- Write in the first person, in time order, like a journal page, in prose (no bullet points).
- 150-400 words, depending on how much substance that day has in the transcript.

RAW TRANSCRIPT ({date}):
{transcript_text}"""

    response = get_client().complete(
        "summary",
        [{"role": "user", "content": prompt}],
        temperature=0.3,
    )
    return response.text.strip()


def spent_usd():
    return _client.spent_usd if _client is not None else 0.0


def main():
    started = time.monotonic()
    handle_help(["Usage: python3 daily_summary_srt.py transcripts_raw/ [output.md] [--json]"])
    json_out = "--json" in sys.argv[1:]
    stream = sys.stderr if json_out else sys.stdout
    positionals = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not positionals:
        print("Usage: python3 daily_summary_srt.py transcripts_raw/ [output.md] [--json]", file=stream)
        sys.exit(EXIT_USAGE)

    srt_dir = Path(positionals[0]).expanduser().resolve()
    if not srt_dir.is_dir():
        print(f"[error] folder not found: {srt_dir}", file=stream)
        sys.exit(EXIT_USAGE)

    try:
        words = labels(publish_languages()[0])
    except ConfigError as exc:
        sys.exit(report_error(exc, EXIT_USAGE, json_out, **summary_fields(started, spent_usd())))
    output_path = Path(positionals[1]).expanduser().resolve() if len(positionals) > 1 \
        else srt_dir.resolve().parent / words["daily_file"]

    days, skipped = group_by_day(srt_dir)
    if skipped:
        print(f"[warning] {len(skipped)} files without a date in the name, skipped:", file=stream)
        for f in skipped:
            print(f"  - {f}", file=stream)

    if not days:
        print("[error] no .srt file with a date in its name.", file=stream)
        sys.exit(EXIT_USAGE)

    print(f"{len(days)} days found: {', '.join(days.keys())}", file=stream)

    try:
        sections = []
        for date, files in days.items():
            print(f"\nProcessing {date} ({len(files)} file{'s' if len(files) > 1 else ''})...", file=stream)
            transcript_text = "\n".join(parse_srt(path) for _, path in files)
            if len(transcript_text) > BATCH_CHARS:
                print(f"  Long transcript ({len(transcript_text)} chars) — sending the first {BATCH_CHARS} chars", file=stream)
                transcript_text = transcript_text[:BATCH_CHARS]
            summary = summarize_day(date, transcript_text)
            sections.append(f"## {date}\n\n{summary}\n")
            print("  ✓ summary written", file=stream)

        with open(output_path, "w", encoding="utf-8") as f:
            f.write(f"# {words['daily_heading']}\n\n")
            f.write("\n".join(sections))

        print(f"\nSaved: {output_path}", file=stream)
    except ConfigError as exc:
        sys.exit(report_error(exc, EXIT_USAGE, json_out, **summary_fields(started, spent_usd())))
    except LLMError as exc:
        sys.exit(report_error(exc, EXIT_RUNTIME, json_out, **summary_fields(started, spent_usd())))

    if json_out:
        print(json.dumps({
            "ok": True,
            "output": str(output_path),
            "days": list(days),
            "skipped": skipped,
            **summary_fields(started, spent_usd()),
        }))
    else:
        print(f"LLM cost: ${get_client().spent_usd:.4f}")


if __name__ == "__main__":
    main()
