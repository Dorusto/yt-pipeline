# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure helpers for the transcription coverage check.

The stock phrase list is the one the rough cut drops as hallucinations; the
coverage check uses it to tell a tag segment from real speech. The helpers
compare the audible stretches of a media file (ffmpeg silencedetect) with the
stretches that carry real words, so a stretch of speech Whisper lost can be
re-transcribed.
"""

from common.text import normalise_text

STOCK_PHRASES = (
    "Să vă mulțumim pentru vizionare!",
    "Mulțumit pentru vizionare",
    "Mulțumim pentru vizionare",
    "Vă mulțumim pentru vizionare",
    "Thanks for watching!",
    "Thank you for watching",
    "Muzica",
    "Music",
    "Subtitrare",
    "Subtitrări",
)


def _numeric(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _marker_value(line, marker):
    index = line.find(marker)
    if index < 0:
        return None
    rest = line[index + len(marker):].strip()
    if not rest:
        return None
    try:
        return float(rest.split()[0])
    except ValueError:
        return None


def _merge_ranges(ranges):
    ordered = sorted(
        (float(start), float(end))
        for start, end in ranges
        if _numeric(start) and _numeric(end) and start < end
    )
    merged = []
    for start, end in ordered:
        if merged and start <= merged[-1][1]:
            if end > merged[-1][1]:
                merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return merged


def _subtract_ranges(outer, inner):
    start, end = outer
    pieces = []
    cursor = start
    for inner_start, inner_end in _merge_ranges(inner):
        if inner_end <= cursor:
            continue
        if inner_start >= end:
            break
        if inner_start > cursor:
            pieces.append((cursor, min(inner_start, end)))
        cursor = max(cursor, inner_end)
        if cursor >= end:
            break
    if cursor < end:
        pieces.append((cursor, end))
    return pieces


def parse_silencedetect(text, duration):
    """Parse ffmpeg silencedetect output into silence ranges ``[(start, end)]``."""
    starts = []
    ends = []
    for line in (text or "").splitlines():
        start = _marker_value(line, "silence_start:")
        if start is not None:
            starts.append(start)
        end = _marker_value(line, "silence_end:")
        if end is not None:
            ends.append(end)
    pairs = list(zip(starts, ends))
    if len(starts) > len(ends) and _numeric(duration):
        pairs.append((starts[-1], float(duration)))
    return sorted((start, end) for start, end in pairs if start < end)


def audible_ranges(silences, duration):
    """The complement of the silence ranges over ``[0, duration]``."""
    if not _numeric(duration) or duration <= 0:
        return []
    duration = float(duration)
    clamped = []
    for start, end in silences or []:
        if not _numeric(start) or not _numeric(end):
            continue
        start = max(0.0, float(start))
        end = min(duration, float(end))
        if start < end:
            clamped.append((start, end))
    audible = []
    cursor = 0.0
    for start, end in _merge_ranges(clamped):
        if start > cursor:
            audible.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < duration:
        audible.append((cursor, duration))
    return audible


def real_word_ranges(segments, phrases):
    """Ranges covered by segments that are not only stock phrases or tags."""
    phrase_set = {normalise_text(phrase) for phrase in phrases or []}
    ranges = []
    for segment in segments or []:
        words = segment.get("words") or []
        if not words:
            continue
        text = segment.get("text") or " ".join(str(word.get("word", "")) for word in words)
        if normalise_text(text) in phrase_set:
            continue
        start = segment.get("start")
        end = segment.get("end")
        if not _numeric(start):
            start = words[0].get("start")
        if not _numeric(end):
            end = words[-1].get("end")
        if not _numeric(start) or not _numeric(end):
            continue
        if float(start) < float(end):
            ranges.append((float(start), float(end)))
    return _merge_ranges(ranges)


def coverage_gaps(audible, words, min_gap_s):
    """Audible stretches with no real words, longer than ``min_gap_s``."""
    gaps = []
    for start, end in audible or []:
        for gap_start, gap_end in _subtract_ranges((start, end), words or []):
            if gap_end - gap_start > min_gap_s:
                gaps.append((gap_start, gap_end))
    return sorted(gaps)
