import json

import pytest

from common.timeline_words import TimelineWordsError, timeline_words_from_file


def write_json(tmp_path, data, name="words.json"):
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_flat_list_shape_returns_the_sorted_list(tmp_path):
    path = write_json(tmp_path, [
        {"word": "doi", "start": 2.0, "end": 2.5},
        {"word": "unu", "start": 1.0, "end": 1.5},
        {"word": "   ", "start": 0.0, "end": 0.5},
    ])
    assert timeline_words_from_file(path) == [
        {"word": "unu", "start": 1.0, "end": 1.5},
        {"word": "doi", "start": 2.0, "end": 2.5},
    ]


def test_flat_list_word_not_an_object_raises(tmp_path):
    path = write_json(tmp_path, ["unu"])
    with pytest.raises(TimelineWordsError) as excinfo:
        timeline_words_from_file(path)
    assert str(excinfo.value) == f"'{path}': word 0 is not an object"


def test_flat_list_word_without_numeric_times_raises(tmp_path):
    path = write_json(tmp_path, [{"word": "unu", "start": "x", "end": 1.5}])
    with pytest.raises(TimelineWordsError) as excinfo:
        timeline_words_from_file(path)
    assert str(excinfo.value) == f"'{path}': a word entry has no numeric start/end"


def test_whisper_object_shape_returns_the_same_flat_list(tmp_path):
    path = write_json(tmp_path, {
        "text": "unu doi",
        "segments": [
            {
                "start": 0.0,
                "end": 2.0,
                "text": "unu doi",
                "words": [
                    {"word": "doi", "start": 2.0, "end": 2.5},
                    {"word": "unu", "start": 1.0, "end": 1.5},
                ],
            },
        ],
        "language": "ro",
    })
    assert timeline_words_from_file(path) == [
        {"word": "unu", "start": 1.0, "end": 1.5},
        {"word": "doi", "start": 2.0, "end": 2.5},
    ]


def test_whisper_object_word_without_numeric_times_raises(tmp_path):
    path = write_json(tmp_path, {"segments": [{"words": [{"word": "unu"}]}]})
    with pytest.raises(TimelineWordsError) as excinfo:
        timeline_words_from_file(path)
    assert str(excinfo.value) == f"'{path}': a word entry has no numeric start/end"


def test_dict_without_segments_names_both_shapes(tmp_path):
    path = write_json(tmp_path, {"words": []})
    with pytest.raises(TimelineWordsError) as excinfo:
        timeline_words_from_file(path)
    message = str(excinfo.value)
    assert "JSON list of words" in message
    assert "segments list" in message


@pytest.mark.parametrize("data", ["text", 3, None])
def test_other_shapes_name_both_accepted_shapes(tmp_path, data):
    path = write_json(tmp_path, data)
    with pytest.raises(TimelineWordsError) as excinfo:
        timeline_words_from_file(path)
    message = str(excinfo.value)
    assert "JSON list of words" in message
    assert "segments list" in message
