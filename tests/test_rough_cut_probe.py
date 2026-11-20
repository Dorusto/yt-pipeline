import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import rough_cut  # noqa: E402


def test_probe_reads_the_strings_ffprobe_writes(tmp_path, monkeypatch):
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"x")
    payload = json.dumps({"format": {"duration": "3421.280000", "start_time": "0.040000"}})
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=payload))
    assert rough_cut.probe_media(media) == (3421.28, 0.04)
