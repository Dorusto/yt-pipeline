import json
import re
import shutil
import sys
import types
from pathlib import Path

import pytest

import doctor


EXPECTED_NAMES = [
    "python_deps",
    "ffmpeg",
    "ffprobe",
    "config",
    "models",
    "openrouter_api_key",
    "disk_space",
    "workspace_writable",
    "workspace_outside_source",
    "originals_read_only",
    "publish_chain",
    "whisper_package",
    "publish_config",
]


def clean_config():
    return {
        "models": {
            "vision": "z-ai/glm-5.3-flash",
            "director": "deepseek/deepseek-v4.1-flash",
        },
        "llm_backend": "openrouter",
        "llm_budget_usd": 5.0,
    }


def patch_config(monkeypatch, config, filename="config.yaml"):
    monkeypatch.setattr(
        doctor, "load_project_config", lambda: (config, Path(filename))
    )


@pytest.fixture(autouse=True)
def clean_project(monkeypatch):
    patch_config(monkeypatch, clean_config())
    monkeypatch.setenv("OPENROUTER_API_KEY", "placeholder-key-for-tests")


def run_main(capsys, argv):
    code = doctor.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def find_check(summary, name):
    return next(check for check in summary["checks"] if check["name"] == name)


def test_all_checks_present_in_order(capsys):
    code, out, err = run_main(capsys, ["--json"])
    summary = json.loads(out)
    assert [check["name"] for check in summary["checks"]] == EXPECTED_NAMES

    code, out, err = run_main(capsys, [])
    names = [
        re.match(r"\[(\w+)\s*\]\s+(\S+)", line).group(2)
        for line in out.splitlines()
        if line.startswith("[")
    ]
    assert names == EXPECTED_NAMES


def test_python_deps_names_interpreter(capsys):
    code, out, err = run_main(capsys, ["--json"])
    check = find_check(json.loads(out), "python_deps")
    assert check["status"] == "ok"
    assert sys.executable in check["detail"]


def test_python_deps_fail_names_interpreter(monkeypatch, capsys):
    real_import = doctor.importlib.import_module

    def fake_import(name):
        if name == "numpy":
            raise ImportError("blocked for the test")
        return real_import(name)

    monkeypatch.setattr(doctor.importlib, "import_module", fake_import)
    code, out, err = run_main(capsys, ["--json"])
    check = find_check(json.loads(out), "python_deps")
    assert check["status"] == "fail"
    assert "missing: numpy" in check["detail"]
    assert sys.executable in check["detail"]


def test_missing_api_key_fails(monkeypatch, capsys):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    code, out, err = run_main(capsys, ["--json"])
    summary = json.loads(out)
    check = find_check(summary, "openrouter_api_key")
    assert code == 1
    assert summary["ok"] is False
    assert check["status"] == "fail"
    assert "OPENROUTER_API_KEY" in check["fix"]


def test_api_key_never_printed(monkeypatch, capsys):
    secret = "placeholder-secret-must-not-print"
    monkeypatch.setenv("OPENROUTER_API_KEY", secret)
    for argv in (["--json"], []):
        code, out, err = run_main(capsys, argv)
        assert code == 0
        assert secret not in out
        assert secret not in err


def test_mock_backend_needs_no_key(monkeypatch, capsys):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    config = clean_config()
    config["llm_backend"] = "mock"
    patch_config(monkeypatch, config)
    code, out, err = run_main(capsys, ["--json"])
    check = find_check(json.loads(out), "openrouter_api_key")
    assert check["status"] == "ok"
    assert "mock" in check["detail"]


def test_missing_model_role_fails(monkeypatch, capsys):
    config = clean_config()
    del config["models"]["director"]
    patch_config(monkeypatch, config)
    code, out, err = run_main(capsys, ["--json"])
    check = find_check(json.loads(out), "models")
    assert check["status"] == "fail"
    assert "director" in check["fix"]


def test_workspace_inside_source_fails(capsys, tmp_path):
    source = tmp_path / "raw"
    source.mkdir()
    workspace = source / "ws"
    code, out, err = run_main(
        capsys,
        ["--source", str(source), "--workspace", str(workspace), "--json"],
    )
    summary = json.loads(out)
    assert code == 1
    assert find_check(summary, "workspace_outside_source")["status"] == "fail"


def test_originals_writable_warns_and_read_only_ok(capsys, tmp_path):
    source = tmp_path / "raw"
    source.mkdir()
    code, out, err = run_main(capsys, ["--source", str(source), "--json"])
    summary = json.loads(out)
    assert find_check(summary, "originals_read_only")["status"] == "warn"
    assert code == 0

    source.chmod(0o555)
    try:
        code, out, err = run_main(capsys, ["--source", str(source), "--json"])
        summary = json.loads(out)
        assert find_check(summary, "originals_read_only")["status"] == "ok"
    finally:
        source.chmod(0o755)


def test_disk_space_thresholds(monkeypatch, capsys):
    state = {"free": 0}

    def fake_disk_usage(path):
        return types.SimpleNamespace(total=0, used=0, free=state["free"])

    monkeypatch.setattr(shutil, "disk_usage", fake_disk_usage)
    for free_gb, expected in ((1, "fail"), (3, "warn"), (100, "ok")):
        state["free"] = free_gb * 1024 ** 3
        code, out, err = run_main(capsys, ["--json"])
        assert find_check(json.loads(out), "disk_space")["status"] == expected


