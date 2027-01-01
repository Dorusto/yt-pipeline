#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Upload a publish kit, or one video without speech, to YouTube as private, through youtubeuploader.

Usage:
    python3 scripts/youtube_upload.py --kit DIR [--caption-language CODE] \
        [--playlist ID] [--category NUMBER] [--publish-at TIME] [--ai] [--dry-run] [--login] [--again] [--json]
    python3 scripts/youtube_upload.py --video FILE --title TEXT --description TEXT \
        [--playlist ID] [--category NUMBER] [--publish-at TIME] [--ai] [--dry-run] [--login] [--again] [--json]

The kit's ``studio.md`` is what goes up: title, description per language and
tags, with the video, the thumbnail and one subtitle. ``--video`` sends a video
that has no speech with only a title and a description. The upload is always
private and nobody is notified; no flag or config key changes that.
``--publish-at`` is the one way to publish: YouTube makes the private video
public at that time. The upload
itself is done by the external program youtubeuploader
(https://github.com/porjo/youtubeuploader), which is not bundled. No model is
called.
"""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from common.config import ConfigError, youtube_setting
from common.errors import report_error
from common.exit_codes import EXIT_OK, EXIT_RUNTIME, EXIT_USAGE
from common.jsonio import load_json, now_iso, write_json
from common.kit import (
    DESCRIPTION_MAX,
    KIT_TAGS_MAX,
    THUMBNAIL_MAX_BYTES,
    TITLE_MAX,
    UPLOAD_RECORD_NAME,
    read_studio_kit,
)
from common.language import clip_language, language_name

REPO_ROOT = Path(__file__).resolve().parents[1]
UPLOAD_META_NAME = "youtube_meta.json"
PRIVACY = "private"
DEFAULT_UPLOADER = "youtubeuploader"
VIDEO_ID_LINE = re.compile(r"Upload successful! Video ID: (\S+)")
LOGIN_LINES = ("Cached token is invalid", "Error opening URL", "authorization URL", "Visit the URL below")
BROWSER_OPENERS = ("xdg-open", "x-www-browser", "www-browser", "open")


class UploadError(RuntimeError):
    """Raised for a kit or setting that cannot be uploaded; nothing has run."""


def playlist_id(value):
    """The playlist ID in ``value``, an ID or a YouTube link; a title is refused, it could create a playlist."""
    match = re.search(r"[?&]list=([\w-]+)", value)
    found = match.group(1) if match else value
    if not re.fullmatch(r"[A-Za-z0-9_-]{12,}", found):
        raise argparse.ArgumentTypeError(f"not a playlist ID or link: {value}")
    return found


def category_id(value):
    if not re.fullmatch(r"[0-9]{1,2}", value):
        raise argparse.ArgumentTypeError(f"not a category number: {value}")
    return value


def publish_time(value):
    """A future ISO 8601 time with its offset; a time without one would be read as a guess."""
    try:
        moment = datetime.fromisoformat(re.sub(r"[Zz]$", "+00:00", value))
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an ISO 8601 time: {value}") from None
    if moment.tzinfo is None:
        raise argparse.ArgumentTypeError(f"add the offset, e.g. {value}+01:00")
    if moment <= datetime.now(timezone.utc):
        raise argparse.ArgumentTypeError(f"not in the future: {value}")
    return moment.isoformat(timespec="seconds")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="youtube_upload.py",
        description=(
            "Upload a publish kit, or one video without speech, to YouTube as a private video "
            "with youtubeuploader. Subscribers are not notified. Only one subtitle goes up per run."
        ),
        epilog=(
            "examples:\n"
            "  python3 scripts/youtube_upload.py --kit kit/ --dry-run\n"
            "  python3 scripts/youtube_upload.py --kit kit/ --login\n"
            "  python3 scripts/youtube_upload.py --video short.mp4 --title \"One minute of rain\" "
            "--description \"No talking, only rain.\" --dry-run\n"
            "setup: docs/guides/youtube-upload.md"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--kit", help="publish kit folder written by publish_kit.py")
    source.add_argument(
        "--video",
        help="video without speech, sent without a kit or a subtitle; needs --title and --description",
    )
    parser.add_argument("--title", help="with --video: the YouTube title")
    parser.add_argument("--description", help="with --video: the YouTube description")
    parser.add_argument(
        "--caption-language",
        dest="caption_language",
        help="with --kit: language code of the subtitle to upload (default: the clip's language)",
    )
    parser.add_argument(
        "--playlist",
        action="append",
        default=[],
        type=playlist_id,
        metavar="ID",
        help="existing playlist to add the video to, its ID or link (repeatable)",
    )
    parser.add_argument(
        "--category",
        type=category_id,
        metavar="NUMBER",
        help="YouTube category number, e.g. 27 Education, 28 Science & Technology (default: YouTube's own)",
    )
    parser.add_argument(
        "--publish-at",
        dest="publish_at",
        type=publish_time,
        metavar="TIME",
        help="schedule: YouTube makes the video public at this time, e.g. 2027-01-11T18:00:00+01:00",
    )
    parser.add_argument(
        "--ai",
        action="store_true",
        help='declare AI use: sets "Altered content" to yes',
    )
    parser.add_argument(
        "--uploader",
        help="youtubeuploader program (else YT_PIPELINE_YOUTUBE_UPLOADER, youtube.uploader, PATH)",
    )
    parser.add_argument(
        "--secrets",
        help="OAuth client JSON (else YT_PIPELINE_YOUTUBE_SECRETS or youtube.client_secrets)",
    )
    parser.add_argument(
        "--token",
        help="login token file (else YT_PIPELINE_YOUTUBE_TOKEN or youtube.token)",
    )
    parser.add_argument(
        "--login",
        action="store_true",
        help="allow youtubeuploader to open the browser for the Google login",
    )
    parser.add_argument(
        "--again",
        action="store_true",
        help="upload although the kit or video was already uploaded (makes a second video)",
    )
    parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help="check the input and print what would run; no network, no login",
    )
    parser.add_argument("--json", action="store_true", help="print a machine-readable summary")
    return parser


def read_kit(kit, caption_language=None):
    """Read and check the kit; return the metadata, the files to send and what stays by hand."""
    sheet = read_studio_kit(kit / "studio.md")
    if sheet is None:
        raise UploadError(f"not a publish kit (no studio.md): {kit}")
    publish = list(sheet["descriptions"])
    clip = sheet["clip"]
    if not publish or not clip:
        raise UploadError(f"studio.md has no description block or no default caption language: {kit}")
    main = publish[0]
    titles, descriptions = sheet["titles"], sheet["descriptions"]
    if not titles.get(main):
        raise UploadError("studio.md has no title block")
    if not descriptions[main]:
        raise UploadError("studio.md has an empty description")

    errors = []
    for language in publish:
        title = titles.get(language) or ""
        if len(title) > TITLE_MAX:
            errors.append(f"{language.upper()} title is {len(title)} characters, over the {TITLE_MAX} limit")
        if len(descriptions[language]) > DESCRIPTION_MAX:
            errors.append(
                f"{language.upper()} description is {len(descriptions[language])} characters, "
                f"over the {DESCRIPTION_MAX} limit"
            )
    tags_line = ", ".join(sheet["tags"])
    if len(tags_line) > KIT_TAGS_MAX:
        errors.append(f"tags line is {len(tags_line)} characters, over the {KIT_TAGS_MAX} limit")

    video = kit / sheet["upload"] if sheet["upload"] else None
    if video is None or not video.is_file():
        errors.append(f"video not found: {video or 'studio.md has no Upload line'}")
    thumbnail = kit / "thumbnail.jpg"
    if not thumbnail.is_file():
        thumbnail = None
    elif thumbnail.stat().st_size > THUMBNAIL_MAX_BYTES:
        errors.append(f"thumbnail is over the 2 MB limit: {thumbnail}")

    pattern = re.compile(re.escape(sheet["name"]) + r"_([A-Z]{2,3})\.srt")
    subtitles = {
        match.group(1).lower(): path
        for path in sorted(kit.iterdir())
        if (match := pattern.fullmatch(path.name))
    }
    wanted = (caption_language or clip).lower()
    if wanted not in subtitles:
        errors.append(
            f"no {wanted.upper()} subtitles in the kit (it has: "
            f"{', '.join(code.upper() for code in subtitles) or 'none'})"
        )
    if errors:
        raise UploadError("; ".join(errors))

    metadata = {
        "title": titles[main],
        "description": descriptions[main],
        "tags": sheet["tags"],
        "privacyStatus": PRIVACY,
        "language": clip,
    }
    localizations = {
        language: {"title": titles[language], "description": descriptions[language]}
        for language in publish
        if language != clip and titles.get(language)
    }
    if localizations:
        metadata["localizations"] = localizations
    warnings = [
        f"no {language_name(language)} title in studio.md: add its title and description in Studio"
        for language in publish
        if language != clip and not titles.get(language)
    ]
    return {
        "metadata": metadata,
        "video": video,
        "thumbnail": thumbnail,
        "caption": subtitles[wanted],
        "caption_language": wanted,
        "by_hand": {code: path for code, path in subtitles.items() if code != wanted},
        "warnings": warnings,
    }


def read_video(video, title, description):
    """The same plan as ``read_kit`` for one video without speech: no subtitle, no thumbnail, no tags."""
    if title is None or description is None:
        raise UploadError("--video needs --title and --description")
    title, description = title.strip(), description.strip()
    errors = [f"{flag} is empty" for flag, text in (("--title", title), ("--description", description)) if not text]
    if len(title) > TITLE_MAX:
        errors.append(f"title is {len(title)} characters, over the {TITLE_MAX} limit")
    if len(description) > DESCRIPTION_MAX:
        errors.append(f"description is {len(description)} characters, over the {DESCRIPTION_MAX} limit")
    if not video.is_file():
        errors.append(f"video not found: {video}")
    if errors:
        raise UploadError("; ".join(errors))
    language = clip_language()
    return {
        "metadata": {
            "title": title,
            "description": description,
            "privacyStatus": PRIVACY,
            "language": language,
        },
        "video": video,
        "thumbnail": None,
        "caption": None,
        "caption_language": language,
        "by_hand": {},
        "warnings": ["no thumbnail is sent with --video: YouTube picks a frame; change it in Studio"],
    }


def private_file(flag, key, cli_value, forbidden):
    """The secrets or token path, refused inside the repository, the kit or the video folder."""
    path = youtube_setting(key, cli_value)
    if path is None:
        return None
    path = Path(path).expanduser().resolve()
    for folder in forbidden:
        if path.is_relative_to(folder):
            raise UploadError(f"the {flag} file must be outside {folder}: {path}")
    return path


def missing_setting(flag, key, env):
    return f"no YouTube {key} file: pass {flag} FILE, set {env}, or set youtube.{key} in the config"


def build_command(uploader, meta_path, plan, secrets, token):
    command = [
        uploader,
        "-filename", str(plan["video"]),
        "-metaJSON", str(meta_path),
        "-privacy", PRIVACY,
        "-notify=false",
        "-language", plan["caption_language"],
    ]
    if plan["caption"]:
        command += ["-caption", str(plan["caption"])]
    if plan["thumbnail"]:
        command += ["-thumbnail", str(plan["thumbnail"])]
    command += ["-secrets", str(secrets or "<client-secrets>"), "-cache", str(token or "<token>"), "-quiet"]
    return command


def block_browsers(folder):
    """An environment in which youtubeuploader finds no program that opens a browser."""
    for name in BROWSER_OPENERS:
        stub = Path(folder) / name
        stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        stub.chmod(0o700)
    return {**os.environ, "PATH": f"{folder}{os.pathsep}{os.environ.get('PATH', '')}"}


def run_uploader(command, login, on_video_id):
    """Run youtubeuploader; return ``(returncode, output lines, stopped for a login)``."""
    lines = []
    with tempfile.TemporaryDirectory() as stubs:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            env=None if login else block_browsers(stubs),
        )
        try:
            for line in process.stdout:
                line = line.rstrip()
                if not login and any(marker in line for marker in LOGIN_LINES):
                    return None, lines, True
                lines.append(line)
                if line:
                    print(line, file=sys.stderr, flush=True)
                match = VIDEO_ID_LINE.search(line)
                if match:
                    on_video_id(match.group(1))
            return process.wait(), lines, False
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def upload_record(video_id, plan, output, succeeded):
    """What one upload sent and did not send, from what youtubeuploader printed."""
    # Playlists come last: a playlist line, or an error about one, means the thumbnail and caption went up.
    playlist_reached = any("to playlist" in line or "playlist ID" in line for line in output)
    thumbnail_sent = succeeded or playlist_reached or any(line.startswith("Uploading caption") for line in output)
    playlists = plan["metadata"].get("playlistIds", [])
    added = [name for name in playlists if succeeded or any(f"({name})" in line for line in output)]
    parts = [("video", plan["video"].name, True)]
    if plan["caption"]:
        parts.append(("caption", plan["caption"].name, succeeded or playlist_reached))
    if plan["thumbnail"]:
        parts.append(("thumbnail", plan["thumbnail"].name, thumbnail_sent))
    parts.extend((f"playlist {name}", name, name in added) for name in playlists)
    return {
        "video_id": video_id,
        "uploaded_at": now_iso(),
        "privacy": PRIVACY,
        "title": plan["metadata"]["title"],
        **({"publish_at": plan["metadata"]["publishAt"]} if "publishAt" in plan["metadata"] else {}),
        "sent": {part: name for part, name, sent in parts if sent},
        "not_sent": {part: name for part, name, sent in parts if not sent},
        "by_hand": [path.name for path in plan["by_hand"].values()],
    }


def by_hand_lines(plan):
    return [
        f"add by hand in Studio: {path.name} ({language_name(code)} subtitles)"
        for code, path in plan["by_hand"].items()
    ]


def main(argv=None):
    args = build_parser().parse_args(argv)
    started = time.monotonic()
    is_kit = args.video is None
    source = Path(args.kit if is_kit else args.video).expanduser().resolve()
    if is_kit:
        record_path, meta_path = source / UPLOAD_RECORD_NAME, source / UPLOAD_META_NAME
    else:
        record_path = Path(f"{source}.{UPLOAD_RECORD_NAME}")
        meta_path = Path(f"{source}.{UPLOAD_META_NAME}")
    try:
        if is_kit:
            if args.title is not None or args.description is not None:
                raise UploadError("--title and --description go with --video; a kit's come from studio.md")
            plan = read_kit(source, args.caption_language)
            if plan["thumbnail"] is None:
                plan["warnings"].append("no thumbnail.jpg in the kit: YouTube picks a frame; add the thumbnail in Studio")
            forbidden = [REPO_ROOT, source, source.parent, plan["video"].resolve().parent]
        else:
            if args.caption_language:
                raise UploadError("--caption-language goes with --kit; --video sends no subtitle")
            plan = read_video(source, args.title, args.description)
            forbidden = [REPO_ROOT, source.parent, Path(args.video).expanduser().parent.resolve()]
        if args.playlist:
            plan["metadata"]["playlistIds"] = list(dict.fromkeys(args.playlist))
        if args.category:
            plan["metadata"]["categoryId"] = args.category
        if args.publish_at:
            plan["metadata"]["publishAt"] = args.publish_at
        if args.ai:
            plan["metadata"]["containsSyntheticMedia"] = True
        secrets = private_file("--secrets", "client_secrets", args.secrets, forbidden)
        token = private_file("--token", "token", args.token, forbidden)
        uploader = youtube_setting("uploader", args.uploader) or DEFAULT_UPLOADER
        if secrets is not None and not secrets.is_file():
            raise UploadError(f"client secrets file not found: {secrets}")
        if token is not None and not token.parent.is_dir():
            raise UploadError(f"the folder of the token file does not exist: {token.parent}")

        warnings = list(plan["warnings"])
        previous = None
        if record_path.exists():
            previous = (load_json(record_path) or {}).get("video_id") or "unknown id"

        if not args.dry_run:
            if previous and not args.again:
                raise UploadError(
                    f"this {'kit' if is_kit else 'file'} was already uploaded (video {previous}, see {record_path}); "
                    "--again makes a second video"
                )
            if secrets is None:
                raise UploadError(missing_setting("--secrets", "client_secrets", "YT_PIPELINE_YOUTUBE_SECRETS"))
            if token is None:
                raise UploadError(missing_setting("--token", "token", "YT_PIPELINE_YOUTUBE_TOKEN"))
            if not token.is_file() and not args.login:
                raise UploadError(
                    f"not logged in yet (no token file {token}): run this tool once with --login, "
                    "which opens the browser for the Google login and then uploads"
                )
            found = shutil.which(uploader)
            if found is None:
                raise UploadError(
                    f"youtubeuploader not found ({uploader}): install it or pass --uploader, set "
                    "YT_PIPELINE_YOUTUBE_UPLOADER or youtube.uploader in the config"
                )
            uploader = found
        else:
            if previous:
                warnings.append(f"already uploaded as {previous}: a real run needs --again")
            if secrets is None:
                warnings.append(missing_setting("--secrets", "client_secrets", "YT_PIPELINE_YOUTUBE_SECRETS"))
            if token is None:
                warnings.append(missing_setting("--token", "token", "YT_PIPELINE_YOUTUBE_TOKEN"))
            elif not token.is_file():
                warnings.append("no token file yet: the first real run needs --login")
    except (UploadError, ConfigError, OSError) as exc:
        return report_error(exc, EXIT_USAGE, args.json)

    command = build_command(uploader, meta_path, plan, secrets, token)
    files = {
        "video": str(plan["video"]),
        "caption": str(plan["caption"]) if plan["caption"] else None,
        "thumbnail": str(plan["thumbnail"]) if plan["thumbnail"] else None,
    }
    summary = {
        "ok": True,
        "dry_run": args.dry_run,
        "privacy": PRIVACY,
        "command": command,
        "metadata": plan["metadata"],
        "files": files,
        "by_hand": [str(path) for path in plan["by_hand"].values()],
        "warnings": warnings,
    }
    for warning in warnings:
        print(f"[warn] {warning}", file=sys.stderr)

    if args.dry_run:
        if not args.json:
            print("dry run, nothing is uploaded")
            print(shlex.join(command))
            print(json.dumps(plan["metadata"], ensure_ascii=False, indent=2))
            print("files: " + ", ".join(path for path in files.values() if path))
    else:
        video_ids = []

        def remember(video_id):
            video_ids.append(video_id)
            write_json(record_path, upload_record(video_id, plan, [], False))

        try:
            write_json(meta_path, plan["metadata"])
            returncode, output, needs_login = run_uploader(command, args.login, remember)
            if video_ids:
                write_json(record_path, upload_record(video_ids[0], plan, output, returncode == 0))
            if token.is_file():
                token.chmod(0o600)
        except OSError as exc:
            uploaded = f"; the video IS on YouTube as private ({video_ids[0]})" if video_ids else ""
            return report_error(
                f"upload failed: {exc}{uploaded}", EXIT_RUNTIME, args.json,
                video_id=video_ids[0] if video_ids else None,
            )
        if needs_login:
            return report_error(
                "the login is missing or expired: run this tool again with --login",
                EXIT_USAGE, args.json,
            )
        if not video_ids:
            tail = " | ".join(line for line in output[-5:] if line)
            return report_error(
                f"youtubeuploader reported no video ID (exit {returncode}): {tail}. "
                "Check Studio before trying again.",
                EXIT_RUNTIME, args.json,
            )
        record = load_json(record_path)
        if returncode != 0:
            missing = ", ".join(
                part if part.endswith(name) else f"{part} {name}" for part, name in record["not_sent"].items())
            return report_error(
                f"the video IS on YouTube as private ({video_ids[0]}), but youtubeuploader then "
                f"failed (exit {returncode}); not sent: {missing or 'nothing known'}. Add it in Studio; "
                "another run would make a second video.",
                EXIT_RUNTIME, args.json, video_id=video_ids[0], not_sent=record["not_sent"],
            )
        summary.update(video_id=video_ids[0], record=str(record_path))
        if not args.json:
            scheduled = f", public at {args.publish_at}" if args.publish_at else ""
            print(f"uploaded as private{scheduled}: {video_ids[0]} (record: {record_path})")

    summary.update(wall_time_s=round(time.monotonic() - started, 3), llm_cost_usd=0.0)
    if args.json:
        print(json.dumps(summary))
    else:
        for line in by_hand_lines(plan):
            print(line)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
