# SPDX-License-Identifier: AGPL-3.0-or-later
"""Text-file reading shared by the tools."""

import unicodedata
from pathlib import Path


def read_text(path, label, error=ValueError, quote=True):
    """Read a UTF-8 text file, raising ``error(message)`` when it is missing or unreadable."""
    try:
        return Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise error(f"{label} file not found: {path}")
    except OSError as exc:
        shown = f"'{path}'" if quote else f"{path}"
        raise error(f"cannot read {label} file {shown}: {exc}")


def normalise_text(text):
    """Lower-case, drop diacritics and punctuation and collapse the spaces."""
    decomposed = unicodedata.normalize("NFKD", text)
    without_marks = "".join(char for char in decomposed if not unicodedata.combining(char))
    without_punctuation = "".join(
        char for char in without_marks if not unicodedata.category(char).startswith("P")
    )
    return " ".join(without_punctuation.lower().split())
