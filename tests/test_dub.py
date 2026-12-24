"""dub.py with fake model workers and tiny generated media: no model, no GPU, no network."""

import json
import math
import subprocess
import sys

import numpy as np
import pytest

import dub
from common import dub_audio, dub_engines
from common.dub_phrases import sentences_from_srt, word_error

PREAMBLE = """import json, math, os, struct, sys, wave
job = json.load(open(sys.argv[1], encoding="utf-8"))
here = os.path.dirname(os.path.abspath(__file__))
def tone(path, seconds, rate=24000):
    data = b"".join(struct.pack("<h", int(8000 * math.sin(i * 0.1))) for i in range(int(seconds * rate)))
    with wave.open(path, "wb") as out:
        out.setnchannels(1); out.setsampwidth(2); out.setframerate(rate); out.writeframes(data)
def note(line):
    with open(os.path.join(here, "calls.txt"), "a") as log:
        log.write(line + chr(10))
"""
GENERATE = """
for item in job["items"]:
    tone(item["out"], 1.0)
    note("take " + item["text"])
    with open(os.path.join(here, "texts.json"), "a") as log:
        log.write(json.dumps([os.path.basename(item["out"])[:-4], item["text"]]) + chr(10))
"""
CHECK = """
texts = dict(json.loads(line) for line in open(os.path.join(here, "texts.json")))
heard = {i["name"]: "something else" if "stubborn" in texts[i["name"]] else texts[i["name"]] for i in job["items"]}
json.dump(heard, open(job["out"], "w"))
"""
SEPARATE = """
for folder in (os.path.join(job["out_dir"], "htdemucs", "orig"),
               os.path.join(job["second_out_dir"], "htdemucs", "no_vocals")):
    os.makedirs(folder, exist_ok=True)
    tone(os.path.join(folder, "no_vocals.wav"), 6.0, 44100)
note("separate")
"""

SRT = """1
00:00:00,500 --> 00:00:02,000
The first short sentence

2
00:00:02,500 --> 00:00:04,000
A stubborn second one

3
00:00:04,500 --> 00:00:05,500
And the third
"""


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True, capture_output=True)


@pytest.fixture
def project(tmp_path, monkeypatch):
    workers = tmp_path / "workers"
    workers.mkdir()
    for name, body in (("gen_qwen.py", GENERATE), ("gen_chatterbox.py", GENERATE),
                       ("check_whisper.py", CHECK), ("separate.py", SEPARATE)):
        (workers / name).write_text(PREAMBLE + body, encoding="utf-8")
    monkeypatch.setattr(dub_engines, "WORKER_DIR", workers)
    monkeypatch.setattr(dub_engines.tempfile, "gettempdir", lambda: str(tmp_path))
    model = tmp_path / "model"
    model.mkdir()
    (model / "htdemucs.yaml").write_text("models: []\n", encoding="utf-8")
    entry = f"{{python: '{sys.executable}', model: '{model}'}}"
    config = tmp_path / "config.yaml"
    config.write_text(
        "models: {director: m}\nllm_budget_usd: 0\nllm_backend: mock\n"
        f"dub:\n  threads: 1\n  qwen: {entry}\n  demucs: {entry}\n", encoding="utf-8")
    video, srt, voice = tmp_path / "talk.mp4", tmp_path / "talk_EN.srt", tmp_path / "voice.wav"
    ffmpeg("-f", "lavfi", "-i", "testsrc=size=160x90:rate=10:duration=6", "-f", "lavfi", "-i",
           "sine=frequency=300:duration=6", "-c:v", "mpeg4", "-c:a", "aac", "-shortest", str(video))
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=200:duration=1", str(voice))
    srt.write_text(SRT, encoding="utf-8")
    out = tmp_path / "out"
    argv = ["--video", str(video), "--srt", str(srt), "--voice", str(voice), "--out", str(out),
            "--config", str(config), "--json"]
    return {"tmp": tmp_path, "workers": workers, "config": config, "video": video, "out": out, "argv": argv}


def run(capsys, argv):
    code = dub.main(argv)
    return code, json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def calls(project):
    return (project["workers"] / "calls.txt").read_text().splitlines()


def video_hash(path):
    done = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v", "-c", "copy", "-f", "md5", "-"],
                          check=True, capture_output=True, text=True)
    return done.stdout


def cue(number, start, end, text):
    return f"{number}\n00:00:{start:06.3f} --> 00:00:{end:06.3f}\n{text}\n".replace(".", ",", 2)


