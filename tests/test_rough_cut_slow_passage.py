import json

import yaml

import rough_cut as rc


def words_document(segments):
    return {
        "segments": [
            {
                "id": index,
                "start": words[0][1],
                "end": words[-1][2],
                "text": " ".join(word[0] for word in words),
                "words": [
                    {"word": text, "start": start, "end": end}
                    for text, start, end in words
                ],
            }
            for index, words in enumerate(segments)
        ]
    }


def run_case(tmp_path, capsys, segments, config=None):
    words_path = tmp_path / "words.json"
    words_path.write_text(json.dumps(words_document(segments)), encoding="utf-8")
    sessions_path = tmp_path / "sessions.yaml"
    sessions_path.write_text(
        yaml.safe_dump({"sessions": [{"camera": "/rec/cam.mp4", "words": str(words_path)}]}),
        encoding="utf-8",
    )
    out = tmp_path / "edit.json"
    argv = [str(sessions_path), "--out", str(out), "--json"]
    if config is not None:
        config_path = tmp_path / "config.yaml"
        config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
        argv += ["--config", str(config_path)]
    code = rc.main(argv)
    captured = capsys.readouterr()
    summary = json.loads(captured.out) if captured.out.strip() else None
    return code, out, summary


def windows_of(edit):
    return [(round(slot["in_s"], 6), round(slot["out_s"], 6)) for slot in edit["video"]]


def test_slow_passage_stays_one_window(tmp_path, capsys):
    segments = [[(f"w{index}", 1.2 * index, 1.2 * index + 0.4)] for index in range(6)]
    code, out, summary = run_case(tmp_path, capsys, segments)
    assert code == 0
    edit = json.loads(out.read_text(encoding="utf-8"))
    assert windows_of(edit) == [(0.0, 6.7)]
    assert summary["cuts"]["pause"] == 0


def test_slow_passage_half_second_gaps_stays_one_window(tmp_path, capsys):
    segments = [[(f"w{index}", 0.9 * index, 0.9 * index + 0.4)] for index in range(6)]
    code, out, summary = run_case(tmp_path, capsys, segments)
    assert code == 0
    edit = json.loads(out.read_text(encoding="utf-8"))
    assert windows_of(edit) == [(0.0, 5.2)]
    assert summary["cuts"]["pause"] == 0


def test_real_pause_between_sentences_still_cut(tmp_path, capsys):
    segments = [
        [("Bună", 0.0, 0.4), ("ziua", 0.5, 0.9), ("tuturor", 1.0, 1.4)],
        [("Salut", 2.9, 3.3), ("din", 3.4, 3.8), ("nou", 3.9, 4.3)],
    ]
    code, out, summary = run_case(tmp_path, capsys, segments)
    assert code == 0
    edit = json.loads(out.read_text(encoding="utf-8"))
    assert windows_of(edit) == [(0.0, 1.7), (2.6, 4.6)]
    assert summary["cuts"]["pause"] == 1


def test_pause_between_passage_and_neighbour_still_cut(tmp_path, capsys):
    segments = [
        [("a", 0.0, 0.4)],
        [("b", 1.2, 1.6)],
        [("c", 2.4, 2.8)],
        [("d", 3.6, 4.0)],
        [("e", 5.5, 5.9), ("f", 6.0, 6.4), ("g", 6.5, 6.9)],
    ]
    code, out, summary = run_case(tmp_path, capsys, segments)
    assert code == 0
    edit = json.loads(out.read_text(encoding="utf-8"))
    assert windows_of(edit) == [(0.0, 4.3), (5.2, 7.2)]


def test_short_run_below_min_segments_still_cut(tmp_path, capsys):
    segments = [
        [("a", 0.0, 0.4)],
        [("b", 1.2, 1.6)],
        [("c", 2.4, 2.8)],
    ]
    code, out, summary = run_case(tmp_path, capsys, segments)
    assert code == 0
    edit = json.loads(out.read_text(encoding="utf-8"))
    assert windows_of(edit) == [(0.0, 0.7), (0.9, 1.9), (2.1, 3.1)]
    assert summary["cuts"]["pause"] == 2


def test_config_overrides_slow_passage_keys(tmp_path, capsys):
    segments = [
        [("a", 0.0, 0.4)],
        [("b", 1.2, 1.6)],
    ]
    code, out, summary = run_case(
        tmp_path, capsys, segments, config={"slow_passage_min_segments": 2}
    )
    assert code == 0
    edit = json.loads(out.read_text(encoding="utf-8"))
    assert windows_of(edit) == [(0.0, 1.9)]
