import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = sorted((ROOT / "scripts").glob("*.py"))

SITECUSTOMIZE = '''\
import sys


class _BlockCv2Numpy:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "cv2" or fullname.startswith("cv2."):
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
        if fullname == "numpy" or fullname.startswith("numpy."):
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
        return None


sys.meta_path.insert(0, _BlockCv2Numpy())
'''


@pytest.fixture(scope="module")
def blocked_env(tmp_path_factory):
    blocker_dir = tmp_path_factory.mktemp("no-cv2-numpy")
    (blocker_dir / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
    env = dict(os.environ)
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(blocker_dir) + (os.pathsep + existing if existing else "")
    return env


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
