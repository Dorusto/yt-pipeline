# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one place that talks to OpenShorts: which version is in use, and framing clips with it.

OpenShorts (MIT, https://github.com/mutonby/openshorts) runs in its own container,
without a network and with only the work folder mounted. Nothing of it is copied
into this repo. ``openshorts_setup.py`` installs and updates it.
"""

import json
import os
import subprocess
from pathlib import Path

IMAGE = "yt-openshorts"
REPO_URL = "https://github.com/mutonby/openshorts"
WORKER = Path(__file__).resolve().parents[2] / "docker" / "openshorts" / "worker.py"
FRAME_TIMEOUT_S = 1800
MAX_CPUS = 8


class OpenShortsError(RuntimeError):
    """OpenShorts is missing or failed; the message says what to do."""


def home():
    """The folder that holds the checkout and the state of the installed versions."""
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "yt-pipeline" / "openshorts"


def read_state():
    """``{"current", "previous", "candidate"}`` commits; empty when nothing is installed."""
    path = home() / "state.json"
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise OpenShortsError(f"cannot read {path}: {exc}") from exc


def save_versions(state):
    path = home() / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".tmp")
    partial.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.replace(partial, path)


def image_for(commit):
    return f"{IMAGE}:{commit[:12]}"


def docker(*args, timeout=60):
    """Run a docker command and return the finished process; a missing docker is a clear error."""
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError as exc:
        raise OpenShortsError("the openshorts engine needs Docker; install it or use --engine builtin") from exc
    except subprocess.TimeoutExpired as exc:
        raise OpenShortsError(f"docker {args[0]} did not finish in {timeout} s") from exc


def has_image(commit):
    return docker("image", "inspect", image_for(commit)).returncode == 0


def version_in_use(version=None):
    """The commit to run: ``version`` ("candidate" or a commit), else the current one."""
    state = read_state()
    commit = state.get("candidate") if version == "candidate" else version or state.get("current")
    if not commit:
        what = "no OpenShorts candidate" if version == "candidate" else "OpenShorts is not installed"
        raise OpenShortsError(f"{what}; run openshorts_setup.py, or use --engine builtin")
    if not has_image(commit):
        raise OpenShortsError(f"the image {image_for(commit)} is missing; run openshorts_setup.py --rebuild")
    return commit


def gpu_args():
    """The docker options for the NVIDIA card, or none when containers cannot reach it."""
    info = docker("info", "--format", "{{json .}}")
    try:
        details = json.loads(info.stdout or "{}")
    except ValueError:
        details = {}
    devices = [device.get("ID", "") for device in details.get("DiscoveredDevices") or []]
    if "nvidia.com/gpu=all" in devices:
        chosen = ["--device", "nvidia.com/gpu=all"]
    elif "nvidia" in (details.get("Runtimes") or {}):
        chosen = ["--gpus", "all"]
    else:
        return []
    return [*chosen, "-e", "NVIDIA_DRIVER_CAPABILITIES=compute,video,utility", "-e", "FFMPEG_ENCODER=nvenc"]


def frame_clips(clips, work_dir, version=None):
    """Frame ``clips`` (files inside ``work_dir``) as 9:16; returns ``(commit, results)``.

    A clip is ``{"source", "output", "words", "pro"}`` with file names relative to
    ``work_dir``. Any failure raises: there is no silent move to the built-in engine.
    """
    commit = version_in_use(version)
    work_dir = Path(work_dir).resolve()
    inside = [{**clip, "source": f"/work/{clip['source']}", "output": f"/work/{clip['output']}"} for clip in clips]
    job, result = work_dir / "openshorts_job.json", work_dir / "openshorts_result.json"
    job.write_text(json.dumps({"clips": inside}, ensure_ascii=False), encoding="utf-8")
    result.unlink(missing_ok=True)
    user = ["--user", f"{os.getuid()}:{os.getgid()}"] if hasattr(os, "getuid") else []
    done = docker(
        "run", "--rm", "--network", "none", "--cpus", str(min(MAX_CPUS, os.cpu_count() or 1)),
        *user, "-e", "USER=yt", "-e", "LOGNAME=yt", *gpu_args(),
        "-v", f"{work_dir}:/work", "-v", f"{WORKER}:/worker.py:ro",
        image_for(commit), "python", "/worker.py", f"/work/{job.name}", f"/work/{result.name}",
        timeout=FRAME_TIMEOUT_S,
    )
    (work_dir / "openshorts.log").write_text(done.stdout + done.stderr, encoding="utf-8")
    if done.returncode != 0 or not result.is_file():
        lines = [line for line in done.stderr.splitlines() if line.strip()]
        reason = lines[-1] if lines else "no message"
        raise OpenShortsError(f"OpenShorts failed: {reason} (log: {work_dir / 'openshorts.log'})")
    results = json.loads(result.read_text(encoding="utf-8"))["clips"]
    for clip in clips:
        if not (work_dir / clip["output"]).is_file():
            raise OpenShortsError(f"OpenShorts wrote no {clip['output']} (log: {work_dir / 'openshorts.log'})")
    return commit, results


def words_after_cuts(words, keep):
    """Move words onto the timeline left after the cuts; ``keep`` is ``[[start, end], ...]`` or None."""
    if not keep:
        return words
    moved, offset = [], 0.0
    for start, end in keep:
        for word in words:
            if start <= (word["start"] + word["end"]) / 2 < end:
                moved.append({
                    **word,
                    "start": offset + max(word["start"], start) - start,
                    "end": offset + min(word["end"], end) - start,
                })
        offset += end - start
    return moved
