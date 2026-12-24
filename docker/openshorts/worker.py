# SPDX-License-Identifier: AGPL-3.0-or-later
"""Runs inside the OpenShorts image: frame clips as 9:16 with its own functions.

``worker.py JOB RESULT``. JOB is ``{"clips": [{"source", "output", "words", "speech", "pro"}]}``;
``speech`` holds the measured word times that pause cuts must stay out of (empty when
there are none), in seconds of the clip like ``words``;
``pro`` is null or ``{"background": 0..1, "grade": bool, "cut_pauses": bool, "movement": bool}``
(the last two default to true). RESULT lists, per clip,
the layouts used and the stretches kept, in seconds of the source clip.
"""

import json
import os
import sys

sys.path.insert(0, "/app")

# Whisper can stretch a word over the pause next to it, so a cut gives way only this much.
MAX_SHIFT_S = 0.5
MIN_CUT_S = 0.15


def keep_words_out(silent, words):
    """Pull the edges of each ``(start, end)`` silence out of the words, at most ``MAX_SHIFT_S``.

    An end moves back to the first word start inside the silence, a start moves forward
    to the last word end inside it; what is left shorter than ``MIN_CUT_S`` is dropped.
    """
    if not words:
        return silent
    kept = []
    for a, b in silent:
        starts = [word["start"] for word in words if a <= word["start"] < b]
        ends = [word["end"] for word in words if a < word["end"] <= b]
        left = min(max(ends), a + MAX_SHIFT_S) if ends else a
        right = max(min(starts), b - MAX_SHIFT_S) if starts else b
        if right - left >= MIN_CUT_S:
            kept.append((left, right))
    return kept


def set_look(pro_mode, look):
    """Set how much light the background keeps and, without the grade, leave colours alone."""
    import numpy as np

    if not hasattr(pro_mode, "BACKGROUND_GAIN"):
        raise RuntimeError("this OpenShorts version has no background setting for pro mode")
    pro_mode.BACKGROUND_GAIN = float(look["background"])
    if not look["grade"]:
        ramp = np.arange(256, dtype=np.uint8)
        pro_mode.grade_lut = lambda: np.stack([ramp] * 3, axis=1).reshape(256, 1, 3)
        pro_mode.static_gain = lambda width, height: np.ones((height // 2, width // 2), np.float32)


def set_edit(pro_mode, look, speech=()):
    """Set the pause cuts and the framing changes; the shots stay, the background dimming needs them.

    With ``speech`` (word times) the cuts stay out of the words. OpenShorts adds its own
    air inside each silence it gets (0.13 s after its start, 0.10 s before its end).
    """
    import numpy as np

    if not look.get("cut_pauses", True):
        if not hasattr(pro_mode, "silences"):
            raise RuntimeError("this OpenShorts version has no way to keep the pauses in pro mode")
        pro_mode.silences = lambda *args, **kwargs: []
    elif speech:
        if not hasattr(pro_mode, "silences"):
            raise RuntimeError("this OpenShorts version has no way to keep pause cuts out of the words")
        # The module stays loaded between clips: wrap the original, never an earlier wrapper.
        measure = getattr(pro_mode.silences, "measure", pro_mode.silences)

        def silences(*args, **kwargs):
            return keep_words_out(measure(*args, **kwargs), speech)

        silences.measure = measure
        pro_mode.silences = silences
    if not look.get("movement", True):
        if not hasattr(pro_mode, "frame_matrix"):
            raise RuntimeError("this OpenShorts version has no way to keep the framing still in pro mode")
        pro_mode.frame_matrix = lambda *args, **kwargs: np.eye(2, 3, dtype=np.float32)


def frame(clip):
    import layout_ranges
    import main

    look = clip.get("pro")
    framed = clip["output"] + ".framed.mp4" if look else clip["output"]
    if not main.render_clip(clip["source"], framed, "vertical"):
        raise RuntimeError("OpenShorts could not frame the clip")
    ranges = layout_ranges.read(framed) or []
    if not look:
        return {"layouts": ranges, "keep": None, "pro": False}
    import pro_mode

    set_look(pro_mode, look)
    set_edit(pro_mode, look, clip.get("speech") or ())
    try:
        if not pro_mode.suggested(framed, ranges):
            raise pro_mode.NotApplicable("not one person talking to the camera")
        words = [{"w": word["word"], "s": word["start"], "e": word["end"]} for word in clip["words"]]
        done = pro_mode.render(framed, clip["output"], words, ranges)
    except pro_mode.NotApplicable as exc:
        os.replace(framed, clip["output"])
        return {"layouts": ranges, "keep": None, "pro": False, "note": str(exc)}
    os.remove(framed)
    return {"layouts": ranges, "keep": done["keep"], "pro": True}


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as handle:
        job = json.load(handle)
    results = [frame(clip) for clip in job["clips"]]
    with open(sys.argv[2], "w", encoding="utf-8") as handle:
        json.dump({"clips": results}, handle)
