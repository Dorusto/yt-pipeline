import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import subs_from_edit  # noqa: E402


def word(text, start, source_s, source="a.json"):
    return {"word": text, "start": start, "end": start + 0.2, "source": source, "source_s": source_s}


def test_a_cue_stops_at_a_jump_in_the_footage():
    cues = subs_from_edit.build_cues([word("unu", 0.0, 10.0), word("doi", 0.3, 10.3), word("trei", 0.6, 300.0)])
    assert [[item["word"] for item in cue] for cue in cues] == [["unu", "doi"], ["trei"]]


def test_a_cue_stops_when_the_session_changes():
    cues = subs_from_edit.build_cues([word("unu", 0.0, 10.0), word("doi", 0.3, 10.3, "b.json")])
    assert len(cues) == 2


def test_words_without_a_source_pack_as_before():
    plain = [{"word": "unu", "start": 0.0, "end": 0.2}, {"word": "doi", "start": 0.3, "end": 0.5}]
    assert len(subs_from_edit.build_cues(plain)) == 1
