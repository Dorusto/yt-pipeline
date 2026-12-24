#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Make a voice track in another language from the subtitle, with a local cloned voice.

Steps, each kept and reused by the next run: split the subtitle into sentences
(``phrases.json``, which you may edit), separate the voice from the other sound
(Demucs), generate takes (Qwen3-TTS or Chatterbox), check them with Whisper, fit
the best one into its time, mix it over the background and put it under the
untouched picture. Everything runs on this computer.

Usage:
    yt dub --video FINAL.mp4 --srt NAME_EN.srt --voice reference.wav --out DIR
    yt dub --srt NAME_EN.srt --out DIR --phrases-only

Exit codes: 0 done; 1 done, but some phrases are late or not word-perfect;
2 usage, input or config error; 3 a step failed.
"""

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path

from common.config import ConfigError
from common.dub_engines import VOICE_ENGINES
from common.errors import report_error
from common.exit_codes import EXIT_ATTENTION, EXIT_OK, EXIT_RUNTIME, EXIT_USAGE
from common.ffmpeg_tools import probe_duration
from common.jsonio import load_json, write_json
from common.summary import summary_fields
from common.text import read_text

DEFAULT_TAKES = 2
EXTRA_TAKES = 3
LATE_S = 0.15
QWEN_LANGUAGES = {
    "zh": "Chinese", "en": "English", "ja": "Japanese", "ko": "Korean", "de": "German",
    "fr": "French", "ru": "Russian", "pt": "Portuguese", "es": "Spanish", "it": "Italian",
}
ISO_639_2 = {
    "zh": "zho", "en": "eng", "ja": "jpn", "ko": "kor", "de": "deu",
    "fr": "fra", "ru": "rus", "pt": "por", "es": "spa", "it": "ita",
}


class UsageError(RuntimeError):
    """A bad flag or input; nothing ran."""


def parse_clock(value):
    parts = value.split(":")
    if len(parts) > 3:
        raise ValueError(value)
    seconds = 0.0
    for part in parts:
        seconds = seconds * 60 + float(part)
    return seconds


def keep_range(value):
    """``START-END`` in seconds, ``mm:ss`` or ``h:mm:ss``."""
    try:
        start, end = (parse_clock(part) for part in value.split("-"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a START-END range: {value}") from None
    if not 0 <= start < end:
        raise argparse.ArgumentTypeError(f"the range must end after it starts: {value}")
    return start, end


def build_parser():
    parser = argparse.ArgumentParser(
        description="Make a voice track in another language from the subtitle, with a local cloned voice.",
        epilog="Example: yt dub --video FINAL.mp4 --srt NAME_EN.srt --voice reference.wav --out dub/",
    )
    parser.add_argument("--video", help="the finished video; its picture is copied, never re-encoded")
    parser.add_argument("--srt", required=True, help="the subtitle in the language to speak")
    parser.add_argument("--voice", help="a short, clean recording of the voice to clone (your own, or with consent)")
    parser.add_argument("--out", required=True, help="folder for the outputs, phrases.json and the work files")
    parser.add_argument("--language", default="en", help="language code of the subtitle (default: en)")
    parser.add_argument("--engine", choices=VOICE_ENGINES, default="qwen",
                        help="voice model (default: qwen; chatterbox speaks English only)")
    parser.add_argument("--keep", type=keep_range, nargs="+", action="extend", default=[], metavar="START-END",
                        help="keep the original sound here (a song, another speaker), e.g. 1:20-1:45")
    parser.add_argument("--takes", type=int, default=DEFAULT_TAKES,
                        help=f"takes per phrase (default: {DEFAULT_TAKES}; {EXTRA_TAKES} more for a phrase "
                             "with no word-perfect one)")
    parser.add_argument("--voice-lufs", type=float, default=-17.0,
                        help="loudness of the voice (default: -17; raise it, e.g. -15, next to a loud --keep song)")
    parser.add_argument("--phrases-only", action="store_true", help="write phrases.json and stop")
    parser.add_argument("--overwrite", action="store_true", help="replace the video and audio of an earlier run")
    parser.add_argument("--config", help="config file with the dub section (default: config.yaml)")
    parser.add_argument("--json", action="store_true", help="print a machine-readable summary")
    return parser


def load_phrases(srt, out, warnings):
    """The phrases of ``out/phrases.json``, split from the subtitle when there is none yet."""
    from common.dub_phrases import check_phrases, sentences_from_srt

    path = out / "phrases.json"
    if path.is_file():
        phrases = load_json(path)
        if srt.stat().st_mtime > path.stat().st_mtime:
            warnings.append(f"the subtitle is newer than {path}; delete that file to split it again")
    else:
        phrases = sentences_from_srt(read_text(srt, "subtitle", UsageError))
        if not phrases:
            raise UsageError(f"no subtitles found in {srt}")
        write_json(path, phrases)
    try:
        check_phrases(phrases)
    except ValueError as exc:
        raise UsageError(f"{path}: {exc}") from exc
    return phrases


def file_digest(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def take_files(takes_dir, key):
    """The finished takes of one phrase, by take number."""
    found = {}
    for path in takes_dir.glob(f"{key}_*.wav"):
        number = path.stem.rsplit("_", 1)[1]
        if number.isdigit():
            found[int(number)] = path
    return dict(sorted(found.items()))


class Takes:
    """The takes of one run: what exists, what is missing, what was heard."""

    def __init__(self, args, settings, work, phrases):
        self.args, self.settings, self.work = args, settings, work
        self.dir = work / "takes"
        self.dir.mkdir(exist_ok=True)
        base = [args.engine, settings["engine"]["model"], file_digest(args.voice), args.language]
        self.keys = [
            hashlib.sha256("\n".join([*base, phrase["text"]]).encode("utf-8")).hexdigest()[:16]
            for phrase in phrases
        ]
        self.phrases = phrases
        self.generated = 0

    def generate(self, wanted, step):
        """Make the missing takes; ``wanted`` maps a phrase index to its number of takes."""
        from common.dub_engines import run_worker

        items = {}
        for index, count in wanted.items():
            key, phrase = self.keys[index], self.phrases[index]
            existing = take_files(self.dir, key)
            tokens = int(14 * max(4, (phrase["end"] - phrase["start"]) * 1.6))
            number = 0
            while len(existing) < count:
                if number not in existing:
                    path = self.dir / f"{key}_{number}.wav"
                    existing[number] = path
                    item = items.setdefault(str(path), {
                        "text": phrase["text"], "out": str(path), "take": number,
                        "seed": 1000 * number + int(key[:6], 16), "max_tokens": tokens,
                    })
                    item["max_tokens"] = max(item["max_tokens"], tokens)
                number += 1
        if not items:
            return
        ordered = sorted(items.values(), key=lambda item: item["take"])
        job = {
            "model": self.settings["engine"]["model"], "voice": str(Path(self.args.voice).resolve()),
            "language": self.args.language, "language_name": QWEN_LANGUAGES[self.args.language],
            "threads": self.settings["threads"], "items": ordered,
        }
        run_worker(f"gen_{self.args.engine}.py", self.settings["engine"]["python"], job, self.work,
                   self.settings["threads"], step)
        self.generated += len(ordered)

    def measure(self, cache_name, script, python, extra, step):
        """Run a per-take measurement for the takes that are not in its cache yet."""
        from common.dub_engines import run_worker

        cache_path = self.work / cache_name
        cache = load_json(cache_path) or {}
        names = {path.stem: path for key in self.keys for path in take_files(self.dir, key).values()}
        missing = [{"name": name, "file": str(path)} for name, path in names.items() if name not in cache]
        if missing:
            fresh_path = self.work / f"{step}_result.json"
            fresh_path.unlink(missing_ok=True)
            job = {**extra, "items": missing, "out": str(fresh_path), "threads": self.settings["threads"]}
            try:
                run_worker(script, python, job, self.work, self.settings["threads"], step)
            finally:
                cache.update(load_json(fresh_path) or {})
                write_json(cache_path, cache)
        return cache

    def heard(self, step):
        cache = self.measure("asr.json", "check_whisper.py", sys.executable,
                             {"model": self.settings["whisper"]["model"], "language": self.args.language}, step)
        unheard = [name for key in self.keys for name in (p.stem for p in take_files(self.dir, key).values())
                   if name not in cache]
        if unheard:
            from common.dub_engines import EngineError
            raise EngineError(f"{step} returned nothing for {len(unheard)} takes")
        return cache

    def errors(self, index, heard):
        from common.dub_phrases import word_error

        text = self.phrases[index]["text"]
        return [word_error(text, heard[path.stem], self.args.language)
                for path in take_files(self.dir, self.keys[index]).values()]

    def rated(self, heard, similarity):
        from common.dub_phrases import word_error

        return [
            [{"name": path.stem, "path": path, "sim": similarity.get(path.stem, 0.0),
              "err": word_error(phrase["text"], heard[path.stem], self.args.language)}
             for path in take_files(self.dir, key).values()] if key else []
            for key, phrase in zip(self.keys, self.phrases)
        ]


def separate(video, settings, work):
    """``(original sound, first pass background, second pass background)``, separated once per video."""
    from common.dub_audio import BED_SR, ffmpeg
    from common.dub_engines import EngineError, run_worker

    original = work / "orig.wav"
    background = work / "sep" / "htdemucs" / "orig" / "no_vocals.wav"
    second = work / "sep2" / "htdemucs" / "no_vocals" / "no_vocals.wav"
    stamp_path = work / "source.json"
    stat = video.stat()
    stamp = {"video": str(video), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
    if load_json(stamp_path) == stamp and original.is_file() and background.is_file() and second.is_file():
        return original, background, second
    stamp_path.unlink(missing_ok=True)
    ffmpeg(["-i", str(video), "-map", "0:a:0", "-af", "aresample=async=1:first_pts=0", "-ac", "2",
            "-ar", str(BED_SR), str(original)], settings["threads"])
    job = {"audio": str(original), "out_dir": str(work / "sep"), "second_out_dir": str(work / "sep2"),
           "model": settings["demucs"]["model"], "threads": settings["threads"]}
    run_worker("separate.py", settings["demucs"]["python"], job, work, settings["threads"], "separate")
    for path in (background, second):
        if not path.is_file():
            raise EngineError(f"Demucs wrote no {path}")
    write_json(stamp_path, stamp)
    return original, background, second


def mux(video, mixed, video_out, audio_out, language, threads):
    """The new sound under the untouched picture, and the sound alone for a second track."""
    from common.dub_audio import ffmpeg

    part_video = video_out.with_name(video_out.stem + ".part.mp4")
    part_audio = audio_out.with_name(audio_out.stem + ".part.m4a")
    ffmpeg(["-i", str(video), "-i", str(mixed), "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac",
            "-b:a", "256k", "-metadata:s:a:0", f"language={ISO_639_2[language]}", "-movflags", "+faststart",
            str(part_video)], threads)
    ffmpeg(["-i", str(mixed), "-c:a", "aac", "-b:a", "256k", str(part_audio)], threads)
    os.replace(part_video, video_out)
    os.replace(part_audio, audio_out)


def make(args, out, video, phrases, video_out, audio_out, warnings):
    """Run the model steps and write the outputs; return the report."""
    from common import dub_audio
    from common.dub_engines import EngineError, load_dub_config

    voice = Path(args.voice)
    try:
        settings = load_dub_config(args.engine, args.config)
    except ConfigError as exc:
        raise UsageError(str(exc)) from exc
    duration = probe_duration(video)
    if not duration:
        raise UsageError(f"ffprobe cannot read {video}")
    if not dub_audio.has_rubberband():
        raise UsageError("this ffmpeg has no rubberband filter; install a build with librubberband")
    for number, phrase in enumerate(phrases, 1):
        if phrase["start"] >= duration:
            raise UsageError(f"phrase {number} starts after the video ends; is this the subtitle of this video?")
    keep = sorted(args.keep)
    voiced = [i for i, phrase in enumerate(phrases) if not dub_audio.in_keep(phrase, keep)]
    if not voiced:
        raise UsageError("every phrase lies inside a --keep range; there is nothing to say")
    work = out / "work"
    work.mkdir(exist_ok=True)

    original, background, second = separate(video, settings, work)

    takes = Takes(args, settings, work, phrases)
    takes.generate({i: args.takes for i in voiced}, "generate")
    voiced_keys = {takes.keys[i] for i in voiced}
    takes.keys = [key if key in voiced_keys else "" for key in takes.keys]
    heard = takes.heard("check")
    imperfect = {i: args.takes + EXTRA_TAKES for i in voiced if min(takes.errors(i, heard)) > 0}
    if imperfect:
        takes.generate(imperfect, "generate_more")
        heard = takes.heard("check_more")
    similarity = {}
    if settings["similarity"]:
        try:
            similarity = takes.measure(
                "similarity.json", "speaker_sim.py", settings["similarity"]["python"],
                {"model": settings["similarity"]["model"], "voice": str(voice.resolve())}, "similarity")
        except EngineError as exc:
            warnings.append(f"speaker similarity skipped: {exc}")

    print("[dub] fit and mix", file=sys.stderr, flush=True)
    track, rows = dub_audio.fit_voice(phrases, takes.rated(heard, similarity), duration, keep, work,
                                      settings["threads"])
    dub_audio.write_wav(work / "voice.wav", track)
    bed = dub_audio.blend_background(*(
        dub_audio.read_audio(path, settings["threads"], dub_audio.BED_SR, 2) for path in (background, second)))
    if keep:
        source = dub_audio.read_audio(original, settings["threads"], dub_audio.BED_SR, 2)
        bed = dub_audio.keep_original(bed, source, keep)
    dub_audio.write_wav(work / "bed.wav", bed, dub_audio.BED_SR)
    length = len(track) / dub_audio.SR
    dub_audio.mix(work / "voice.wav", work / "bed.wav", work / "mix.wav", length, settings["threads"],
                  args.voice_lufs)
    mux(video, work / "mix.wav", video_out, audio_out, args.language, settings["threads"])
    past_end = round(length - duration, 2) if length > duration + 0.05 else 0.0
    if past_end:
        warnings.append(f"the voice ends {past_end:.2f} s after the video; no words were cut")
    return {
        "engine": args.engine,
        "language": args.language,
        "voice_lufs": args.voice_lufs,
        "video": str(video_out),
        "audio": str(audio_out),
        "phrases": len(phrases),
        "voiced": len(rows),
        "kept_original": [i + 1 for i in range(len(phrases)) if i not in voiced],
        "takes_generated": takes.generated,
        "speaker_similarity": bool(similarity),
        "sped_up": [{"phrase": r["phrase"], "speed": r["speed"]} for r in rows if r["speed"] > 1.005],
        "late": [{"phrase": r["phrase"], "late_s": r["late_s"]} for r in rows if r["late_s"] > LATE_S],
        "over": [{"phrase": r["phrase"], "over_s": r["over_s"]} for r in rows if r["over_s"] > 0],
        "not_word_perfect": [{"phrase": r["phrase"], "err": r["err"], "text": r["text"], "heard": heard[r["take"]]}
                             for r in rows if r["err"] > 0],
        "past_end_s": past_end,
        "keep": keep,
        "rows": rows,
    }


def run(args, warnings):
    out = Path(args.out).expanduser().resolve()
    srt = Path(args.srt).expanduser().resolve()
    if not srt.is_file():
        raise UsageError(f"file not found: {srt}")
    if args.takes < 1:
        raise UsageError("--takes must be 1 or more")
    if not -70 <= args.voice_lufs <= -5:
        raise UsageError("--voice-lufs must be between -70 and -5")
    if args.language not in QWEN_LANGUAGES:
        raise UsageError(f"--language must be one of: {', '.join(sorted(QWEN_LANGUAGES))}")
    if args.engine == "chatterbox" and args.language != "en":
        raise UsageError("chatterbox speaks English only; use --engine qwen")
    if args.phrases_only:
        out.mkdir(parents=True, exist_ok=True)
        phrases = load_phrases(srt, out, warnings)
        return {"phrases": len(phrases), "phrases_file": str(out / "phrases.json")}
    for flag in ("video", "voice"):
        value = getattr(args, flag)
        if not value:
            raise UsageError(f"--{flag} is required (or use --phrases-only)")
        if not Path(value).expanduser().is_file():
            raise UsageError(f"file not found: {value}")
    video = Path(args.video).expanduser().resolve()
    args.voice = str(Path(args.voice).expanduser().resolve())
    video_out = out / f"{video.stem}-{args.language}.mp4"
    audio_out = out / f"{video.stem}-{args.language}_audio.m4a"
    for output in (video_out, audio_out):
        if output.resolve() in (video, srt, Path(args.voice)):
            raise UsageError(f"an output would replace an input: {output}; choose another --out")
    existing = [path for path in (video_out, audio_out) if os.path.lexists(path)]
    if existing and not args.overwrite:
        listed = "".join(f"\n  {path}" for path in existing)
        raise UsageError(f"these files already exist, nothing was written:{listed}\n"
                         "Add --overwrite to replace them.")
    out.mkdir(parents=True, exist_ok=True)
    phrases = load_phrases(srt, out, warnings)
    report = make(args, out, video, phrases, video_out, audio_out, warnings)
    write_json(out / "dub.json", {**report, "warnings": warnings})
    return report


def print_report(report, warnings):
    for warning in warnings:
        print(f"[warn] {warning}", file=sys.stderr)
    if "video" not in report:
        print(f"{report['phrases']} phrases in {report['phrases_file']}")
        return
    print(f"{report['voiced']} phrases spoken, {len(report['kept_original'])} kept original")
    print(f"sped up: {len(report['sped_up'])}; late: {[row['phrase'] for row in report['late']]}; "
          f"past the next start: {[row['phrase'] for row in report['over']]}")
    for row in report["not_word_perfect"]:
        print(f"not word-perfect, phrase {row['phrase']}: {row['text']} -> heard: {row['heard']}")
    print(f"video: {report['video']}\naudio: {report['audio']}")


def main(argv=None):
    started = time.monotonic()
    args = build_parser().parse_args(argv)
    warnings = []
    try:
        report = run(args, warnings)
    except UsageError as exc:
        return report_error(exc, EXIT_USAGE, args.json, **summary_fields(started))
    except (RuntimeError, OSError) as exc:
        return report_error(exc, EXIT_RUNTIME, args.json, **summary_fields(started))
    attention = any(report.get(key) for key in ("late", "over", "not_word_perfect", "past_end_s"))
    code = EXIT_ATTENTION if attention else EXIT_OK
    if args.json:
        print(json.dumps({"ok": True, "exit_code": code, **report, "warnings": warnings,
                          **summary_fields(started)}, ensure_ascii=False))
    else:
        print_report(report, warnings)
    return code


if __name__ == "__main__":
    sys.exit(main())
