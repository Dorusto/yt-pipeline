# SPDX-License-Identifier: AGPL-3.0-or-later
"""The cue building shared by the subtitle tools."""

from common.constants import PAUSE_SPLIT_S

SENTENCE_END = (".", "!", "?", "\u2026")
MAX_LINES = 2
MAX_LINE_CHARS = 42
SOURCE_JUMP_S = 8.0


def attach_hyphen_suffixes(placements):
    """Glue Whisper's split clitics back on: "task" + "-uri" -> "task-uri", "m" + "-am" -> "m-am"."""
    merged = []
    for item in placements:
        if merged and item["word"].startswith("-") and len(item["word"]) > 1:
            previous = dict(merged[-1])
            previous["word"] = previous["word"] + item["word"]
            previous["end"] = max(previous["end"], item["end"])
            merged[-1] = previous
        else:
            merged.append(item)
    return merged


def layout_lines(words):
    """Greedily pack words into lines of at most ``MAX_LINE_CHARS`` characters."""
    lines = []
    current = []
    for word in words:
        if not current:
            current = [word]
        elif len(" ".join(current)) + 1 + len(word) <= MAX_LINE_CHARS:
            current.append(word)
        else:
            lines.append(current)
            current = [word]
    if current:
        lines.append(current)
    return lines


def cue_fits(words):
    """True when ``words`` fit a cue: at most 2 lines of at most 42 characters."""
    if len(words) <= 1:
        return True
    lines = layout_lines(words)
    if len(lines) > MAX_LINES:
        return False
    return all(len(" ".join(line)) <= MAX_LINE_CHARS or len(line) == 1 for line in lines)


def ends_sentence(word):
    return word.endswith(SENTENCE_END)


def source_jump(item, next_item):
    """True when the next word comes from elsewhere in the footage: a cue never spans that cut."""
    if "source" not in item or "source" not in next_item:
        return False
    if item["source"] != next_item["source"]:
        return True
    return not 0 <= next_item["source_s"] - item["source_s"] <= SOURCE_JUMP_S


def build_cues(placements):
    """Pack the timeline words into cues by punctuation, pause, source jump and line capacity."""
    cues = []
    current = []
    total = len(placements)
    for index, item in enumerate(placements):
        if current and not cue_fits([entry["word"] for entry in current] + [item["word"]]):
            cues.append(current)
            current = []
        current.append(item)
        if index + 1 < total:
            next_item = placements[index + 1]
            pause = round((next_item["start"] - item["end"]) * 1000)
            if ends_sentence(item["word"]) or pause > PAUSE_SPLIT_S * 1000 or source_jump(item, next_item):
                cues.append(current)
                current = []
    if current:
        cues.append(current)
    return cues


def format_ms(total_ms):
    total_ms = max(0, int(total_ms))
    hours = total_ms // 3_600_000
    minutes = (total_ms % 3_600_000) // 60_000
    seconds = (total_ms % 60_000) // 1000
    millis = total_ms % 1000
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def build_srt(cues):
    blocks = []
    for index, cue in enumerate(cues, 1):
        start_ms = round(cue[0]["start"] * 1000)
        end_ms = round(cue[-1]["end"] * 1000)
        text = "\n".join(" ".join(line) for line in layout_lines([piece["word"] for piece in cue]))
        blocks.append(f"{index}\n{format_ms(start_ms)} --> {format_ms(end_ms)}\n{text}")
    return "\n\n".join(blocks) + "\n"
