# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fit the takes of ``dub.py`` into the subtitle times and mix them under the picture."""

import subprocess
import wave

import numpy as np

from common.dub_engines import EngineError, low_priority
from common.ffmpeg_tools import ffmpeg_path

SR = 48000
BED_SR = 44100
MAX_TEMPO = 1.12
BORROW_S = 0.25
VOICE_RMS = 0.12
VOICE_LUFS = -17.0
MUSIC_DBFS = -40.0
MUSIC_BLOCK_S = 0.25
MUSIC_MARGIN_S = 1.0
MUSIC_FADE_S = 0.4


def ffmpeg(args, threads, capture=False):
    done = subprocess.run(
        [*low_priority(), ffmpeg_path(), "-v", "error", "-nostdin", "-y", "-threads", str(threads), *args],
        capture_output=True,
    )
    if done.returncode != 0:
        lines = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise EngineError(f"ffmpeg failed: {lines[-1] if lines else 'no message'}")
    return done.stdout if capture else None


def has_rubberband():
    done = subprocess.run([ffmpeg_path(), "-hide_banner", "-filters"], capture_output=True, text=True)
    return " rubberband " in done.stdout


def read_audio(path, threads, rate=SR, channels=1):
    raw = ffmpeg(["-i", str(path), "-f", "f32le", "-ac", str(channels), "-ar", str(rate), "-"], threads, capture=True)
    samples = np.frombuffer(raw, dtype="<f4").astype(np.float64)
    return samples.reshape(-1, channels) if channels > 1 else samples


def write_wav(path, samples, rate=SR):
    data = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1 if data.ndim == 1 else data.shape[1])
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(data.tobytes())


def trim_silence(samples, rate=SR):
    """The take without the silence around it (30 ms kept before, 80 ms after); None when silent."""
    hop = int(rate * 0.01)
    levels = np.array([np.sqrt(np.mean(samples[i:i + hop] ** 2)) for i in range(0, len(samples) - hop, hop)])
    if not len(levels):
        return None
    loud = np.where(levels > max(levels.max() * 0.02, 1e-4))[0]
    if not len(loud):
        return None
    first = max(0, loud[0] * hop - int(0.03 * rate))
    return samples[first:min(len(samples), (loud[-1] + 1) * hop + int(0.08 * rate))]


def in_keep(phrase, keep):
    middle = (phrase["start"] + phrase["end"]) / 2
    return any(a <= middle <= b for a, b in keep)


