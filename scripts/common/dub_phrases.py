# SPDX-License-Identifier: AGPL-3.0-or-later
"""Subtitles to whole sentences with times, and the word check of a take (``dub.py``)."""

import difflib
import math
import re

from common.srt import parse_srt

PAUSE_PLAIN_S = 0.7
PAUSE_PUNCTUATED_S = 1.2
SOFT_BREAK_S = 9.0
LONG_PHRASE_S = 11.0
MID_SENTENCE_SHARE = 0.25
SENTENCE_END = ".?!…"
SOFT_END = ",;:"
LINK_WORDS = frozenset(
    "that if when as what and but because the a an of to in on for with so or than how where who which "
    "while is are was".split()
)
NUMBERS = dict(zero="0", one="1", two="2", three="3", four="4", five="5", six="6", seven="7", eight="8",
               nine="9", ten="10", euro="euros", ok="okay")


def _continues(previous, following):
    """True when a cue without punctuation goes on in the next one."""
    if re.match(r"(and |so )?if\b", previous, re.I) and "," not in previous:
        return True
    first = following.split()[0]
    acronym = len(first) > 1 and first.isupper()
    last = re.sub(r"\W", "", previous.split()[-1]).lower()
    return not following[0].isupper() or acronym or last in LINK_WORDS


def sentences_from_srt(srt_text):
    """Return ``[{start, end, text}]``: one entry per sentence.

    Handles subtitles whose cues end at sentence ends without punctuation and
    punctuated subtitles whose cues break mid-sentence. Times inside a cue are
    taken in proportion to the characters.
    """
    cues = []
    for cue in parse_srt(srt_text.lstrip("\ufeff").replace("\r", "")):
        text = re.sub(r"<[^>]+>|\{[^}]*\}", "", cue["text"])
        text = re.sub(r"\s+", " ", text).strip()
        if text:
            cues.append((cue["start"], cue["end"], text))
    lower = sum(text[0].islower() for _, _, text in cues)
    punctuated = lower >= MID_SENTENCE_SHARE * len(cues)
    pause = PAUSE_PUNCTUATED_S if punctuated else PAUSE_PLAIN_S

    chars, starts, ends, cuts = [], [], [], set()
    sentence_start = 0.0
    for number, (start, end, text) in enumerate(cues):
        if number:
            chars.append(" ")
            starts.append(start)
            ends.append(start)
        else:
            sentence_start = start
        step = (end - start) / len(text)
        for index, char in enumerate(text):
            chars.append(char)
            starts.append(start + step * index)
            ends.append(start + step * (index + 1))
        if number + 1 == len(cues):
            break
        following = cues[number + 1]
        soft = text[-1] in SOFT_END
        broken = following[0] - end > pause
        if not punctuated:
            broken = (broken or text[-1] in SENTENCE_END
                      or (soft and end - sentence_start > SOFT_BREAK_S)
                      or (not soft and not _continues(text, following[2])))
        if broken:
            cuts.add(len(chars))
            sentence_start = following[0]
    joined = "".join(chars)
    cuts.update(m.end() for m in re.finditer(r"[.?!…][\"”']?\s+(?=[A-Z\"“#0-9])", joined))

    phrases = []

    def add(i, j, mid_sentence=False):
        while i < j and joined[i] == " ":
            i += 1
        while j > i and joined[j - 1] == " ":
            j -= 1
        if i >= j:
            return
        if ends[j - 1] - starts[i] > LONG_PHRASE_S:
            clauses = [
                i + m.end()
                for m in re.finditer(r"[,;:—–]\s*|\s(?=(?:and|but|so|because|which|while)\s)", joined[i:j])
                if 0.25 < m.end() / (j - i) < 0.75
            ]
            if clauses:
                middle = min(clauses, key=lambda point: abs(point - (i + j) / 2))
                add(i, middle, mid_sentence=True)
                add(middle, j, mid_sentence)
                return
        text = joined[i:j].replace("’", "'").replace("—", ", ").replace(" ,", ",").strip()
        if text[-1] not in SENTENCE_END + '"”':
            text = text.rstrip(SOFT_END + "—– ") + ("," if mid_sentence else ".")
        phrases.append({"start": round(starts[i], 3), "end": round(ends[j - 1], 3), "text": text})

    points = [0, *sorted(cuts), len(joined)]
    for i, j in zip(points, points[1:]):
        add(i, j)
    return phrases


def check_phrases(phrases):
    """Raise ValueError unless ``phrases`` is a usable, time-ordered list (the user may edit it)."""
    if not isinstance(phrases, list) or not phrases:
        raise ValueError("it holds no phrases")
    previous = 0.0
    for number, phrase in enumerate(phrases, 1):
        if not isinstance(phrase, dict):
            raise ValueError(f"phrase {number} is not an object with start, end and text")
        start, end, text = phrase.get("start"), phrase.get("end"), phrase.get("text")
        for value in (start, end):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"phrase {number} needs a number for start and end")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"phrase {number} has no text")
        if start < previous or end < start:
            raise ValueError(f"phrase {number} is out of time order")
        previous = start


def _words(text, language):
    text = text.lower().replace("’", "'").replace("€", " euros ").replace("-", " ")
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    words = re.sub(r"[^\w' ]", " ", text).split()
    return [NUMBERS.get(word, word) for word in words] if language == "en" else words


def word_error(text, heard, language="en"):
    """How far what a listener hears is from the text: 0.0 is word-perfect."""
    matcher = difflib.SequenceMatcher(None, _words(text, language), _words(heard, language), autojunk=False)
    return round(1 - matcher.ratio(), 3)
