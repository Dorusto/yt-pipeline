# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read a ``chapters.json`` and validate it against ``schemas/chapters.schema.json``.

``chapters.json`` is the chapter source of truth: ``chapters.py`` and
``edit_select.py`` write it, and the FilmCraft export, the metadata draft and
the Shorts ranking read it. A hand-written file may carry a numeric
``schema_version`` (``1`` or ``1.0``); the reader normalises it to a string
before validating, so the schema keeps its string type.
"""

import json
from pathlib import Path

from common.schema import SchemaError, validate_or_raise


class ChaptersFileError(Exception):
    """A chapters.json that cannot be read or does not match the schema."""


def normalise_schema_version(document):
    """Return the document with a numeric ``schema_version`` turned into a string.

    An integral number (``1`` or ``1.0``) becomes ``"1"`` and a non-integral
    number becomes ``str(value)``; a string, a bool or a missing value is
    returned unchanged.
    """
    if not isinstance(document, dict):
        return document
    value = document.get("schema_version")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return document
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    normalised = dict(document)
    normalised["schema_version"] = str(value)
    return normalised


def read_chapters(path):
    """Read a chapters.json, normalise its schema_version and validate it against the schema."""
    resolved = Path(path).expanduser()
    try:
        text = resolved.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ChaptersFileError(f"chapters file not found: {resolved}")
    except OSError as exc:
        raise ChaptersFileError(f"cannot read chapters file '{resolved}': {exc}")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ChaptersFileError(f"chapters file '{resolved}' is not valid JSON: {exc}")
    if not isinstance(document, dict):
        raise ChaptersFileError(f"chapters file '{resolved}' must be a JSON object")
    if "schema_version" in document:
        version = document["schema_version"]
        if isinstance(version, bool) or not isinstance(version, (str, int, float)):
            raise ChaptersFileError(
                "schema_version must be a string (a number is accepted), "
                f"got {type(version).__name__}"
            )
    document = normalise_schema_version(document)
    try:
        validate_or_raise(document, "chapters")
    except SchemaError as exc:
        raise ChaptersFileError(f"chapters file '{resolved}' is not valid chapters.json: {exc}")
    return document
