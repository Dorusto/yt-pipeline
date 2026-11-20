import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import mode_b  # noqa: E402


def frames(values):
    return [(float(i), np.full((4, 4, 3), value, dtype=np.uint8)) for i, value in enumerate(values)]


def test_a_frozen_capture_is_all_identical_frames():
    assert mode_b.frozen_fraction(frames([10, 10, 10, 10])) == 1.0


def test_a_changing_screen_is_not_frozen():
    assert mode_b.frozen_fraction(frames([10, 40, 80, 120])) == 0.0
