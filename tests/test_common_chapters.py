import json

import pytest

from common.chapters import ChaptersFileError, normalise_schema_version, read_chapters


def write_chapters(tmp_path, document, name="chapters.json"):
    path = tmp_path / name
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def valid_document(**overrides):
    document = {
        "schema_version": "0.1",
        "tool": "hand",
        "chapters": [
            {"start_s": 0.0, "title": "Intro"},
            {"start_s": 2.5, "title": "Demo"},
        ],
    }
    document.update(overrides)
    return document


def test_numeric_schema_version_becomes_a_string(tmp_path):
    path = write_chapters(tmp_path, valid_document(schema_version=1))
    document = read_chapters(path)
    assert document["schema_version"] == "1"
    assert document["chapters"] == [
        {"start_s": 0.0, "title": "Intro"},
        {"start_s": 2.5, "title": "Demo"},
    ]


def test_integral_float_schema_version_becomes_a_string(tmp_path):
    path = write_chapters(tmp_path, valid_document(schema_version=1.0))
    assert read_chapters(path)["schema_version"] == "1"


def test_string_schema_version_is_unchanged(tmp_path):
    path = write_chapters(tmp_path, valid_document(schema_version="1"))
    assert read_chapters(path)["schema_version"] == "1"


def test_normalise_schema_version_keeps_a_non_integral_number():
    assert normalise_schema_version({"schema_version": 1.5})["schema_version"] == "1.5"


def test_normalise_schema_version_leaves_a_string_unchanged():
    document = {"schema_version": "0.1"}
    assert normalise_schema_version(document)["schema_version"] == "0.1"


def test_normalise_schema_version_leaves_a_missing_value_unchanged():
    document = {"tool": "hand"}
    assert normalise_schema_version(document) == {"tool": "hand"}


@pytest.mark.parametrize(
    "value,type_name",
    [(None, "NoneType"), ([], "list"), (True, "bool")],
    ids=["null", "list", "bool"],
)
def test_bad_schema_version_type_is_an_error(tmp_path, value, type_name):
    path = write_chapters(tmp_path, valid_document(schema_version=value))
    with pytest.raises(ChaptersFileError) as exc:
        read_chapters(path)
    assert (
        f"schema_version must be a string (a number is accepted), got {type_name}"
        in str(exc.value)
    )


def test_missing_file_is_an_error(tmp_path):
    path = tmp_path / "nope.json"
    with pytest.raises(ChaptersFileError) as exc:
        read_chapters(path)
    assert "not found" in str(exc.value)
    assert str(path) in str(exc.value)


def test_invalid_json_is_an_error(tmp_path):
    path = tmp_path / "chapters.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ChaptersFileError) as exc:
        read_chapters(path)
    assert str(path) in str(exc.value)


def test_non_object_document_is_an_error(tmp_path):
    path = write_chapters(tmp_path, [])
    with pytest.raises(ChaptersFileError) as exc:
        read_chapters(path)
    assert str(path) in str(exc.value)


def test_schema_violation_is_an_error(tmp_path):
    path = write_chapters(tmp_path, valid_document(chapters=[]))
    with pytest.raises(ChaptersFileError) as exc:
        read_chapters(path)
    assert str(path) in str(exc.value)
