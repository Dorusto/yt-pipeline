from common.coverage import (
    STOCK_PHRASES,
    audible_ranges,
    coverage_gaps,
    parse_silencedetect,
    real_word_ranges,
)


def test_parse_silencedetect_pairs_starts_and_ends():
    text = (
        "[silencedetect @ 0x1] silence_start: 1.0\n"
        "[silencedetect @ 0x1] silence_end: 3.0 | silence_duration: 2.0\n"
        "[silencedetect @ 0x1] silence_start: 5.5\n"
        "[silencedetect @ 0x1] silence_end: 6.0 | silence_duration: 0.5\n"
    )
    assert parse_silencedetect(text, 10.0) == [(1.0, 3.0), (5.5, 6.0)]


def test_parse_silencedetect_trailing_start_runs_to_duration():
    text = "[silencedetect @ 0x1] silence_start: 8.0\n"
    assert parse_silencedetect(text, 10.0) == [(8.0, 10.0)]


def test_parse_silencedetect_trailing_start_without_duration_is_dropped():
    text = "[silencedetect @ 0x1] silence_start: 8.0\n"
    assert parse_silencedetect(text, None) == []


def test_parse_silencedetect_ignores_unparseable_lines():
    text = "not a marker\n[silencedetect @ 0x1] silence_start: nope\n"
    assert parse_silencedetect(text, 10.0) == []


def test_audible_ranges_complements_and_clamps():
    assert audible_ranges([(1.0, 3.0)], 5.0) == [(0.0, 1.0), (3.0, 5.0)]
    assert audible_ranges([(-1.0, 2.0), (4.0, 9.0)], 5.0) == [(2.0, 4.0)]
    assert audible_ranges([(0.0, 5.0)], 5.0) == []


def test_audible_ranges_without_a_positive_duration_is_empty():
    assert audible_ranges([(1.0, 2.0)], None) == []
    assert audible_ranges([(1.0, 2.0)], 0.0) == []


def test_real_word_ranges_skips_stock_phrases_and_merges():
    segments = [
        {
            "start": 0.0,
            "end": 1.0,
            "text": "Bună",
            "words": [{"word": "Bună", "start": 0.0, "end": 1.0}],
        },
        {
            "start": 1.0,
            "end": 1.5,
            "text": "Muzica",
            "words": [{"word": "Muzica", "start": 1.0, "end": 1.5}],
        },
        {
            "start": 1.5,
            "end": 2.0,
            "text": "Salut",
            "words": [{"word": "Salut", "start": 1.5, "end": 2.0}],
        },
        {
            "start": 2.0,
            "end": 2.5,
            "text": "lume",
            "words": [{"word": "lume", "start": 2.0, "end": 2.5}],
        },
    ]
    assert real_word_ranges(segments, STOCK_PHRASES) == [(0.0, 1.0), (1.5, 2.5)]


def test_real_word_ranges_uses_words_when_segment_times_are_missing():
    segments = [
        {"text": "Salut", "words": [{"word": "Salut", "start": 3.0, "end": 3.5}]},
    ]
    assert real_word_ranges(segments, STOCK_PHRASES) == [(3.0, 3.5)]


def test_coverage_gaps_finds_a_long_gap_and_ignores_a_short_one():
    audible = [(0.0, 100.0)]
    words = [(0.0, 10.0), (35.0, 60.0), (70.0, 100.0)]
    assert coverage_gaps(audible, words, 20.0) == [(10.0, 35.0)]
