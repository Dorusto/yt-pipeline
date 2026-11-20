import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import obs_watch  # noqa: E402

START = "10:00:00.000: ==== Recording Start ===============================\n"
STOP = "10:30:00.000: ==== Recording Stop ================================\n"


def stream(time, name, state):
    return f'{time}: [pipewire] Stream {name} state: "{state}" (error: none)\n'


def feed(lines):
    watcher = obs_watch.Watcher()
    return [alert for alert in map(watcher.feed, lines) if alert]


def test_a_stream_error_during_a_recording_is_one_alert():
    alerts = feed(
        [
            START,
            stream("10:00:20.995", "0xa", "paused"),
            stream("10:00:21.209", "0xa", "error"),
            stream("10:00:21.300", "0xa", "error"),
        ]
    )
    assert alerts == [{"time": "10:00:21", "kind": "capture_lost"}]


def test_a_pause_that_recovers_is_no_alert():
    assert feed([START, stream("10:00:20.000", "0xa", "paused"), stream("10:00:30.000", "0xa", "streaming")]) == []


def test_the_next_recording_warns_while_the_capture_stays_dead():
    alerts = feed([START, stream("10:00:21.000", "0xa", "error"), STOP, START])
    assert [alert["kind"] for alert in alerts] == ["capture_lost", "started_on_dead_capture"]


def test_a_reopened_capture_clears_the_warning():
    alerts = feed([stream("09:59:00.000", "0xa", "error"), stream("09:59:30.000", "0xa", "streaming"), START])
    assert [alert["kind"] for alert in alerts] == ["capture_lost"]


def test_check_reports_a_lost_capture_and_exits_for_attention(tmp_path, capsys):
    log = tmp_path / "2026-01-01 10-00-00.txt"
    log.write_text(START + stream("10:00:21.000", "0xa", "error"), encoding="utf-8")
    assert obs_watch.main(["--check", "--log", str(log), "--json"]) == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary["alerts"][0]["time"] == "10:00:21"
    assert "wall_time_s" in summary


def test_check_on_a_clean_log_exits_zero(tmp_path, capsys):
    log = tmp_path / "2026-01-01 10-00-00.txt"
    log.write_text(START + STOP, encoding="utf-8")
    assert obs_watch.main(["--check", "--log-dir", str(tmp_path)]) == 0
    assert "no lost capture" in capsys.readouterr().out


def test_check_without_a_log_is_a_usage_error(tmp_path):
    assert obs_watch.main(["--check", "--log-dir", str(tmp_path)]) == 2
