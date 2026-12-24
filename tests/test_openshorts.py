"""OpenShorts engine: versions, the container call, the settings and the caption timing. No Docker, no network."""

import json
import subprocess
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
    assert settings({"engine": "openshorts", "pro_mode": True})[1] == {"background": 1.0, "grade": False}
    assert settings({"engine": "openshorts", "pro_mode": {"background": 0.6}})[1]["background"] == 0.6


@pytest.mark.parametrize("config", [
    {"engine": "other"}, {"pro_mode": True}, {"engine": "openshorts", "pro_mode": {"background": 2}},
    {"engine": "openshorts", "pro_mode": {"dim": 1}}, {"engine": "openshorts", "pro_mode": {"grade": "no"}},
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
