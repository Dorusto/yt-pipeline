"""youtube_upload.py: a publish kit goes up as private, through a fake youtubeuploader."""

import json
import socket
import stat
import sys

import pytest

import publish_kit
import youtube_upload
from common.config import ConfigError, load_config
from common.exit_codes import EXIT_OK, EXIT_RUNTIME, EXIT_USAGE

FAKE = """#!{python}
import json, sys
from pathlib import Path
here = Path(__file__).parent
(here / "args.json").write_text(json.dumps(sys.argv[1:]))
mode = (here / "mode").read_text() if (here / "mode").exists() else "ok"
args = dict(zip(sys.argv[1:], sys.argv[2:]))
if mode == "expired":
    print("Cached token is invalid (refresh token revoked or expired), re-authenticating...", flush=True)
    import time
    time.sleep(60)
print("Uploading file " + args["-filename"])
if mode == "no_video":
    sys.exit("error making YouTube API call: quotaExceeded")
print("\\nUpload successful! Video ID: abc123")
if "-thumbnail" in args:
    print("Uploading thumbnail " + args["-thumbnail"])
    if mode == "bad_thumbnail":
        sys.exit("error making YouTube API call: forbidden")
if "-caption" in args:
    print("Uploading caption " + args["-caption"])
if mode == "bad_caption":
    sys.exit("error inserting caption: forbidden")
for number, name in enumerate(json.loads(Path(args["-metaJSON"]).read_text()).get("playlistIds", [])):
    if mode == "bad_playlist" and number:
        sys.exit(f"error adding video to playlist: playlist ID {{name}} doesn't exist")
    print(f"Video added to playlist Some list ({{name}})")
"""

METADATA = {
    "titles": ["Titlu romanesc", "Alt titlu"],
    "titles_en": ["English title", "Other title"],
    "description_ro": "Descriere.\nDoua randuri.",
    "description_en": "Description.",
    "tags": ["unu", "doi words"],
    "pinned_comment": "Ce folosesti?",
}


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for name in ("UPLOADER", "SECRETS", "TOKEN"):
        monkeypatch.delenv(f"YT_PIPELINE_YOUTUBE_{name}", raising=False)
    config = tmp_path / "config.yaml"
    config.write_text("models: {vision: a}\nllm_budget_usd: 1\nllm_backend: mock\n", encoding="utf-8")
    monkeypatch.setenv("YT_CONFIG", str(config))

    def refuse(*args, **kwargs):
        pytest.fail("a test opened a socket")

    monkeypatch.setattr(socket, "socket", refuse)


@pytest.fixture
def setup(tmp_path):
    """A real kit written by publish_kit, a fake uploader and the login files."""
    project = tmp_path / "clip"
    video_folder = tmp_path / "video"
    private = tmp_path / "private"
    for folder in (project, video_folder, private):
        folder.mkdir()
    (project / "metadata.json").write_text(json.dumps(METADATA), encoding="utf-8")
    for code in ("RO", "EN"):
        (project / f"clip_{code}.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nx\n", encoding="utf-8")
    final = video_folder / "final.mp4"
    final.write_bytes(b"video")
    assert publish_kit.main(["--project", str(project), "--final-video", str(final)]) == EXIT_OK
    uploader = private / "youtubeuploader"
    uploader.write_text(FAKE.format(python=sys.executable), encoding="utf-8")
    uploader.chmod(uploader.stat().st_mode | stat.S_IXUSR)
    (private / "client.json").write_text("{}", encoding="utf-8")
    (private / "token.json").write_text("{}", encoding="utf-8")
    return {"kit": video_folder / "kit", "project": project, "final": final, "private": private}


def run(setup, capsys, *extra):
    private = setup["private"]
    argv = [
        "--kit", str(setup["kit"]),
        "--uploader", str(private / "youtubeuploader"),
        "--secrets", str(private / "client.json"),
        "--token", str(private / "token.json"),
        "--json",
    ]
    capsys.readouterr()
    code = youtube_upload.main(argv + list(extra))
    return code, json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def sent_args(setup):
    return json.loads((setup["private"] / "args.json").read_text(encoding="utf-8"))