def fit_voice(phrases, takes, duration, keep, work_dir, threads):
    """Place the best take of every phrase; return ``(voice track, one row per voiced phrase)``.

    ``takes[i]`` is ``[{"name", "path", "err", "sim"}]``. A take is never cut:
    it is sped up by at most ``MAX_TEMPO``, may start a little early into the
    pause before, and otherwise runs late, which the row reports. The track is
    longer than the video when the last words need it.
    """
    placed, rows, previous = [], [], 0.0
    for index, phrase in enumerate(phrases):
        if in_keep(phrase, keep):
            continue
        anchor, floor = phrase["start"], 0.0
        for a, b in keep:
            if a <= anchor < b:
                anchor = b
            if b <= anchor:
                floor = max(floor, b)
        limit = phrases[index + 1]["start"] if index + 1 < len(phrases) else duration
        limit = min([limit, *(a for a, _ in keep if a > anchor)]) - 0.04
        best = None
        for take in takes[index]:
            samples = trim_silence(read_audio(take["path"], threads))
            if samples is None:
                continue
            need = len(samples) / SR / max(0.05, limit - anchor)
            cost = (take["err"] * 8 + max(0, need - 1) * 4 + max(0, need - MAX_TEMPO) * 6
                    + max(0, 0.7 - need) * 2 - take["sim"])
            if best is None or cost < best[0]:
                best = (cost, take, samples)
        if best is None:
            raise EngineError(f"phrase {index + 1} has no take with sound: {phrase['text']}")
        _, take, samples = best
        natural = len(samples) / SR
        early = max(0.0, min(BORROW_S, anchor - previous - 0.08, anchor - floor)) if natural > limit - anchor else 0.0
        start = max(anchor - early, previous + 0.04, floor)
        tempo = min(MAX_TEMPO, max(1.0, natural / max(0.05, limit - start)))
        take_in, take_out = work_dir / "take_in.wav", work_dir / "take_out.wav"
        write_wav(take_in, samples)
        ffmpeg(["-i", str(take_in), "-af", f"rubberband=tempo={tempo:.4f}:pitchq=quality:formant=preserved,"
                f"aresample={SR}", "-ac", "1", str(take_out)], threads)
        spoken = read_audio(take_out, threads)
        audible = spoken[np.abs(spoken) > 0.01]
        if len(audible):
            spoken = spoken * (VOICE_RMS / np.sqrt(np.mean(audible ** 2)))
        fade = min(int(0.008 * SR), len(spoken) // 2)
        spoken[:fade] *= np.linspace(0, 1, fade)
        spoken[len(spoken) - fade:] *= np.linspace(1, 0, fade)
        previous = start + len(spoken) / SR
        placed.append((int(start * SR), spoken))
        rows.append({
            "phrase": index + 1, "take": take["name"], "start": round(start, 2), "end": round(previous, 2),
            "speed": round(tempo, 3), "late_s": round(max(0.0, start - phrase["start"]), 2),
            "over_s": round(max(0.0, previous - limit - 0.04), 2), "err": take["err"],
            "similarity": take["sim"], "text": phrase["text"],
        })
    length = max([int(duration * SR), *(at + len(spoken) for at, spoken in placed)])
    track = np.zeros(length)
    for at, spoken in placed:
        track[at:at + len(spoken)] += spoken
    return track, rows


def blend_background(first, second, rate=BED_SR):
    """The background to mix under the voice, from the two separation passes.

    The second pass has no rest of the original voice but is worse on music, so
    the first one is used where it is louder than ``MUSIC_DBFS`` (and
    ``MUSIC_MARGIN_S`` around that), the second everywhere else.
    """
    length = min(len(first), len(second))
    first, second = first[:length], second[:length]
    block = int(MUSIC_BLOCK_S * rate)
    threshold = 10 ** (MUSIC_DBFS / 20)
    loud = np.array([np.sqrt(np.mean(first[i:i + block] ** 2)) > threshold for i in range(0, length, block)])
    margin = round(MUSIC_MARGIN_S / MUSIC_BLOCK_S)
    near = np.array([loud[max(0, i - margin):i + margin + 1].any() for i in range(len(loud))])
    gain = np.repeat(near.astype(float), block)[:length]
    fade = int(MUSIC_FADE_S * rate)
    padded = np.pad(gain, (fade // 2, fade - 1 - fade // 2), mode="edge")
    total = np.concatenate(([0.0], np.cumsum(padded)))
    gain = np.clip((total[fade:] - total[:-fade]) / fade, 0.0, 1.0)[:, None]
    return first * gain + second * (1 - gain)


def keep_original(bed, original, keep, rate=BED_SR):
    """Put the original sound, voice included, back into the background inside the keep ranges."""
    length = min(len(bed), len(original))
    gain = np.zeros(length)
    for a, b in keep:
        gain[int(a * rate):int(b * rate)] = 1
    ramp = int(0.05 * rate)
    gain = np.convolve(gain, np.ones(ramp) / ramp, "same")[:length, None]
    return bed[:length] * (1 - gain) + original[:length] * gain


def mix(voice_wav, bed_wav, out_wav, length_s, threads, voice_lufs=VOICE_LUFS):
    """Voice at ``voice_lufs`` over the separated background."""
    ffmpeg(["-i", str(voice_wav), "-i", str(bed_wav), "-filter_complex",
            f"[0:a]acompressor=threshold=-24dB:ratio=2.5:attack=5:release=120,loudnorm=I={voice_lufs}:TP=-1.5:LRA=11,"
            "aresample=48000,aformat=channel_layouts=stereo[v];[1:a]aresample=48000,"
            "aformat=channel_layouts=stereo[m];[v][m]amix=inputs=2:normalize=0:duration=longest,"
            "alimiter=limit=0.84:level=0,apad[a]",
            "-map", "[a]", "-t", f"{length_s:.3f}", "-ar", "48000", str(out_wav)], threads)
