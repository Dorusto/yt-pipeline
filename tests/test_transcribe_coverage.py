import json
import subprocess
from pathlib import Path

import transcribe


class StubTranscriber:
    name = "stub"
    device = "cpu"
    model_name = "stub"

    def __init__(self):
        self.calls = []

    def transcribe(self, media_path, language, condition_on_previous_text=True):
        self.calls.append((media_path, language, condition_on_previous_text))
        start = float(Path(media_path).read_text(encoding="utf-8"))
        if start < 60:
            return {
                "segments": [
                    {
                        "id": 0,
                        "start": 0.0,
                        "end": 30.0,
                        "text": "vorbe",
                        "words": [{"word": "vorbe", "start": 0.0, "end": 30.0}],
                    }
                ]
            }
        return {"segments": []}


def fake_extract(media_path, start_s, end_s, out_path):
    Path(out_path).write_text(str(start_s), encoding="utf-8")


def test_gap_found_filled_and_unfilled_reported():
    result = {
        "text": "Bună Muzica Salut",
        "segments": [
            {
                "id": 0,
                "start": 0.0,
                "end": 10.0,
                "text": "Bună",
                "words": [{"word": "Bună", "start": 0.0, "end": 10.0}],
            },
            {
                "id": 1,
                "start": 30.0,
                "end": 31.0,
                "text": "Muzica",
                "words": [{"word": "Muzica", "start": 30.0, "end": 31.0}],
            },
            {
                "id": 2,
                "start": 60.0,
                "end": 70.0,
                "text": "Salut",
                "words": [{"word": "Salut", "start": 60.0, "end": 70.0}],
            },
        ],
    }
    stub = StubTranscriber()
    result, gaps = transcribe.fill_coverage_gaps(
        result, stub, "ro", [(0.0, 100.0)], "media.wav", min_gap_s=20.0, extract=fake_extract
    )
    assert [(gap["start_s"], gap["end_s"]) for gap in gaps] == [(10.0, 60.0), (70.0, 100.0)]
    assert [gap["filled"] for gap in gaps] == [True, False]
    assert all(segment["text"] != "Muzica" for segment in result["segments"])
    starts = sorted(segment["start"] for segment in result["segments"])
    assert 10.0 in starts and 40.0 in starts
    assert all(call[2] is False for call in stub.calls)


def test_resolve_condition_on_previous_text():
    assert transcribe.resolve_condition_on_previous_text(True, config={}) is True
    assert transcribe.resolve_condition_on_previous_text(
        False, config={"transcribe": {"condition_on_previous_text": True}}
    ) is True
    assert transcribe.resolve_condition_on_previous_text(False, config={}) is False


def test_resolve_coverage_min_gap_s():
    assert transcribe.resolve_coverage_min_gap_s(5.0, config={}) == 5.0
    assert transcribe.resolve_coverage_min_gap_s(
        None, config={"transcribe": {"coverage_min_gap_s": 12.5}}
    ) == 12.5
    assert transcribe.resolve_coverage_min_gap_s(None, config={}) == 20.0


def make_tone_silence_tone_wav(path):
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-y", "-v", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=2",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            "-filter_complex", "[0:a][1:a][2:a]concat=n=3:v=0:a=1",
            str(path),
        ],
        check=True,
    )


def test_silencedetect_ranges_on_a_generated_wav(tmp_path):
    media = tmp_path / "tone.wav"
    make_tone_silence_tone_wav(media)
    duration = transcribe.probe_duration(media)
    assert duration is not None
    ranges = transcribe.silencedetect_ranges(media, duration)
    assert len(ranges) == 1
    start, end = ranges[0]
    assert abs(start - 1.0) < 0.3
    assert abs(end - 3.0) < 0.3


def test_mock_run_has_no_coverage_gaps(tmp_path, capsys):
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"stand-in media for the mock backend")
    out = tmp_path / "out"
    code = transcribe.main([str(media), "--backend", "mock", "--out-dir", str(out), "--json"])
    summary = json.loads(capsys.readouterr().out)
    assert code == 0
    assert summary["coverage_gaps"] == []
    assert summary["warnings"] == []
