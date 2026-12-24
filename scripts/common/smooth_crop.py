# SPDX-License-Identifier: AGPL-3.0-or-later
"""Smooth a moving crop path: a small dead zone, then a zero-phase ease.

``numpy`` is imported inside the functions so that ``--help`` works without it.
"""

DEAD_ZONE_PX = 15.0
EASE_S = 2.0


def dead_zone(values, width=DEAD_ZONE_PX):
    """Hold still until the input is more than ``width`` pixels away, then trail it by ``width``."""
    held = []
    current = float(values[0])
    for value in values:
        offset = float(value) - current
        if abs(offset) > width:
            current = float(value) - (width if offset > 0 else -width)
        held.append(current)
    return held


def ease(values, fps, seconds=EASE_S):
    """Average each frame with a centred Hann window; the ends are padded with their own value."""
    import numpy as np

    size = max(1, int(round(seconds * fps))) | 1
    window = np.hanning(size + 2)[1:-1]
    padded = np.pad(np.asarray(values, dtype=float), size // 2, mode="edge")
    return np.convolve(padded, window / window.sum(), mode="valid")


def smooth_positions(points, fps, start=0.0, duration=None):
    """One smoothed ``(xs, ys)`` position per output frame for reframe ``points``.

    ``start`` is the segment's timeline start, so frame 0 is at ``start``;
    ``duration`` defaults to the time of the last point.
    """
    import numpy as np

    times = [float(point["t_s"]) - start for point in points]
    if duration is None:
        duration = times[-1]
    frames = np.arange(max(1, int(round(duration * fps)) + 1)) / fps
    return tuple(
        ease(dead_zone(np.interp(frames, times, [float(point[key]) for point in points])), fps)
        for key in ("x", "y")
    )
