#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fix wrong terms in an .srt file with a list of corrections.

Usage:
    python3 correct_srt.py input.srt
    python3 correct_srt.py input.srt output.srt
    python3 correct_srt.py input.srt output.srt --capitalised
    python3 correct_srt.py input.srt output.srt --json

Without an output name the file is input_corrected.srt (input_corectat.srt when
the clip language is ro).

Corrections file, next to this script, one per clip language: corrections.txt
for ro, corrections_<code>.txt for any other.
Format: wrong|correct (one correction per line). A ``*`` before the wrong part
also fixes the capitalised variant (first letter only): *wrong|correct also
turns Wrong into Correct. Lines starting with # are ignored.
A missing file falls back to corrections_example.txt (no corrections).
"""

import json
import sys
import time

from common.cli import handle_help
from common.config import ConfigError
from common.language import clip_language, labels
from common.corrections import (
    CORRECTIONS_EXAMPLE_FILE,
    CORRECTIONS_FILE,
    CorrectionsError,
    apply_corrections,
    count_changes,
    default_corrections_file,
    load_corrections,
    resolve_corrections_file,
)
from common.summary import summary_fields
from common.exit_codes import EXIT_ATTENTION, EXIT_USAGE, EXIT_RUNTIME
from common.errors import report_error


def main():
    started = time.monotonic()
    handle_help([
        "Usage: python3 correct_srt.py input.srt [output.srt] [--capitalised] [--json]",
        "Example: python3 correct_srt.py raw.srt Clip_EN.srt --capitalised",
    ])
    json_out = "--json" in sys.argv[1:]
    try:
        run(json_out, started)
    except (CorrectionsError, ConfigError) as exc:
        sys.exit(report_error(exc, EXIT_USAGE, json_out, **summary_fields(started)))


def run(json_out=False, started=None):
    started = time.monotonic() if started is None else started
    stream = sys.stderr if json_out else sys.stdout
    positionals = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not positionals:
        print(
            "Usage: python3 correct_srt.py input.srt [output.srt] [--capitalised] [--json]",
            file=stream,
        )
        print(
            "Example: python3 correct_srt.py raw.srt Clip_EN.srt --capitalised",
            file=stream,
        )
        sys.exit(EXIT_USAGE)

    input_file = positionals[0]
    language = clip_language()
    suffix = labels(language)["corrected_suffix"]
    output_file = positionals[1] if len(positionals) > 1 else input_file.replace(".srt", f"{suffix}.srt")
    capitalised = "--capitalised" in sys.argv[1:]

    corrections_path = resolve_corrections_file(
        default_corrections_file(language, CORRECTIONS_FILE), CORRECTIONS_EXAMPLE_FILE
    )
    corrections = load_corrections(corrections_path) if corrections_path else []
    print(f"Corrections loaded: {len(corrections)}", file=stream)

    with open(input_file, encoding="utf-8") as f:
        content = f.read()

    corrected = apply_corrections(content, corrections, capitalised=capitalised)

    changes = count_changes(content, corrections, capitalised=capitalised)
    print(f"Terms replaced: {changes}", file=stream)

    with open(output_file, "w", encoding="utf-8") as f:
        f.write(corrected)

    print(f"Saved: {output_file}", file=stream)
    if json_out:
        print(json.dumps({
            "ok": True,
            "output": str(output_file),
            "corrections": len(corrections),
            "changes": changes,
            **summary_fields(started),
        }))


if __name__ == "__main__":
    main()
