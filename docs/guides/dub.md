# A voice track in another language (`yt dub`)

`yt dub` takes the finished video and its subtitle in the other language and
writes a copy of the video with that language spoken by a cloned voice, plus the
audio alone for a second audio track in Studio. The picture is copied, never
re-encoded. There is no lip sync.

**Clone only your own voice, or a voice whose owner gave you written consent.
Tell viewers in the description that the voice is synthetic.**

**The voice and the audio never leave the computer.** Every model runs locally,
the workers run with `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1`, and the
tool downloads nothing: you download the models once with the commands below.

## What you need

- Linux with an NVIDIA card with 8 GB of video memory (the only setup it was
  made on). Speaker similarity runs on the CPU, separation on the card when
  4 GB of it are free, else on the CPU.
- ffmpeg with the `rubberband` filter (`ffmpeg -filters | grep rubberband`).
- The pipeline's own `.venv` (Whisper runs there).
- One separate Python environment per model, outside the repository: their
  dependencies do not fit together.

| Part | Licence, checked at the source on 2026-12-24 | Model download | Environment on disk |
|:---|:---|:---|:---|
| [Qwen3-TTS 12Hz 1.7B Base](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base) (default voice) | Apache-2.0 (model card and [code](https://github.com/QwenLM/Qwen3-TTS)) | 4.5 GB | about 6 GB, Python 3.12 |
| [Chatterbox](https://github.com/resemble-ai/chatterbox) (second voice, English only) | MIT (code and [model card](https://huggingface.co/ResembleAI/chatterbox)) | 3.2 GB | about 6 GB, Python 3.11 |
| [Demucs](https://github.com/facebookresearch/demucs) `htdemucs` (separation) | MIT (code; the repository states no separate licence for the weights) | 84 MB | about 6 GB with CUDA torch, less with CPU torch |
| [Whisper](https://github.com/openai/whisper) `turbo` (check) | MIT | 1.6 GB | the pipeline's `.venv` |

Chatterbox adds an inaudible watermark (Resemble AI's Perth) to everything it
generates. Its repository says that as of August 2026 it is no longer
maintained; the Demucs repository is archived. The versions below are pinned.

## Install

`<dub>` is any folder outside the repository. Install only the voice you want.

Qwen3-TTS (it also wants the `sox` program installed):

```bash
python3.12 -m venv <dub>/qwen-env
<dub>/qwen-env/bin/pip install qwen-tts==0.1.1
<dub>/qwen-env/bin/hf download Qwen/Qwen3-TTS-12Hz-1.7B-Base --local-dir <dub>/models/Qwen3-TTS-12Hz-1.7B-Base
```

Chatterbox:

```bash
python3.11 -m venv <dub>/chatterbox-env
<dub>/chatterbox-env/bin/pip install chatterbox-tts==0.1.7
<dub>/chatterbox-env/bin/hf download ResembleAI/chatterbox ve.safetensors t3_cfg.safetensors s3gen.safetensors tokenizer.json conds.pt --local-dir <dub>/models/chatterbox
```

Demucs (always needed):

```bash
python3.12 -m venv <dub>/demucs-env
<dub>/demucs-env/bin/pip install demucs==4.1.0 soundfile
mkdir -p <dub>/models/demucs
curl -L -o <dub>/models/demucs/955717e8-8726e21a.th https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/955717e8-8726e21a.th
printf "models: ['955717e8']\n" > <dub>/models/demucs/htdemucs.yaml
```

Whisper, once, from the repository folder:

```bash
.venv/bin/python -c "import whisper; whisper.load_model('turbo', device='cpu')"
```

## Config

In `config.yaml`:

```yaml
dub:
  threads: 4
  qwen:
    python: <dub>/qwen-env/bin/python
    model: <dub>/models/Qwen3-TTS-12Hz-1.7B-Base
  chatterbox:
    python: <dub>/chatterbox-env/bin/python
    model: <dub>/models/chatterbox
  demucs:
    python: <dub>/demucs-env/bin/python
    model: <dub>/models/demucs
  whisper:
    model: turbo
```

## Run

```bash
yt dub --video FINAL.mp4 --srt NAME_EN.srt --voice reference.wav --out <out>
```

`reference.wav` is a short, clean recording of the voice to clone.

1. **Phrases.** The subtitle is split into whole sentences with times and written
   to `<out>/phrases.json`. `--phrases-only` stops here. Edit the file to change
   what is said (spell out names and numbers the way they should sound); the next
   run uses it and generates only the changed phrases. Delete it to split the
   subtitle again.
2. **Separation.** Demucs takes the voice out, so music and effects stay. It
   runs twice: one pass leaves a faint copy of the original voice where there is
   no music. The first pass is used where it is louder than -40 dBFS (with 1 s
   around it), the second, cleaned one everywhere else.
3. **Takes.** `--takes` per phrase (default 2). `--engine chatterbox` uses the
   other voice.
4. **Check.** Whisper writes down what a listener hears. A phrase without a
   word-perfect take gets 3 more.
5. **Fit.** The best take, sped up at most 1.12 times, starting up to 0.25 s early
   into a pause. Words are never cut: a phrase that still does not fit runs late,
   and if the last one runs past the video, the audio is longer than the video.
6. **Mix.** The voice at -17 LUFS (`--voice-lufs`) over the background:
   `<name>-<language>.mp4`, `<name>-<language>_audio.m4a` and `dub.json`.

`--keep 1:20-1:45` (several allowed) keeps the original sound in a range, for a
song or another speaker; phrases whose middle lies in it are not spoken. A kept
song can be louder than the voice: raise the voice, e.g. `--voice-lufs -15`.

A run that stops can be started again with the same command: finished takes, the
checks and the separation are kept in `<out>/work`. An existing video or audio
output is replaced only with `--overwrite`.

Exit codes: `0` done; `1` done, but `dub.json` lists phrases that are late or not
word-perfect, so listen to them; `2` input or config error, nothing was
generated; `3` a step failed (the message names its log).

## Load on the computer

The heavy steps run one at a time, also across two `yt dub` runs, at low CPU and
disk priority with `dub.threads` threads. The graphics card holds one model at a
time (about 5 GB at most). Out of memory stops the run with a message; close
other programs that use the card and run it again.
