# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shared Whisper backend used by ``transcribe.py`` and ``subs_from_export.py``."""

import os
import shutil
import subprocess
from pathlib import Path

from common.language import clip_language
from common.wordlists import word_list
from common.config import load_config

MISSING_WHISPER = (
    "openai-whisper is not installed (pip install openai-whisper); "
    "use --backend mock for offline runs"
)
EXTRACTION_RATE = 16000
MOCK_MODEL = "tiny"
GPU_MODEL = "turbo"
CPU_ENGLISH_MODEL = "small"
CPU_NON_ENGLISH_MODEL = "medium"
WHISPER_MODEL_ENV = "YT_PIPELINE_WHISPER_MODEL"
BACKENDS = ("whisper", "mock")

MOCK_TEXT = word_list("ro", "mock_text")
MOCK_WORD_TIMES = tuple(tuple(word) for word in word_list("ro", "mock_words"))


class TranscribeRuntimeError(Exception):
    """Raised when transcription fails after it started (whisper, ffmpeg)."""


class TranscriberUsageError(Exception):
    """Raised when the backend choice is invalid (an unknown --backend)."""


class Transcriber:
    """Backend interface: transcribe a media file and return the Whisper result dict."""

    name = "base"
    device = "cpu"
    model_name = MOCK_MODEL

    def transcribe(self, media_path, language, condition_on_previous_text=True):
        raise NotImplementedError


class MockTranscriber(Transcriber):
    """Deterministic offline backend: any input returns the same short result."""

    name = "mock"
    device = "mock"

    def __init__(self, model=None):
        self.model_name = model or MOCK_MODEL

    def transcribe(self, media_path, language, condition_on_previous_text=True):
        spoken = clip_language(language)
        if word_list(spoken, "mock_words") is None:
            spoken = "en"
        text = word_list(spoken, "mock_text")
        words = [
            {"word": word, "start": start, "end": end, "probability": 0.9}
            for word, start, end in word_list(spoken, "mock_words")
        ]
        return {
            "text": text,
            "language": clip_language(language),
            "segments": [
                {"id": 0, "start": 0.0, "end": 4.2, "text": text, "words": words}
            ],
        }


def _cuda_available():
    try:
        import torch
    except ImportError:
        return False
    try:
        return bool(torch.cuda.is_available())
    except Exception:
        return False


def default_model(device, language):
    """The Whisper model for a device and language: turbo on GPU, medium/small on CPU."""
    if device == "cuda":
        return GPU_MODEL
    if language == "en":
        return CPU_ENGLISH_MODEL
    return CPU_NON_ENGLISH_MODEL


def resolve_model(cli_model=None, language="ro", device="cpu", config=None):
    """The Whisper model: --model, else the env var, else transcribe.model, else the default."""
    if cli_model:
        return cli_model
    from_env = os.environ.get(WHISPER_MODEL_ENV)
    if from_env:
        return from_env
    data = config if config is not None else load_config()
    section = data.get("transcribe")
    if isinstance(section, dict):
        value = section.get("model")
        if value:
            return value
    return default_model(device, language)


class WhisperTranscriber(Transcriber):
    """Real backend: one ``openai-whisper`` run with word timestamps."""

    name = "whisper"

    def __init__(self, model=None, language="ro"):
        try:
            import whisper
        except ImportError:
            raise TranscribeRuntimeError(MISSING_WHISPER)
        self._whisper = whisper
        self.device = "cuda" if _cuda_available() else "cpu"
        self.model_name = model or resolve_model(None, language, self.device)
        self.model = None

    def transcribe(self, media_path, language, condition_on_previous_text=True):
        if self.model is None:
            try:
                self.model = self._whisper.load_model(self.model_name, device=self.device)
            except Exception as exc:
                raise TranscribeRuntimeError(
                    f"failed to load Whisper model '{self.model_name}': {exc}"
                )
        language_arg = None if language in (None, "auto") else language
        try:
            return self.model.transcribe(
                str(media_path),
                language=language_arg,
                word_timestamps=True,
                verbose=False,
                condition_on_previous_text=condition_on_previous_text,
            )
        except Exception as exc:
            raise TranscribeRuntimeError(f"Whisper failed on '{media_path}': {exc}")


def make_transcriber(backend, model, language="ro"):
    if backend == "mock":
        return MockTranscriber(model)
    if backend == "whisper":
        return WhisperTranscriber(model, language)
    raise TranscriberUsageError(f"unknown --backend '{backend}'; use one of {', '.join(BACKENDS)}")


def ffmpeg_binary():
    return shutil.which("ffmpeg") or "ffmpeg"


def extract_audio(media_path, out_path):
    """Extract the media file's audio to a mono 16 kHz wav with ffmpeg."""
    command = [
        ffmpeg_binary(),
        "-y",
        "-v",
        "error",
        "-i",
        str(media_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(EXTRACTION_RATE),
        "-f",
        "wav",
        str(out_path),
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True)
    except OSError as exc:
        raise TranscribeRuntimeError(f"could not run ffmpeg: {exc}")
    if result.returncode != 0:
        tail = (result.stderr or "").strip().splitlines()
        detail = tail[-1] if tail else "unknown error"
        raise TranscribeRuntimeError(f"ffmpeg could not extract audio from {media_path}: {detail}")
    return Path(out_path)
