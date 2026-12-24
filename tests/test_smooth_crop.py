import shutil
import subprocess

import numpy as np
import pytest

import shorts_generator as sg
from common.smooth_crop import DEAD_ZONE_PX, smooth_positions

FPS = 25.0
BAR_X = 960


def as_points(times, xs, offset=0.0):
    return [{"t_s": float(t) + offset, "x": int(round(x)), "y": 0} for t, x in zip(times, xs)]


def jitter_path(move=0.0, offset=0.0):
    """4 Hz samples over 12 s: +-10 px head jitter and a move of ``move`` px from 5 s to 7 s."""
    times = np.arange(0, 12.01, 0.25)
    jitter = 10 * np.sin(times * 2 * np.pi * 0.7)
    return as_points(times, 500 + move * np.clip((times - 5) / 2, 0, 1) + jitter, offset)


def test_head_jitter_around_a_still_speaker_gives_a_constant_crop():
    xs, ys = smooth_positions(jitter_path(), FPS)
    assert np.ptp(xs) == 0
    assert np.ptp(ys) == 0


def test_a_real_move_is_followed_smoothly_and_without_reversals():
    points = jitter_path(move=200)
    xs, _ = smooth_positions(points, FPS)
    raw = [point["x"] for point in points]
    speed = np.diff(xs) * FPS
    assert abs(xs[-1] - 700) <= DEAD_ZONE_PX
    assert np.abs(np.diff(speed)).max() < 5
    assert speed.min() > -1e-9
    assert xs.min() >= min(raw) - 1e-9
    assert xs.max() <= max(raw) + 1e-9


def test_a_later_segment_start_gives_the_same_movement():
    early, _ = smooth_positions(jitter_path(move=200), FPS, duration=12.0)
    late, _ = smooth_positions(jitter_path(move=200, offset=600.0), FPS, start=600.0, duration=12.0)
    assert np.allclose(early, late)


@pytest.mark.parametrize("duration", [0.0, 0.04, 0.5])
def test_short_clips_and_single_points(duration):
    xs, ys = smooth_positions([{"t_s": 3.0, "x": 77, "y": 5}], FPS, start=3.0, duration=duration)
    assert len(xs) == round(duration * FPS) + 1
    assert np.allclose(xs, 77)
    assert np.allclose(ys, 5)


def make_bar_video(path, seconds):
    """A 1920x1080 yuv420p video with one soft vertical bar centred on source column BAR_X."""
    columns = np.arange(1920)
    row = (16 + 200 * np.exp(-0.5 * ((columns - BAR_X) / 12.0) ** 2)).round().astype(np.uint8)
    frame = np.tile(row, (1080, 1)).tobytes() + bytes([128]) * (960 * 540 * 2)
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", "1920x1080", "-r", str(int(FPS)), "-i", "-",
            "-c:v", "ffv1", str(path),
        ],
        input=frame * int(seconds * FPS), check=True,
    )


def crop_positions(video, filtergraph, start, end, window_w, cell_h):
    """The source column of the crop's left edge in every rendered frame, read from the bar."""
    raw = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-ss", str(start), "-to", str(end), "-i", str(video),
            "-vf", filtergraph, "-fps_mode", "passthrough",
            "-f", "rawvideo", "-pix_fmt", "yuv420p", "-",
        ],
        check=True, capture_output=True,
    ).stdout
    frames = np.frombuffer(raw, np.uint8).reshape(-1, 608 * 1080 * 3 // 2)
    positions = []
    for frame in frames:
        row = frame[: 608 * 1080].reshape(1080, 608)[cell_h // 2].astype(float)
        weight = np.where(row > 24, row - 16, 0)
        centre = (weight * np.arange(608)).sum() / weight.sum()
        positions.append(BAR_X + 0.5 - (centre + 0.5) * window_w / 608)
    return np.array(positions)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
@pytest.mark.parametrize("layout", ["face", "split"])
def test_ffmpeg_follows_the_planned_path_frame_by_frame(tmp_path, layout):
    video = tmp_path / "bar.mkv"
    make_bar_video(video, 7)
    folder = tmp_path / "it's a, [test]; 1:2"
    folder.mkdir()
    commands = folder / "seg_crop.cmd"
    start, end = 1.0, 6.0
    record = {
        "crop_w": 608,
        "crop_h": 1080,
        "fps": FPS,
        "points": [
            {"t_s": t, "x": x, "y": 0}
            for t, x in [(1.0, 560), (2.0, 560), (3.5, 760), (4.0, 760), (6.0, 700)]
        ],
    }
    if layout == "face":
        window_w, cell_h, shift = 608, 1080, 0.0
        filtergraph = sg.crop_filter_from_path(record, start, end - start, commands)
    else:
        split = sg.split_settings({})
        cell_h = round(1080 * split["face_cell_frac"])
        window_w = round(round(1080 * split["face_h_frac"]) * 608 / cell_h)
        shift = 304 - window_w / 2
        filtergraph = sg.split_filter_from_path(record, split, start, end - start, commands)
    face_points = [{**point, "x": point["x"] + shift} for point in record["points"]]
    planned = np.rint(smooth_positions(face_points, FPS, start, end - start)[0])

    measured = crop_positions(video, filtergraph, start, end, window_w, cell_h)

    assert len(measured) >= (end - start) * FPS - 1
    planned = planned[: len(measured)]
    assert np.abs(measured - planned).max() < 1
    assert np.abs(np.diff(measured)).max() <= np.abs(np.diff(planned)).max() + 0.6
    slow = np.abs(np.diff(planned)) == 1
    assert slow.any()
    assert np.abs(np.diff(measured)[slow] - np.diff(planned)[slow]).max() < 0.6
    assert set(np.rint(planned) % 2) == {0, 1}
