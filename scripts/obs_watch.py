#!/usr/bin/env python3
"""Sound an alarm the moment OBS loses the screen capture, while you still can refilm.

On Linux, OBS reads the screen through PipeWire. When the monitor drops, even for a
few seconds, the stream ends in an error and never comes back: OBS keeps recording
the last frame and shows no warning. The OBS log says so, so this tool follows it.

The alarm is a critical desktop notification and a sound, repeated while the
recording runs on a dead capture. It also fires at the next Recording Start, since
the capture stays dead between recordings until OBS reopens it.

Examples:
  python scripts/obs_watch.py
  python scripts/obs_watch.py --check --json
  python scripts/obs_watch.py --check --log "2026-10-31 14-25-28.txt"

Exit codes: 0 no lost capture, 1 --check found one, 2 usage error.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common.errors import report_error  # noqa: E402
from common.exit_codes import EXIT_ATTENTION, EXIT_OK, EXIT_USAGE  # noqa: E402
from common.summary import summary_fields  # noqa: E402

DEFAULT_LOG_DIR = Path.home() / ".config" / "obs-studio" / "logs"
DEFAULT_SOUND = Path("/usr/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga")
DEFAULT_REPEAT_S = 20.0
POLL_S = 1.0

STREAM_LINE = re.compile(r'^(?P<time>[\d:.]+): \[pipewire\] Stream (?P<stream>\S+) state: "(?P<state>\w+)"')
RECORD_LINE = re.compile(r"^(?P<time>[\d:.]+): ==== Recording (?P<what>Start|Stop) =")


class Watcher:
    """The state of the capture streams and the recording, read line by line from the log."""

    def __init__(self):
        self.broken = {}
        self.recording = False

    def feed(self, line):
        """Return an alert dict when this line means the recording lost, or has no, screen capture."""
        record = RECORD_LINE.match(line)
        if record:
            self.recording = record["what"] == "Start"
            if self.recording and self.broken:
                return {"time": record["time"][:8], "kind": "started_on_dead_capture"}
            return None
        stream = STREAM_LINE.match(line)
        if not stream:
            return None
        if stream["state"] != "error":
            if stream["state"] != "paused":
                self.broken.pop(stream["stream"], None)
            return None
        already_lost = bool(self.broken)
        self.broken[stream["stream"]] = stream["time"][:8]
        return None if already_lost else {"time": stream["time"][:8], "kind": "capture_lost"}


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="Alarm when OBS loses the screen capture; follows the OBS log.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--log-dir", default=str(DEFAULT_LOG_DIR), help="the OBS logs folder")
    parser.add_argument("--log", help="read this log file instead of the newest one (with --check)")
    parser.add_argument("--check", action="store_true", help="read the log once, report, and exit")
    parser.add_argument("--sound", default=str(DEFAULT_SOUND), help="the alarm sound file")
    parser.add_argument(
        "--repeat-s",
        type=float,
        default=DEFAULT_REPEAT_S,
        help=f"repeat the alarm this often while recording on a dead capture (default {DEFAULT_REPEAT_S:g})",
    )
    parser.add_argument("--json", action="store_true", help="print a machine-readable summary (with --check)")
    return parser.parse_args(argv)


def newest_log(log_dir):
    logs = [path for path in Path(log_dir).glob("*.txt") if path.is_file()]
    return max(logs, key=lambda path: path.stat().st_mtime) if logs else None


def check(path):
    """Return every alert in a finished log, in order."""
    watcher = Watcher()
    alerts = []
    with open(path, encoding="utf-8", errors="replace") as log:
        for line in log:
            alert = watcher.feed(line)
            if alert:
                alerts.append(alert)
    return alerts


def alarm(message, sound):
    """Notify and play the sound; a missing program must not stop the watch."""
    print(f"[alarm] {message}", flush=True)
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "-u", "critical", "OBS: screen capture lost", message], check=False)
    if shutil.which("pw-play") and Path(sound).is_file():
        subprocess.run(["pw-play", sound], check=False)


def alert_message(alert):
    if alert["kind"] == "capture_lost":
        return f"Screen capture lost at {alert['time']}. Reopen the capture in OBS, then record again."
    return f"Recording started at {alert['time']} on a dead screen capture. Stop, reopen the capture, start again."


def follow(args):
    """Follow the newest log until interrupted; a new log means OBS restarted, with a fresh state."""
    path = handle = None
    watcher = Watcher()
    catching_up = True
    last_alarm = 0.0
    while True:
        newest = newest_log(args.log_dir)
        if newest is not None and newest != path:
            if handle:
                handle.close()
            path, handle = newest, open(newest, encoding="utf-8", errors="replace")
            watcher = Watcher()
            print(f"watching {path}", flush=True)
        for line in iter(handle.readline, "") if handle else ():
            alert = watcher.feed(line)
            if alert and not catching_up:
                alarm(alert_message(alert), args.sound)
                last_alarm = time.monotonic()
        catching_up = False
        if watcher.recording and watcher.broken and time.monotonic() - last_alarm >= args.repeat_s:
            alarm("Still recording on a dead screen capture.", args.sound)
            last_alarm = time.monotonic()
        time.sleep(POLL_S)


def run_check(args):
    started = time.monotonic()
    path = Path(args.log) if args.log else newest_log(args.log_dir)
    if path is None or not path.is_file():
        raise FileNotFoundError(f"no OBS log found: {args.log or args.log_dir}")
    alerts = check(path)
    if args.json:
        print(json.dumps({"ok": True, "log": str(path), "alerts": alerts, **summary_fields(started)}))
    else:
        for alert in alerts:
            print(alert_message(alert))
        if not alerts:
            print(f"no lost capture in {path}")
    return EXIT_ATTENTION if alerts else EXIT_OK


def main(argv=None):
    args = parse_args(argv)
    try:
        if args.check:
            return run_check(args)
        if not Path(args.log_dir).is_dir():
            raise FileNotFoundError(f"no OBS logs folder: {args.log_dir}")
        follow(args)
    except OSError as error:
        return report_error(error, EXIT_USAGE, args.json)
    except KeyboardInterrupt:
        pass
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
