#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Install, update and switch the OpenShorts version used by ``shorts_generator.py --engine openshorts``.

Usage:
    python3 scripts/openshorts_setup.py                 # install the newest version
    python3 scripts/openshorts_setup.py --status        # versions, and what is new upstream
    python3 scripts/openshorts_setup.py --update        # build the newest next to the current one
    python3 scripts/openshorts_setup.py --use candidate # switch after comparing the results
    python3 scripts/openshorts_setup.py --use previous  # go back

An update never replaces the version in use: it becomes the candidate, tried with
``shorts_generator.py --engine openshorts --engine-version candidate``. The checkout
and the state stay in ``~/.local/share/yt-pipeline/openshorts``.
"""

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import common  # noqa: F401
from common import openshorts
from common.errors import report_error
from common.exit_codes import EXIT_OK, EXIT_RUNTIME, EXIT_USAGE
from common.openshorts import OpenShortsError
from common.summary import summary_fields

DOCKERFILE = Path(__file__).resolve().parents[1] / "docker" / "openshorts" / "Dockerfile"
# Never part of the image: the separately licensed folder and what framing does not use.
LEFT_OUT = ("cloud", "dashboard", "tests", "remotion", "render-service", "screenshots", "docs", ".git")
BUILD_TIMEOUT_S = 3600


class SetupUsageError(OpenShortsError):
    """The request makes no sense in the current state; nothing ran."""


def git(*args, cwd=None):
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if done.returncode != 0:
        raise OpenShortsError(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def fetch_newest():
    """Clone or fetch the upstream repo and return its newest commit."""
    source = openshorts.home() / "source"
    if not source.is_dir():
        source.parent.mkdir(parents=True, exist_ok=True)
        git("clone", "--quiet", "--single-branch", "--no-checkout", openshorts.REPO_URL, str(source))
    git("fetch", "--quiet", "origin", "HEAD", cwd=source)
    return git("rev-parse", "FETCH_HEAD", cwd=source)


def changes_between(old, new):
    """Subjects of the upstream commits after ``old``, newest first."""
    if not old or old == new:
        return []
    return git("log", "--format=%h %cs %s", f"{old}..{new}", cwd=openshorts.home() / "source").splitlines()


def build(commit, log):
    """Build the image of one commit from a clean export of the checkout."""
    source, context = openshorts.home() / "source", openshorts.home() / "build"
    shutil.rmtree(context, ignore_errors=True)
    context.mkdir(parents=True)
    try:
        git("--work-tree", str(context), "checkout", "--quiet", "--force", commit, "--", ".", cwd=source)
        for name in LEFT_OUT:
            shutil.rmtree(context / name, ignore_errors=True)
        log(f"building {openshorts.image_for(commit)} (several minutes the first time)...")
        done = openshorts.docker(
            "build", "-f", str(DOCKERFILE), "-t", openshorts.image_for(commit), str(context), timeout=BUILD_TIMEOUT_S
        )
        build_log = openshorts.home() / "build.log"
        build_log.write_text(done.stdout + done.stderr, encoding="utf-8")
        # Docker without BuildKit can report success for an image it did not make.
        if done.returncode != 0 or not openshorts.has_image(commit):
            raise OpenShortsError(f"the image was not built (log: {build_log})")
    finally:
        shutil.rmtree(context, ignore_errors=True)


def install_or_update(state, log):
    newest = fetch_newest()
    if newest in (state.get("current"), state.get("candidate")) and openshorts.has_image(newest):
        return state, []
    changes = changes_between(state.get("current"), newest)
    build(newest, log)
    if state.get("current"):
        return {**state, "candidate": newest}, changes
    return {**state, "current": newest}, changes


def use(state, wanted):
    commit = state.get(wanted) if wanted in ("candidate", "previous") else wanted
    if not commit:
        raise SetupUsageError(f"there is no {wanted} version")
    if not openshorts.has_image(commit):
        raise SetupUsageError(f"the image {openshorts.image_for(commit)} is missing")
    if commit == state.get("current"):
        return state
    switched = {**state, "current": commit, "previous": state.get("current")}
    if switched.get("candidate") == commit:
        switched.pop("candidate")
    return switched


def build_parser():
    parser = argparse.ArgumentParser(
        description="Install, update and switch the OpenShorts version that frames the Shorts."
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--status", action="store_true", help="show the versions and what is new upstream")
    action.add_argument("--update", action="store_true", help="build the newest version as the candidate")
    action.add_argument("--rebuild", action="store_true", help="build the version in use again")
    action.add_argument("--use", metavar="VERSION", help="switch to candidate, previous or a built commit")
    parser.add_argument("--json", action="store_true", help="print a machine-readable summary")
    return parser


def main(argv=None):
    started = time.monotonic()
    args = build_parser().parse_args(argv)

    def log(message):
        if not args.json:
            print(message)

    try:
        state, changes = openshorts.read_state(), []
        if args.status:
            if state.get("current"):
                changes = changes_between(state["current"], fetch_newest())
        elif args.use:
            state = use(state, args.use)
            openshorts.save_versions(state)
        elif args.rebuild:
            if not state.get("current"):
                raise SetupUsageError("nothing is installed yet; run without --rebuild")
            build(state["current"], log)
        else:
            state, changes = install_or_update(state, log)
            openshorts.save_versions(state)
    except SetupUsageError as exc:
        return report_error(exc, EXIT_USAGE, args.json, **summary_fields(started))
    except OpenShortsError as exc:
        return report_error(exc, EXIT_RUNTIME, args.json, **summary_fields(started))

    for name in ("current", "candidate", "previous"):
        log(f"{name}: {state.get(name) or '-'}")
    if changes:
        log(f"new upstream since the version in use ({len(changes)}):")
        for line in changes:
            log(f"  {line}")
    if args.json:
        print(json.dumps({
            "ok": True, **{name: state.get(name) for name in ("current", "candidate", "previous")},
            "changes": changes, **summary_fields(started),
        }))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
