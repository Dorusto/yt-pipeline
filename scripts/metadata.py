#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build a metadata.md publish draft from a corrected .srt of the clip and a context note.

The tool sends the prompt in ``prompts/metadata.md`` plus the context, the
transcript and the links to the ``metadata`` model role, then assembles the
description deterministically: the channel's fixed wording (``channel.fixed``)
is inserted verbatim and never taken from the model. A human reviews the draft;
nothing is uploaded. It also writes ``metadata.json`` next to ``metadata.md``
with the validated fields, so the publish kit is deterministic from the model
JSON. With ``--chapters`` the chapters come from a ``chapters.json`` (the
chapter source of truth) instead of the model answer.

Usage:
    python3 metadata.py SRT --context CONTEXT.md [--title TITLE]
        [--chapters chapters.json] [--previous-url URL] [--repo-url URL]
        [--out-dir DIR] [--name NAME] [--prompt PATH] [--omit PART[,PART]]
        [--json]
"""

import argparse
import json
import sys
import time
from pathlib import Path

from common.chapters import ChaptersFileError, read_chapters
from common.channel import (
    DESCRIPTION_PARTS,
    description_order,
    fixed_string,
    fixed_strings,
    members_placeholder_used,
    style_section,
    style_strings,
)
from common.config import METADATA_OMIT_PARTS, ConfigError, load_config
from common.language import prompt_values, publish_languages, render_prompt
from common.llm import LLMError, make_client
from common.srt import format_clock, format_transcript, parse_srt
from common.text import read_text
from common.exit_codes import EXIT_OK, EXIT_ATTENTION, EXIT_USAGE, EXIT_RUNTIME
from common.errors import report_error

DEFAULT_PROMPT = Path(__file__).resolve().parents[1] / "prompts" / "metadata.md"
DEFAULT_LANGUAGES = ("ro", "en")

_client = None


class MetadataError(Exception):
    """A user-facing error that exits with code 2 and writes nothing."""


class MetadataRuntimeError(MetadataError):
    """Raised when the model answer cannot be used after the call."""

def get_client():
    global _client
    if _client is None:
        _client = make_client()
    return _client


def build_message(
    prompt_text,
    context_text,
    transcript_text,
    channel_url,
    previous_url,
    repo_url,
    chosen_title=None,
    style=None,
):
    parts = [prompt_text]
    section = style_section(style)
    if section is not None:
        parts.append(section)
    parts.extend(["## Context", context_text])
    if chosen_title is not None:
        parts.extend(["## Chosen title", chosen_title])
    parts.extend(["## Transcript", transcript_text])
    links = [f"channel_url: {channel_url}"]
    if previous_url:
        links.append(f"previous_url: {previous_url}")
    if repo_url:
        links.append(f"repo_url: {repo_url}")
    parts.append("## Links")
    parts.extend(links)
    return "\n\n".join(parts)


def require_key(data, key):
    if key not in data:
        raise MetadataRuntimeError(f"model JSON is missing key '{key}'")
    return data[key]


def require_localized(value, key, languages):
    if not isinstance(value, dict):
        names = " and ".join(f"'{lang}'" for lang in languages)
        raise MetadataRuntimeError(f"model JSON key '{key}' must be an object with {names}")
    for lang in languages:
        if not isinstance(value.get(lang), str):
            raise MetadataRuntimeError(f"model JSON key '{key}.{lang}' must be a string")
    return value


def optional_localized(value, key, languages):
    if value is None:
        return None
    return require_localized(value, key, languages)


def validate_model_json(data, require_chapters=True, languages=DEFAULT_LANGUAGES):
    """Validate the model contract and return the normalized fields.

    When ``require_chapters`` is False the ``chapters`` key is optional and its
    value is ignored (the caller supplies the chapters from a file).
    """
    if not isinstance(data, dict):
        raise MetadataRuntimeError("model response is not a JSON object")

    titles = require_key(data, "titles")
    if not isinstance(titles, list) or len(titles) != 3 or not all(isinstance(t, str) for t in titles):
        raise MetadataRuntimeError("model JSON key 'titles' must be a list of exactly 3 strings")

    translated = {}
    for lang in languages[1:]:
        key = f"titles_{lang}"
        value = require_key(data, key)
        if not isinstance(value, list) or len(value) != 3 or not all(isinstance(t, str) for t in value):
            raise MetadataRuntimeError(f"model JSON key '{key}' must be a list of exactly 3 strings")
        translated[key] = value

    intro = require_localized(require_key(data, "intro"), "intro", languages)
    github_line = optional_localized(require_key(data, "github_line"), "github_line", languages)
    previous_line = optional_localized(require_key(data, "previous_line"), "previous_line", languages)
    subscribe_line = require_localized(require_key(data, "subscribe_line"), "subscribe_line", languages)

    promo_lines = require_key(data, "promo_lines")
    if not isinstance(promo_lines, list):
        raise MetadataRuntimeError("model JSON key 'promo_lines' must be a list")
    for index, promo in enumerate(promo_lines):
        if not isinstance(promo, dict):
            raise MetadataRuntimeError(f"model JSON key 'promo_lines[{index}]' must be an object")
        for field in (*languages, "label"):
            if not isinstance(promo.get(field), str):
                raise MetadataRuntimeError(f"model JSON key 'promo_lines[{index}].{field}' must be a string")

    chapters = None
    if require_chapters:
        chapters = require_key(data, "chapters")
        if not isinstance(chapters, list):
            raise MetadataRuntimeError("model JSON key 'chapters' must be a list")
        for index, chapter in enumerate(chapters):
            if not isinstance(chapter, dict):
                raise MetadataRuntimeError(f"model JSON key 'chapters[{index}]' must be an object")
            if not isinstance(chapter.get("timestamp"), str):
                raise MetadataRuntimeError(f"model JSON key 'chapters[{index}].timestamp' must be a string")
            if not isinstance(chapter.get("title"), str):
                raise MetadataRuntimeError(f"model JSON key 'chapters[{index}].title' must be a string")
            for lang in languages[1:]:
                key = f"title_{lang}"
                if key in chapter and not isinstance(chapter[key], str):
                    raise MetadataRuntimeError(
                        f"model JSON key 'chapters[{index}].{key}' must be a string"
                    )

    tags = require_key(data, "tags")
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        raise MetadataRuntimeError("model JSON key 'tags' must be a list of strings")

    pinned_comment = require_key(data, "pinned_comment")
    if not isinstance(pinned_comment, str):
        raise MetadataRuntimeError("model JSON key 'pinned_comment' must be a string")

    return {
        "titles": titles,
        **translated,
        "intro": intro,
        "github_line": github_line,
        "previous_line": previous_line,
        "subscribe_line": subscribe_line,
        "promo_lines": promo_lines,
        "chapters": chapters,
        "tags": tags,
        "pinned_comment": pinned_comment,
    }


def normalize_timestamp(value):
    parts = value.split(":")
    if len(parts) == 2:
        hours, minutes, seconds = "0", parts[0], parts[1]
    elif len(parts) == 3:
        hours, minutes, seconds = parts
    else:
        return None
    if not (hours.isdigit() and minutes.isdigit() and seconds.isdigit()):
        return None
    if int(minutes) >= 60 or int(seconds) >= 60:
        return None
    return f"{int(hours):02d}:{int(minutes):02d}:{int(seconds):02d}"


def timestamp_seconds(normalized):
    hours, minutes, seconds = normalized.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds)


def validate_chapters(chapters, srt_end):
    """Normalize chapter timestamps and check order and range; name the offending chapter."""
    normalized = []
    previous = -1
    for index, chapter in enumerate(chapters):
        raw = chapter["timestamp"]
        stamp = normalize_timestamp(raw)
        if stamp is None:
            raise MetadataError(
                f"chapter {index + 1} ('{raw}') has an invalid timestamp; use HH:MM:SS or MM:SS"
            )
        seconds = timestamp_seconds(stamp)
        if seconds > srt_end:
            raise MetadataError(
                f"chapter {index + 1} ('{raw}') is beyond the transcript end ({format_clock(srt_end)})"
            )
        if seconds < previous:
            raise MetadataError(f"chapter {index + 1} ('{raw}') is before the previous chapter")
        if index == 0 and seconds != 0:
            raise MetadataError(f"chapter 1 ('{raw}') must start at 00:00:00")
        normalized_chapter = {"timestamp": stamp, "title": chapter["title"]}
        normalized_chapter.update(
            {key: value for key, value in chapter.items() if key.startswith("title_")}
        )
        normalized.append(normalized_chapter)
        previous = seconds
    return normalized


def load_chapters_file(path):
    """Read a ``chapters.json``, validate it against the schema and return model-shaped chapters."""
    try:
        document = read_chapters(path)
    except ChaptersFileError as exc:
        raise MetadataError(str(exc))
    return [
        {
            "timestamp": format_clock(chapter["start_s"]),
            **{key: chapter[key] for key in ("title", "title_en") if key in chapter},
        }
        for chapter in document["chapters"]
    ]


def fill_members(fixed, members):
    """Return a copy of ``fixed`` with ``{members}`` filled in every members_sentence string."""
    filled = dict(fixed)
    sentence = fixed.get("members_sentence")
    if isinstance(sentence, dict):
        filled["members_sentence"] = {
            lang: (text.replace("{members}", members) if isinstance(text, str) else text)
            for lang, text in sentence.items()
        }
    return filled


def resolve_omit(cli_values, config):
    """The description parts to leave out: ``--omit`` when given, else ``metadata.omit``, else none."""
    if cli_values is not None:
        names = []
        for value in cli_values:
            names.extend(part.strip() for part in value.split(",") if part.strip())
        for name in names:
            if name not in METADATA_OMIT_PARTS:
                raise MetadataError(
                    f"--omit part must be one of: {', '.join(METADATA_OMIT_PARTS)}"
                )
        return tuple(dict.fromkeys(names))
    section = config.get("metadata")
    if not isinstance(section, dict):
        return ()
    names = section.get("omit")
    if not names:
        return ()
    if not isinstance(names, list):
        raise ConfigError("metadata.omit must be a list")
    for name in names:
        if name not in METADATA_OMIT_PARTS:
            raise ConfigError(
                f"metadata.omit contains unknown part '{name}'; valid parts: "
                f"{', '.join(METADATA_OMIT_PARTS)}"
            )
    return tuple(names)


def build_description(fields, lang, fixed, previous_url, order=None, omit=()):
    if order is None:
        order = DESCRIPTION_PARTS
    paragraphs = []
    for part in order:
        if part in omit:
            continue
        if part == "intro":
            paragraphs.append(fields["intro"][lang])
        elif part == "github":
            if fields["github_line"] is not None:
                paragraphs.append(fields["github_line"][lang])
        elif part == "members":
            members_sentence = fixed_string(fixed, "members_sentence", lang)
            if members_sentence is not None:
                paragraphs.append(members_sentence)
        elif part == "previous":
            if previous_url and fields["previous_line"] is not None:
                paragraphs.append(fields["previous_line"][lang])
        elif part == "subscribe":
            paragraphs.append(fields["subscribe_line"][lang])
        elif part == "promo":
            for promo in fields["promo_lines"]:
                paragraphs.append(f"[{promo['label']}] {promo[lang]}")
        elif part == "closing":
            closing = fixed_string(fixed, "closing", lang)
            if closing is not None:
                paragraphs.append(closing)
    return "\n\n".join(paragraphs)


def build_markdown(name, fields, chapters, descriptions, languages):
    """``descriptions`` maps each publish language to its description."""
    lines = [
        f"# Metadata draft — {name}",
        "",
        "## Titles",
    ]
    for index, title in enumerate(fields["titles"], 1):
        lines.append(f"{index}. {title}")
    for lang in languages[1:]:
        lines.append(f"## Titles ({lang.upper()})")
        for index, title in enumerate(fields[f"titles_{lang}"], 1):
            lines.append(f"{index}. {title}")
    for lang in languages:
        lines.extend([f"## Description {lang.upper()}", "", descriptions[lang], ""])
    lines.append("## Chapters")
    for chapter in chapters:
        lines.append(f"{chapter['timestamp']} {chapter['title']}")
    for lang in languages[1:]:
        key = f"title_{lang}"
        if any(key in chapter for chapter in chapters):
            lines.extend(["", f"## Chapters ({lang.upper()})"])
            for chapter in chapters:
                lines.append(f"{chapter['timestamp']} {chapter.get(key) or chapter['title']}")
    lines.extend([
        "",
        "## Tags",
        ", ".join(fields["tags"]),
        "",
        "## Pinned comment",
        fields["pinned_comment"],
        "",
    ])
    return "\n".join(lines)


def run(
    srt_path,
    context_path,
    previous_url=None,
    repo_url=None,
    out_dir=None,
    name=None,
    prompt_path=None,
    chapters_path=None,
    title=None,
    omit=None,
):
    """Build the draft and return the ``--json`` summary; raise ``MetadataError`` on bad input."""
    started = time.monotonic()

    srt_path = Path(srt_path).expanduser()
    context_path = Path(context_path).expanduser()
    srt_text = read_text(srt_path, "SRT", MetadataError)
    context_text = read_text(context_path, "context", MetadataError)

    if title is not None and not title.strip():
        raise MetadataError("--title must be a non-empty string")

    config = load_config()
    languages = publish_languages(config)
    omit_parts = resolve_omit(omit, config)
    fixed = fixed_strings(config)
    style = style_strings(config)
    order = description_order(style)
    channel_url = (config.get("channel") or {}).get("github_url")
    if not isinstance(channel_url, str) or not channel_url.strip():
        raise MetadataError("config is missing channel.github_url (a non-empty string)")
    if members_placeholder_used(fixed):
        members = (config.get("channel") or {}).get("members")
        if not isinstance(members, str) or not members.strip():
            raise MetadataError("config is missing channel.members (a non-empty string)")
        fixed = fill_members(fixed, members)

    prompt_file = Path(prompt_path).expanduser() if prompt_path else DEFAULT_PROMPT
    prompt_text = read_text(prompt_file, "prompt", MetadataError)

    cues = parse_srt(srt_text)
    srt_end = max((cue["end"] for cue in cues), default=0.0)
    transcript_text = format_transcript(cues)

    file_chapters = load_chapters_file(chapters_path) if chapters_path else None

    message = build_message(
        render_prompt(prompt_text, prompt_values(config)),
        context_text,
        transcript_text,
        channel_url,
        previous_url,
        repo_url,
        title,
        style=style,
    )
    answer = get_client().complete_json(
        "metadata",
        [{"role": "user", "content": message}],
        temperature=0.3,
    )

    fields = validate_model_json(
        answer.data, require_chapters=chapters_path is None, languages=languages
    )
    chapters = validate_chapters(
        file_chapters if file_chapters is not None else fields["chapters"], srt_end
    )

    descriptions = {
        lang: build_description(fields, lang, fixed, previous_url, order, omit_parts)
        for lang in languages
    }

    output_name = name or srt_path.stem
    out_path = Path(out_dir).expanduser() if out_dir else srt_path.parent
    out_path.mkdir(parents=True, exist_ok=True)
    output_file = out_path / "metadata.md"
    output_file.write_text(
        build_markdown(output_name, fields, chapters, descriptions, languages),
        encoding="utf-8",
    )
    json_file = out_path / "metadata.json"
    json_file.write_text(
        json.dumps(
            {
                "name": output_name,
                "titles": fields["titles"],
                **{f"titles_{lang}": fields[f"titles_{lang}"] for lang in languages[1:]},
                **{f"description_{lang}": descriptions[lang] for lang in languages},
                "chapters": chapters,
                "tags": fields["tags"],
                "pinned_comment": fields["pinned_comment"],
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    return {
        "output": str(output_file),
        "titles": len(fields["titles"]),
        "chapters": len(chapters),
        "chapters_source": "model" if file_chapters is None else "file",
        "tags": len(fields["tags"]),
        "wall_time_s": round(time.monotonic() - started, 3),
        "llm_cost_usd": get_client().spent_usd,
    }


def build_parser():
    parser = argparse.ArgumentParser(
        prog="metadata.py",
        description=(
            "Build a metadata.md publish draft from a corrected .srt and a context "
            "note, in the publish languages; a human reviews it and nothing is uploaded."
        ),
        epilog=(
            "example:\n"
            "  python3 scripts/metadata.py clip_RO.srt --context context.md --json\n"
            "  python3 scripts/metadata.py clip_RO.srt --context context.md "
            "--title \"The chosen title\" --json\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("srt", help="corrected .srt of the clip (timeline time)")
    parser.add_argument("--context", required=True, help="markdown note with the clip's angle")
    parser.add_argument(
        "--title",
        default=None,
        help="the chosen title the model uses verbatim as the first title",
    )
    parser.add_argument(
        "--chapters",
        default=None,
        help="chapters.json to use instead of the model's chapters (schemas/chapters.schema.json)",
    )
    parser.add_argument("--previous-url", default=None, help="relevant earlier clip to link")
    parser.add_argument("--repo-url", default=None, help="the clip's own code repo")
    parser.add_argument("--out-dir", default=None, help="output folder (default: the SRT's parent)")
    parser.add_argument("--name", default=None, help="draft name (default: the SRT stem)")
    parser.add_argument("--prompt", default=None, help="alternative prompt file")
    parser.add_argument(
        "--omit",
        action="append",
        default=None,
        metavar="PART[,PART]",
        help=(
            "description parts to leave out, comma-separated and repeatable "
            f"({', '.join(METADATA_OMIT_PARTS)}); overrides metadata.omit"
        ),
    )
    parser.add_argument("--json", action="store_true", help="print a machine-readable summary")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        summary = run(
            args.srt,
            args.context,
            previous_url=args.previous_url,
            repo_url=args.repo_url,
            out_dir=args.out_dir,
            name=args.name,
            prompt_path=args.prompt,
            chapters_path=args.chapters,
            title=args.title,
            omit=args.omit,
        )
    except (MetadataRuntimeError, LLMError) as exc:
        return report_error(exc, EXIT_RUNTIME, args.json)
    except (MetadataError, ConfigError) as exc:
        return report_error(exc, EXIT_USAGE, args.json)

    if args.json:
        print(json.dumps(summary))
    else:
        origin = " from the chapters file" if summary["chapters_source"] == "file" else ""
        print(
            f"written: {summary['output']} "
            f"({summary['titles']} titles, {summary['chapters']} chapters{origin}, {summary['tags']} tags)"
        )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
