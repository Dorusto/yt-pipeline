import json
import os
import subprocess
import sys
from pathlib import Path

from common.missing_package import missing_package_message

ROOT = Path(__file__).resolve().parents[1]

SITECUSTOMIZE = '''\
import sys


class _BlockYaml:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "yaml" or fullname.startswith("yaml."):
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
        return None


sys.meta_path.insert(0, _BlockYaml())
'''


def _blocked_env(tmp_path):
    blocker_dir = tmp_path / "blocker"
    blocker_dir.mkdir()
    (blocker_dir / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(blocker_dir) + os.pathsep + str(ROOT / "scripts")
    return env


def _venv_python(repo):
    if os.name == "nt":
        return repo / ".venv" / "Scripts" / "python.exe"
    return repo / ".venv" / "bin" / "python"


def _make_venv(repo):
    for relative in (".venv/bin/python", ".venv/Scripts/python.exe"):
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")


def test_message_names_venv_when_present_and_not_running(tmp_path):
    _make_venv(tmp_path)
    message = missing_package_message("yaml", executable="/usr/bin/python3", repo=tmp_path, prefix="/usr")
    assert "run this tool with" in message
    assert str(_venv_python(tmp_path)) in message


def test_message_installs_when_venv_is_running(tmp_path):
    _make_venv(tmp_path)
    message = missing_package_message(
        "yaml", executable="/usr/bin/python3", repo=tmp_path, prefix=str(tmp_path / ".venv")
    )
    assert "install it with:" in message


def test_message_installs_when_no_venv(tmp_path):
    message = missing_package_message("yaml", executable="/usr/bin/python3", repo=tmp_path, prefix="/usr")
    assert "install it with:" in message


def test_json_error_object(tmp_path):
    result = subprocess.run(
        [sys.executable, "-c", "import common; import yaml", "--json"],
        capture_output=True,
        text=True,
        timeout=120,
        env=_blocked_env(tmp_path),
    )
    assert result.returncode == 2
    stdout_lines = result.stdout.strip().splitlines()
    assert len(stdout_lines) == 1
    payload = json.loads(stdout_lines[0])
    assert payload["ok"] is False
    assert payload["exit_code"] == 2
    stderr_lines = [line for line in result.stderr.splitlines() if line.strip()]
    assert len(stderr_lines) == 1
    assert "is missing in" in stderr_lines[0]


def test_missing_common_submodule_shows_traceback(tmp_path):
    result = subprocess.run(
        [sys.executable, "-c", "import common; import common.nope"],
        capture_output=True,
        text=True,
        timeout=120,
        env=_blocked_env(tmp_path),
    )
    assert result.returncode == 1
    assert "Traceback" in result.stderr


def test_other_exception_shows_traceback(tmp_path):
    result = subprocess.run(
        [sys.executable, "-c", "import common; raise ValueError('boom')"],
        capture_output=True,
        text=True,
        timeout=120,
        env=_blocked_env(tmp_path),
    )
    assert result.returncode == 1
    assert "Traceback" in result.stderr