def test_split_cues_that_are_sentences_without_punctuation():
    srt = "\n".join([cue(1, 1, 3, "We open the box"), cue(2, 3.1, 5, "Then we look at the"),
                     cue(3, 5.1, 7, "Green lamp inside"), cue(4, 8.5, 9, "That is all")])
    phrases = sentences_from_srt(srt)
    assert [p["text"] for p in phrases] == [
        "We open the box.", "Then we look at the Green lamp inside.", "That is all."]
    assert (phrases[1]["start"], phrases[1]["end"]) == (3.1, 7.0)


def test_split_punctuated_cues_that_break_mid_sentence():
    srt = "\n".join([cue(1, 0, 4, "We open the box and"), cue(2, 4, 8, "look inside. It is"),
                     cue(3, 8, 10, "empty.")])
    phrases = sentences_from_srt(srt)
    assert [p["text"] for p in phrases] == ["We open the box and look inside.", "It is empty."]
    assert phrases[0]["start"] == 0.0 and 4 < phrases[0]["end"] <= phrases[1]["start"] < 8


def test_split_cuts_a_long_sentence_at_a_clause():
    text = "we walked along the river for a very long time, and then we walked all the way back home."
    phrases = sentences_from_srt(cue(1, 0, 16, text))
    assert len(phrases) == 2 and phrases[0]["text"].endswith("time,")


def test_word_error_ignores_spelling_of_numbers_only():
    assert word_error("Ten euro, OK?", "10 euros okay") == 0
    assert word_error("The red door", "The red floor") > 0


def test_phrases_only_keeps_the_edited_file(tmp_path, capsys):
    srt = tmp_path / "a.srt"
    srt.write_text(SRT, encoding="utf-8")
    argv = ["--srt", str(srt), "--out", str(tmp_path / "out"), "--phrases-only", "--json"]
    code, report = run(capsys, argv)
    assert (code, report["phrases"]) == (0, 3)
    path = tmp_path / "out" / "phrases.json"
    path.write_text(json.dumps([{"start": 1, "end": 2, "text": "Mine."}]), encoding="utf-8")
    assert run(capsys, argv)[1]["phrases"] == 1
    path.write_text("[{}]", encoding="utf-8")
    assert run(capsys, argv)[0] == 2


def test_full_run_then_resume(project, capsys):
    code, report = run(capsys, project["argv"])
    assert code == 1, report
    assert [row["phrase"] for row in report["not_word_perfect"]] == [2]
    out = project["out"]
    assert (out / "talk-en.mp4").is_file() and (out / "talk-en_audio.m4a").is_file()
    assert json.loads((out / "dub.json").read_text())["voiced"] == 3
    assert video_hash(out / "talk-en.mp4") == video_hash(project["video"])
    first = calls(project)
    assert first.count("separate") == 1
    assert len([line for line in first if "stubborn" in line]) == 5
    assert len(first) == 1 + 2 + 2 + 5

    code, report = run(capsys, project["argv"])
    assert code == 2 and "--overwrite" in report["error"]
    assert calls(project) == first

    code, report = run(capsys, [*project["argv"], "--overwrite"])
    assert (code, report["takes_generated"], calls(project)) == (1, 0, first)

    phrases = json.loads((out / "phrases.json").read_text())
    phrases[0]["text"] = "A changed sentence."
    (out / "phrases.json").write_text(json.dumps(phrases), encoding="utf-8")
    code, report = run(capsys, [*project["argv"], "--overwrite"])
    assert report["takes_generated"] == 2
    assert calls(project)[len(first):] == ["take A changed sentence."] * 2


def test_keep_range_is_not_voiced(project, capsys):
    code, report = run(capsys, [*project["argv"], "--keep", "2.4-4.2"])
    assert code == 0, report
    assert report["kept_original"] == [2]
    assert not any("stubborn" in line for line in calls(project))


def test_missing_config_and_engine(project, capsys):
    project["config"].write_text("models: {director: m}\nllm_budget_usd: 0\nllm_backend: mock\n", encoding="utf-8")
    code, report = run(capsys, project["argv"])
    assert code == 2 and "dub section" in report["error"]
    project["config"].write_text(project["config"].read_text() + "dub: {qwen: {model: x}}\n", encoding="utf-8")
    code, report = run(capsys, project["argv"])
    assert code == 2 and "dub.qwen.python" in report["error"]


