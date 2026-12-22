# SPDX-License-Identifier: AGPL-3.0-or-later
"""Publish-kit helpers shared by publish.py and publish_kit.py."""

from pathlib import Path

STUDIO_KIT_PREFIX = "# Studio kit"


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
