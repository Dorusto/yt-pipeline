"""Find/replace corrections for transcript text (the publish chain's ``corrections.txt``).

Format: one ``wrong|correct`` pair per line, ``#`` lines ignored; the replace is
plain, case-sensitive text substitution over the whole file. A leading ``*`` on
the wrong side also fixes the capitalised variant (first letter only), off by
default. ``correct_srt.py`` applies the list to an .srt and
``shorts_generator.py`` applies it to the word text of a timeline
``_words.json``. Each language has its own list (``default_corrections_file``). A missing corrections file falls back to
``corrections_example.txt`` (no corrections).
"""

import sys
from collections import namedtuple
from pathlib import Path

from common.wordlists import word_list

CORRECTIONS_FILE = Path(__file__).resolve().parents[1] / "corrections.txt"
CORRECTIONS_EXAMPLE_FILE = Path(__file__).resolve().parents[1] / "corrections_example.txt"

Correction = namedtuple("Correction", "wrong correct capitalised")


class CorrectionsError(Exception):
    """A user-facing error: the corrections file cannot be read."""


def load_corrections(path):
    """Return the ``[Correction]`` entries of a corrections file."""
    corrections = []
    try:
        with open(path, encoding="utf-8") as handle:
            for lineno, line in enumerate(handle, start=1):
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split("|", 1)
                if len(parts) == 2:
                    wrong, correct = parts
                    capitalised = wrong.startswith("*")
                    if capitalised:
                        wrong = wrong[1:]
                    if wrong == "":
                        raise CorrectionsError(
                            f"corrections line {lineno}: the wrong part is empty"
                        )
                    corrections.append(Correction(wrong, correct, capitalised))
    except FileNotFoundError:
        raise CorrectionsError(f"cannot read corrections '{path}': file not found")
    except OSError as exc:
        raise CorrectionsError(f"cannot read corrections '{path}': {exc}")
    return corrections


def default_corrections_file(language, base=CORRECTIONS_FILE):
    """The corrections list of ``language``: ``base`` itself or a sibling with the code."""
    if word_list(language, "unsuffixed_corrections"):
        return Path(base)
    return Path(base).with_name(f"corrections_{language}.txt")


def resolve_corrections_file(path, example=None):
    """Return the corrections file to read, falling back to the example when missing."""
    path = Path(path)
    if path.exists():
        return path
    example = Path(example) if example is not None else CORRECTIONS_EXAMPLE_FILE
    print(
        f"[warning] corrections file not found: {path}; using the example: {example}",
        file=sys.stderr,
    )
    if example.exists():
        return example
    return None


def apply_corrections(text, corrections, capitalised=False):
    """Apply every ``Correction`` to ``text`` in order, optionally fixing capitalised variants."""
    for correction in corrections:
        text = text.replace(correction.wrong, correction.correct)
        if (capitalised or correction.capitalised) and correction.wrong[:1].islower():
            cap_wrong = correction.wrong[0].upper() + correction.wrong[1:]
            cap_correct = correction.correct[:1].upper() + correction.correct[1:]
            text = text.replace(cap_wrong, cap_correct)
    return text


def count_changes(text, corrections, capitalised=False):
    """Count the corrections that change something, including the capitalised variant."""
    count = 0
    for correction in corrections:
        if correction.wrong and correction.wrong in text:
            count += 1
            continue
        if (capitalised or correction.capitalised) and correction.wrong[:1].islower():
            cap_wrong = correction.wrong[0].upper() + correction.wrong[1:]
            if cap_wrong in text:
                count += 1
    return count
