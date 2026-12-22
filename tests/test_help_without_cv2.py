import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = sorted((ROOT / "scripts").glob("*.py"))

CV2_NUMPY = ("cv2", "numpy")
BLOCKED = ("cv2", "numpy", "yaml", "jsonschema", "pysubs2", "mcp", "PIL", "openai", "filelock", "psutil")

SITECUSTOMIZE = '''\
import sys

BLOCKED = %r


class _BlockPackages:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in BLOCKED:
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
        return None


sys.meta_path.insert(0, _BlockPackages())
'''


def _blocked_env(tmp_path_factory, blocked):
    blocker_dir = tmp_path_factory.mktemp("blocked-" + "-".join(blocked))
    (blocker_dir / "sitecustomize.py").write_text(SITECUSTOMIZE % (blocked,), encoding="utf-8")
    env = dict(os.environ)
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(blocker_dir) + (os.pathsep + existing if existing else "")
    return env


@pytest.fixture(scope="module")
def blocked_env(tmp_path_factory):
    return _blocked_env(tmp_path_factory, CV2_NUMPY)


@pytest.fixture(scope="module")
def blocked_all_env(tmp_path_factory):
    return _blocked_env(tmp_path_factory, BLOCKED)


@pytest.mark.parametrize("path", TOOLS, ids=lambda path: path.name)
def test_help_without_cv2_numpy(path, blocked_env):
    result = subprocess.run(
        [sys.executable, str(path), "--help"],
        capture_output=True,
        text=True,
        timeout=120,
        env=blocked_env,
    )
    stderr_tail = "\n".join(result.stderr.strip().splitlines()[-20:])
    assert result.returncode == 0, (
        f"{path.name} --help exited {result.returncode}\nstderr tail:\n{stderr_tail}"
    )


@pytest.mark.parametrize("path", TOOLS, ids=lambda path: path.name)
def test_help_without_third_party_packages(path, blocked_all_env):
    if path.name == "serve.py":
        pytest.skip("serve.py is a stable file and imports yaml before common by design")
    result = subprocess.run(
        [sys.executable, str(path), "--help"],
        capture_output=True,
        text=True,
        timeout=120,
        env=blocked_all_env,
    )
    if result.returncode == 0:
        return
    stderr_lines = [line for line in result.stderr.splitlines() if line.strip()]
    assert result.returncode == 2, (
        f"{path.name} --help exited {result.returncode}\nstderr:\n{result.stderr}"
    )
    assert len(stderr_lines) == 1, (
        f"{path.name} --help stderr is not one line:\n{result.stderr}"
    )
    assert "is missing in" in stderr_lines[0], (
        f"{path.name} --help stderr does not name the missing package:\n{result.stderr}"
    )
    assert "Traceback" not in result.stderr, (
        f"{path.name} --help printed a traceback:\n{result.stderr}"
    )
