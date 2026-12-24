---
name: yt-dub
description: Make a voice track in another language from the finished video and its translated .srt, spoken by a local cloned voice (Qwen3-TTS or Chatterbox), with music and effects kept under it; writes a dubbed MP4 and the audio alone for a second Studio audio track. Use when the user wants to dub a clip, add an English audio track, or publish a clip with their own voice in another language. Trigger phrases - "dublează clipul", "fă pista audio în engleză", "pune voce în engleză pe clip", "dub this video", "add an English audio track".
compatibility: Run with the `yt` entry point on PATH. Needs ffmpeg with the rubberband filter, an NVIDIA GPU with 8 GB, and the model environments of docs/guides/dub.md set in the dub section of config.yaml.
---

# yt-dub

```bash
yt dub --video FINAL.mp4 --srt NAME_EN.srt --voice reference.wav --out <out>
yt dub --srt NAME_EN.srt --out <out> --phrases-only
```

Flags: `--language en`, `--engine qwen|chatterbox` (chatterbox: English only), `--keep START-END ...` (original sound there), `--takes N`, `--voice-lufs -17` (raise it next to a loud kept song), `--overwrite`, `--config FILE`, `--json`.

## Rules

- Clone only the user's own voice or one they have written consent for, and tell them to say in the description that the voice is synthetic.
- Install and download steps are in `docs/guides/dub.md`; the tool downloads nothing. Do not install or download without the user's yes.
- The run is long and uses the graphics card. Ask before starting it while another job uses the card.
- Offer `--phrases-only` first: the user can fix `phrases.json` before anything is generated.
- After a run, name the phrases in `late`, `over` and `not_word_perfect` so the user listens to them. Never add `--overwrite` on your own.

## Output

- `<out>/<name>-<language>.mp4`, `<out>/<name>-<language>_audio.m4a`, `<out>/dub.json`, `<out>/phrases.json`, work files in `<out>/work`.
- `--json` output: `{"ok": true, "exit_code": 0, "video": "...", "audio": "...", "phrases": 0, "voiced": 0, "kept_original": [], "takes_generated": 0, "speaker_similarity": false, "sped_up": [], "late": [], "over": [], "not_word_perfect": [], "past_end_s": 0.0, "keep": [], "rows": [], "warnings": [], "wall_time_s": 0.0, "llm_cost_usd": 0.0}`; with `--phrases-only`: `{"ok": true, "phrases": 0, "phrases_file": "..."}`.
- Exit `0` done, `1` done with phrases to listen to, `2` input or config error, `3` a step failed; a failure prints `[error]` and with `--json` `{"ok": false, "error": "...", "exit_code": N}`.
