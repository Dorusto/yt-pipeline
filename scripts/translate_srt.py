#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Translate an .srt file from one language to another with the translation model.
Keeps the .srt structure: numbers, timestamps, blank lines.

Usage:
    python3 translate_srt.py input.srt
    python3 translate_srt.py input.srt output_EN.srt
    python3 translate_srt.py input.srt video.mp4 --json
    python3 translate_srt.py input.srt --from en --to fr

--from defaults to the clip language (language.clip, else ro) and --to to the
first publish language that differs from it (else en). Without an output name
the file is input_<TO>.srt.

Needs OPENROUTER_API_KEY in the environment (or a backend that needs no key).
Needs: pip install openai
"""

import json
import re
import sys
import time
from pathlib import Path

from common.cli import handle_help
from common.config import ConfigError, load_config
from common.language import clip_language, language_name, publish_languages
from common.llm import LLMError, make_client
from common.pool import ordered_map
from common.summary import summary_fields
from common.exit_codes import EXIT_ATTENTION, EXIT_USAGE, EXIT_RUNTIME
from common.errors import report_error

BATCH_SIZE = 20
WORKERS = 4
MAX_LINE_CHARS = 42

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
            segments.append({
                "num": lines[0],
                "time": lines[1],
                "text": "\n".join(lines[2:])
            })
    return segments


def wrap_subtitle(text, width=MAX_LINE_CHARS):
    """Lay a translated cue out as at most 2 lines, each at most ``width`` characters when it fits."""
    words = text.split()
    if len(" ".join(words)) <= width:
        return " ".join(words)
    # Pick the split that keeps the longer line shortest, so the two lines stay balanced.
    best = min(range(1, len(words)),
               key=lambda k: max(len(" ".join(words[:k])), len(" ".join(words[k:]))),
               default=len(words))
    return " ".join(words[:best]) + "\n" + " ".join(words[best:])


def translate_batch(texts, source="ro", target="en"):
    numbered = "\n".join(f"[{i+1}] {t}" for i, t in enumerate(texts))
    prompt = (
        f"Translate the following {language_name(source)} subtitle lines to {language_name(target)}.\n"
        "Rules:\n"
        "- Keep the [N] prefix on each line\n"
        "- Preserve the exact number of lines (one [N] per input line)\n"
        f"- Natural, conversational {language_name(target)}\n"
        f"- Keep each line about as long as the {language_name(source)} one; it is a subtitle read in a few seconds\n"
        "- Do not merge or split items\n\n"
        f"{numbered}"
    )
    response = get_client().complete(
        "translate",
        [{"role": "user", "content": prompt}],
        temperature=0.3,
    )
    result = response.text.strip()
    translations = {}
    for line in result.splitlines():
        m = re.match(r"\[(\d+)\]\s*(.*)", line)
        if m:
            translations[int(m.group(1))] = m.group(2)
    return translations


def option(args, name):
    """Take ``name VALUE`` or ``name=VALUE`` out of ``args``; return the value or None."""
    for index, token in enumerate(args):
        if token == name and index + 1 < len(args):
            value = args[index + 1]
            del args[index:index + 2]
            return value
        if token.startswith(f"{name}="):
            del args[index]
            return token.split("=", 1)[1]
    return None


def resolve_languages(source, target):
    """The ``(source, target)`` pair: the flags, else the configured languages."""
    config = load_config()
    source = clip_language(source, config)
    if target is None:
        others = [code for code in publish_languages(config) if code != source]
        target = others[0] if others else "en"
    if source == target:
        raise ConfigError(f"nothing to translate from '{source}' to '{target}': pass --to")
    return source, target


def spent_usd():
    return _client.spent_usd if _client is not None else 0.0


def main():
    started = time.monotonic()
    usage = "Usage: python3 translate_srt.py input.srt [video.mp4 | output.srt] [--from CODE] [--to CODE] [--json]"
    handle_help([usage])
    args = sys.argv[1:]
    json_out = "--json" in args
    stream = sys.stderr if json_out else sys.stdout
    source = option(args, "--from")
    target = option(args, "--to")
    positionals = [a for a in args if not a.startswith("--")]
    if not positionals:
        print(usage, file=stream)
        sys.exit(EXIT_USAGE)
    try:
        source, target = resolve_languages(source, target)
    except ConfigError as exc:
        sys.exit(report_error(exc, EXIT_USAGE, json_out, **summary_fields(started, spent_usd())))
    suffix = f"_{target.upper()}.srt"

    input_file = Path(positionals[0])
    if len(positionals) > 1 and positionals[1].lower().endswith(".mp4"):
        video_dir = Path(positionals[1]).expanduser().resolve().parent
        output_file = video_dir / input_file.name.replace(".srt", suffix)
    elif len(positionals) > 1:
        output_file = Path(positionals[1])
    else:
        output_file = input_file.with_name(input_file.name.replace(".srt", suffix))

    segments = parse_srt(input_file)
    print(f"Segments found: {len(segments)}", file=stream)

    texts = [s["text"].replace("\n", " ") for s in segments]
    translated_texts = {}

    try:
        starts = list(range(0, len(texts), BATCH_SIZE))
        print(f"Translating {len(texts)} segments in {len(starts)} batches, {WORKERS} at a time...", file=stream)
        for i, result in ordered_map(
            lambda i: (i, translate_batch(texts[i:i + BATCH_SIZE], source, target)), starts, WORKERS
        ):
            for j, translation in result.items():
                translated_texts[i + j] = translation

        with open(output_file, "w", encoding="utf-8") as f:
            for idx, seg in enumerate(segments):
                translation = wrap_subtitle(translated_texts.get(idx + 1, seg["text"]))
                f.write(f"{seg['num']}\n{seg['time']}\n{translation}\n\n")

        print(f"Saved: {output_file}", file=stream)
    except ConfigError as exc:
        sys.exit(report_error(exc, EXIT_USAGE, json_out, **summary_fields(started, spent_usd())))
    except LLMError as exc:
        sys.exit(report_error(exc, EXIT_RUNTIME, json_out, **summary_fields(started, spent_usd())))

    if json_out:
        print(json.dumps({
            "ok": True,
            "output": str(output_file),
            "segments": len(segments),
            **summary_fields(started, spent_usd()),
        }))
    else:
        print(f"LLM cost: ${get_client().spent_usd:.4f}")


if __name__ == "__main__":
    main()