def test_out_of_memory_is_explained(project, capsys):
    (project["workers"] / "gen_qwen.py").write_text(
        "import sys\nsys.exit('torch.OutOfMemoryError: CUDA out of memory')\n", encoding="utf-8")
    code, report = run(capsys, project["argv"])
    assert code == 3 and "out of memory" in report["error"] and "Close other programs" in report["error"]
    assert not (project["out"] / "talk-en.mp4").exists()


def take(tmp_path, name, seconds):
    path = tmp_path / f"{name}.wav"
    dub_audio.write_wav(path, 0.3 * np.sin(np.arange(int(seconds * dub_audio.SR)) * 0.05))
    return {"name": name, "path": path, "err": 0.0, "sim": 0.0}


def test_fit_never_cuts_and_never_exceeds_the_speed_limit(tmp_path):
    phrases = [{"start": 0.5, "end": 1.5, "text": "a"}, {"start": 1.5, "end": 2.5, "text": "b"}]
    takes = [[take(tmp_path, "long", 3.0)], [take(tmp_path, "last", 2.0)]]
    track, rows = dub_audio.fit_voice(phrases, takes, 3.0, [], tmp_path, 1)
    assert [row["speed"] for row in rows] == [dub_audio.MAX_TEMPO] * 2
    assert rows[0]["over_s"] > 1 and rows[1]["late_s"] > 1
    assert rows[1]["start"] >= rows[0]["end"]
    assert rows[1]["end"] - rows[1]["start"] >= 2.0 / dub_audio.MAX_TEMPO - 0.05
    assert math.isclose(len(track) / dub_audio.SR, rows[1]["end"], abs_tol=0.01)
    assert len(track) / dub_audio.SR > 3.0


def test_fit_prefers_the_word_perfect_take_and_stops_before_a_keep_range(tmp_path):
    phrases = [{"start": 1.0, "end": 2.0, "text": "a"}]
    wrong = {**take(tmp_path, "wrong", 0.9), "err": 0.5}
    track, rows = dub_audio.fit_voice(phrases, [[wrong, take(tmp_path, "right", 1.3)]], 8.0, [(2.0, 3.0)],
                                      tmp_path, 1)
    assert rows[0]["take"] == "right" and rows[0]["speed"] > 1 and rows[0]["end"] <= 2.0


def test_keep_puts_the_original_sound_back():
    bed, original = np.zeros((44100, 2)), np.ones((44100, 2))
    mixed = dub_audio.keep_original(bed, original, [(0.25, 0.75)])
    assert mixed[22050, 0] == pytest.approx(1) and mixed[4410, 0] == 0


def test_background_keeps_the_first_pass_only_around_music():
    rate = 1000
    first, second = np.full((8 * rate, 2), 0.001), np.zeros((8 * rate, 2))
    first[3 * rate:4 * rate] = 0.1
    blended = dub_audio.blend_background(first, second, rate)
    assert blended.shape == first.shape
    assert np.all(blended[:int(1.7 * rate)] == 0) and np.all(blended[int(5.3 * rate):] == 0)
    np.testing.assert_allclose(blended[int(2.2 * rate):int(4.8 * rate)], first[int(2.2 * rate):int(4.8 * rate)])
    assert 0 < blended[2 * rate, 0] < first[2 * rate, 0]


def test_background_below_the_threshold_is_all_second_pass_and_music_all_first():
    second = np.full((3000, 2), 0.5)
    quiet, music = np.full((3000, 2), 0.009), np.full((3000, 2), 0.011)
    np.testing.assert_allclose(dub_audio.blend_background(quiet, second, 1000), second)
    np.testing.assert_allclose(dub_audio.blend_background(music, second, 1000), music)


def test_voice_loudness_is_checked(project, capsys):
    code, report = run(capsys, [*project["argv"], "--voice-lufs", "3"])
    assert code == 2 and "--voice-lufs" in report["error"]
    code, report = run(capsys, [*project["argv"], "--voice-lufs", "-14"])
    assert report["voice_lufs"] == -14


def test_workers_run_offline_at_low_priority_with_a_thread_limit():
    env = dub_engines.worker_env(3)
    assert (env["HF_HUB_OFFLINE"], env["OMP_NUM_THREADS"]) == ("1", "3")
    assert dub_engines.low_priority()[:3] in ([], ["nice", "-n", "19"], ["ionice", "-c3"])