def value_after(args, flag):
    return args[args.index(flag) + 1]


def record(setup):
    return json.loads((setup["kit"] / "youtube_upload.json").read_text(encoding="utf-8"))


def test_the_upload_is_always_private(setup, capsys):
    code, summary = run(setup, capsys)
    assert code == EXIT_OK and summary["video_id"] == "abc123"
    args = sent_args(setup)
    assert value_after(args, "-privacy") == "private"
    assert "-notify=false" in args
    meta = json.loads((setup["kit"] / "youtube_meta.json").read_text(encoding="utf-8"))
    assert meta["privacyStatus"] == "private"
    assert "publishAt" not in meta
    options = {option for action in youtube_upload.build_parser()._actions for option in action.option_strings}
    assert not options & {"--privacy", "--notify", "--public"}


@pytest.mark.parametrize("key", ["privacy", "publishAt", "notify"])
def test_no_config_key_changes_the_privacy(tmp_path, key):
    path = tmp_path / "bad.yaml"
    path.write_text(
        f"models: {{vision: a}}\nllm_budget_usd: 1\nllm_backend: mock\nyoutube: {{{key}: public}}\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="youtube keys"):
        load_config(path)


def test_the_kit_is_what_goes_up(setup, capsys):
    code, summary = run(setup, capsys)
    meta = summary["metadata"]
    assert meta["title"] == "Titlu romanesc"
    assert meta["description"] == "Descriere.\nDoua randuri."
    assert meta["language"] == "ro"
    assert meta["tags"] == ["unu", "doi words"]
    assert meta["localizations"] == {"en": {"title": "English title", "description": "Description."}}
    args = sent_args(setup)
    assert value_after(args, "-caption").endswith("clip_RO.srt")
    assert value_after(args, "-language") == "ro"
    assert value_after(args, "-filename") == str(setup["kit"] / "final.mp4")
    assert [path.rsplit("/", 1)[-1] for path in summary["by_hand"]] == ["clip_EN.srt"]
    assert record(setup)["by_hand"] == ["clip_EN.srt"]
    assert record(setup)["not_sent"] == {}


def test_an_edit_of_studio_md_is_uploaded(setup, capsys):
    sheet = setup["kit"] / "studio.md"
    sheet.write_text(sheet.read_text(encoding="utf-8").replace("```\nTitlu romanesc\n```", "```\nAles de mana\n```"), encoding="utf-8")
    assert run(setup, capsys, "--dry-run")[1]["metadata"]["title"] == "Ales de mana"


def test_the_caption_language_can_be_chosen(setup, capsys):
    code, summary = run(setup, capsys, "--caption-language", "en")
    args = sent_args(setup)
    assert value_after(args, "-caption").endswith("clip_EN.srt")
    assert value_after(args, "-language") == "en"
    assert summary["metadata"]["language"] == "ro"
    assert record(setup)["by_hand"] == ["clip_RO.srt"]


def test_dry_run_needs_no_binary_and_writes_nothing(setup, capsys, monkeypatch):
    monkeypatch.setattr(youtube_upload.subprocess, "Popen", lambda *a, **k: pytest.fail("ran"))
    before = sorted(setup["kit"].iterdir())
    capsys.readouterr()
    code = youtube_upload.main(["--kit", str(setup["kit"]), "--dry-run", "--json"])
    summary = json.loads(capsys.readouterr().out)
    assert code == EXIT_OK and summary["dry_run"] is True
    assert summary["command"][0] == "youtubeuploader"
    assert any("YT_PIPELINE_YOUTUBE_SECRETS" in warning for warning in summary["warnings"])
    assert summary["llm_cost_usd"] == 0.0 and "wall_time_s" in summary
    assert sorted(setup["kit"].iterdir()) == before


def test_a_too_long_title_is_refused_before_anything_runs(setup, capsys):
    sheet = setup["kit"] / "studio.md"
    sheet.write_text(sheet.read_text(encoding="utf-8").replace("```\nTitlu romanesc\n```", "```\n" + "a" * 101 + "\n```"), encoding="utf-8")
    code, error = run(setup, capsys)
    assert code == EXIT_USAGE and "101 characters" in error["error"]
    assert not (setup["private"] / "args.json").exists()


def test_no_token_stops_unless_login_is_given(setup, capsys):
    (setup["private"] / "token.json").unlink()
    code, error = run(setup, capsys)
    assert code == EXIT_USAGE and "--login" in error["error"]
    assert not (setup["private"] / "args.json").exists()
    assert run(setup, capsys, "--login")[0] == EXIT_OK


def test_an_expired_login_never_opens_a_browser(setup, capsys):
    (setup["private"] / "mode").write_text("expired")
    code, error = run(setup, capsys)
    assert code == EXIT_USAGE and "--login" in error["error"]
    assert not (setup["kit"] / "youtube_upload.json").exists()


@pytest.mark.parametrize("where", ["kit", "video", "repo"])
def test_login_files_inside_the_kit_video_folder_or_repo_are_refused(setup, capsys, where):
    folder = {"kit": setup["kit"], "video": setup["final"].parent, "repo": youtube_upload.REPO_ROOT}[where]
    code, error = run(setup, capsys, "--token", str(folder / "token.json"))
    assert code == EXIT_USAGE and "outside" in error["error"]


def test_a_second_upload_needs_again(setup, capsys):
    assert run(setup, capsys)[0] == EXIT_OK
    (setup["private"] / "args.json").unlink()
    code, error = run(setup, capsys)
    assert code == EXIT_USAGE and "abc123" in error["error"]
    assert not (setup["private"] / "args.json").exists()
    assert run(setup, capsys, "--again")[0] == EXIT_OK


def test_rebuilding_the_kit_keeps_the_record(setup, capsys):
    assert run(setup, capsys)[0] == EXIT_OK
    argv = ["--project", str(setup["project"]), "--final-video", str(setup["final"])]
    assert publish_kit.main(argv) == EXIT_OK
    assert record(setup)["video_id"] == "abc123"


@pytest.mark.parametrize(
    "mode, missing", [("bad_thumbnail", ["caption", "thumbnail"]), ("bad_caption", ["caption"])]
)
def test_a_failure_after_the_video_id_still_records_the_video(setup, capsys, mode, missing):
    from PIL import Image

    Image.new("RGB", (1280, 720)).save(setup["kit"] / "thumbnail.jpg")
    (setup["private"] / "mode").write_text(mode)
    code, error = run(setup, capsys)
    assert code == EXIT_RUNTIME
    assert "IS on YouTube as private" in error["error"] and error["video_id"] == "abc123"
    assert sorted(record(setup)["not_sent"]) == missing


def test_a_failure_without_a_video_id_writes_no_record(setup, capsys):
    (setup["private"] / "mode").write_text("no_video")
    code, error = run(setup, capsys)
    assert code == EXIT_RUNTIME and "quotaExceeded" in error["error"]
    assert not (setup["kit"] / "youtube_upload.json").exists()


def test_playlists_are_sent_as_ids(setup, capsys):
    link = "https://www.youtube.com/playlist?list=PLfirst_list-01&si=x"
    code, _ = run(setup, capsys, "--playlist", link, "--playlist", "PLsecond_list-02")
    meta = json.loads((setup["kit"] / "youtube_meta.json").read_text(encoding="utf-8"))
    assert code == EXIT_OK
    assert meta["playlistIds"] == ["PLfirst_list-01", "PLsecond_list-02"]
    assert "playlistTitles" not in meta and meta["privacyStatus"] == "private"
    assert record(setup)["sent"]["playlist PLfirst_list-01"] == "PLfirst_list-01"


def test_a_playlist_title_is_refused(setup, capsys):
    with pytest.raises(SystemExit):
        run(setup, capsys, "--playlist", "My travel videos")


def test_a_failed_playlist_is_the_only_part_reported_missing(setup, capsys):
    (setup["private"] / "mode").write_text("bad_playlist", encoding="utf-8")
    code, _ = run(setup, capsys, "--playlist", "PLfirst_list-01", "--playlist", "PLsecond_list-02")
    saved = record(setup)
    assert code == EXIT_RUNTIME
    assert list(saved["not_sent"]) == ["playlist PLsecond_list-02"]
    assert "caption" in saved["sent"] and "playlist PLfirst_list-01" in saved["sent"]


def test_a_kit_without_a_thumbnail_says_so(setup, capsys):
    _, summary = run(setup, capsys, "--dry-run")
    assert any("no thumbnail.jpg" in line for line in summary["warnings"])


def test_the_category_is_sent_only_when_given(setup, capsys):
    _, plain = run(setup, capsys, "--dry-run")
    _, chosen = run(setup, capsys, "--dry-run", "--category", "28")
    assert "categoryId" not in plain["metadata"]
    assert chosen["metadata"]["categoryId"] == "28"
    with pytest.raises(SystemExit):
        run(setup, capsys, "--dry-run", "--category", "Education")


TEXTS = ("--title", "One minute of rain", "--description", "No talking.\nOnly rain.")


def video_argv(setup, video, *extra):
    private = setup["private"]
    return [
        "--video", str(video),
        "--uploader", str(private / "youtubeuploader"),
        "--secrets", str(private / "client.json"),
        "--token", str(private / "token.json"),
        "--json", *extra,
    ]


def run_video(setup, capsys, video, *extra):
    capsys.readouterr()
    code = youtube_upload.main(video_argv(setup, video, *extra))
    return code, json.loads(capsys.readouterr().out.strip().splitlines()[-1])


@pytest.fixture
def short(tmp_path):
    folder = tmp_path / "shorts"
    folder.mkdir()
    video = folder / "rain.mp4"
    video.write_bytes(b"video")
    return video


def test_a_video_without_speech_goes_up_with_only_its_texts(setup, short, capsys):
    code, summary = run_video(setup, capsys, short, *TEXTS, "--category", "24", "--playlist", "PLfirst_list-01")
    assert code == EXIT_OK and summary["video_id"] == "abc123"
    args = sent_args(setup)
    assert "-caption" not in args and "-thumbnail" not in args
    assert value_after(args, "-filename") == str(short)
    assert value_after(args, "-privacy") == "private" and "-notify=false" in args
    assert value_after(args, "-language") == "ro"
    meta = json.loads((short.parent / "rain.mp4.youtube_meta.json").read_text(encoding="utf-8"))
    assert meta == {
        "title": "One minute of rain", "description": "No talking.\nOnly rain.", "privacyStatus": "private",
        "language": "ro", "playlistIds": ["PLfirst_list-01"], "categoryId": "24",
    }
    saved = json.loads((short.parent / "rain.mp4.youtube_upload.json").read_text(encoding="utf-8"))
    assert saved["sent"] == {"video": "rain.mp4", "playlist PLfirst_list-01": "PLfirst_list-01"}
    assert saved["not_sent"] == {}


def test_a_video_dry_run_shows_the_texts_and_writes_nothing(setup, short, capsys, monkeypatch):
    monkeypatch.setattr(youtube_upload.subprocess, "Popen", lambda *a, **k: pytest.fail("ran"))
    code, summary = run_video(setup, capsys, short, *TEXTS, "--dry-run")
    assert code == EXIT_OK and summary["metadata"]["title"] == "One minute of rain"
    assert summary["files"] == {"video": str(short), "caption": None, "thumbnail": None}
    assert "-caption" not in summary["command"]
    assert list(short.parent.iterdir()) == [short]


def test_two_videos_in_one_folder_do_not_block_each_other(setup, short, capsys):
    other = short.with_name("wind.mp4")
    other.write_bytes(b"video")
    assert run_video(setup, capsys, short, *TEXTS)[0] == EXIT_OK
    assert run_video(setup, capsys, other, *TEXTS)[0] == EXIT_OK
    code, error = run_video(setup, capsys, short, *TEXTS)
    assert code == EXIT_USAGE and "already uploaded" in error["error"]
    assert run_video(setup, capsys, short, *TEXTS, "--again")[0] == EXIT_OK


@pytest.mark.parametrize(
    "extra, message",
    [
        ((), "needs --title and --description"),
        (("--title", "a" * 101, "--description", "x"), "101 characters"),
        (("--title", "x", "--description", "a" * 5001), "5001 characters"),
        (("--title", " ", "--description", "x"), "--title is empty"),
        ((*TEXTS, "--caption-language", "en"), "--caption-language"),
    ],
)
def test_bad_video_input_is_refused_before_anything_runs(setup, short, capsys, extra, message):
    code, error = run_video(setup, capsys, short, *extra)
    assert code == EXIT_USAGE and message in error["error"]
    assert not (setup["private"] / "args.json").exists()


def test_video_and_kit_do_not_mix(setup, short, capsys):
    with pytest.raises(SystemExit):
        run_video(setup, capsys, short, *TEXTS, "--kit", str(setup["kit"]))
    code, error = run(setup, capsys, "--title", "Other")
    assert code == EXIT_USAGE and "studio.md" in error["error"]


def test_the_login_rules_hold_for_a_video(setup, short, capsys):
    for folder in (short.parent, youtube_upload.REPO_ROOT):
        code, error = run_video(setup, capsys, short, *TEXTS, "--token", str(folder / "token.json"))
        assert code == EXIT_USAGE and "outside" in error["error"]
    (setup["private"] / "token.json").unlink()
    code, error = run_video(setup, capsys, short, *TEXTS)
    assert code == EXIT_USAGE and "--login" in error["error"]
    assert not (setup["private"] / "args.json").exists()


def test_a_kit_without_subtitles_is_still_refused(setup, capsys):
    for path in setup["kit"].glob("*.srt"):
        path.unlink()
    code, error = run(setup, capsys)
    assert code == EXIT_USAGE and "subtitles" in error["error"]


def test_the_record_stays_true_without_a_caption(tmp_path):
    plan = {
        "video": tmp_path / "a.mp4", "thumbnail": tmp_path / "t.jpg", "caption": None, "by_hand": {},
        "metadata": {"title": "T", "playlistIds": ["PLfirst_list-01"]},
    }
    before = youtube_upload.upload_record("id", plan, ["Uploading thumbnail t.jpg"], False)
    assert sorted(before["not_sent"]) == ["playlist PLfirst_list-01", "thumbnail"]
    after = youtube_upload.upload_record("id", plan, ["error: playlist ID PLfirst_list-01 doesn't exist"], False)
    assert after["sent"] == {"video": "a.mp4", "thumbnail": "t.jpg"}


def test_publish_at_schedules_a_private_upload(setup, short, capsys):
    code, _ = run_video(setup, capsys, short, *TEXTS, "--publish-at", "2999-01-11T18:00+01:00")
    assert code == EXIT_OK
    assert value_after(sent_args(setup), "-privacy") == "private"
    meta = json.loads((short.parent / "rain.mp4.youtube_meta.json").read_text(encoding="utf-8"))
    assert meta["privacyStatus"] == "private" and meta["publishAt"] == "2999-01-11T18:00:00+01:00"
    saved = json.loads((short.parent / "rain.mp4.youtube_upload.json").read_text(encoding="utf-8"))
    assert saved["publish_at"] == "2999-01-11T18:00:00+01:00"


@pytest.mark.parametrize("value", ["tomorrow", "2999-01-11T18:00:00", "2020-01-01T18:00:00+01:00"])
def test_a_bad_publish_time_is_refused_before_anything_runs(setup, short, capsys, value):
    with pytest.raises(SystemExit) as stop:
        youtube_upload.main(video_argv(setup, short, *TEXTS, "--publish-at", value))
    assert stop.value.code == EXIT_USAGE
    assert not (setup["private"] / "args.json").exists()


def test_ai_use_is_declared_only_with_the_flag(setup, short, capsys):
    meta_file = short.parent / "rain.mp4.youtube_meta.json"
    run_video(setup, capsys, short, *TEXTS)
    assert "containsSyntheticMedia" not in json.loads(meta_file.read_text(encoding="utf-8"))
    code, _ = run_video(setup, capsys, short, *TEXTS, "--ai", "--again")
    assert code == EXIT_OK
    assert json.loads(meta_file.read_text(encoding="utf-8"))["containsSyntheticMedia"] is True

