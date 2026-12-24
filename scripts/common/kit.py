# SPDX-License-Identifier: AGPL-3.0-or-later
"""Publish-kit helpers shared by publish.py, publish_kit.py and youtube_upload.py."""

import re
from pathlib import Path

from common.language import language_name

STUDIO_KIT_PREFIX = "# Studio kit"
TITLE_MAX = 100
DESCRIPTION_MAX = 5000
KIT_TAGS_MAX = 500
THUMBNAIL_MAX_BYTES = 2_000_000
UPLOAD_RECORD_NAME = "youtube_upload.json"


def studio_kit_name(path):
    """Return the clip name of a studio.md first line ('' when missing), or None when it is not a publish kit."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    if not lines or not lines[0].startswith(STUDIO_KIT_PREFIX):
        return None
    name = lines[0][len(STUDIO_KIT_PREFIX):].strip()
    if name[:1] in ("—", "–", "-"):
        name = name[1:].strip()
    return name


def _sections(text):
    """``{heading: lines}`` for every ``## `` section of a sheet; a fenced block keeps its own ``##`` lines."""
    sections = {None: []}
    current, fenced = None, False
    for line in text.splitlines():
        if line == "```":
            fenced = not fenced
        if not fenced and line.startswith("## "):
            current = line[3:].strip()
            sections[current] = []
        else:
            sections[current].append(line)
    return sections


def _block(lines):
    """The text of a section's first fenced block, or None."""
    if not lines or "```" not in lines:
        return None
    start = lines.index("```") + 1
    if "```" not in lines[start:]:
        return None
    return "\n".join(lines[start:lines.index("```", start)]).strip()


def read_studio_kit(path):
    """What a studio.md holds: clip name and language, video, titles, descriptions, tags; None when it is no kit."""
    name = studio_kit_name(path)
    if not name:
        return None
    text = Path(path).read_text(encoding="utf-8")
    sections = _sections(text)
    descriptions = {}
    for heading, lines in sections.items():
        match = re.fullmatch(r"Description \(([A-Z]{2,3})\)", heading or "")
        if match:
            descriptions[match.group(1).lower()] = _block(lines) or ""
    titles = {}
    for index, language in enumerate(descriptions):
        heading = f"{language_name(language)} title" if index else "Title"
        titles[language] = _block(sections.get(heading))
    tags = next((_block(lines) for heading, lines in sections.items() if (heading or "").startswith("Tags (")), "")
    upload = re.search(r"^Upload: `(.+?)`", text, re.MULTILINE)
    clip = re.search(r"^- Default caption language: ([A-Z]{2,3})\.", text, re.MULTILINE)
    return {
        "name": name,
        "clip": clip.group(1).lower() if clip else None,
        "upload": upload.group(1) if upload else None,
        "titles": titles,
        "descriptions": descriptions,
        "tags": [tag.strip() for tag in (tags or "").split(",") if tag.strip()],
    }
