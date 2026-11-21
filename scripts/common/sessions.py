"""Which slot of an edit is a session's camera angle."""

import re
from pathlib import Path

from common.media import CAMERA_PREFIX

PHONE_CLIP_RE = re.compile(r"^(?:IMG|VID)_\d{8}_\d{6}$")


def is_camera_name(name):
    """Return True when a file name is a camera angle: the `camera ` prefix or a phone clip name."""
    stem = Path(str(name)).stem
    return stem.startswith(CAMERA_PREFIX) or bool(PHONE_CLIP_RE.match(stem))


def is_camera_slot(slot, document):
    """Return True when the slot is a session's camera angle, not a paired screen file."""
    if Path(slot["clip"]).stem.startswith(CAMERA_PREFIX):
        return True
    slots = document.get("video") or []
    index = next((position for position, candidate in enumerate(slots) if candidate is slot), None)
    if index is None:
        return True
    slot_id = slot.get("id")
    if slot_id is None:
        return True
    if index > 0 and slots[index - 1].get("id") == slot_id:
        return True
    if index + 1 < len(slots) and slots[index + 1].get("id") == slot_id:
        return False
    return True
