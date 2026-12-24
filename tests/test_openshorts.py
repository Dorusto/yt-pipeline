"""OpenShorts engine: versions, the container call, the settings and the caption timing. No Docker, no network."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import openshorts_setup
import shorts_generator
from common import openshorts

OLD, NEW = "a" * 40, "b" * 40


@pytest.fixture
def data_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(openshorts, "has_image", lambda commit: True)
    return tmp_path


@pytest.fixture
def upstream(data_home, monkeypatch):
    built = []
    monkeypatch.setattr(openshorts_setup, "fetch_newest", lambda: NEW)
    monkeypatch.setattr(openshorts_setup, "changes_between", lambda old, new: ["b 2026-12-24 feat: x"] if old else [])
    monkeypatch.setattr(openshorts_setup, "build", lambda commit, log: built.append(commit))
    monkeypatch.setattr(openshorts, "has_image", lambda commit: commit in built or commit == OLD)
    return built


def run_setup(capsys, *args):
    code = openshorts_setup.main([*args, "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_first_install_is_used_at_once(upstream, capsys):
    code, out = run_setup(capsys)
    assert (code, out["current"], out["candidate"]) == (0, NEW, None)
    assert upstream == [NEW]


def test_update_becomes_a_candidate_then_switches_and_goes_back(upstream, capsys):
    openshorts.save_versions({"current": OLD})
    _, out = run_setup(capsys, "--update")
    assert (out["current"], out["candidate"], out["changes"]) == (OLD, NEW, ["b 2026-12-24 feat: x"])
    _, out = run_setup(capsys, "--use", "candidate")
    assert (out["current"], out["candidate"], out["previous"]) == (NEW, None, OLD)
    _, out = run_setup(capsys, "--use", "previous")
    assert (out["current"], out["previous"]) == (OLD, NEW)


def test_use_without_that_version_is_a_usage_error(upstream, capsys):
    code, out = run_setup(capsys, "--use", "candidate")
    assert (code, out["ok"]) == (2, False)


def test_a_failed_build_keeps_the_version_in_use(upstream, capsys, monkeypatch):
    openshorts.save_versions({"current": OLD})

    def fail(commit, log):
        raise openshorts.OpenShortsError("the image was not built")

    monkeypatch.setattr(openshorts_setup, "build", fail)
    assert run_setup(capsys, "--update")[0] == 3
    assert openshorts.read_state() == {"current": OLD}


def test_build_leaves_out_the_separately_licensed_folder(data_home, monkeypatch):
    seen = {}

    def fake_git(*args, cwd=None):
        for name in ("cloud", "fonts"):
            (openshorts.home() / "build" / name).mkdir()

    def fake_docker(*args, timeout=60):
        seen["context"] = sorted(path.name for path in (openshorts.home() / "build").iterdir())
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(openshorts_setup, "git", fake_git)
    monkeypatch.setattr(openshorts, "docker", fake_docker)
    openshorts_setup.build(NEW, lambda message: None)
    assert seen["context"] == ["fonts"]


def test_build_that_leaves_no_image_is_an_error(data_home, monkeypatch):
    monkeypatch.setattr(openshorts_setup, "git", lambda *args, cwd=None: "")
    monkeypatch.setattr(openshorts, "docker", lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(openshorts, "has_image", lambda commit: False)
    with pytest.raises(openshorts.OpenShortsError, match="not built"):
        openshorts_setup.build(NEW, lambda message: None)


def fake_run(tmp_path, returncode=0, write=True, calls=None):
    def docker(*args, timeout=60):
        if args[0] == "info":
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")
        if calls is not None:
            calls.append(args)
        if write:
            (tmp_path / "out.mp4").write_bytes(b"x")
            result = {"clips": [{"layouts": [], "keep": None, "pro": False}]}
            (tmp_path / "openshorts_result.json").write_text(json.dumps(result))
        return SimpleNamespace(returncode=returncode, stdout="", stderr="boom\n")
    return docker


CLIP = {"source": "in.mp4", "output": "out.mp4", "words": [], "pro": None}


def test_the_container_has_no_network(data_home, tmp_path, monkeypatch):
    openshorts.save_versions({"current": OLD})
    calls = []
    monkeypatch.setattr(openshorts, "docker", fake_run(tmp_path, calls=calls))
    commit, results = openshorts.frame_clips([CLIP], tmp_path)
    assert commit == OLD and results[0]["pro"] is False
    command = " ".join(calls[0])
    assert "--network none" in command and openshorts.image_for(OLD) in command


@pytest.mark.parametrize("kwargs", [{"returncode": 1}, {"write": False}])
def test_a_failed_container_is_an_error(data_home, tmp_path, monkeypatch, kwargs):
    openshorts.save_versions({"current": OLD})
    monkeypatch.setattr(openshorts, "docker", fake_run(tmp_path, **kwargs))
    with pytest.raises(openshorts.OpenShortsError, match="boom"):
        openshorts.frame_clips([CLIP], tmp_path)


def test_not_installed_says_what_to_run(data_home):
    with pytest.raises(openshorts.OpenShortsError, match="openshorts_setup.py"):
        openshorts.version_in_use()


@pytest.mark.parametrize("info, expected", [
    ({}, []),
    ({"DiscoveredDevices": [{"ID": "nvidia.com/gpu=all"}]}, ["--device", "nvidia.com/gpu=all"]),
    ({"Runtimes": {"nvidia": {}}}, ["--gpus", "all"]),
])
def test_graphics_card_options(monkeypatch, info, expected):
    monkeypatch.setattr(openshorts, "docker", lambda *a, **k: SimpleNamespace(stdout=json.dumps(info)))
    assert openshorts.gpu_args()[:2] == expected


def test_missing_docker_is_a_clear_error(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(openshorts.OpenShortsError, match="needs Docker"):
        openshorts.docker("info")


def test_words_follow_the_cuts():
    words = [{"word": w, "start": s, "end": e} for w, s, e in (("a", 0.0, 0.5), ("cut", 1.0, 1.4), ("b", 2.0, 2.5))]
    moved = openshorts.words_after_cuts(words, [[0.0, 0.8], [1.9, 3.0]])
    assert [word["word"] for word in moved] == ["a", "b"]
    assert moved[1]["start"] == pytest.approx(0.9) and moved[1]["end"] == pytest.approx(1.4)
    assert openshorts.words_after_cuts(words, None) == words


def test_engine_settings():
    settings = shorts_generator.engine_settings
    assert settings({}) == ("builtin", None)
    assert settings({"engine": "openshorts"}, "builtin") == ("builtin", None)
    defaults = {"background": 1.0, "grade": False, "cut_pauses": True, "movement": True}
    assert settings({"engine": "openshorts", "pro_mode": True})[1] == defaults
    for key in ("cut_pauses", "movement"):
        assert settings({"engine": "openshorts", "pro_mode": {key: False}})[1] == {**defaults, key: False}
    assert settings({"engine": "openshorts", "pro_mode": {"background": 0.6}})[1]["background"] == 0.6


@pytest.mark.parametrize("config", [
    {"engine": "other"}, {"pro_mode": True}, {"engine": "openshorts", "pro_mode": {"background": 2}},
    {"engine": "openshorts", "pro_mode": {"dim": 1}}, {"engine": "openshorts", "pro_mode": {"grade": "no"}},
    {"engine": "openshorts", "pro_mode": {"cut_pauses": "no"}},
    {"engine": "openshorts", "pro_mode": {"movement": 0}},
])
def test_wrong_engine_settings_are_refused(config):
    with pytest.raises(RuntimeError):
        shorts_generator.engine_settings(config)


def test_a_new_cue_with_a_capital_starts_a_caption():
    cues = [{"text": "one two", "start": 0, "end": 1}, {"text": "Three four", "start": 1, "end": 2},
            {"text": "five", "start": 2, "end": 3}]
    words = shorts_generator.mark_cue_starts(shorts_generator.words_from_srt_segments(cues), cues)
    phrases = shorts_generator.split_phrases(shorts_generator.merge_hyphenated(words))
    assert [[word["word"] for word in phrase] for phrase in phrases] == [["one", "two"], ["Three", "four", "five"]]


def load_worker(monkeypatch):
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec = importlib.util.spec_from_file_location("openshorts_worker", openshorts.WORKER)
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    return worker


def fake_pro_mode():
    return SimpleNamespace(
        BACKGROUND_GAIN=0.5,
        silences=lambda env: [(1.0, 2.0)],
        frame_matrix=lambda anchor, z, width, height: "moved",
    )


@pytest.mark.parametrize("switches, cuts, moves", [
    ({}, True, True),
    ({"cut_pauses": True, "movement": True}, True, True),
    ({"cut_pauses": False}, False, True),
    ({"movement": False}, True, False),
    ({"cut_pauses": False, "movement": False}, False, False),
])
def test_worker_switches_the_cuts_and_the_movement(monkeypatch, switches, cuts, moves):
    pro_mode = fake_pro_mode()
    load_worker(monkeypatch).set_edit(pro_mode, switches)
    assert pro_mode.silences(None) == ([(1.0, 2.0)] if cuts else [])
    matrix = pro_mode.frame_matrix((10, 20), 1.3, 608, 1080)
    if moves:
        assert matrix == "moved"
    else:
        assert matrix.dtype == "float32" and matrix.tolist() == [[1, 0, 0], [0, 1, 0]]


@pytest.mark.parametrize("switches, missing", [({"cut_pauses": False}, "silences"), ({"movement": False}, "frame_matrix")])
def test_worker_refuses_a_version_without_the_function(monkeypatch, switches, missing):
    pro_mode = fake_pro_mode()
    delattr(pro_mode, missing)
    with pytest.raises(RuntimeError, match="this OpenShorts version"):
        load_worker(monkeypatch).set_edit(pro_mode, switches)


def test_worker_applies_the_switches_before_the_pro_render(monkeypatch, tmp_path):
    pro_mode = fake_pro_mode()
    seen = {}

    def render(clip_path, out_path, words, ranges):
        seen["silences"] = pro_mode.silences(None)
        return {"keep": [[0.0, 6.0]]}

    pro_mode.render = render
    pro_mode.suggested = lambda path, ranges: True
    pro_mode.NotApplicable = type("NotApplicable", (RuntimeError,), {})
    output = str(tmp_path / "out.mp4")
    monkeypatch.setitem(sys.modules, "pro_mode", pro_mode)
    monkeypatch.setitem(sys.modules, "layout_ranges", SimpleNamespace(read=lambda path: []))
    monkeypatch.setitem(sys.modules, "main", SimpleNamespace(
        render_clip=lambda source, framed, layout: Path(framed).write_bytes(b"x") > 0,
    ))
    look = {"background": 1.0, "grade": True, "cut_pauses": False, "movement": True}
    result = load_worker(monkeypatch).frame({"source": "in.mp4", "output": output, "words": [], "pro": look})
    assert result["pro"] is True and seen["silences"] == []


def test_words_keep_their_times_when_nothing_is_cut():
    words = [{"word": "a", "start": 0.2, "end": 0.5}, {"word": "b", "start": 5.4, "end": 6.0}]
    assert openshorts.words_after_cuts(words, [[0.0, 6.0]]) == words


@pytest.mark.parametrize("movement, bottom", [(True, shorts_generator.PRO_SAFE_ZONE_FRAC),
                                              (False, shorts_generator.DEFAULT_SAFE_ZONE_FRAC)])
def test_captions_sit_lower_only_when_the_framing_moves(monkeypatch, tmp_path, movement, bottom):
    cfg = tmp_path / "shorts_config.yaml"
    cfg.write_text(
        'video: "Clip.mp4"\nsrt: "Clip_RO.srt"\nengine: openshorts\n'
        f"pro_mode:\n  movement: {str(movement).lower()}\n"
        "segments:\n  - name: Hook\n    start: '00:00:00'\n    end: '00:00:03'\n",
        encoding="utf-8",
    )
    (tmp_path / "Clip.mp4").write_bytes(b"")
    (tmp_path / "Clip_RO.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\none two\n", encoding="utf-8")
    monkeypatch.setattr(shorts_generator, "CONFIG_PATH", cfg)
    monkeypatch.setattr(shorts_generator, "version_in_use", lambda version: OLD)
    monkeypatch.setattr(
        shorts_generator, "frame_with_openshorts",
        lambda *args: (tmp_path / "framed.mp4", {"keep": None, "pro": True}),
    )
    monkeypatch.setattr(shorts_generator, "probe_duration", lambda path: 3.0)
    monkeypatch.setattr(shorts_generator, "render_short", lambda *args, **kwargs: "libx264")
    bottoms = []
    monkeypatch.setattr(
        shorts_generator, "generate_karaoke_ass",
        lambda words, path, brand, safe_zone_frac, scale: bottoms.append(safe_zone_frac),
    )
    assert shorts_generator.main(["--video", str(tmp_path / "Clip.mp4"), "--yes", "--encoder", "libx264"]) == 0
    assert bottoms == [bottom]


def word(start, end):
    return {"word": "w", "start": start, "end": end}


def test_a_pause_cut_stops_before_a_quiet_word_start(monkeypatch):
    # Measured on a real Short: the silence ends at the loud onset (10.58), the word starts at 10.16.
    keep_out = load_worker(monkeypatch).keep_words_out
    assert keep_out([(8.75, 10.58)], [word(8.2, 8.66), word(10.16, 10.72)]) == [(8.75, 10.16)]


@pytest.mark.parametrize("silent, words, expected", [
    ((2.0, 4.0), [], (2.0, 4.0)),
    ((2.0, 4.0), [word(1.0, 1.9), word(4.1, 4.5)], (2.0, 4.0)),
    ((2.0, 4.0), [word(1.0, 2.3)], (2.3, 4.0)),
    ((2.0, 4.0), [word(1.0, 3.5)], (2.5, 4.0)),  # a stretched word moves the start by 0.5 s only
    ((2.0, 4.0), [word(2.4, 4.5)], (2.0, 3.5)),  # and the end too
    ((2.0, 4.0), [word(3.8, 4.5), word(3.6, 3.7)], (2.5, 3.6)),  # the earliest start, and a quiet word inside
    ((2.0, 2.5), [word(1.5, 2.2), word(2.3, 2.8)], None),  # 0.1 s left is not worth a cut
])
def test_pause_cuts_stay_out_of_the_words(monkeypatch, silent, words, expected):
    result = load_worker(monkeypatch).keep_words_out([silent], words)
    assert result == ([pytest.approx(expected)] if expected else [])


def test_worker_wraps_the_silences_once_per_clip(monkeypatch):
    worker, pro_mode = load_worker(monkeypatch), fake_pro_mode()
    worker.set_edit(pro_mode, {}, [word(1.8, 2.4)])
    assert pro_mode.silences(None) == [(1.0, 1.8)]
    worker.set_edit(pro_mode, {}, [word(0.5, 1.2)])
    assert pro_mode.silences(None) == [(1.2, 2.0)]
    worker.set_edit(pro_mode, {"cut_pauses": False}, [word(0.5, 1.2)])
    assert pro_mode.silences(None) == []


@pytest.mark.parametrize("measured", [True, False])
def test_only_measured_word_times_reach_the_pause_cuts(monkeypatch, tmp_path, measured):
    cfg = tmp_path / "shorts_config.yaml"
    cfg.write_text(
        'video: "Clip.mp4"\nsrt: "Clip_RO.srt"\nengine: openshorts\npro_mode: true\n'
        "segments:\n  - name: Hook\n    start: '00:00:10'\n    end: '00:00:13'\n",
        encoding="utf-8",
    )
    (tmp_path / "Clip.mp4").write_bytes(b"")
    (tmp_path / "Clip_RO.srt").write_text("1\n00:00:10,000 --> 00:00:12,000\none two\n", encoding="utf-8")
    words_file = tmp_path / "words.json"
    words_file.write_text(json.dumps([word(10.5, 11.0), word(11.5, 12.0)]), encoding="utf-8")
    seen = {}

    def framing(video, start, end, words, speech, *args):
        seen["speech"] = [(item["start"], item["end"]) for item in speech]
        return tmp_path / "framed.mp4", {"keep": None, "pro": True}

    monkeypatch.setattr(shorts_generator, "CONFIG_PATH", cfg)
    monkeypatch.setattr(shorts_generator, "version_in_use", lambda version: OLD)
    monkeypatch.setattr(shorts_generator, "frame_with_openshorts", framing)
    monkeypatch.setattr(shorts_generator, "probe_duration", lambda path: 3.0)
    monkeypatch.setattr(shorts_generator, "render_short", lambda *args, **kwargs: "libx264")
    monkeypatch.setattr(shorts_generator, "generate_karaoke_ass", lambda *args: None)
    argv = ["--video", str(tmp_path / "Clip.mp4"), "--yes", "--encoder", "libx264"]
    assert shorts_generator.main(argv + (["--words", str(words_file)] if measured else [])) == 0
    assert seen["speech"] == ([(0.5, 1.0), (1.5, 2.0)] if measured else [])
