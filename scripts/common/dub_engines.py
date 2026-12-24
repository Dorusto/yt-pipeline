# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one place that talks to the dubbing models: their config and their worker processes.

The voice engines and Demucs live in their own Python environments outside the
repository. A worker script from ``scripts/dub_workers/`` is run with that
environment's interpreter and gets one JSON job file. Workers run offline, one
at a time, at low priority and with a thread limit.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from filelock import FileLock

from common.config import ConfigError, load_config

WORKER_DIR = Path(__file__).resolve().parents[1] / "dub_workers"
VOICE_ENGINES = ("qwen", "chatterbox")
DEFAULT_THREADS = 4
SECTION_KEYS = {"threads", "qwen", "chatterbox", "demucs", "whisper"}
WHERE = "config.yaml (or the file given by --config or YT_CONFIG)"
OOM_MARKS = ("out of memory", "outofmemoryerror", "cublas_status_alloc", "cannot allocate memory")


class EngineError(RuntimeError):
    """A worker failed; the message says what to do."""


def _entry(section, name, needs_python=True):
    entry = section.get(name) or {}
    if not isinstance(entry, dict) or set(entry) - {"python", "model"}:
        raise ConfigError(f"dub.{name} must be a mapping with the keys python and model")
    wanted = ("python", "model") if needs_python else ()
    for key in wanted:
        if not entry.get(key):
            raise ConfigError(f"dub.{name}.{key} is not set; set it in {WHERE}, see docs/guides/dub.md")
    found = {key: os.path.expanduser(str(value)) for key, value in entry.items() if value}
    if needs_python:
        if not os.path.isfile(found["python"]):
            raise ConfigError(f"dub.{name}.python does not exist: {found['python']}")
        if not os.path.isdir(found["model"]):
            raise ConfigError(f"dub.{name}.model is not a folder: {found['model']}")
    return found


def load_dub_config(engine, path=None):
    """The checked ``dub:`` settings for a run with ``engine``; raise ConfigError."""
    section = load_config(path).get("dub")
    if not isinstance(section, dict):
        raise ConfigError(f"the dub section is missing; add it to {WHERE}, see docs/guides/dub.md")
    unknown = set(section) - SECTION_KEYS
    if unknown:
        raise ConfigError(f"unknown keys under dub: {', '.join(sorted(map(str, unknown)))}")
    threads = section.get("threads", DEFAULT_THREADS)
    if isinstance(threads, bool) or not isinstance(threads, int) or threads < 1:
        raise ConfigError("dub.threads must be a whole number of 1 or more")
    settings = {
        "threads": threads,
        "engine": _entry(section, engine),
        "demucs": _entry(section, "demucs"),
        "whisper": {"model": "turbo", **_entry(section, "whisper", needs_python=False)},
        "similarity": None,
    }
    if not os.path.isfile(os.path.join(settings["demucs"]["model"], "htdemucs.yaml")):
        raise ConfigError("dub.demucs.model must hold htdemucs.yaml and its weights, see docs/guides/dub.md")
    chatterbox = section.get("chatterbox") or {}
    if isinstance(chatterbox, dict) and chatterbox.get("python") and chatterbox.get("model"):
        python, model = (os.path.expanduser(str(chatterbox[key])) for key in ("python", "model"))
        if os.path.isfile(python) and os.path.isfile(os.path.join(model, "ve.safetensors")):
            settings["similarity"] = {"python": python, "model": model}
    return settings


def low_priority():
    """The command prefix that runs a program at low CPU and disk priority."""
    prefix = []
    if shutil.which("nice"):
        prefix += ["nice", "-n", "19"]
    if shutil.which("ionice"):
        prefix += ["ionice", "-c3"]
    return prefix


def worker_env(threads):
    env = {
        **os.environ,
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "CUDA_DEVICE_ORDER": "PCI_BUS_ID",
        "PYTHONUNBUFFERED": "1",
    }
    for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        env[name] = str(threads)
    env.pop("PYTHONPATH", None)
    return env


def run_worker(script, python, job, work_dir, threads, step):
    """Run one worker with ``job``; only one heavy step runs on the computer at a time."""
    work_dir = Path(work_dir)
    job_file, log_file = work_dir / f"{step}_job.json", work_dir / f"{step}.log"
    job_file.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    owner = os.getuid() if hasattr(os, "getuid") else "user"
    lock = FileLock(str(Path(tempfile.gettempdir()) / f"yt-dub-{owner}.lock"))
    with lock, open(log_file, "w", encoding="utf-8") as log:
        print(f"[dub] {step} (log: {log_file})", file=sys.stderr, flush=True)
        done = subprocess.run(
            [*low_priority(), python, str(WORKER_DIR / script), str(job_file)],
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=worker_env(threads),
        )
    if done.returncode == 0:
        return
    text = log_file.read_text(encoding="utf-8", errors="replace")
    if done.returncode in (-9, 137) or any(mark in text.lower() for mark in OOM_MARKS):
        raise EngineError(
            f"{step}: out of memory. Close other programs that use the graphics card or memory and run "
            f"the same command again; finished work is kept (log: {log_file})"
        )
    lines = [line for line in text.splitlines() if line.strip()]
    raise EngineError(f"{step} failed: {lines[-1] if lines else 'no message'} (log: {log_file})")