def test_workspace_writable_probe(capsys, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    bad_workspace = blocker / "ws"
    code, out, err = run_main(capsys, ["--workspace", str(bad_workspace), "--json"])
    summary = json.loads(out)
    assert find_check(summary, "workspace_writable")["status"] == "fail"

    good_workspace = tmp_path / "ws"
    code, out, err = run_main(capsys, ["--workspace", str(good_workspace), "--json"])
    summary = json.loads(out)
    assert find_check(summary, "workspace_writable")["status"] == "ok"
    assert not (good_workspace / ".doctor-probe").exists()


def test_json_summary_fields(capsys):
    code, out, err = run_main(capsys, ["--json"])
    summary = json.loads(out)
    assert summary["tool"] == "scripts/doctor.py"
    assert isinstance(summary["ok"], bool)
    assert isinstance(summary["checks"], list) and summary["checks"]
    assert isinstance(summary["fixes"], list)
    assert isinstance(summary["wall_time_s"], (int, float))
    assert summary["llm_cost_usd"] == 0.0


def test_all_good_prints_all_good(monkeypatch, capsys):
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda path: types.SimpleNamespace(total=0, used=0, free=100 * 1024 ** 3),
    )
    config = clean_config()
    config["models"]["translate"] = "deepseek/deepseek-v4.1-flash"
    config["models"]["metadata"] = "deepseek/deepseek-v4.1-flash"
    config["channel"] = {"members": "Andrei, Mihai"}
    patch_config(monkeypatch, config)
    monkeypatch.setattr(doctor.importlib.util, "find_spec", lambda name: object())
    code, out, err = run_main(capsys, [])
    assert code == 0
    assert out.rstrip().splitlines()[-1] == "all good"


def test_publish_chain_ok_for_real_clis(capsys):
    code, out, err = run_main(capsys, ["--json"])
    check = find_check(json.loads(out), "publish_chain")
    assert check["status"] == "ok"
    assert check["detail"] == "4 publish CLIs answer --help"


def test_publish_chain_fails_when_script_missing(monkeypatch, capsys):
    monkeypatch.setattr(doctor, "PUBLISH_CLIS", ("scripts/does_not_exist.py",))
    code, out, err = run_main(capsys, ["--json"])
    summary = json.loads(out)
    check = find_check(summary, "publish_chain")
    assert check["status"] == "fail"
    assert "scripts/does_not_exist.py" in check["detail"]
    assert summary["ok"] is False
    assert code == 1


def test_whisper_package_warns_without_module(monkeypatch, capsys):
    monkeypatch.setattr(doctor.importlib.util, "find_spec", lambda name: None)
    code, out, err = run_main(capsys, ["--json"])
    summary = json.loads(out)
    check = find_check(summary, "whisper_package")
    assert check["status"] == "warn"
    assert "openai-whisper" in check["fix"]
    assert summary["ok"] is True
    assert code == 0


def test_whisper_package_ok_when_found(monkeypatch, capsys):
    monkeypatch.setattr(doctor.importlib.util, "find_spec", lambda name: object())
    code, out, err = run_main(capsys, ["--json"])
    check = find_check(json.loads(out), "whisper_package")
    assert check["status"] == "ok"


def test_publish_config_warns_listing_missing(monkeypatch, capsys):
    config = clean_config()
    config["channel"] = {"fixed": {"members_sentence": {"ro": "Mulțumim {members}!"}}}
    patch_config(monkeypatch, config)
    code, out, err = run_main(capsys, ["--json"])
    summary = json.loads(out)
    check = find_check(summary, "publish_config")
    assert check["status"] == "warn"
    assert "models.translate" in check["detail"]
    assert "models.metadata" in check["detail"]
    assert "channel.members" in check["detail"]
    assert summary["ok"] is True
    assert code == 0


def test_publish_config_ok_with_all_keys(monkeypatch, capsys):
    config = clean_config()
    config["models"]["translate"] = "deepseek/deepseek-v4.1-flash"
    config["models"]["metadata"] = "deepseek/deepseek-v4.1-flash"
    config["channel"] = {
        "members": "Andrei, Mihai",
        "fixed": {"members_sentence": {"ro": "Mulțumim {members}!"}},
    }
    patch_config(monkeypatch, config)
    code, out, err = run_main(capsys, ["--json"])
    check = find_check(json.loads(out), "publish_config")
    assert check["status"] == "ok"
    assert check["detail"] == "publish roles and channel.members set"


def test_publish_config_warns_on_empty_members(monkeypatch, capsys):
    config = clean_config()
    config["models"]["translate"] = "deepseek/deepseek-v4.1-flash"
    config["models"]["metadata"] = "deepseek/deepseek-v4.1-flash"
    config["channel"] = {
        "members": "   ",
        "fixed": {"members_sentence": {"ro": "Mulțumim {members}!"}},
    }
    patch_config(monkeypatch, config)
    code, out, err = run_main(capsys, ["--json"])
    check = find_check(json.loads(out), "publish_config")
    assert check["status"] == "warn"
    assert "channel.members" in check["detail"]


def test_publish_config_ok_without_members_placeholder(monkeypatch, capsys):
    config = clean_config()
    config["models"]["translate"] = "deepseek/deepseek-v4.1-flash"
    config["models"]["metadata"] = "deepseek/deepseek-v4.1-flash"
    config["channel"] = {"fixed": {"members_sentence": {"ro": "Mulțumim tuturor!"}}}
    patch_config(monkeypatch, config)
    code, out, err = run_main(capsys, ["--json"])
    check = find_check(json.loads(out), "publish_config")
    assert check["status"] == "ok"
    assert check["detail"] == "publish roles set"


def test_warn_alone_keeps_ok(monkeypatch, capsys):
    monkeypatch.setattr(doctor.importlib.util, "find_spec", lambda name: None)
    code, out, err = run_main(capsys, ["--json"])
    summary = json.loads(out)
    assert summary["ok"] is True
    assert code == 0
