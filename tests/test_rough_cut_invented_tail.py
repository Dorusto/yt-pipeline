import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import rough_cut  # noqa: E402


def word(text, start, end):
    return {"text": text, "start": start, "end": end}


REAL = [word("Hello", 1.0, 1.4), word("there", 1.5, 1.9), word("friend", 2.0, 2.4)]
INVENTED = [
    word("Thanks", 30.0, 30.4),
    word("for", 30.4, 30.4),
    word("watching", 30.4, 30.4),
    word("this", 30.4, 30.4),
]


def test_invented_tail_over_end_silence_is_dropped():
    words, dropped = rough_cut.drop_invented_tail(REAL + INVENTED, 0.6)
    assert words == REAL
    assert dropped == 4


def test_real_closing_sentence_after_a_pause_stays():
    closing = [word("See", 30.0, 30.3), word("you", 30.4, 30.6), word("soon", 30.7, 31.0)]
    words, dropped = rough_cut.drop_invented_tail(REAL + closing, 0.6)
    assert words == REAL + closing
    assert dropped == 0


def test_a_take_without_pauses_is_untouched():
    words, dropped = rough_cut.drop_invented_tail(REAL, 0.6)
    assert words == REAL
    assert dropped == 0


def test_valid_duration_near_the_last_word_gives_no_duration_warning():
    config = {"handle_s": 0.12, "pause_gap_s": 0.6}
    warnings = []
    rough_cut.pause_removals([word("a", 1.0, 2.0)], config, 2.05, warnings, "camera x.mp4")
    assert warnings == []


def test_missing_duration_still_warns():
    config = {"handle_s": 0.12, "pause_gap_s": 0.6}
    warnings = []
    rough_cut.pause_removals([word("a", 1.0, 2.0)], config, None, warnings, "camera x.mp4")
    assert any("no usable duration" in text for text in warnings)
