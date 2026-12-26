# yt-pipeline

A plugin for a coding agent, first Claude Code, that takes a spoken clip from the raw
recording to a published video: rough cut, subtitles, titles, thumbnail, Shorts and a
private upload. The agent does the thinking, the tools do the work, and you choose
and approve.

It is for people who film themselves talking and already work with an agent. No model
key is needed: your agent answers the steps that need a model. OpenRouter or a local
model is an option in the config. Every step is a separate command you can run alone.

## What works today

| Part | Tools | Usable | What is missing |
|:---|:---|---:|:---|
| Subtitles and translation | `transcribe`, `correct_srt`, `translate_srt` | 80 % | a test on a clean computer |
| Talking-head cut | `mode_b`, `rough_cut`, `edit_select`, `chapters` | 60 % | better cuts on slow and unscripted talk |
| Finishing in FilmCraft | `loudness`, `colour`, `graphics`, `check_export` | 60 % | loudness on the open project, readable counters |
| Titles, description, publish kit | `publish`, `metadata`, `publish_kit` | 60 % | every claim checked against the subtitles |
| Thumbnail | `thumbnail`, `thumbnail_concepts` | 60 % | an automatic check of the picture |
| Shorts | `shorts_rank`, `shorts_generator`, `shorts_kit` | 60 % | steadier framing by default |
| Private upload to YouTube | `youtube_upload` | 60 % | use on a published clip |
| Voice track in another language | `dub` | 80 % | a test on a clean computer |
| Background removal | `matte` | 20 % | a check on a real clip |
| B-roll search in your own footage | planned | 0 % | the tool (#189) |
| Holiday director (frozen) | `recap`, `llm_director`, `render` | 20 % | a comparison with other tools (#190) |
| Web app (frozen) | `serve` | 40 % | the same comparison |

20 % for each of five checks passed: tests, accepted by the owner, used on a published
clip, no known fault, used on another computer. The checks per part: [docs/STATUS.md](docs/STATUS.md).

Missing something? [Vote with a thumbs up on the open issues](https://github.com/Dorusto/yt-pipeline/issues?q=is%3Aissue+is%3Aopen+sort%3Areactions-%2B1-desc).

## Install

```bash
git clone https://github.com/Dorusto/yt-pipeline && cd yt-pipeline
uv venv && uv pip install -r requirements.txt
```

Put `bin/yt` on your `PATH` ([docs/AGENT_SETUP.md](docs/AGENT_SETUP.md)), then in Claude Code:

```
/plugin install yt-director --marketplace Dorusto/yt-pipeline
/plugin install yt-publish --marketplace Dorusto/yt-pipeline
/plugin install yt-shorts --marketplace Dorusto/yt-pipeline
/plugin install yt-editor --marketplace Dorusto/yt-pipeline
/plugin install yt-admin --marketplace Dorusto/yt-pipeline
```

Then ask for what you need, for example "make a rough cut of the recordings in this
folder" or "prepare the publish kit for this video".

Install per OS — `ffmpeg` + `ffprobe` first: `sudo apt install ffmpeg` (Linux),
`brew install ffmpeg` (macOS), `winget install ffmpeg` (Windows, then reopen the
shell). Python 3.11+ and `uv` everywhere (`pip install uv`). On Windows run the
commands from PowerShell with `.venv\Scripts\python.exe`.

## Where to go next

- The holiday director, the web app and the phone flow: [docs/guides/user-guide.md](docs/guides/user-guide.md)
- Every tool, grouped, with flags and examples: [docs/guides/tools.md](docs/guides/tools.md)
- What it costs and how to support it: [docs/guides/user-guide.md](docs/guides/user-guide.md)
- Phone-only flow (Syncthing → inbox → serve → ntfy): [docs/guides/phone-flow.md](docs/guides/phone-flow.md)
- Run a pilot host for friends: [docs/guides/pilot-host.md](docs/guides/pilot-host.md)
- Use it from an AI agent (Claude Code or opencode): [docs/AGENT_SETUP.md](docs/AGENT_SETUP.md)
- Work on the code with an AI agent: [AGENTS.md](AGENTS.md) (shared by Claude Code, opencode and DeepSeek).
- What it can and cannot do yet: [docs/ROADMAP.md](docs/ROADMAP.md)

Licensed under [AGPL-3.0-or-later](LICENSE); third-party licences are listed in
[docs/licences.md](docs/licences.md) and [NOTICE.md](NOTICE.md). External
contributions need a signed CLA — see [CONTRIBUTING.md](CONTRIBUTING.md).
