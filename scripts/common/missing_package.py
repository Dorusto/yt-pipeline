# SPDX-License-Identifier: AGPL-3.0-or-later
"""One-line message and excepthook for a third-party package missing from the running interpreter."""

import os
import sys
from pathlib import Path

from common.errors import report_error
from common.exit_codes import EXIT_USAGE


def missing_package_message(package, executable=None, repo=None, prefix=None):
    """One line for a third-party package missing from the running interpreter."""
    executable = sys.executable if executable is None else executable
    repo = Path(__file__).resolve().parents[2] if repo is None else Path(repo)
    prefix = sys.prefix if prefix is None else prefix
    if os.name == "nt":
        venv_python = repo / ".venv" / "Scripts" / "python.exe"
    else:
        venv_python = repo / ".venv" / "bin" / "python"
    if venv_python.exists() and os.path.abspath(prefix) != os.path.abspath(str(repo / ".venv")):
        return (
            f"Python package '{package}' is missing in {executable}; "
            f"run this tool with {venv_python}, or with bin/yt"
        )
    return (
        f"Python package '{package}' is missing in {executable}; "
        f"install it with: {executable} -m pip install -r {repo}/requirements.txt"
    )


def install_hook():
    """Install the sys.excepthook that turns a missing third-party package into one line."""
    previous = sys.excepthook

    def hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, ModuleNotFoundError) and getattr(exc_value, "name", None):
            top = exc_value.name.split(".")[0]
            repo = Path(__file__).resolve().parents[2]
            if top != "common" and not (repo / "scripts" / f"{top}.py").exists():
                report_error(missing_package_message(top), EXIT_USAGE, "--json" in sys.argv)
                sys.exit(EXIT_USAGE)
        previous(exc_type, exc_value, exc_tb)

    sys.excepthook = hook
