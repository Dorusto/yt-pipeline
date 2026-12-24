#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Web app for recap workspaces, bound to the tailnet address only.

Usage:
    python scripts/serve.py --workspaces <workspaces>
    python scripts/serve.py --workspaces <workspaces> --inbox <inbox> --check --json

``--workspaces`` is a folder whose direct subfolders are project workspaces. The
Projects page lists, in descending folder-name order, every direct child
directory that holds at least one of ``.run.json``, ``recap_720p.mp4``,
``recap_720p_9x16.mp4``, ``recap_final.mp4``, ``shotlog.html``, ``explain.html`` or ``edit.json``, with a
running/failed/done status badge. Each project page has the Recap / Director / Shots
tabs (recap player, the director's cut in plain words, ``shotlog.html``) and a Re-edit form;
``/upload`` takes clips and photos from a phone browser into the inbox and
starts ``recap.py`` in the background. Only the finished artifacts (both recap formats, final, explain, shots) are ever
served, also from ``versions/vNNN/``; proxies, ``edit.json``, ``.run.json``,
``source/`` symlinks and every other file stay private. The address is a single host, never the wildcard, so
the server is reachable over the tailnet only. The tool writes inside a
workspace only ``.run.json``, ``run.log`` (with a start marker per run) and
``expectations.yaml`` (the Shots-tab review taps); the inbox receives uploads and is
never cleaned.
"""

import argparse
import http.server
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import yaml

from common.config import (
    owner_time,
    upkeep_percent,
    usd_to_eur,
    BRAND_OPTIONS,
    ConfigError,
    DEFAULT_BRAND_LOGO,
    DEFAULT_CREDIT_WARN_USD,
    WEB_FEATURES,
    brand_logo,
    consent_text,
    costs_db,
    credit_warn_usd,
    donation_links,
    inbox_path,
    load_config,
    music_library,
    no_costs_message,
    no_inbox_message,
    no_music_library_message,
    no_notebook_message,
    no_requests_message,
    no_storage_message,
    notebook_path,
    project_totals_url,
    requests_path,
    storage_gb,
    web_features,
)
from common.costs import compute_totals, connect as connect_ledger, list_entries
from common.brief_facts import FACT_LABELS, load_brief_facts, write_brief_facts
from common.decisions import used_shot_keys
from common.director import director_review
from common.excluded import exclude_name, include_name, is_excluded, load_excluded
from common.feedback import append_feedback, read_feedback
from common.jsonio import load_json, write_json
from common.media import clip_kind, earliest_creation_date, video_files
from common.notebook import notebook_ledger_path, notebook_lessons, notebook_waiting
from common.openrouter import key_info
from common.photos import is_photo, proxy_name
from common.edit_timeline import edit_summary as edit_summary_document
from common.runlog import RUN_MARKER, epoch_of, last_run_lines, last_run_start, spend_between
from common.sizes import BYTES_PER_GB, format_gb, format_size_short
from common.theme import THEME_CSS, PROGRESS_CSS
from common.pacing import estimate_all_good
from common.versions import list_versions, valid_version
from common.exit_codes import EXIT_OK, EXIT_ATTENTION, EXIT_USAGE, EXIT_RUNTIME
from common.errors import report_error
from common.llm import LLMError, read_ledger

TOOL = "scripts/serve.py"
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PORT = 8091
DEFAULT_MAX_UPLOAD_MB = 4096
DEFAULT_MAX_TOTAL_MB = 20480
UPLOAD_CHUNK = 65536
STORAGE_WARN_RATIO = 0.8
CREDIT_CACHE_SECONDS = 600
FAILURE_CACHE_SECONDS = 120
HTTP_TIMEOUT_SECONDS = 3
FEEDBACK_TIMEOUT_S = 180
META_TIMEOUT_S = 180
EDIT_DROP_TIMEOUT_S = 900
NOTEBOOK_TIMEOUT_S = 60
WILDCARD_BINDS = {"", "0.0.0.0", "::"}
FOLDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
BRIEF_MAX_CHARS = 4000
UPLOAD_EXTENSIONS = {
    ".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm",
    ".jpg", ".jpeg", ".heic", ".heif", ".png",
}
LENGTH_CHOICES = {"auto": None, "30s": 30, "60s": 60, "90s": 90, "3min": 180, "all": 0, "custom": None}
ORDER_CHOICES = {"auto": None, "chronological": "chronological", "best": "score"}
AMBIENT_CHOICES = {"auto", "6", "8", "12", "16", "20"}
DETECTED_ARTIFACTS = (
    ".run.json",
    "recap_720p.mp4",
    "recap_720p_9x16.mp4",
    "recap_final.mp4",
    "recap_final_9x16.mp4",
    "shotlog.html",
    "explain.html",
    "edit.json",
)
VERTICAL_PREVIEW = "recap_720p_9x16.mp4"
VERTICAL_FINAL = "recap_final_9x16.mp4"
FORMAT_CHOICES = {"auto": None, "16x9": "16x9", "9x16": "9x16", "both": "both"}
SERVED_FILES = (
    "recap_720p.mp4",
    VERTICAL_PREVIEW,
    "recap_final.mp4",
    VERTICAL_FINAL,
    "shotlog.html",
    "explain.html",
)
ARTIFACT_FEATURES = {
    "recap_720p.mp4": "recap",
    VERTICAL_PREVIEW: "recap",
    "recap_final.mp4": "recap",
    VERTICAL_FINAL: "recap",
    "explain.html": "why",
    "shotlog.html": "shots",
}
CONTENT_TYPES = {
    "recap_720p.mp4": "video/mp4",
    VERTICAL_PREVIEW: "video/mp4",
    "recap_final.mp4": "video/mp4",
    VERTICAL_FINAL: "video/mp4",
    "shotlog.html": "text/html; charset=utf-8",
    "explain.html": "text/html; charset=utf-8",
}
ARTIFACT_LABELS = (
    ("recap_720p.mp4", "recap"),
    (VERTICAL_PREVIEW, "vertical"),
    ("recap_final.mp4", "final"),
    (VERTICAL_FINAL, "final vertical"),
    ("explain.html", "why"),
    ("shotlog.html", "shots"),
)
TABS = (("recap", "Recap"), ("director", "Director"), ("files", "Files"), ("shots", "Shots"), ("cuts", "Cuts"), ("shorts", "Shorts"), ("debug", "Debug"))
TAB_KEYS = tuple(key for key, _ in TABS)
SHORTS_LAYOUT_POLICIES = ("auto", "on", "off")
SHORTS_LAYOUTS = ("face", "split")
SHORTS_CANDIDATES_FILE = "shorts_candidates.json"
MUSIC_EXTENSIONS = {".mp3", ".wav", ".m4a", ".flac", ".ogg"}
PROGRESS_RE = re.compile(r"^\[\s*(\d+)/\s*(\d+)\]\s+(\S+)\s+(\S+)")
STEP_SECONDS_RE = re.compile(r"(\d+(?:\.\d+)?)s\b")
LENGTH_MIN_S = 5
LENGTH_MAX_S = 3600
STATION_PLAIN_NAMES = {
    "proxy": "making proxies",
    "motion": "measuring camera motion",
    "quality": "checking quality",
    "describe": "describing shots (vision model)",
    "similarity": "finding look-alike shots",
    "index": "ranking shots",
    "router": "reading the brief",
    "music_pick": "choosing music",
    "llm_director": "editing (model)",
    "explain": "writing the explanation",
    "recap_meta": "writing the title and description",
    "render": "rendering 16:9",
    "render_vertical": "rendering 9:16",
}

BRAND_DIR = REPO_ROOT / "assets" / "brand"
SHOT_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,63}$")
THUMB_NAME_RE = re.compile(r"^(poster|shot-\d{1,4})\.jpg$")
EXPECTATION_KINDS = ("must_include", "wrong_label")
NOTE_MAX_CHARS = 200
EXPECTATIONS_FILE = "expectations.yaml"
CUT_REVIEW_FILE = "cut_review.yaml"
CUT_PREVIEW_DIR = "cut_previews"
CUT_ACTIONS = ("keep", "cut")
CUT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,63}$")
MODE_B_TOOL = "scripts/rough_cut.py"
REEDIT_FIELDS = (
    "brief", "length", "length_s", "order", "audio_clean", "format",
    "speed_ramp", "music", "ambient_under_music_db", "meta",
    "fact_place", "fact_when", "fact_who", "fact_occasion",
)
REQUESTS_MAX_CHARS = 2000
CONTACT_MAX_CHARS = 200
REQUEST_TYPES = ("Feedback", "Feature request")
BRIEF_HINTS = (
    ("The story or the best moment", "The best moment: "),
    ("Mood", "Mood: "),
    ("What to leave out", "Leave out: "),
)
BRIEF_PLACEHOLDER = (
    "For example:\n"
    "The best moment: the ride down the tree-lined lane\n"
    "Mood: calm start, energy at the end\n"
    "Leave out: the parking lot shots"
)
FACT_FIELD_SPECS = (
    ("place", FACT_LABELS["place"], "Lisbon, Portugal"),
    ("when", FACT_LABELS["when"], "April 2026"),
    ("who", FACT_LABELS["who"], "me and a friend"),
    ("occasion", FACT_LABELS["occasion"], "motorbike weekend"),
)


SHOTS_OVERLAY_STYLE = """
.badge.used{color:var(--accent)}
.why-out{font-size:.8rem;color:var(--danger);margin:2px 0 6px;overflow-wrap:anywhere}
.card.in-edit{outline:2px solid var(--accent)}
.shot-actions{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0 0}
.shot-actions button{min-height:44px;padding:0 10px;border-radius:999px;border:1px solid var(--line);
background:var(--surface);color:var(--text);font:inherit;font-size:.8rem;cursor:pointer}
.shot-actions button.on{background:var(--accent);color:var(--bg)}
"""

SHOTS_REVIEW_SCRIPT = """
(function(){var cards=[].slice.call(document.querySelectorAll('article.card'));
if(!cards.length)return;
function info(c){var r=c.querySelector('.range');if(!r)return null;var p=r.textContent.split(' \u00b7 ');if(p.length<3)return null;
return {clip:p[0].trim(),key:p[p.length-1].trim()};}
cards.forEach(function(c){var i=info(c);if(!i)return;var k=i.key;var b=c.querySelector('.badges');if(!b)return;
var wrap=document.createElement('div');wrap.className='shot-actions';
[['must_include','must be in'],['wrong_label','wrong label']].forEach(function(o){
var btn=document.createElement('button');btn.type='button';btn.textContent=o[1];
btn.addEventListener('click',function(){var body=new URLSearchParams();body.set('shot',k);body.set('kind',o[0]);
fetch(window.location.pathname.split('/shotlog.html')[0]+'/expectations',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:body.toString()}).then(function(res){if(res.ok)btn.classList.add('on');});});
wrap.appendChild(btn);});
b.parentNode.insertBefore(wrap,b.nextSibling);});})();
"""

CUTS_STYLE = """
.cut-row{border-top:1px solid var(--line);padding:12px 0}
.cut-row:last-child{border-bottom:1px solid var(--line)}
.cut-head{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline}
.cut-id{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--accent)}
.cut-reason{color:var(--text)}
.cut-meta{color:var(--muted);font-size:.85rem}
.cut-words{color:var(--muted);font-size:.9rem;margin:4px 0;overflow-wrap:anywhere}
.cut-actions{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0 0}
.cut-actions button{min-height:44px;padding:0 14px;border-radius:999px;border:1px solid var(--line);
background:var(--surface);color:var(--text);font:inherit;font-size:.85rem;cursor:pointer}
.cut-actions button.on{background:var(--accent);color:var(--bg)}
.cut-audio{margin-top:8px;width:100%}
@media (max-width:600px){.cut-head{display:block}.cut-meta{display:block;margin-top:2px}}
"""

CUTS_SCRIPT = """
(function(){var base=window.location.pathname.split('?')[0].replace(/\\/$/,'');
[].forEach.call(document.querySelectorAll('.cut-row'),function(row){var id=row.dataset.id;
[].forEach.call(row.querySelectorAll('.cut-actions button'),function(btn){
btn.addEventListener('click',function(){var body=new URLSearchParams();body.set('id',id);body.set('action',btn.dataset.action);
fetch(base+'/cut-review',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:body.toString()}).then(function(res){if(res.ok){[].forEach.call(row.querySelectorAll('.cut-actions button'),function(other){other.classList.remove('on');});btn.classList.add('on');}});});});});})();
"""

SHORTS_STYLE = """
.short-row{border-top:1px solid var(--line);padding:12px 0}
.short-row:last-child{border-bottom:1px solid var(--line)}
.short-head{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline}
.short-rank{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--accent)}
.short-reason{color:var(--text)}
.short-title{margin:4px 0 0}
.short-description{color:var(--text);margin:2px 0 0}
.short-meta{color:var(--muted);font-size:.85rem}
.short-chapter{color:var(--muted);font-size:.9rem;margin:4px 0}
.short-layout{display:flex;align-items:center;gap:8px;margin:6px 0 0}
.short-layout select{width:auto;min-width:120px}
"""

SHORTS_SCRIPT = """
(function(){var base=window.location.pathname.split('?')[0].replace(/\\/$/,'');
[].forEach.call(document.querySelectorAll('.short-row'),function(row){var rank=row.dataset.rank;
[].forEach.call(row.querySelectorAll('.short-layout select'),function(sel){
sel.addEventListener('change',function(){var body=new URLSearchParams();body.set('rank',rank);body.set('layout',sel.value);
fetch(base+'/shorts-candidates',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:body.toString()});});});});})();
"""

META_STYLE = """
.meta-box{border:1px solid var(--line);border-radius:var(--radius-l);padding:12px 14px;margin:0 0 14px;background:var(--surface)}
.meta-box h2{margin:0 0 8px;font-size:1.05rem}
.meta-field{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:baseline;padding:6px 0;border-top:1px solid var(--line)}
.meta-field:first-of-type{border-top:none}
.meta-label{color:var(--muted);font-size:.85rem;flex:1 1 auto}
.meta-value{color:var(--text);flex:1 1 100%;order:3;overflow-wrap:anywhere;white-space:pre-wrap}
.meta-field button.copy{min-height:44px;padding:0 12px;border-radius:999px;border:1px solid var(--line);
background:transparent;color:var(--text);font:inherit;font-size:.8rem;cursor:pointer}
.meta-rewrite{margin:8px 0 0;border-top:1px solid var(--line);padding-top:8px}
.meta-rewrite summary{cursor:pointer;font-weight:600}
.meta-rewrite form{display:grid;gap:8px;margin:8px 0 0}
.meta-cost{color:var(--muted);font-size:.85rem;margin:8px 0 0}
.fact-hint{color:var(--muted);font-size:.8rem}
"""


def is_mode_b(directory):
    """True when the workspace is a Mode B project: sessions.yaml or a rough_cut edit.json."""
    directory = Path(directory)
    if (directory / "sessions.yaml").is_file():
        return True
    try:
        document = json.loads((directory / "edit.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    meta = document.get("meta") if isinstance(document, dict) else None
    return isinstance(meta, dict) and meta.get("tool") == MODE_B_TOOL


def cut_decisions(directory):
    """The cut rows of a Mode B edit.json: rejected cuts plus kept-by-review keeps."""
    try:
        document = json.loads((Path(directory) / "edit.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = document.get("decisions") if isinstance(document, dict) else None
    result = []
    for row in rows or []:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        status = row.get("status")
        reason = row.get("reason")
        if status == "rejected" or (status == "used" and reason == "kept by review"):
            result.append({
                "id": str(row["id"]),
                "status": status,
                "reason": reason,
                "clip": row.get("clip"),
                "window_in_s": row.get("window_in_s"),
                "window_out_s": row.get("window_out_s"),
            })
    return result


def shorts_layout_default():
    """The config's ``shorts_layout`` policy, or ``auto`` when it is missing or invalid."""
    try:
        value = load_config().get("shorts_layout", "auto")
    except (ConfigError, OSError, ValueError):
        return "auto"
    if value is True:
        value = "on"
    elif value is False:
        value = "off"
    return value if value in SHORTS_LAYOUT_POLICIES else "auto"


def recap_meta_default():
    """The config's ``recap.meta`` policy as ``on``/``off``, or ``off`` when missing or invalid."""
    try:
        value = load_config().get("recap", {}).get("meta")
    except (ConfigError, OSError, ValueError):
        return "off"
    return "on" if value is True else "off"


def load_shorts_candidates(directory):
    """The candidate rows of a workspace's shorts_candidates.json, or an empty list."""
    try:
        document = json.loads((Path(directory) / SHORTS_CANDIDATES_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = document.get("candidates") if isinstance(document, dict) else None
    return [row for row in rows or [] if isinstance(row, dict)]


def shorts_layout_options(directory):
    """The layout values offered for a project: ``face`` only for a camera-only session."""
    try:
        document = json.loads((Path(directory) / "edit.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return SHORTS_LAYOUTS
    sources = document.get("sources") if isinstance(document, dict) else None
    if not isinstance(sources, list):
        return SHORTS_LAYOUTS
    video_names = [
        str(row.get("file") or "")
        for row in sources
        if isinstance(row, dict) and row.get("media_type") != "photo"
    ]
    if not video_names:
        return SHORTS_LAYOUTS
    if any(clip_kind(name) == "screen" for name in video_names):
        return SHORTS_LAYOUTS
    return ("face",)


def set_candidate_layout(path, rank, layout):
    """Rewrite one candidate's ``layout`` key atomically and return the document."""
    path = Path(path)
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError("shorts candidates must be a mapping")
    rows = document.get("candidates")
    if not isinstance(rows, list):
        raise ValueError("candidates must be a list")
    for row in rows:
        if isinstance(row, dict) and row.get("rank") == rank:
            row["layout"] = layout
    write_json(path, document)
    return document


USED_KEYS_RE = re.compile(
    r'<details class="shots-section"[^>]*data-verdict="used"[^>]*data-keys="([^"]*)"'
)


def _shotlog_used_keys(path):
    """The used keys recorded in a shotlog.html's used section, or None when it has none."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return None
    match = USED_KEYS_RE.search(text)
    if match is None:
        return None
    return {key for key in match.group(1).split(",") if key}


def _regenerate_shotlog(directory):
    """Rebuild the workspace shotlog.html with index.py; best effort, never raises."""
    command = [
        sys.executable,
        str(REPO_ROOT / "scripts" / "index.py"),
        "--workspace",
        str(directory),
        "--force",
        "--json",
    ]
    try:
        subprocess.run(command, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return


def shotlog_with_edit(path, directory):
    """The shotlog page with the review buttons, regenerated when the edit changed."""
    path = Path(path)
    used = used_shot_keys(load_json(Path(directory) / "edit.json"))
    recorded = _shotlog_used_keys(path)
    stale = bool(used) if recorded is None else recorded != used
    if stale:
        _regenerate_shotlog(directory)
    text = path.read_text(encoding="utf-8")
    addition = f"<style>{SHOTS_OVERLAY_STYLE}</style><script>{SHOTS_REVIEW_SCRIPT}</script>"
    if "</body>" in text:
        return text.replace("</body>", addition + "</body>", 1)
    return text + addition


class ServeRuntimeError(RuntimeError):
    """Raised when the preview server cannot bind."""


class ServeError(RuntimeError):
    """Raised when the server cannot start or the request is unacceptable."""


def feature_on(features, name):
    """True when the part is enabled; a missing set means every part is on."""
    return features is None or name in features


def build_parser():
    parser = argparse.ArgumentParser(
        prog="serve.py",
        usage=(
            "serve.py [-h] --workspaces WORKSPACES [--bind ADDR] [--port PORT]"
            " [--music-dir DIR] [--check] [--json]"
        ),
        description=(
            "Serve the recap projects in a workspaces folder over the tailnet"
            " (single bind address, tailnet-only)."
        ),
        epilog=(
            "examples:\n"
            "  python scripts/serve.py --workspaces <workspaces>\n"
            "  python scripts/serve.py --workspaces <workspaces> --inbox <inbox> --port 8091 --json\n"
            "  python scripts/serve.py --workspaces <workspaces> --inbox <inbox> --check --json\n"
            "  python scripts/serve.py --workspaces <workspaces> --inbox <inbox> --ledger <costs.db> --requests <requests.jsonl>\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--workspaces",
        required=True,
        help="folder whose direct subfolders are project workspaces",
    )
    parser.add_argument(
        "--bind",
        default=None,
        help="host address to bind (default: auto-detected primary IPv4)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"TCP port, 0 for an ephemeral port (default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--music-dir",
        default=None,
        help=(
            "folder of music tracks offered on the Upload page (or YT_PIPELINE_MUSIC_LIBRARY, "
            "or music.library in the config; no personal default)"
        ),
    )
    parser.add_argument(
        "--inbox",
        default=None,
        help=(
            "inbox the uploads land in (or YT_PIPELINE_INBOX, or inbox.path "
            "in the config; no personal default)"
        ),
    )
    parser.add_argument(
        "--max-upload-mb",
        type=int,
        default=DEFAULT_MAX_UPLOAD_MB,
        help=f"per-file upload size cap in MB (default: {DEFAULT_MAX_UPLOAD_MB})",
    )
    parser.add_argument(
        "--max-total-mb",
        type=int,
        default=DEFAULT_MAX_TOTAL_MB,
        help=f"whole-request upload size cap in MB (default: {DEFAULT_MAX_TOTAL_MB})",
    )
    parser.add_argument(
        "--ledger",
        default=None,
        help=(
            "costs ledger SQLite file (or YT_PIPELINE_COSTS_DB, or costs.path "
            "in the config; no personal default)"
        ),
    )
    parser.add_argument(
        "--requests",
        default=None,
        help=(
            "feedback/requests JSON-lines file (or YT_PIPELINE_REQUESTS, or "
            "requests.path in the config; no personal default)"
        ),
    )
    parser.add_argument(
        "--donation-url",
        default=None,
        help=(
            "optional donation link shown on the Costs page (or "
            "YT_PIPELINE_DONATION_URL, or costs.donation_links / costs.donation_url)"
        ),
    )
    parser.add_argument(
        "--features",
        default=None,
        help="comma-separated web parts to enable (or YT_PIPELINE_FEATURES, or "
             "web.features in the config; default: all of "
             "upload, recap, why, shots, shorts, costs, requests)",
    )
    parser.add_argument(
        "--consent-text",
        default=None,
        help="consent text shown with a required checkbox on the upload page "
             "(or YT_PIPELINE_CONSENT_TEXT, or web.consent_text in the config; "
             "no personal default)",
    )
    parser.add_argument(
        "--storage-gb",
        type=float,
        default=None,
        help="storage limit in GB shown on the Upload and Costs pages (or "
             "YT_PIPELINE_STORAGE_GB, or limits.storage_gb in the config; unset = no limit shown)",
    )
    parser.add_argument(
        "--project-totals-url",
        default=None,
        help="the owner instance's /costs.json URL; set on a friend's instance to mark it as one — "
             "its Costs page then shows only its own costs "
             "(or YT_PIPELINE_PROJECT_TOTALS_URL, or costs.project_totals_url in the config)",
    )
    parser.add_argument(
        "--brand-logo",
        default=None,
        help="logo mark shown in the top bar and used as the favicon "
             "(or YT_PIPELINE_BRAND_LOGO, or brand.logo in the config; default: option-1)",
    )
    parser.add_argument(
        "--notebook",
        default=None,
        help="instance notebook JSON file (or YT_PIPELINE_NOTEBOOK, or notebook.path "
             "in the config; no personal default)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help=(
            "validate the root and the bind, print the summary and exit; without a "
            "configured inbox it warns and still validates the root and the bind"
        ),
    )
    parser.add_argument("--json", action="store_true", help="print a machine-readable summary")
    return parser


def detect_bind():
    """Return this machine's primary IPv4 address, falling back to loopback."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def is_project(directory):
    """Return True when the folder holds at least one project marker file."""
    return any((Path(directory) / name).is_file() for name in DETECTED_ARTIFACTS)


def discover_projects(root):
    """Return the project folder names under ``root``, most recently worked on first."""
    root = Path(root)
    folders = [child for child in root.iterdir() if child.is_dir() and is_project(child)]

    def last_activity(folder):
        times = [
            (folder / name).stat().st_mtime
            for name in DETECTED_ARTIFACTS
            if (folder / name).is_file()
        ]
        return max(times, default=0.0)

    folders.sort(key=lambda folder: (last_activity(folder), folder.name), reverse=True)
    return [folder.name for folder in folders]


def existing_artifacts(directory):
    """Return the served artifact names present in ``directory``, in fixed order."""
    return [name for name in SERVED_FILES if (Path(directory) / name).is_file()]


def content_type_for(path):
    """The Content-Type for a served file: JPEG for thumbnails, else the allowlist."""
    path = Path(path)
    if path.suffix.lower() in (".jpg", ".jpeg"):
        return "image/jpeg"
    return CONTENT_TYPES.get(path.name, "application/octet-stream")


def project_date(directory):
    """The filming date of a project as ``YYYY-MM-DD``: the earliest creation_time in ingest.json."""
    return earliest_creation_date(directory) or ""


def read_run_pid(directory):
    """Return the pid from ``.run.json``, or None when it is absent or malformed."""
    path = Path(directory) / ".run.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    pid = data.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int):
        return None
    return pid


def pid_alive(pid):
    """True when ``pid`` is a live process; a finished child waiting to be reaped is not."""
    import psutil

    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def run_was_stopped(directory):
    """True when ``.run.json`` marks the run as stopped by the owner."""
    path = Path(directory) / ".run.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("stopped") is True


def run_is_ours(directory, pid):
    """True when ``pid`` is still the run recorded in ``.run.json``, not a reused pid.

    Compares the process start time recorded at spawn, or the command line when
    no start time was recorded; with neither, the pid cannot be trusted.
    """
    import psutil

    try:
        data = json.loads((Path(directory) / ".run.json").read_text(encoding="utf-8"))
        process = psutil.Process(pid)
        if not isinstance(data, dict):
            return False
        started = data.get("pid_started")
        if isinstance(started, (int, float)) and not isinstance(started, bool):
            return abs(process.create_time() - float(started)) < 2.0
        command = data.get("command")
        if isinstance(command, list) and command and all(isinstance(part, str) for part in command):
            return process.cmdline() == command
    except (OSError, ValueError, psutil.Error):
        return False
    return False


def _terminate_group(pid):
    """Terminate a run's whole process group: SIGTERM, wait up to 5 s, then SIGKILL."""
    try:
        pgid = os.getpgid(pid)
    except OSError:
        pgid = None
    kill = os.killpg if pgid is not None else os.kill
    target = pgid if pgid is not None else pid
    try:
        kill(target, signal.SIGTERM)
    except OSError:
        return
    deadline = time.time() + 5.0
    while time.time() < deadline:
        if not pid_alive(pid):
            return
        time.sleep(0.1)
    try:
        kill(target, signal.SIGKILL)
    except OSError:
        pass


def stop_run(workspace):
    """Stop the run recorded in ``.run.json`` and mark it stopped; False when nothing runs."""
    workspace = Path(workspace)
    pid = read_run_pid(workspace)
    if pid is None:
        return False
    if run_is_ours(workspace, pid):
        _terminate_group(pid)
    marker = workspace / ".run.json"
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data["stopped"] = True
    write_text_atomic(marker, json.dumps(data, indent=2) + "\n")
    return True


def run_report(directory):
    """What the latest run did: outcome, progress, the station running now and the error."""
    lines = last_run_lines(directory)
    report = {
        "outcome": None,
        "done": 0,
        "total": 0,
        "last": None,
        "failed_at": None,
        "error": None,
        "current": None,
        "current_step": 0,
        "elapsed": None,
        "steps": [],
        "started_at": None,
        "step_started_at": None,
    }
    for line in lines:
        match = PROGRESS_RE.match(line)
        if match:
            report["total"] = int(match.group(2))
            if match.group(4) == "start":
                report["current"] = match.group(3)
                report["current_step"] = int(match.group(1))
                continue
            seconds = STEP_SECONDS_RE.search(line[match.end():])
            report["steps"].append({
                "step": int(match.group(1)),
                "name": match.group(3),
                "seconds": float(seconds.group(1)) if seconds else None,
            })
            report["done"] = int(match.group(1))
            report["last"] = match.group(3)
            report["current"] = None
            report["current_step"] = 0
            if match.group(4) == "FAIL" and report["failed_at"] is None:
                report["failed_at"] = match.group(3)
            continue
        stripped = line.strip()
        if stripped.startswith("{") and '"scripts/recap.py"' in stripped:
            try:
                data = json.loads(stripped)
            except ValueError:
                continue
            if isinstance(data, dict):
                report["outcome"] = data.get("status")
    report["error"] = failure_text(lines)
    report["started_at"] = last_run_start(directory)
    report["cost_usd"] = spend_between(directory, report["started_at"]) if report["started_at"] else None
    if report["current"] is not None:
        report["elapsed"] = run_log_age(directory)
        if report["elapsed"] is not None:
            report["step_started_at"] = time.time() - report["elapsed"]
    return report


# The display rate from the config (costs.usd_to_eur); None shows dollars.
EUR_PER_USD = None


def format_cost(usd):
    """€1.234,56 (or $ without a rate): two decimals, a decimal comma; < €0,01 for a tiny spend."""
    if usd is None:
        return "?"
    symbol, value = ("\u20ac", usd * EUR_PER_USD) if EUR_PER_USD else ("$", usd)
    if 0 < abs(value) < 0.01:
        return f"< {symbol}0,01"
    text = f"{value:,.2f}".replace(",", " ").replace(".", ",").replace(" ", ".")
    return f"{symbol}{text}"


def tree_size_bytes(path):
    """Total size in bytes of every file under ``path``; 0 when it does not exist."""
    base = Path(path)
    if not base.exists():
        return 0
    total = 0
    for child in base.rglob("*"):
        try:
            if child.is_file():
                total += child.stat().st_size
        except OSError:
            continue
    return total


def storage_usage_bytes(root, inbox):
    """Bytes used by the workspaces and the inbox folders."""
    return tree_size_bytes(root) + (tree_size_bytes(inbox) if inbox else 0)


def storage_line(server):
    """The '34 GB of 100 GB used' line, or '' when no limit is set."""
    if server.storage_gb is None:
        return ""
    used = storage_usage_bytes(server.root, server.inbox)
    limit = server.storage_gb * BYTES_PER_GB
    ratio = used / limit if limit else 0.0
    if ratio >= STORAGE_WARN_RATIO:
        return (
            f'<p class="storage warn">{format_gb(used)} of '
            f"{server.storage_gb:g} GB used (almost full)</p>"
        )
    return f'<p class="storage">{format_gb(used)} of {server.storage_gb:g} GB used</p>'


def fetch_model_credit(api_key, timeout=HTTP_TIMEOUT_SECONDS, opener=None):
    """GET the OpenRouter key endpoint; return {"usage", "limit", "remaining"} or raise."""
    data = key_info(api_key, timeout=timeout, opener=opener)
    usage = float(data.get("usage") or 0.0)
    limit = data.get("limit")
    limit = float(limit) if limit is not None else None
    remaining = data.get("limit_remaining")
    if remaining is not None:
        remaining = float(remaining)
    elif limit is not None:
        remaining = limit - usage
    return {"usage": usage, "limit": limit, "remaining": remaining}


_credit_cache = {"at": 0.0, "value": None, "failed_at": float("-inf")}


def model_credit(api_key, now=None, timeout=HTTP_TIMEOUT_SECONDS, opener=None):
    """Cached OpenRouter credit info, or None when unknown (cached 10 minutes)."""
    now = time.monotonic() if now is None else now
    if _credit_cache["value"] is not None and now - _credit_cache["at"] < CREDIT_CACHE_SECONDS:
        return _credit_cache["value"]
    if _credit_cache["value"] is None and now - _credit_cache["failed_at"] < FAILURE_CACHE_SECONDS:
        return None
    if not api_key:
        return None
    try:
        value = fetch_model_credit(api_key, timeout=timeout, opener=opener)
    except (OSError, ValueError, KeyError):
        value = None
    _credit_cache["at"] = now
    _credit_cache["value"] = value
    _credit_cache["failed_at"] = now if value is None else float("-inf")
    return value


def credit_remaining(server):
    """Return ``(remaining, limit)`` from the cached OpenRouter credit, or None when unknown."""
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        return None
    credit = model_credit(api_key)
    if credit is None:
        return None
    limit = credit["limit"]
    if limit is None:
        return None
    remaining = credit["remaining"]
    if remaining is None:
        remaining = limit - credit["usage"]
    return remaining, limit


def credit_line(server):
    """The 'Model credit: ...' line, or '' when no OpenRouter key is set."""
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        return ""
    credit = model_credit(api_key)
    if credit is None:
        return '<p class="credit">Model credit: unknown</p>'
    if credit["limit"] is None:
        return '<p class="credit">Model credit: no credit limit set</p>'
    remaining, limit = credit_remaining(server)
    warn = " warn" if remaining < server.credit_warn_usd else ""
    return f'<p class="credit{warn}">Model credit: {format_cost(remaining)} left of {format_cost(limit)}</p>'


def credit_warning(server):
    """The low-credit banner, or '' when the key has enough credit or is unknown."""
    resolved = credit_remaining(server)
    if resolved is None:
        return ""
    remaining, limit = resolved
    if remaining >= server.credit_warn_usd:
        return ""
    return (
        f'<p class="notice credit-warning">Low model credit: {format_cost(remaining)} left of '
        f"{format_cost(limit)} \u2014 a run may pass the key limit. Add credit before starting.</p>"
    )


def signed_cost(usd):
    """A cost with a real minus sign in front of the dollar sign."""
    return ("\u2212" if usd < 0 else "") + format_cost(abs(usd))


def totals_rows(totals, fixed_notes=()):
    """The ledger totals: the balance as the headline, then what the project has cost, line by line."""
    balance = totals["balance_usd"]
    state = "plus" if balance >= 0 else "minus"
    by_kind = totals.get("by_kind") or {}
    api = (totals.get("development_total_usd", 0.0) + totals.get("model_total_usd", 0.0)
           + totals.get("investments_usd", 0.0))
    lines = [("AI models and building the app", format_cost(api), "From the spend ledger.")]
    if totals.get("fixed_total_usd"):
        months = totals.get("fixed_months", 0)
        note = "; ".join(fixed_notes) or "Fixed monthly costs."
        lines.append((
            "Server and running costs",
            format_cost(totals["fixed_total_usd"]),
            f'{format_cost(totals["monthly_running_usd"])} a month for {months} month'
            f'{"s" if months != 1 else ""}. {note}',
        ))
    if totals.get("upkeep_usd"):
        lines.append((
            "Upkeep and the owner's time",
            format_cost(totals["upkeep_usd"]),
            f'{totals.get("upkeep_percent", 0):g} % on top of the costs above.',
        ))
    rows = "".join(
        f'<tr><th scope="row">{html_escape(name)}<span class="why">{html_escape(why)}</span></th>'
        f'<td class="num cost">{value}</td></tr>'
        for name, value, why in lines
    )
    total = totals.get("total_cost_usd", api + totals.get("fixed_total_usd", 0.0))
    return (
        f'<div class="balance {state}">'
        f'<span class="balance-label">Balance</span>'
        f'<span class="balance-value num">{signed_cost(balance)}</span>'
        f'<span class="balance-note">Donations minus everything the project has cost so far.</span>'
        "</div>"
        '<dl class="cost-stats">'
        f'<div><dt>Monthly running</dt><dd class="num">{format_cost(totals["monthly_running_usd"])}</dd></div>'
        f'<div><dt>Development total</dt><dd class="num">{format_cost(totals["development_total_usd"])}</dd></div>'
        f'<div><dt>Donations</dt><dd class="num">{format_cost(totals["donations_usd"])}</dd></div>'
        "</dl>"
        '<table class="clip-costs cost-lines"><caption>What the project has cost</caption>'
        f"<tbody>{rows}</tbody>"
        f'<tfoot><tr><th scope="row">Total</th><td class="num cost">{format_cost(total)}</td></tr></tfoot>'
        "</table>"
    )


def instance_model_spend(costs):
    """Sum of the per-clip model costs that could be read."""
    return float(sum(cost for cost in costs if cost))


def instance_paid(ledger):
    """What this instance's person has paid back: the donations in its own ledger, 0 without one."""
    if ledger is None or not Path(ledger).is_file():
        return 0.0
    try:
        connection = connect_ledger(ledger)
        try:
            return float(sum(entry["amount_usd"] for entry in list_entries(connection, "donation")))
        finally:
            connection.close()
    except (sqlite3.Error, OSError):
        return 0.0


def instance_due_block(spent_usd, paid_usd, limit_usd=None):
    """A friend's headline: their own model cost minus what they paid back, red while some is still open."""
    due = max(0.0, spent_usd - paid_usd)
    limit = f" Credit limit: {format_cost(limit_usd)}." if limit_usd else ""
    if spent_usd < 0.005:
        state, value = "zero", format_cost(0.0)
        note = "Your edits have not used any AI models yet."
    else:
        state = "minus" if due >= 0.005 else "plus"
        value = format_cost(due) if due >= 0.005 else "Paid"
        note = (f"The AI models behind your edits cost {format_cost(spent_usd)}; "
                f"you have paid {format_cost(paid_usd)}.")
    return (
        f'<div class="balance {state}">'
        '<span class="balance-label">Your model cost to cover</span>'
        f'<span class="balance-value num">{value}</span>'
        f'<span class="balance-note">{note}{limit}</span>'
        "</div>"
    )


def owner_time_block(time_info):
    """The owner's time, on the owner's own page only: hours and, with a rate, what they are worth."""
    if not time_info:
        return ""
    hours = time_info["hours"]
    worth = ""
    if time_info["rate_eur"]:
        value = f"{hours * time_info['rate_eur']:,.0f}".replace(",", ".")
        worth = f'<span class="owner-worth num">worth about \u20ac{value} at \u20ac{time_info["rate_eur"]:g} an hour</span>'
    note = html_escape(time_info["note"]) if time_info["note"] else "An estimate."
    return (
        '<div class="owner-time"><span class="owner-label">Your time on the project (only you see this)</span>'
        f'<span class="owner-hours num">about {hours:g} hours</span>{worth}'
        f'<span class="owner-note">{note} Not part of the balance.</span></div>'
    )


def donations_list(entries):
    """The donation history, newest first, or an empty-state line."""
    if not entries:
        return ('<section class="donations"><h2>Donations</h2>'
                '<p class="empty">No donations yet. The first one shows up here.</p></section>')
    rows = "".join(
        f'<li><span class="num">{html_escape(entry["date"])}</span>'
        f'<span class="note">{html_escape(entry.get("note") or "Donation")}</span>'
        f'<span class="num amount">{format_cost(entry["amount_usd"])}</span></li>'
        for entry in sorted(entries, key=lambda e: e["date"], reverse=True)
    )
    return f'<section class="donations"><h2>Donations</h2><ul class="donation-list">{rows}</ul></section>'


def run_log_age(directory):
    """Seconds since run.log was last written, or None when it cannot be read."""
    try:
        return time.time() - (Path(directory) / "run.log").stat().st_mtime
    except OSError:
        return None


def failure_text(lines):
    """The most telling line of the first failure in the log, or None."""
    for index, line in enumerate(lines):
        if not (line.startswith("[error]") and " failed" in line):
            continue
        detail = None
        for follow in lines[index + 1:]:
            if PROGRESS_RE.match(follow) or follow.startswith("[error]") or follow.lstrip().startswith("{"):
                break
            if follow.strip():
                detail = follow.strip()
        return detail or line[len("[error]"):].strip()
    return None


def project_status(directory):
    """Return running, stopped, failed or done for one project workspace."""
    directory = Path(directory)
    pid = read_run_pid(directory)
    if pid is None:
        return "done"
    if run_was_stopped(directory):
        return "stopped"
    if pid_alive(pid) and run_is_ours(directory, pid):
        return "running"
    report = run_report(directory)
    if report["outcome"] == "done":
        return "done"
    if report["outcome"] == "failed" or report["failed_at"]:
        return "failed"
    if not (directory / "recap_720p.mp4").is_file() and not (directory / VERTICAL_PREVIEW).is_file():
        return "failed"
    return "done"


def list_music_tracks(music_dir):
    """Return the audio file names offered on the Upload page, sorted by name."""
    if music_dir is None:
        return []
    directory = Path(music_dir).expanduser()
    try:
        names = [
            child.name
            for child in directory.iterdir()
            if child.is_file() and child.suffix.lower() in MUSIC_EXTENSIONS
        ]
    except OSError:
        return []
    return sorted(names)


def html_escape(text):
    """Escape a value for safe interpolation into the generated HTML."""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


LENGTH_SCRIPT = """
[].forEach.call(document.querySelectorAll('select[name=length]'),function(s){var i=s.parentNode.querySelector('.length-s');if(!i)return;
function sync(){var on=s.value==='custom';i.hidden=!on;if(!on)i.value='';}
s.addEventListener('change',function(){sync();if(s.value==='custom')i.focus();});sync();});
"""

DROP_ICON = (
    '<svg class="drop-icon" viewBox="0 0 24 24" aria-hidden="true" fill="none" '
    'stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">'
    '<rect x="3" y="5" width="18" height="14" rx="2"/>'
    '<path d="M3 9h18M7 5v4M17 5v4M12 12v5M9.5 14.5 12 12l2.5 2.5"/></svg>'
)

DROP_STYLE = (
    ".drop{border:2px dashed var(--line);border-radius:var(--radius-l);padding:var(--sp-5) var(--sp-4);"
    "text-align:center;background:var(--surface);color:var(--muted)}"
    ".drop.over{border-style:solid;border-color:var(--accent);color:var(--text)}"
    ".drop-icon{width:40px;height:40px;display:block;margin:0 auto var(--sp-2);color:var(--accent)}"
    ".drop-hint{margin:0}"
    ".drop-count{font-weight:600;color:var(--text)}"
    ".drop-list{list-style:none;margin:var(--sp-3) 0 0;padding:0;text-align:left;display:grid;gap:4px}"
    ".drop-list li{display:flex;justify-content:space-between;gap:var(--sp-3);font-size:var(--fs-s)}"
    ".drop-list .fsize{color:var(--muted);font-variant-numeric:tabular-nums}"
    ".brief-card{padding:var(--sp-4);border:1px solid var(--line);border-radius:var(--radius-l);"
    "background:var(--surface);max-width:520px}"
    ".brief-card label{display:grid;gap:6px;font-size:.95rem}"
    ".facts-card{padding:var(--sp-4);border:1px solid var(--line);border-radius:var(--radius-l);"
    "background:var(--surface);max-width:520px;display:grid;gap:8px;margin:0 0 var(--sp-3)}"
    ".facts-card label{display:grid;gap:4px;font-size:.95rem}"
    ".facts-card input{min-height:44px;padding:0 10px;border-radius:var(--radius-s);"
    "border:1px solid var(--line);background:var(--bg);color:var(--text);font:inherit}"
    ".fact-hint{color:var(--muted);font-size:.8rem}"
)

# Drag and drop for the upload form: every drop (or pick) adds to the selection
# instead of replacing it, and a drop anywhere on the page lands in the form.
DROP_SCRIPT = """
(function(){var z=document.querySelector('[data-drop]');if(!z)return;var inp=z.querySelector('input[type=file]');var c=z.querySelector('.drop-count');var list=z.querySelector('.drop-list');var keep=[];
function size(n){return n>=1048576?(n/1048576).toFixed(1)+' MB':Math.max(1,Math.round(n/1024))+' KB';}
function esc(s){return String(s).replace(/[<>&"]/g,'');}
function show(){c.textContent=keep.length?keep.length+(keep.length===1?' file selected':' files selected'):'';
if(list){list.hidden=!keep.length;list.innerHTML=keep.map(function(f){return '<li><span class="fname">'+esc(f.name)+'</span><span class="fsize">'+size(f.size)+'</span></li>';}).join('');}}
function put(list){[].forEach.call(list,function(f){if(!keep.some(function(k){return k.name===f.name&&k.size===f.size;}))keep.push(f);});
try{var dt=new DataTransfer();keep.forEach(function(f){dt.items.add(f);});inp.files=dt.files;}catch(e){}show();}
inp.addEventListener('change',function(){put([].slice.call(inp.files));});
['dragenter','dragover'].forEach(function(t){document.addEventListener(t,function(e){e.preventDefault();z.classList.add('over');});});
document.addEventListener('dragleave',function(e){if(!e.relatedTarget)z.classList.remove('over');});
document.addEventListener('drop',function(e){e.preventDefault();z.classList.remove('over');if(e.dataTransfer&&e.dataTransfer.files.length)put(e.dataTransfer.files);});
})();
"""

# Upload progress: the form is sent with XMLHttpRequest so the page can show how
# much has reached the server; without JavaScript the form posts as before.
UPLOAD_PROGRESS_SCRIPT = """
(function(){var f=document.querySelector('form[action="/upload"]');if(!f||!window.XMLHttpRequest||!window.FormData)return;
var box=f.querySelector('.upload-progress'),bar=box.querySelector('progress'),st=box.querySelector('.upload-status'),btn=f.querySelector('button[type=submit]');
function mb(n){return (n/1048576).toFixed(0)+' MB';}
f.addEventListener('submit',function(e){e.preventDefault();var d=new FormData(f);d.append('submit','start');
var x=new XMLHttpRequest();x.open('POST',f.action);box.hidden=false;btn.disabled=true;var t0=Date.now();
x.upload.onprogress=function(ev){if(!ev.lengthComputable)return;var pc=Math.floor(ev.loaded*100/ev.total);bar.value=pc;
var sec=(Date.now()-t0)/1000,rate=ev.loaded/Math.max(sec,1),left=(ev.total-ev.loaded)/Math.max(rate,1);
st.textContent='Uploading: '+pc+'% ('+mb(ev.loaded)+' of '+mb(ev.total)+'), about '+Math.ceil(left/60)+' min left';};
x.upload.onload=function(){bar.value=100;st.textContent='Upload complete, the server is checking the files...';};
x.onload=function(){if(x.status>=200&&x.status<400){window.location=x.responseURL||'/';}else{btn.disabled=false;st.textContent='Upload failed ('+x.status+'): '+(x.responseText||'').replace(/<[^>]*>/g,' ').trim().slice(0,200);}};
x.onerror=function(){btn.disabled=false;st.textContent='Upload interrupted: the connection to the server was lost. Pick the files again and retry.';};
x.send(d);});})();
"""

RUN_NOTICE_STYLE = (
    ".run-now{margin:.6em 0 .4em;font-size:1.05em}"
    ".step-badge{display:inline-block;padding:.1em .6em;border-radius:999px;border:1px solid currentColor;"
    "font-weight:600;margin-right:.4em}"
    ".run-total{margin:.4em 0}"
    ".run-steps ol{margin:.4em 0;padding-left:1.2em}"
    ".run-steps li{display:flex;justify-content:space-between;gap:1em;max-width:28em}"
    ".run-hint{opacity:.75;margin:.4em 0 0}"
)

NOTEBOOK_STYLE = (
    ".notebook{margin-top:var(--sp-5);border:1px solid var(--line);border-radius:var(--radius-l);"
    "background:var(--surface);padding:var(--sp-3)}"
    ".notebook summary{cursor:pointer;font-family:var(--font-display);font-weight:600}"
    ".notebook ul{list-style:none;margin:var(--sp-3) 0 0;padding:0;display:grid;gap:var(--sp-2)}"
    ".notebook li{display:flex;gap:var(--sp-2);align-items:baseline;justify-content:space-between}"
    ".notebook .lesson-id{color:var(--muted);font-size:var(--fs-s)}"
    ".notebook .proposal{color:var(--accent)}"
    ".notebook form{margin:0}"
    ".notebook button{min-height:var(--tap)}"
)

# Durations in the run notice keep counting between the page refreshes.
TICK_SCRIPT = """
(function(){function f(s){s=Math.max(0,Math.round(s));if(s<60)return s+' s';var m=Math.floor(s/60),r=s%60;
if(m<60)return m+' min '+(r<10?'0':'')+r+' s';var h=Math.floor(m/60);m=m%60;return h+' h '+(m<10?'0':'')+m+' min';}
var d=document.querySelector('details.run-steps');if(d){try{if(sessionStorage.getItem('runSteps')==='open')d.open=true;}catch(e){}d.addEventListener('toggle',function(){try{sessionStorage.setItem('runSteps',d.open?'open':'closed');}catch(e){}});}
var t=[].slice.call(document.querySelectorAll('.tick[data-since]'));if(!t.length)return;
function go(){var n=Date.now()/1000;t.forEach(function(e){e.textContent=f(n-parseFloat(e.dataset.since));});}go();setInterval(go,1000);})();
"""

# Shot removal: tapping a block on the first strip selects it and shows a bin icon
# on it; the icon asks "Remove shot N?" with Yes and No, Yes posts /<project>/drop-shot.
BIN_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 3h6l1 2h4v2H4V5h4zm-3 6h12l-1 12H7z"/></svg>'

ASK_SCRIPT = """
function askYesNo(host, question, onYes){var old=host.querySelector('.shot-ask');if(old)old.remove();
var ask=document.createElement('div');ask.className='shot-ask';
ask.innerHTML='<span>'+question+'</span><button type="button" class="yes">Yes</button><button type="button" class="no">No</button>';
host.appendChild(ask);ask.querySelector('.no').onclick=function(){ask.remove();};
ask.querySelector('.yes').onclick=function(){onYes(ask);};return ask;}
"""

PICK_SCRIPT = """
(function(){var drop=document.querySelector('form.drop-shot');var trim=document.querySelector('form.trim-shot');
var p=document.querySelector('.player');if(!drop||!trim||!p)return;
var hid=drop.querySelector('input[name=shots]');var tshot=trim.querySelector('input[name=shot]');var tdelta=trim.querySelector('input[name=delta]');
var b=[].slice.call(p.querySelectorAll('.strip-track button'));if(!b.length)return;
var trimTotal=0;
function clear(){b.forEach(function(x){x.classList.remove('picked');var d=x.querySelector('.shot-del');if(d)d.remove();});
var a=p.querySelector('.strip .shot-ask');if(a)a.remove();var r=p.querySelector('.strip .shot-edit');if(r)r.remove();trimTotal=0;}
function trimAsk(host,i){var old=host.querySelector('.shot-ask');if(old)old.remove();if(!trimTotal)return;
var ask=document.createElement('div');ask.className='shot-ask';
ask.innerHTML='<span>Shot '+(i+1)+': '+Math.abs(trimTotal)+' s '+(trimTotal>0?'longer':'shorter')+'?</span><button type="button" class="yes">Yes</button><button type="button" class="no">No</button>';
host.appendChild(ask);
ask.querySelector('.no').onclick=function(){ask.remove();trimTotal=0;};
ask.querySelector('.yes').onclick=function(){tshot.value=String(i+1);tdelta.value=String(trimTotal);ask.innerHTML='<span>Shot '+(i+1)+' will be '+Math.abs(trimTotal)+' s '+(trimTotal>0?'longer':'shorter')+'. Making the new version, ready in about 15 s...</span>';trim.submit();};}
function trimRow(host,i){var r=document.createElement('div');r.className='shot-edit';
r.innerHTML='<span>Shot '+(i+1)+'</span><button type="button" class="minus">-1 s</button><button type="button" class="plus">+1 s</button>';
host.appendChild(r);
r.querySelector('.minus').onclick=function(){trimTotal-=1;trimAsk(host,i);};
r.querySelector('.plus').onclick=function(){trimTotal+=1;trimAsk(host,i);};}
b.forEach(function(x,i){x.addEventListener('click',function(){var was=x.classList.contains('picked');clear();if(was)return;
x.classList.add('picked');var d=document.createElement('span');d.className='shot-del';d.setAttribute('role','button');
d.setAttribute('aria-label','Remove shot '+(i+1));d.innerHTML='__BIN__';x.appendChild(d);
d.addEventListener('click',function(e){e.stopPropagation();askYesNo(p.querySelector('.strip'),'Remove shot '+(i+1)+'?',function(ask){hid.value=String(i+1);ask.innerHTML='<span>Removing shot '+(i+1)+', about 15 s...</span>';drop.submit();});});
trimRow(p.querySelector('.strip'),i);});});})();
"""

STRIP_SCRIPT = """
[].forEach.call(document.querySelectorAll('.player'),function(p){var v=p.querySelector('video');var b=[].slice.call(p.querySelectorAll('.strip-track button'));
if(!v||!b.length)return;b.forEach(function(x){x.addEventListener('click',function(){v.currentTime=parseFloat(x.dataset.t);v.play();});});
v.addEventListener('timeupdate',function(){var t=v.currentTime;b.forEach(function(x){var s=parseFloat(x.dataset.t),e=parseFloat(x.dataset.e);x.classList.toggle('now',t>=s&&t<e);});});});
"""

# Copy buttons: tapping one copies its data-copy value to the clipboard and
# shows "Copied" for a moment.
COPY_SCRIPT = """
(function(){function copy(t){if(navigator.clipboard&&navigator.clipboard.writeText){return navigator.clipboard.writeText(t);}
var a=document.createElement('textarea');a.value=t;a.setAttribute('readonly','');a.style.position='fixed';a.style.opacity='0';
document.body.appendChild(a);a.select();try{document.execCommand('copy');}catch(e){}document.body.removeChild(a);return Promise.resolve();}
[].forEach.call(document.querySelectorAll('button.copy'),function(b){b.addEventListener('click',function(){
var t=b.getAttribute('data-copy')||'';var was=b.textContent;Promise.resolve(copy(t)).then(function(){b.textContent='Copied';
setTimeout(function(){b.textContent=was;},1200);});});});})();
"""


def page_script(*parts):
    """Join page scripts, substitute the shared bin icon and prepend the ask helper when used."""
    text = "".join(parts).replace("__BIN__", BIN_ICON)
    if "askYesNo(" in text:
        text = ASK_SCRIPT + text
    return text


CONSENT_SCRIPT = """
(function(){var c=document.querySelector('input[name=consent]');if(!c)return;
var b=document.querySelector('form.upload-form button[type=submit]');if(!b)return;
function sync(){b.disabled=!c.checked;}c.addEventListener('change',sync);sync();})();
"""


def brand_svg(name):
    """Return the text of the brand mark ``name``, or an empty string when it is missing."""
    try:
        return (BRAND_DIR / f"{name}.svg").read_text(encoding="utf-8")
    except OSError:
        return ""


def render_page(title, body, active=None, script="", refresh=None, features=None,
                brand_logo=DEFAULT_BRAND_LOGO):
    """Return one full HTML page with the top bar and the shared theme."""
    nav = []
    for key, href, label in (
        ("projects", "/", "Projects"),
        ("upload", "/upload", "New video"),
        ("costs", "/costs", "Costs"),
    ):
        if key != "projects" and not feature_on(features, key):
            continue
        on = " on" if key == active else ""
        nav.append(f'<a class="nav{on}" href="{href}">{label}</a>')
    tail = f"<script>{script}</script>" if script else ""
    reload_tag = f'<meta http-equiv="refresh" content="{int(refresh)}">' if refresh else ""
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"{reload_tag}"
        '<link rel="icon" type="image/svg+xml" href="/favicon.svg">'
        f"<title>{html_escape(title)}</title>"
        f'<style>{THEME_CSS}{PROGRESS_CSS}</style></head><body><div class="wrap">'
        f'<header class="bar"><a class="mark" href="/">'
        f'<span class="brand-mark" aria-hidden="true">{brand_svg(brand_logo)}</span>'
        f'AI Director</a>{"".join(nav)}</header>'
        f"{body}</div>{tail}"
        "</body></html>\n"
    )


def edit_summary(directory):
    """Read edit.json and return the timeline blocks and totals, or None."""
    path = Path(directory) / "edit.json"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return edit_summary_document(document)


def all_good_estimate(directory):
    """How long an edit with every good shot would be, from shotlog.json; None when absent."""
    try:
        shotlog = json.loads((Path(directory) / "shotlog.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return estimate_all_good(shotlog if isinstance(shotlog, dict) else {})


def format_length(seconds):
    """Seconds as '45 s' or '3 min 20 s'."""
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds} s"
    minutes, rest = divmod(seconds, 60)
    return f"{minutes} min {rest} s" if rest else f"{minutes} min"


def describe_summary(summary):
    """One plain line about an edit: length, shots, photos."""
    if not summary:
        return "No edit yet"
    parts = [f"{summary['total']:.0f} s", f"{summary['shots']} shots"]
    if summary["photos"]:
        parts.append(f"{summary['photos']} photo" + ("s" if summary["photos"] != 1 else ""))
    return ", ".join(parts)


def render_index(entries, features=None, brand_logo=DEFAULT_BRAND_LOGO):
    """Return the Projects page: a grid of poster cards, one per project."""
    rows = []
    for entry in entries:
        name = html_escape(entry["name"])
        status = html_escape(entry["status"])
        facts = html_escape(describe_summary(entry.get("summary")))
        date = html_escape(entry.get("date") or "")
        if entry.get("poster"):
            poster = (
                f'<span class="poster"><img src="/{name}/thumbs/poster.jpg" '
                'alt="" loading="lazy"></span>'
            )
        else:
            poster = '<span class="poster empty" aria-hidden="true"></span>'
        step = ""
        if entry.get("step"):
            step = f'<span class="step-badge">{html_escape(entry["step"])}</span>'
        rows.append(
            f'<li><a class="card" href="/{name}/">{poster}'
            '<span class="card-body">'
            f'<span class="name">{name}</span>'
            f'<span class="state badge-{status}">{status}</span>'
            f'<span class="facts num">{facts}</span>'
            f'<span class="date">{date}</span>'
            f'{step}</span></a></li>'
        )
    if rows:
        body = f'<ul class="projects">{"".join(rows)}</ul>'
    else:
        body = ('<p class="empty">No projects yet. Start one from '
                '<a href="/upload">New video</a>.</p>')
    return render_page(
        "Projects",
        f'<h1>Projects</h1><p class="lede">Every folder you sent, newest first.</p>{body}',
        active="projects",
        features=features,
        brand_logo=brand_logo,
    )


def render_costs(server, thanks=False):
    """The read-only Costs page: per-clip model cost, ledger totals, donation link and the request form."""
    rows, rows_cost = [], []
    for name in discover_projects(server.root):
        directory = Path(server.root) / name
        try:
            cost = read_ledger(directory / "llm_spend.json")["total_usd"]
        except LLMError:
            cost = None
        rows_cost.append(cost)
        versions = len(list_versions(directory))
        rows.append(
            f'<tr><th scope="row"><a href="/{html_escape(name)}/">{html_escape(name)}</a></th>'
            f'<td class="num">{versions} version{"s" if versions != 1 else ""}</td>'
            f'<td class="num cost">{format_cost(cost)}</td></tr>'
        )
    if server.notebook is not None:
        try:
            rows_cost.append(read_ledger(notebook_ledger_path(server.notebook))["total_usd"])
        except LLMError:
            pass
    if rows:
        per_clip = (
            '<table class="clip-costs"><caption>Model cost per clip</caption>'
            '<thead><tr><th scope="col">Project</th><th scope="col">Versions</th>'
            '<th scope="col" class="cost">Model cost</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>'
        )
    else:
        per_clip = '<p class="empty">No projects yet.</p>'

    ledger_parts = []
    donation_entries = None
    if server.ledger is not None and Path(server.ledger).is_file():
        try:
            connection = connect_ledger(server.ledger)
            try:
                totals = compute_totals(connection, upkeep_percent=upkeep_percent())
                fixed_notes = [e["note"] for e in list_entries(connection, "fixed_monthly") if e.get("note")]
                donation_entries = list_entries(connection, "donation")
            finally:
                connection.close()
        except (sqlite3.Error, OSError):
            ledger_parts.append('<p class="empty">The ledger could not be read.</p>')
        else:
            ledger_parts.append(totals_rows(totals, fixed_notes))
    else:
        ledger_parts.append('<p class="empty">The ledger is not set up.</p>')

    donation = ""
    if server.donation_links:
        buttons = "".join(
            f'<a class="donate-link" href="{html_escape(link["url"])}" target="_blank" '
            f'rel="noopener">{html_escape(link["label"])}</a>'
            for link in server.donation_links
        )
        donation = (
            '<section class="donate"><h2>Help cover the costs</h2>'
            "<p>The app runs on a home server and pays for every model call. "
            "A donation keeps it running for everyone.</p>"
            f'<div class="donate-links">{buttons}</div></section>'
        )

    thanks_line = (
        "<p>Thank you, the owner reviews requests and turns them into issues.</p>"
        if thanks
        else ""
    )
    if server.requests is not None and feature_on(server.features, "requests"):
        type_options = "".join(
            f'<option value="{html_escape(value)}"'
            f'{" selected" if value == "Feedback" else ""}>{html_escape(value)}</option>'
            for value in REQUEST_TYPES
        )
        request_form = (
            '<form method="post" action="/costs/request">'
            f'<label>Type<select name="type">{type_options}</select></label>'
            f'<label>Your request<textarea name="text" rows="4" required '
            f'maxlength="{REQUESTS_MAX_CHARS}"></textarea></label>'
            f'<label>Contact (optional)<input type="text" name="contact" '
            f'maxlength="{CONTACT_MAX_CHARS}" autocomplete="off"></label>'
            '<label class="check"><input type="checkbox" name="backed" value="1">'
            '<span>I would back this with a donation</span></label>'
            '<button class="go" type="submit">Send request</button>'
            "</form>"
        )
    else:
        request_form = '<p class="empty">Requests are not set up.</p>'

    # A friend's instance shows only its own model cost to cover, its limits and
    # its own clips; the owner's project totals and donations are not fetched.
    parts = []
    limits = f"{storage_line(server)}{credit_line(server)}"
    limits_box = f"<div class=limits>{limits}</div>" if limits else ""
    if server.project_totals_url:
        spent, limit_usd = instance_model_spend(rows_cost), None
        credit = model_credit(os.environ.get("OPENROUTER_API_KEY", "").strip())
        if credit is not None and credit.get("usage") is not None:
            spent, limit_usd = float(credit["usage"]), credit.get("limit")
        parts.append(donation)
        parts.append(instance_due_block(spent, instance_paid(server.ledger), limit_usd))
        parts.append(limits_box)
        parts.append(per_clip.replace("Model cost per clip", "Model cost of your clips"))
        parts.append(
            '<p class="costs-note">Anything you pay above your model cost goes into '
            "building the app further.</p>"
        )
        donation_entries = None
        lede = "What your edits cost in AI models."
    else:
        parts.append("".join(ledger_parts) + owner_time_block(owner_time()) + per_clip)
        parts.append(limits_box)
        parts.append(donation)
        lede = "What this app has cost, who helped pay for it, and what you have left."

    body = (
        "<h1>Costs</h1>"
        f'<p class="lede">{lede}</p>'
        f'{"".join(parts)}'
        f'{donations_list(donation_entries) if donation_entries is not None else ""}'
        '<section class="requests"><h2>Feedback and requests</h2>'
        "<p>Tell the owner what to fix or build next. Requests turn into planned work.</p>"
        f"{thanks_line}"
        f"{request_form}</section>"
    )
    return render_page("Costs", body, active="costs", features=server.features,
                       brand_logo=server.brand_logo)


def render_brand_page(server):
    """The Brand page: the three logo options side by side, the chosen one badged."""
    cards = []
    for name in BRAND_OPTIONS:
        badge = '<span class="badge">in use</span>' if name == server.brand_logo else ""
        cards.append(
            f'<div class="brand-option">{brand_svg(name)}'
            f'<span class="name">{html_escape(name)}</span>{badge}</div>'
        )
    body = (
        "<h1>Brand</h1>"
        "<p>Set <code>brand.logo</code> in the config (or <code>--brand-logo</code> / "
        "<code>YT_PIPELINE_BRAND_LOGO</code>) to one of the names below.</p>"
        f'<div class="brand-options">{"".join(cards)}</div>'
    )
    return render_page("Brand", body, features=server.features, brand_logo=server.brand_logo)


def append_request(path, line):
    """Append one JSON line to the requests file, creating the parent folder."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(line) + "\n")


def append_feedback_action(workspace, action, text):
    """Append one feedback action line to the workspace's feedback.jsonl."""
    append_feedback(workspace, action, text=text, tool=TOOL)


def render_strip(summary, prefix="", thumbs=()):
    """The edit as a proportional strip under the player; tap a block to jump there."""
    if not summary:
        return ""
    thumbs = set(thumbs)
    buttons = []
    for number, block in enumerate(summary["blocks"], start=1):
        width = max(0.4, block["end"] - block["start"])
        label = html_escape(block["label"])
        style = f"--w:{width:.2f}"
        if number in thumbs:
            style += f";background-image:url('{prefix}thumbs/shot-{number}.jpg')"
        buttons.append(
            f'<button type="button" class="{block["kind"]}" style="{style}" '
            f'data-t="{block["start"]:.2f}" data-e="{block["end"]:.2f}" '
            f'title="{number}: {label} at {block["start"]:.1f} s" '
            f'aria-label="Shot {number}, {label}, at {block["start"]:.1f} s">'
            f'<span class="n">{number}</span></button>'
        )
    return (
        '<div class="strip" aria-label="Edit timeline">'
        f'<div class="strip-track">{"".join(buttons)}</div>'
        f'<div class="strip-summary"><span class="num">{html_escape(describe_summary(summary))}</span></div>'
        "</div>"
    )


def edit_matches_renders(directory):
    """True when the renders in ``directory`` were made from its current edit.json."""
    directory = Path(directory)
    edit = directory / "edit.json"
    renders = [directory / name for name in ("recap_720p.mp4", VERTICAL_PREVIEW) if (directory / name).is_file()]
    if not edit.is_file() or not renders:
        return False
    return edit.stat().st_mtime <= max(path.stat().st_mtime for path in renders)


def render_player(directory, prefix="", heading=None, meta_line=None, trust_edit=False):
    """One player block: the video(s) of a folder, its strip and an optional note."""
    directory = Path(directory)
    parts = [f"<h2>{html_escape(heading)}</h2>"] if heading else []
    has_wide = (directory / "recap_720p.mp4").is_file()
    has_vertical = (directory / VERTICAL_PREVIEW).is_file()
    if has_wide:
        parts.append(
            f'<video controls playsinline preload="metadata" poster="{prefix}thumbs/poster.jpg" '
            f'src="{prefix}recap_720p.mp4"></video>'
        )
    if has_vertical:
        parts.append(
            f'<video class="vertical" controls playsinline preload="metadata" '
            f'poster="{prefix}thumbs/poster.jpg" src="{prefix}{VERTICAL_PREVIEW}"></video>'
        )
    if has_wide or has_vertical:
        if trust_edit or edit_matches_renders(directory):
            summary = edit_summary(directory)
            blocks = summary["blocks"] if summary else []
            thumbs = {
                number for number in range(1, len(blocks) + 1)
                if (directory / "thumbs" / f"shot-{number}.jpg").is_file()
            }
            parts.append(render_strip(summary, prefix=prefix, thumbs=thumbs))
    else:
        parts.append('<p class="empty">This version has no video: its render did not finish.</p>')
    if meta_line:
        parts.append(f'<p class="vmeta">{meta_line}</p>')
    for final_name in ("recap_final.mp4", VERTICAL_FINAL):
        if (directory / final_name).is_file():
            parts.append(
                f'<a class="download" href="{prefix}{final_name}">Download the full-quality {final_name}</a>'
            )
    return f'<div class="player">{"".join(parts)}</div>'


def version_cost(version):
    """Model spend of the run that made this version: since the version before it."""
    stored = version["meta"].get("cost_usd")
    if isinstance(stored, (int, float)) and not isinstance(stored, bool):
        return stored
    path = Path(version["path"])
    made = epoch_of(version["meta"].get("created_at"))
    if made is None:
        return None
    before = None
    for sibling in path.parent.glob("*/version.json"):
        if sibling.parent == path:
            continue
        try:
            other = epoch_of(json.loads(sibling.read_text(encoding="utf-8")).get("created_at"))
        except (OSError, ValueError):
            continue
        if other is not None and other < made and (before is None or other > before):
            before = other
    return spend_between(path.parent.parent, before, made)


def version_meta_line(version):
    """When a version was made, how long it is and the feedback that asked for it."""
    meta = version["meta"]
    bits = []
    created = str(meta.get("created_at") or "")
    if created:
        bits.append(html_escape(created[:16].replace("T", " ")))
    summary = edit_summary(version["path"])
    if summary:
        bits.append(html_escape(describe_summary(summary)))
    cost = version_cost(version)
    if cost is not None:
        bits.append(f"model cost {format_cost(cost)}")
    if meta.get("status") == "failed":
        bits.append(f"failed at {html_escape(meta.get('failed_at') or '?')}")
    feedback = " / ".join(str(item) for item in meta.get("feedback") or [])
    if feedback:
        bits.append(f"asked: \u201c{html_escape(feedback)}\u201d")
    elif meta.get("note"):
        bits.append(html_escape(meta["note"]))
    return " \u00b7 ".join(bits)


def has_video(version):
    return any(name.endswith(".mp4") for name in version["files"])


def pick_version(versions, wanted):
    """The version to show: the one asked for, else the newest with a video, else the newest."""
    by_number = {version["number"]: version for version in versions}
    if wanted in by_number:
        return by_number[wanted]
    with_video = [version for version in versions if has_video(version)]
    if with_video:
        return with_video[-1]
    return versions[-1] if versions else None


def running_step_text(report):
    """The step sentence of the running notice: the station running now or the count so far."""
    current = report.get("current")
    if current:
        name = html_escape(STATION_PLAIN_NAMES.get(current, current))
        return f"Now: {name}"
    if report["total"]:
        return (
            f"{report['done']} of {report['total']} steps done"
            f" (last: {html_escape(report['last'])})"
        )
    return "starting"


def format_duration(seconds):
    """12 s, 4 min 05 s or 1 h 02 min."""
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f"{seconds} s"
    minutes, rest = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} min {rest:02d} s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes:02d} min"


def format_estimate(usd, seconds):
    """The plain-word cost/time estimate, or "" when neither is known."""
    if usd is not None and seconds is not None:
        return f"about {format_cost(usd)} and {format_duration(seconds)}"
    if usd is not None:
        return f"about {format_cost(usd)}"
    if seconds is not None:
        return f"about {format_duration(seconds)}"
    return ""


def live_time(since, seconds):
    """A duration that keeps counting in the browser (TICK_SCRIPT) from ``since``."""
    attr = f' data-since="{since:.0f}"' if since is not None else ""
    return f'<span class="tick"{attr}>{format_duration(seconds)}</span>'


def render_step_list(report):
    """The finished steps with how long each took."""
    rows = []
    for item in report.get("steps") or []:
        label = html_escape(STATION_PLAIN_NAMES.get(item["name"], item["name"]))
        if item["seconds"] is None:
            took = "?"
        elif item["seconds"] == 0:
            took = "already done"
        else:
            took = format_duration(item["seconds"])
        rows.append(f'<li><span>{item["step"]}. {label}</span><span class="num">{took}</span></li>')
    if not rows:
        return ""
    return f'<details class="run-steps"><summary>Steps done</summary><ol>{"".join(rows)}</ol></details>'


def render_run_notice(status, report, has_previous=False, name=None):
    """The banner about the run in progress or the run that failed; empty otherwise."""
    if status == "running":
        bar = ""
        if report["total"]:
            bar = f'<progress max="{report["total"]}" value="{report["done"]}"></progress>'
        now = time.time()
        step_line = ""
        if report.get("current"):
            badge = f'step {report.get("current_step") or 0} of {report["total"]}'
            took = ""
            if report.get("elapsed") is not None:
                took = f' \u00b7 {live_time(report.get("step_started_at"), report["elapsed"])}'
            step_line = (
                f'<p class="run-now"><span class="step-badge">{badge}</span> '
                f'{running_step_text(report)}{took}</p>'
            )
        else:
            step_line = f'<p class="run-now">{running_step_text(report)}</p>'
        total_line = ""
        if report.get("started_at") is not None:
            total_seconds = now - report["started_at"]
            step_seconds = report.get("elapsed")
            if step_seconds is None or abs(total_seconds - step_seconds) >= 1.0:
                total_line = (
                    '<p class="run-total">Total so far: '
                    f'{live_time(report["started_at"], total_seconds)}</p>'
                )
        if report.get("cost_usd") is not None:
            total_line += f'<p class="run-total">Model cost so far: {format_cost(report["cost_usd"])}</p>'
        hint = "This page refreshes by itself."
        if has_previous:
            hint = "The previous version stays below until the new one is ready. " + hint
        stop = ""
        if name:
            stop = (
                f'<form class="stop-run" method="post" action="/{html_escape(name)}/stop-run">'
                '<button class="go" type="submit">Stop</button></form>'
            )
        return (
            f'<div class="notice"><strong>Making a new edit</strong>{step_line}{bar}{total_line}'
            f'{render_step_list(report)}<p class="run-hint">{hint}</p>{stop}</div>'
        )
    if status == "stopped":
        return '<div class="notice"><strong>Stopped. The previous version is still here.</strong></div>'
    if status == "failed":
        where = html_escape(report["failed_at"] or "an unknown step")
        error = f"<br><code>{html_escape(report['error'])}</code>" if report["error"] else ""
        return (
            f'<div class="notice failed"><strong>The last run failed at {where}.</strong>'
            f" The video below is the last one that finished.{error}</div>"
        )
    return ""


def render_drop_form(name, version):
    """A small form that removes shots of the shown version and renders a new one."""
    return (
        f'<form class="drop-shot" method="post" action="/{html_escape(name)}/drop-shot" '
        'enctype="multipart/form-data">'
        f'<input type="hidden" name="version" value="{html_escape(version["name"])}">'
        '<input type="hidden" name="shots" value="">'
        '</form>'
    )


def render_trim_form(name, version):
    """A small form that makes a shot longer or shorter and renders a new version."""
    return (
        f'<form class="trim-shot" method="post" action="/{html_escape(name)}/trim-shot" '
        'enctype="multipart/form-data">'
        f'<input type="hidden" name="version" value="{html_escape(version["name"])}">'
        '<input type="hidden" name="shot" value="">'
        '<input type="hidden" name="delta" value="">'
        '</form>'
    )


def render_version_links(name, versions, shown):
    """The row of version chips."""
    if len(versions) < 2:
        return ""
    base = f"/{html_escape(name)}/?tab=recap"
    chips = []
    for version in versions:
        classes = []
        if version["number"] == shown["number"]:
            classes.append("on")
        if version["meta"].get("status") == "failed" or not has_video(version):
            classes.append("failed")
        label = version["name"].lstrip("v").lstrip("0") or "0"
        chips.append(
            f'<a class="{" ".join(classes)}" href="{base}&amp;v={version["number"]}" '
            f'title="{html_escape(version_meta_line(version))}">v{label}</a>'
        )
    return f'<div class="versions"><span>Version</span>{"".join(chips)}</div>'


def render_meta_box(directory, version_path=None, name=None, version=None, meta_cost=None):
    """The title/description/hashtags box for a workspace or one version, or "" when absent."""
    base = Path(version_path) if version_path else Path(directory)
    data = load_json(base / "recap_meta.json")
    if not isinstance(data, dict):
        return ""
    title = data.get("title")
    description = data.get("description")
    hashtags = data.get("hashtags")
    if not isinstance(title, str) or not isinstance(description, str) or not isinstance(hashtags, list):
        return ""
    hashtag_text = " ".join(str(tag) for tag in hashtags)
    rows = [
        _meta_field("Title", title),
        _meta_field("Description", description),
        _meta_field("Hashtags", hashtag_text),
    ]
    facts = load_brief_facts(directory)
    missing = data.get("missing") or []
    project_name = name or Path(directory).name
    version_field = (
        f'<input type="hidden" name="version" value="{html_escape(version)}">'
        if version is not None
        else ""
    )
    rewrite = (
        '<details class="meta-rewrite"><summary>Rewrite</summary>'
        f'<form method="post" action="/{html_escape(project_name)}/rewrite-meta" '
        'enctype="multipart/form-data">'
        f"{brief_facts_fields_html(facts, missing)}"
        f"{version_field}"
        '<button class="go" type="submit">Rewrite title and description</button>'
        "</form></details>"
    )
    cost_html = ""
    if meta_cost is not None and str(meta_cost).strip():
        try:
            cost_text = format_cost(float(meta_cost))
        except (TypeError, ValueError):
            cost_text = None
        if cost_text is not None:
            cost_html = (
                f'<p class="meta-cost">Title and description rewritten '
                f"(cost {cost_text}).</p>"
            )
    return (
        f"<style>{META_STYLE}</style>"
        '<section class="meta-box"><h2>Title, description and hashtags</h2>'
        f'{"".join(rows)}{rewrite}{cost_html}</section>'
    )


def _meta_field(label, value):
    escaped = html_escape(value)
    return (
        '<div class="meta-field">'
        f'<span class="meta-label">{html_escape(label)}</span>'
        f'<span class="meta-value">{escaped}</span>'
        f'<button type="button" class="copy" data-copy="{escaped}">Copy</button>'
        "</div>"
    )


def reedit_hidden_fields(options):
    """Hidden inputs carrying the current Re-edit options into the chat's approve form."""
    return "".join(
        f'<input type="hidden" name="{field}" value="{html_escape(options.get(field) or "")}">'
        for field in REEDIT_FIELDS
    )


def last_run_options(directory):
    """The form options of the workspace's last run (``.run.json`` ``options``), or {}."""
    data = load_json(Path(directory) / ".run.json")
    if not isinstance(data, dict):
        return {}
    options = data.get("options")
    return options if isinstance(options, dict) else {}


def meta_option_on(directory):
    """False only when the last run explicitly turned the title and description off."""
    return last_run_options(directory).get("meta") != "off"


def normalise_can_do(value):
    """The can_do enum from a stored value; the old bool form reads false -> none, true -> all."""
    if value is False:
        return "none"
    if value is True:
        return "all"
    if value in ("part", "none"):
        return value
    return "all"


def director_fallback_notice(edit, reply):
    """The applied/not-applied owner keys when a rule fallback made the shown edit.

    Returns ``None`` unless the edit's ``meta.director.by`` is ``"rules"`` and the
    last reply row carries the owner's ``add_keys``/``drop_keys``. An ``add_key``
    is applied when it is in the edit, a ``drop_key`` when it is absent.
    """
    if not isinstance(edit, dict) or not isinstance(reply, dict):
        return None
    director = (edit.get("meta") or {}).get("director")
    if not isinstance(director, dict) or director.get("by") != "rules":
        return None
    add_keys = [key for key in (reply.get("add_keys") or []) if isinstance(key, str) and key.strip()]
    drop_keys = [key for key in (reply.get("drop_keys") or []) if isinstance(key, str) and key.strip()]
    if not add_keys and not drop_keys:
        return None
    present = {slot.get("shot_key") for slot in edit.get("video") or []}
    applied = []
    not_applied = []
    for key in add_keys:
        (applied if key in present else not_applied).append(key)
    for key in drop_keys:
        (applied if key not in present else not_applied).append(key)
    return {"applied": applied, "not_applied": not_applied}


def render_chat_panel(directory, name, version_path=None, version_name=""):
    """The chat with the director: the reviewer's objections and the conversation."""
    directory = Path(directory)
    base = Path(version_path) if version_path else directory
    parts = ['<section class="chat" id="chat"><h2>Chat with the director</h2>']
    edit = load_json(base / "edit.json")
    replies = [row for row in read_feedback(directory) if row.get("action") == "reply"]
    notice = director_fallback_notice(edit, replies[-1] if replies else None)
    if notice is not None:
        parts.append(
            '<p class="chat-fallback">The director could not make this edit; '
            "a simpler editor made it.</p>"
        )
        if notice["applied"]:
            parts.append(
                f'<p class="chat-fallback">Applied: {html_escape(", ".join(notice["applied"]))}</p>'
            )
        if notice["not_applied"]:
            parts.append(
                f'<p class="chat-fallback">Not applied: {html_escape(", ".join(notice["not_applied"]))}</p>'
            )
    review = director_review(edit)
    if isinstance(review, dict):
        for objection in review.get("objections") or []:
            if not isinstance(objection, dict):
                continue
            text = objection.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            shot = objection.get("shot")
            shot_html = ""
            if isinstance(shot, int) and not isinstance(shot, bool) and shot > 0:
                shot_html = f'<span class="chat-shot">{shot}</span>'
            parts.append(
                f'<div class="chat-msg director">{shot_html}<p>{html_escape(text)}</p></div>'
            )
    exchanges = []
    for row in replies:
        text = row.get("text")
        reply = row.get("reply")
        if not isinstance(text, str) or not text.strip():
            continue
        if not isinstance(reply, str) or not reply.strip():
            continue
        estimate = row.get("estimate")
        estimate_html = ""
        if isinstance(estimate, dict):
            estimate_text = format_estimate(estimate.get("usd"), estimate.get("s"))
            if estimate_text:
                estimate_html = f'<p class="chat-estimate">{html_escape(estimate_text)}</p>'
        decision_html = ""
        decision_note = row.get("decision_note")
        if isinstance(decision_note, str) and decision_note.strip():
            decision_html = f'<p class="chat-decision">Decision: {html_escape(decision_note)}</p>'
        exchanges.append(
            f'<div class="chat-msg user"><p>{html_escape(text)}</p></div>'
            f'<div class="chat-msg director"><p>{html_escape(reply)}</p>{decision_html}{estimate_html}</div>'
        )
    if exchanges:
        exchanges[-1] = exchanges[-1].replace(
            '<div class="chat-msg user">', '<div class="chat-msg user" id="chat-latest">', 1
        )
    older = exchanges[:-3]
    recent = exchanges[-3:]
    if older:
        parts.append(
            f'<details class="chat-earlier"><summary>Earlier messages ({len(older)})</summary>'
            f'{"".join(older)}</details>'
        )
    parts.extend(recent)
    version_field = (
        f'<input type="hidden" name="version" value="{html_escape(version_name)}">'
        if version_name
        else ""
    )
    parts.append(
        f'<form class="chat-form" method="post" action="/{html_escape(name)}/feedback-reply" '
        'enctype="multipart/form-data">'
        f"{version_field}"
        '<textarea name="feedback" rows="2" required '
        'placeholder="drop 0071/s2, tunnel longer"></textarea>'
        '<button class="go" type="submit">Send</button>'
        "</form>"
    )
    if replies:
        last = replies[-1]
        can_do = normalise_can_do(last.get("can_do"))
        if can_do == "all":
            hint = last["text"] + "\n\nDirector's reading: " + last["reply"]
            decision_note = last.get("decision_note")
            if isinstance(decision_note, str) and decision_note.strip():
                hint += "\n\nDecision: " + decision_note
            parts.append(
                f'<form class="chat-approve" method="post" action="/{html_escape(name)}/re-edit" '
                'enctype="multipart/form-data">'
                f'<input type="hidden" name="feedback" value="{html_escape(hint)}">'
                '<input type="hidden" name="approved" value="1">'
                '<input type="hidden" name="submit" value="reedit">'
                f"{reedit_hidden_fields(last_run_options(directory))}"
                '<button class="go" type="submit">Make the new version</button>'
                "</form>"
            )
        else:
            parts.append(
                '<button class="go" type="button" disabled>Answer the director first</button>'
            )
    parts.append("</section>")
    return "".join(parts)


def render_recap_panel(directory, name=None, wanted=None, compare_with=None, status=None, report=None,
                       meta_cost=None):
    """Return the Recap tab panel: run notice, version chips, the player(s) with their strips."""
    directory = Path(directory)
    status = status or project_status(directory)
    report = report or run_report(directory)
    versions = list_versions(directory)
    has_previous = any(has_video(version) for version in versions) or (
        (directory / "recap_720p.mp4").is_file() or (directory / VERTICAL_PREVIEW).is_file()
    )
    parts = [render_run_notice(status, report, has_previous=has_previous, name=name)]
    shown = pick_version(versions, wanted)
    if shown is None:
        has_any = (directory / "recap_720p.mp4").is_file() or (directory / VERTICAL_PREVIEW).is_file()
        if has_any:
            parts.append(render_player(directory, trust_edit=status != "running" and edit_matches_renders(directory)))
        else:
            parts.append('<p class="empty">No recap yet. It appears here when the render finishes.</p>')
            for final_name in ("recap_final.mp4", VERTICAL_FINAL):
                if (directory / final_name).is_file():
                    parts.append(
                        f'<a class="download" href="{final_name}">Download the full-quality {final_name}</a>'
                    )
        if meta_option_on(directory):
            parts.append(render_meta_box(directory, name=name, version=None, meta_cost=meta_cost))
        return "\n".join(part for part in parts if part)
    compare = pick_version(versions, compare_with) if compare_with is not None else None
    if compare is not None and compare["number"] == shown["number"]:
        compare = None
    parts.append(render_version_links(name or directory.name, versions, shown))
    if status != "running" and shown is not versions[-1]:
        parts.append(render_delete_version_form(name or directory.name, shown))
    if status != "running" and has_video(shown):
        parts.append(render_drop_form(name or directory.name, shown))
        parts.append(render_trim_form(name or directory.name, shown))
    heading = shown["name"].lstrip("v").lstrip("0") or "0"
    parts.append(
        render_player(
            shown["path"],
            prefix=f"versions/{shown['name']}/",
            heading=f"Version {heading}" + (" (latest)" if shown is versions[-1] else ""),
            meta_line=version_meta_line(shown),
            trust_edit=True,
        )
    )
    if meta_option_on(directory):
        parts.append(
            render_meta_box(directory, shown["path"], name=name, version=shown["name"],
                            meta_cost=meta_cost)
        )
    if compare is not None:
        other = compare["name"].lstrip("v").lstrip("0") or "0"
        parts.append(
            render_player(
                compare["path"],
                prefix=f"versions/{compare['name']}/",
                heading=f"Version {other}",
                meta_line=version_meta_line(compare),
                trust_edit=True,
            )
        )
    return "\n".join(part for part in parts if part)


def render_iframe_panel(directory, artifact, empty_text):
    """Return a tab panel embedding ``artifact``, or a placeholder line."""
    if (Path(directory) / artifact).is_file():
        return f'<iframe src="{artifact}" title="{html_escape(artifact)}"></iframe>'
    return f'<p class="empty">{html_escape(empty_text)}</p>'


def render_cuts_panel(directory, name):
    """The Cuts tab: one row per automatic cut with a keep/cut toggle and an audio preview."""
    directory = Path(directory)
    decisions = cut_decisions(directory)
    if not decisions:
        return '<p class="empty">No cuts to review yet. Run scripts/rough_cut.py first.</p>'
    actions = cut_review_actions(directory / CUT_REVIEW_FILE)
    rows = []
    for decision in decisions:
        cut_id = html_escape(decision["id"])
        reason = html_escape(decision.get("reason") or "")
        clip = html_escape(decision.get("clip") or "")
        start = decision.get("window_in_s")
        end = decision.get("window_out_s")
        span = f"{format_timecode(start)}\u2013{format_timecode(end)}"
        length = ""
        if isinstance(start, (int, float)) and isinstance(end, (int, float)):
            length = f"{end - start:.1f} s"
        words = html_escape(cut_words_text(directory, decision))
        current = actions.get(decision["id"])
        buttons = []
        for action in CUT_ACTIONS:
            on = " on" if current == action else ""
            buttons.append(
                f'<button type="button" class="cut-{action}{on}" data-action="{action}">{action}</button>'
            )
        rows.append(
            f'<article class="cut-row" data-id="{cut_id}">'
            f'<div class="cut-head"><span class="cut-id">{cut_id}</span>'
            f'<span class="cut-reason">{reason}</span>'
            f'<span class="cut-meta num">{clip} \u00b7 {span} \u00b7 {length}</span></div>'
            f'<p class="cut-words">{words}</p>'
            f'<div class="cut-actions">{"".join(buttons)}</div>'
            f'<audio class="cut-audio" controls preload="none" '
            f'src="/{html_escape(name)}/cut-audio?id={cut_id}"></audio>'
            f'</article>'
        )
    return f'<style>{CUTS_STYLE}</style><div class="cuts">{"".join(rows)}</div>'


def render_shorts_panel(directory, name):
    """The Shorts tab: one row per ranked candidate with a face/split layout select."""
    directory = Path(directory)
    candidates = load_shorts_candidates(directory)
    if not candidates:
        return '<p class="empty">No Shorts candidates yet. Run scripts/shorts_rank.py first.</p>'
    layouts = shorts_layout_options(directory)
    rows = []
    for candidate in candidates:
        rank = candidate.get("rank")
        start = candidate.get("start_s")
        end = candidate.get("end_s")
        span = f"{format_timecode(start)}\u2013{format_timecode(end)}"
        duration = candidate.get("duration_s")
        length = f"{float(duration):.1f} s" if isinstance(duration, (int, float)) else ""
        score = candidate.get("score")
        hook = candidate.get("hook")
        payoff = candidate.get("payoff")
        score_text = f"score {float(score):.1f}" if isinstance(score, (int, float)) else ""
        hook_text = (
            f"hook {float(hook):.0f} / payoff {float(payoff):.0f}"
            if isinstance(hook, (int, float)) and isinstance(payoff, (int, float))
            else ""
        )
        meta = " \u00b7 ".join(part for part in (f"[{span}]", length, score_text, hook_text) if part)
        reason = html_escape(candidate.get("reason") or "")
        title = html_escape(candidate.get("title") or "")
        description = html_escape(candidate.get("description") or "")
        title_html = f'<p class="short-title">{title}</p>' if title else ""
        description_html = f'<p class="short-description">{description}</p>' if description else ""
        chapter = candidate.get("chapter_title")
        chapter_html = f'<p class="short-chapter">Chapter: {html_escape(chapter)}</p>' if chapter else ""
        current = candidate.get("layout") if candidate.get("layout") in layouts else "face"
        select = render_select("layout", [(value, value) for value in layouts], default=current)
        rows.append(
            f'<article class="short-row" data-rank="{html_escape(rank)}">'
            f'<div class="short-head"><span class="short-rank">#{html_escape(rank)}</span>'
            f'<span class="short-meta num">{meta}</span></div>'
            f"{title_html}"
            f'<p class="short-reason">{reason}</p>'
            f"{description_html}"
            f"{chapter_html}"
            f'<div class="short-layout"><label>Layout {select}</label></div>'
            f'</article>'
        )
    return f'<style>{SHORTS_STYLE}</style><div class="shorts">{"".join(rows)}</div>'


def recorded_source(directory):
    """The inbox source folder recorded in .run.json, or None."""
    data = load_json(Path(directory) / ".run.json")
    if not isinstance(data, dict):
        return None
    source = data.get("source")
    return Path(source) if source else None


def edit_file_names(path):
    """The set of clip and photo file names used by an edit.json, or an empty set."""
    data = load_json(path)
    if not isinstance(data, dict):
        return set()
    names = set()
    for slot in data.get("video") or []:
        if not isinstance(slot, dict):
            continue
        for key in ("clip", "photo"):
            value = slot.get(key)
            if isinstance(value, str) and value:
                names.add(value)
    for source in data.get("sources") or []:
        if isinstance(source, dict):
            value = source.get("file")
            if isinstance(value, str) and value:
                names.add(value)
    return names


def ingest_lengths(path):
    """Map each clip file name in ingest.json to its duration_s."""
    data = load_json(path)
    if not isinstance(data, dict):
        return {}
    lengths = {}
    for clip in data.get("clips") or []:
        if isinstance(clip, dict) and clip.get("file"):
            lengths[clip["file"]] = clip.get("duration_s")
    return lengths


def _file_row(path, kind, edit_names, excluded, lengths, new=False):
    name = path.name
    return {
        "name": name,
        "kind": kind,
        "size_bytes": path.stat().st_size if path.exists() else 0,
        "length_s": lengths.get(name) if kind == "clip" else None,
        "in_edit": name in edit_names,
        "new": new,
        "excluded": is_excluded(name, excluded),
    }


def _has_proxy(proxy_dir, path):
    return (proxy_dir / proxy_name(path)).is_file()


def project_files(directory):
    """Every clip and photo of a project with its edit state, from proxies and the inbox source."""
    directory = Path(directory)
    proxy_dir = directory / "proxy"
    edit_names = edit_file_names(directory / "edit.json")
    excluded = load_excluded(directory)
    lengths = ingest_lengths(directory / "ingest.json")
    files = []
    seen = set()
    for path in video_files(proxy_dir):
        files.append(_file_row(path, "clip", edit_names, excluded, lengths))
        seen.add(path.name)
    if proxy_dir.is_dir():
        for path in sorted(proxy_dir.iterdir(), key=lambda item: item.name):
            if path.is_file() and is_photo(path):
                files.append(_file_row(path, "photo", edit_names, excluded, lengths))
                seen.add(path.name)
    source = recorded_source(directory)
    if source is not None and source.is_dir():
        for path in video_files(source):
            if path.name in seen or _has_proxy(proxy_dir, path):
                continue
            files.append(_file_row(path, "clip", edit_names, excluded, lengths, new=True))
            seen.add(path.name)
        for path in sorted(source.iterdir(), key=lambda item: item.name):
            if not path.is_file() or not is_photo(path):
                continue
            if path.name in seen or _has_proxy(proxy_dir, path):
                continue
            files.append(_file_row(path, "photo", edit_names, excluded, lengths, new=True))
            seen.add(path.name)
    return files


def _render_file_row(name, row):
    if row["kind"] == "photo":
        meta = f"photo · {format_size_short(row['size_bytes'])}"
    else:
        length = row["length_s"]
        length_text = (
            f"{length:.1f} s"
            if isinstance(length, (int, float)) and not isinstance(length, bool)
            else "clip"
        )
        meta = f"{length_text} · {format_size_short(row['size_bytes'])}"
    if row["excluded"]:
        state = "left out"
    elif row["new"]:
        state = "new"
    elif row["in_edit"]:
        state = "in the edit"
    else:
        state = "not in the edit"
    if row["excluded"]:
        form = (
            f'<form class="file-row" method="post" action="/{html_escape(name)}/exclude-file">'
            f'<input type="hidden" name="name" value="{html_escape(row["name"])}">'
            '<input type="hidden" name="action" value="include">'
            '<button type="submit" class="bring-back">Bring back</button>'
            "</form>"
        )
    else:
        form = (
            f'<form class="file-row" method="post" action="/{html_escape(name)}/exclude-file">'
            f'<input type="hidden" name="name" value="{html_escape(row["name"])}">'
            '<input type="hidden" name="action" value="exclude">'
            '<button type="submit" class="file-del" aria-label="Leave out">'
            '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 3h6l1 2h4v2H4V5h4zm-3 6h12l-1 12H7z"/></svg>'
            "</button></form>"
        )
    return (
        f'<div class="file-row"><span class="file-name">{html_escape(row["name"])}</span>'
        f'<span class="file-meta">{html_escape(meta)}</span>'
        f'<span class="file-state">{html_escape(state)}</span>{form}</div>'
    )


def render_files_panel(directory, name, features=None, consent_text=None):
    """The Files tab: every clip and photo with its state, add files and leave a file out."""
    files = project_files(directory)
    total = len(files)
    new = sum(1 for row in files if row["new"])
    excluded = sum(1 for row in files if row["excluded"])
    rows = "".join(_render_file_row(name, row) for row in files)
    consent = ""
    if consent_text:
        consent = (
            f'<p class="consent-text">{html_escape(consent_text)}</p>'
            '<label class="consent"><input type="checkbox" name="consent" value="1" required>'
            " I agree</label>"
        )
    add = (
        '<details class="add-files"><summary>Add files</summary>'
        f'<form method="post" action="/{html_escape(name)}/add-files" enctype="multipart/form-data">'
        '<div class="drop" data-drop>'
        '<input type="file" name="files" multiple accept="video/*,image/*">'
        '<p class="drop-hint">Drag clips and photos here, or tap to choose. '
        '<span class="drop-count"></span></p></div>'
        f"{consent}"
        '<button class="go" type="submit">Add files</button>'
        "</form></details>"
    )
    new_line = ""
    if new:
        new_line = (
            f'<p class="files-new">{new} new files. They join the next edit. '
            f'<a href="/{html_escape(name)}/?tab=files&reedit=1">Make a new edit</a></p>'
        )
    summary = (
        f'<p class="files-summary">{total} files, {new} new since the last edit, '
        f"{excluded} left out</p>"
    )
    return f"<style>{DROP_STYLE}</style>{summary}{new_line}{rows}{add}"


def render_notebook_panel(notebook, name):
    """Return the collapsible notebook section, or an empty string when no notebook is set."""
    if notebook is None:
        return ""
    lessons = notebook_lessons(notebook)
    waiting = notebook_waiting(notebook)

    def lesson_row(lesson):
        lesson_id = html_escape(str(lesson.get("id") or ""))
        text = html_escape(str(lesson.get("text") or ""))
        label = ""
        if lesson.get("kind") == "proposal" and lesson.get("part"):
            label = f' <span class="proposal">\u2192 channel.fixed.{html_escape(str(lesson["part"]))}</span>'
        return (
            f'<li><span><span class="lesson-id">{lesson_id}</span> {text}{label}</span>'
            f'<form method="post" action="/{html_escape(name)}/notebook-delete">'
            f'<input type="hidden" name="id" value="{lesson_id}">'
            f'<button type="submit">Delete</button></form></li>'
        )

    rows = [lesson_row(lesson) for lesson in lessons]
    inner = "<ul>" + "".join(rows) + "</ul>" if rows else '<p class="empty">No lessons yet.</p>'
    if waiting:
        waiting_rows = "".join(lesson_row(lesson) for lesson in waiting)
        inner += (
            '<p class="notebook-full">The notebook is full. Remove a lesson to make room '
            "for a new one.</p>"
            f'<ul class="waiting">{waiting_rows}</ul>'
        )
    return (
        f'<details class="notebook" id="notebook">'
        f'<summary>Notebook ({len(lessons)} lessons)</summary>{inner}</details>'
    )


def render_director_explanation(directory, shown):
    """The director's cut in plain words: the idea, the structure, the shots and the editor's report."""
    directory = Path(directory)
    plan = load_json(directory / "director_plan.json")
    if not isinstance(plan, dict):
        return '<p class="empty">No director data yet.</p>'
    parts = ["<h2>The director's cut</h2>"]
    parts.append(
        f'<p class="director-idea"><strong>Idea:</strong> {html_escape(str(plan.get("idea") or ""))}</p>'
    )
    structure = plan.get("structure") if isinstance(plan.get("structure"), dict) else {}
    parts.append(
        f'<p class="director-structure"><strong>Structure:</strong> '
        f'{html_escape(str(structure.get("kind") or ""))} — {html_escape(str(structure.get("why") or ""))}</p>'
    )
    beats = structure.get("beats") if isinstance(structure.get("beats"), list) else []
    beat_rows = []
    for beat in beats:
        if not isinstance(beat, dict):
            continue
        beat_rows.append(
            f'<li><strong>{html_escape(str(beat.get("name") or ""))}</strong> — '
            f'{html_escape(str(beat.get("intent") or ""))} ({html_escape(str(beat.get("target_s") or ""))} s)</li>'
        )
    if beat_rows:
        parts.append(f'<ul class="director-beats">{"".join(beat_rows)}</ul>')
    shots = plan.get("shots") if isinstance(plan.get("shots"), list) else []
    shot_rows = []
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        shot_rows.append(
            f'<li><span class="shot-key">{html_escape(str(shot.get("shot_key") or ""))}</span> '
            f'{html_escape(str(shot.get("purpose") or ""))} — {html_escape(str(shot.get("why") or ""))}</li>'
        )
    if shot_rows:
        parts.append(
            f'<details class="director-shots-fold"><summary>Shot by shot ({len(shot_rows)} shots)</summary>'
            f'<ol class="director-shots">{"".join(shot_rows)}</ol></details>'
        )
    parts.append(render_editor_report(directory))
    parts.append(render_director_notes(directory, shown))
    return "".join(parts)


def render_editor_report(directory):
    """The editor's report in plain words: the length, what it could not do and the look-alike neighbours."""
    report = load_json(Path(directory) / "editor_report.json")
    parts = ["<section class=\"director-report\"><h3>Editor's report</h3>"]
    if not isinstance(report, dict):
        parts.append('<p class="empty">No editor report yet.</p>')
        parts.append("</section>")
        return "".join(parts)
    total = html_escape(str(report.get("total_length_s")))
    target = report.get("target_length_s")
    if target is None:
        parts.append(f"<p>{total} s</p>")
    else:
        parts.append(f"<p>{total} s of {html_escape(str(target))} s</p>")
    could_not_do = report.get("could_not_do") if isinstance(report.get("could_not_do"), list) else []
    if could_not_do:
        rows = "".join(f"<li>{html_escape(str(note))}</li>" for note in could_not_do)
        parts.append(f'<ul class="could-not-do">{rows}</ul>')
    similar = report.get("similar_neighbours") if isinstance(report.get("similar_neighbours"), list) else []
    if similar:
        rows = []
        for pair in similar:
            if not isinstance(pair, dict):
                continue
            rows.append(
                f'<li>{html_escape(str(pair.get("first") or ""))} and '
                f'{html_escape(str(pair.get("second") or ""))} look alike '
                f'({html_escape(str(pair.get("score") or ""))})</li>'
            )
        parts.append(
            f'<details class="similar-fold"><summary>Shots that look alike ({len(rows)})</summary>'
            f'<ul class="similar-neighbours">{"".join(rows)}</ul></details>'
        )
    parts.append("</section>")
    return "".join(parts)


def render_director_notes(directory, shown):
    """The notes of the rounds, or the shown edit's own notes when the rounds carry none."""
    directory = Path(directory)
    rounds = load_json(directory / "director_rounds.json")
    round_rows = rounds.get("rounds") if isinstance(rounds, dict) and isinstance(rounds.get("rounds"), list) else []
    notes = []
    for row in round_rows:
        if not isinstance(row, dict):
            continue
        review = row.get("review")
        if not isinstance(review, dict):
            continue
        for note in review.get("notes") or []:
            if isinstance(note, str) and note.strip():
                notes.append((row.get("round"), note))
    parts = ['<section class="director-notes"><h3>Notes</h3>']
    if notes:
        multiple = len(round_rows) > 1
        rows = []
        for round_number, note in notes:
            prefix = f"Round {round_number}: " if multiple else ""
            rows.append(f"<li>{html_escape(prefix + note)}</li>")
        parts.append(f"<ul>{''.join(rows)}</ul>")
    else:
        path = Path(shown["path"]) / "edit.json" if shown else directory / "edit.json"
        edit = load_json(path)
        director = (edit.get("meta") or {}).get("director") if isinstance(edit, dict) else None
        fallback = director.get("notes") if isinstance(director, dict) else None
        if isinstance(fallback, list) and fallback:
            rows = "".join(f"<li>{html_escape(str(note))}</li>" for note in fallback)
            parts.append(f"<ul>{rows}</ul>")
        else:
            parts.append('<p class="empty">No notes.</p>')
    parts.append("</section>")
    return "".join(parts)


def render_debug_panel(directory, name):
    """The Debug tab: the shot list, the raw plan, report, rounds and model calls."""
    directory = Path(directory)
    plan = load_json(directory / "director_plan.json")
    parts = ['<div class="debug"><h2>Debug</h2>']
    if not isinstance(plan, dict):
        parts.append('<p class="empty">No director data yet.</p></div>')
        return "".join(parts)
    edit = load_json(directory / "edit.json")
    slots = edit.get("video") if isinstance(edit, dict) and isinstance(edit.get("video"), list) else []
    plan_shots = {}
    for shot in plan.get("shots") or []:
        if isinstance(shot, dict) and shot.get("id") is not None:
            plan_shots[shot["id"]] = shot
    rows = []
    for slot in slots:
        if not isinstance(slot, dict):
            continue
        shot = plan_shots.get(slot.get("id")) or {}
        if slot.get("kind") == "photo":
            window = "photo"
        else:
            window = f"{slot.get('in_s')}–{slot.get('out_s')}"
        moment = shot.get("moment") if isinstance(shot.get("moment"), dict) else {}
        moment_text = moment.get("at_s")
        if moment_text is None:
            moment_text = moment.get("hint")
        rows.append(
            "<tr>"
            f"<td>{html_escape(str(slot.get('id') or ''))}</td>"
            f"<td>{html_escape(str(slot.get('shot_key') or ''))}</td>"
            f"<td>{html_escape(window)}</td>"
            f"<td>{html_escape(str(shot.get('technique') or ''))}</td>"
            f"<td>{html_escape(str(moment_text if moment_text is not None else ''))}</td>"
            "</tr>"
        )
    parts.append("<h3>Shots</h3>")
    parts.append(
        "<table><thead><tr><th>id</th><th>shot</th><th>window</th><th>technique</th><th>moment</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )
    for heading, filename in (
        ("Plan", "director_plan.json"),
        ("Editor report", "editor_report.json"),
        ("Rounds", "director_rounds.json"),
    ):
        data = load_json(directory / filename)
        parts.append(f"<h3>{heading}</h3><pre>{html_escape(json.dumps(data, ensure_ascii=False))}</pre>")
    parts.append("<h3>Costs and model calls</h3>")
    ledger = load_json(directory / "llm_spend.json")
    entries = ledger.get("entries") if isinstance(ledger, dict) and isinstance(ledger.get("entries"), list) else []
    cost_rows = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        cost_rows.append(
            "<tr>"
            f"<td>{html_escape(str(entry.get('role') or ''))}</td>"
            f"<td>{html_escape(str(entry.get('model') or ''))}</td>"
            f"<td>{html_escape(str(entry.get('cost_usd') or ''))}</td>"
            "</tr>"
        )
    parts.append(
        "<table><thead><tr><th>role</th><th>model</th><th>cost</th></tr></thead>"
        f"<tbody>{''.join(cost_rows)}</tbody></table>"
    )
    total = (edit.get("meta") or {}).get("llm_cost_usd") if isinstance(edit, dict) else None
    total_line = f"Total: {html_escape(str(total))} USD"
    rounds = load_json(directory / "director_rounds.json")
    if isinstance(rounds, dict) and rounds.get("total_cost_usd") is not None:
        total_line += f" (rounds: {html_escape(str(rounds['total_cost_usd']))} USD)"
    parts.append(f"<p>{total_line}</p></div>")
    return "".join(parts)


def render_director_panel(directory, name, notebook=None, wanted=None):
    """The Director tab: the director's cut in plain words, the chat and the collapsible notebook."""
    directory = Path(directory)
    shown = pick_version(list_versions(directory), wanted)
    if shown is not None:
        chat = render_chat_panel(
            directory, name, version_path=shown["path"], version_name=shown["name"]
        )
    else:
        chat = render_chat_panel(directory, name)
    return render_director_explanation(directory, shown) + chat + render_notebook_panel(notebook, name)


def _render_tabs(name, enabled, tab):
    """The project tab bar: Recap, Director, Files, Cuts, Shorts and Debug."""
    labels = dict(TABS)
    def link(key):
        active = ' class="active"' if key == tab else ""
        anchor = "#chat-latest" if key == "director" else ""
        return f'<a href="/{html_escape(name)}/?tab={key}{anchor}"{active}>{html_escape(labels[key])}</a>'

    parts = []
    if "recap" in enabled:
        parts.append(link("recap"))
    if "director" in enabled:
        parts.append(link("director"))
    if "files" in enabled:
        parts.append(link("files"))
    for key in ("cuts", "shorts"):
        if key in enabled:
            parts.append(link(key))
    # Debug stays reachable at ?tab=debug but has no link for now.
    return f'<nav class="tabs">{"".join(parts)}</nav>'


def render_project(name, directory, tab, music_tracks=(), wanted=None, compare_with=None, features=None,
                   feedback_prefill="", reedit_open=False, consent_text=None,
                   brand_logo=DEFAULT_BRAND_LOGO, meta_cost=None, notebook=None):
    """Return the project page with the tabs and the Re-edit form."""
    directory = Path(directory)
    mode_b = is_mode_b(directory)
    has_shorts = (directory / SHORTS_CANDIDATES_FILE).is_file()
    status = project_status(directory)
    report = run_report(directory)
    enabled = []
    for key, label in TABS:
        if key == "cuts" and not mode_b:
            continue
        if key == "shorts" and (not has_shorts or not feature_on(features, "shorts")):
            continue
        if key in ("recap", "shots") and not feature_on(features, key):
            continue
        if key in ("files", "director") and not feature_on(features, "recap"):
            continue
        enabled.append(key)
    if tab not in enabled:
        tab = enabled[0] if enabled else "recap"
    nav = _render_tabs(name, enabled, tab)
    panels = {}
    if "recap" in enabled:
        panels["recap"] = render_recap_panel(directory, name, wanted, compare_with, status, report,
                                             meta_cost=meta_cost)
    if "director" in enabled:
        panels["director"] = render_director_panel(directory, name, notebook=notebook, wanted=wanted)
    if "shots" in enabled:
        panels["shots"] = render_iframe_panel(
            directory,
            "shotlog.html",
            "No shot list yet. It appears when the analysis finishes.",
        )
    if "cuts" in enabled:
        panels["cuts"] = render_cuts_panel(directory, name)
    if "shorts" in enabled:
        panels["shorts"] = render_shorts_panel(directory, name)
    if "files" in enabled:
        panels["files"] = render_files_panel(directory, name, features, consent_text=consent_text)
    panels["debug"] = render_debug_panel(directory, name)
    lede = f'<span class="state badge-{status}">{status}</span>'
    estimate = all_good_estimate(directory)
    if estimate and estimate["shots"]:
        lede += (
            f' <span class="facts num">All good shots would make about '
            f'{format_length(estimate["seconds"])} ({estimate["shots"]} shots)</span>'
        )
    files = project_files(directory)
    total = len(files)
    new = sum(1 for row in files if row["new"])
    excluded = sum(1 for row in files if row["excluded"])
    files_line = (
        f'{total} files, {new} new since the last edit, {excluded} left out · '
        f'<a href="/{html_escape(name)}/?tab=files">Manage files</a>'
    )
    shown = pick_version(list_versions(directory), wanted)
    shown_version = shown["name"] if shown else ""
    reedit = (
        render_reedit(
            name,
            music_tracks,
            features=features,
            feedback_prefill=feedback_prefill,
            files_line=files_line,
            open_=reedit_open,
            facts=load_brief_facts(directory),
            version=shown_version,
        )
        if feature_on(features, "recap")
        else ""
    )
    body = (
        f"<style>{RUN_NOTICE_STYLE}{NOTEBOOK_STYLE}</style><h1>{html_escape(name)}</h1>"
        f'<p class="lede">{lede}</p>'
        f"{render_delete_form(name)}"
        f"{nav}"
        f'<section class="panel">{panels.get(tab, "")}</section>'
        f"{reedit}"
    )
    script_parts = []
    if tab == "recap":
        script_parts += [STRIP_SCRIPT, TICK_SCRIPT, PICK_SCRIPT, COPY_SCRIPT, DELETE_VERSION_SCRIPT]
    script_parts += [LENGTH_SCRIPT, DELETE_SCRIPT, BRIEF_HINTS_SCRIPT]
    if tab == "cuts":
        script_parts.append(CUTS_SCRIPT)
    if tab == "shorts":
        script_parts.append(SHORTS_SCRIPT)
    if tab == "files":
        script_parts += [DROP_SCRIPT, UPLOAD_PROGRESS_SCRIPT, FILES_SCRIPT]
    script = page_script(*script_parts)
    refresh = 20 if status == "running" else None
    return render_page(name, body, active="projects", script=script, refresh=refresh, features=features,
                       brand_logo=brand_logo)


def render_select(name, options, default=None):
    """Return one ``<select>`` with the given (value, label) options."""
    rendered = "".join(
        f'<option value="{html_escape(value)}"'
        f'{" selected" if default == value else ""}>{html_escape(label)}</option>'
        for value, label in options
    )
    return f'<select name="{html_escape(name)}">{rendered}</select>'


def option_fields(music_tracks):
    """The shared option selects, every one defaulting to Auto."""
    music_options = [("auto", "Auto"), ("none", "none")]
    music_options.extend((track, track) for track in music_tracks)
    return [
        (
            "Length",
            render_select(
                "length",
                [
                    ("auto", "Auto"), ("30s", "30s"), ("60s", "60s"), ("90s", "90s"),
                    ("3min", "3 min"), ("all", "All good shots"), ("custom", "Exact seconds\u2026"),
                ],
                default="auto",
            )
            + f'<input class="length-s" type="number" name="length_s" min="{LENGTH_MIN_S}" '
            f'max="{LENGTH_MAX_S}" step="1" inputmode="numeric" placeholder="seconds, e.g. 45" '
            'aria-label="Length in seconds">',
        ),
        (
            "Order",
            render_select(
                "order",
                [("auto", "Auto"), ("chronological", "chronological"), ("best", "best")],
                default="auto",
            ),
        ),
        (
            "Clean the sound",
            render_select("audio_clean", [("auto", "Auto"), ("yes", "yes"), ("no", "no")], default="auto"),
        ),
        (
            "Format",
            render_select(
                "format",
                [("auto", "Auto (16:9)"), ("16x9", "16:9"), ("9x16", "9:16"), ("both", "both")],
                default="auto",
            ),
        ),
        (
            "Speed ramp",
            render_select(
                "speed_ramp",
                [("auto", "Auto (off)"), ("off", "off"), ("on", "on")],
                default="auto",
            ),
        ),
        (
            "Shorts layout",
            render_select(
                "shorts_layout",
                [("auto", "Auto"), ("on", "on"), ("off", "off")],
                default=shorts_layout_default(),
            ),
        ),
        (
            "Title and description",
            render_select("meta", [("auto", "Auto (off)"), ("off", "off"), ("on", "on")],
                          default=recap_meta_default()),
        ),
        ("Music", render_select("music", music_options, default="auto")),
        (
            "Ambient under the music (dB)",
            render_select(
                "ambient_under_music_db",
                [("auto", "Auto"), ("6", "6"), ("8", "8"), ("12", "12"), ("16", "16"), ("20", "20")],
                default="auto",
            ),
        ),
    ]


def is_short_control(control):
    """Selects and number boxes sit two to a row."""
    return control.startswith("<select") or control.startswith('<input type="number"')


def render_form_rows(fields):
    rows = [f"<label>{html_escape(label)}{control}</label>" for label, control in fields]
    paired = []
    index = 0
    while index < len(rows):
        if index + 1 < len(rows) and is_short_control(fields[index][1]) and is_short_control(fields[index + 1][1]):
            paired.append(f'<div class="pair">{rows[index]}{rows[index + 1]}</div>')
            index += 2
        else:
            paired.append(rows[index])
            index += 1
    return "\n".join(paired)


AUTO_HINT = '<p class="hint">Leave anything on Auto and the director decides from the brief and the footage.</p>'


def brief_hints_html():
    """The row of brief hint chips; tapping one appends its line to the brief."""
    chips = "".join(
        f'<button type="button" class="chip" data-line="{html_escape(line)}">'
        f'{html_escape(label)}</button>'
        for label, line in BRIEF_HINTS
    )
    return f'<div class="brief-hints">{chips}</div>'


def facts_from_fields(fields):
    """The four facts from a form's fields (keys fact_place, fact_when, fact_who, fact_occasion)."""
    return {
        name: (fields.get(f"fact_{name}") or "").strip()
        for name, _, _ in FACT_FIELD_SPECS
    }


def brief_facts_fields_html(facts=None, missing=None):
    """A card with the four optional fact inputs, above the brief.

    Input names are ``fact_place``, ``fact_when``, ``fact_who``, ``fact_occasion``;
    values come from ``facts`` (a dict, default empty). A field whose name is in
    ``missing`` gets a ``<span class="fact-hint">Add this for a better title</span>``.
    """
    facts = facts or {}
    missing = set(missing or [])
    rows = []
    for name, label, placeholder in FACT_FIELD_SPECS:
        value = facts.get(name) or ""
        hint = (
            '<span class="fact-hint">Add this for a better title</span>'
            if name in missing
            else ""
        )
        rows.append(
            f"<label>{html_escape(label)}"
            f'<input type="text" name="fact_{name}" value="{html_escape(value)}" '
            f'placeholder="{html_escape(placeholder)}">{hint}</label>'
        )
    return f'<div class="card facts-card">{"".join(rows)}</div>'


def render_delete_form(name):
    """A small form that deletes the project and its inbox source."""
    return f'<form class="delete-project" method="post" action="/{html_escape(name)}/delete"></form>'


def render_delete_version_form(name, version):
    """A small form that deletes one version (never the latest)."""
    number = version["number"]
    question = f"Delete version {number}? Its video and files are removed for good."
    return (
        f'<form class="delete-version" method="post" action="/{html_escape(name)}/delete-version">'
        f'<input type="hidden" name="version" value="{html_escape(version["name"])}">'
        f'<button type="button" class="version-del" data-question="{html_escape(question)}">'
        f"{BIN_ICON}<span>Delete this version</span></button></form>"
    )


DELETE_SCRIPT = """
(function(){var f=document.querySelector('form.delete-project');if(!f)return;
var h=document.querySelector('h1');if(!h)return;
var b=document.createElement('button');b.type='button';b.className='project-del';
b.setAttribute('aria-label','Delete this project');b.innerHTML='__BIN__';h.appendChild(b);
b.addEventListener('click',function(){askYesNo(h.parentNode,'Delete this project?',function(ask){ask.innerHTML='<span>Deleting, about 5 s...</span>';f.submit();});});})();
"""

DELETE_VERSION_SCRIPT = """
(function(){var f=document.querySelector('form.delete-version');if(!f)return;
var b=f.querySelector('button.version-del');if(!b)return;
b.addEventListener('click',function(){var q=b.getAttribute('data-question')||'Delete this version?';
askYesNo(f,q,function(ask){ask.innerHTML='<span>Deleting the version...</span>';f.submit();});});})();
"""

BRIEF_HINTS_SCRIPT = """
(function(){[].forEach.call(document.querySelectorAll('.brief-hints'),function(row){
var box=row.parentNode.querySelector('textarea.brief-input');if(!box)return;
[].forEach.call(row.querySelectorAll('button.chip'),function(chip){
chip.addEventListener('click',function(){var line=chip.getAttribute('data-line')||'';
var value=box.value;if(value&&value.slice(-1)!=='\\n')value+='\\n';
box.value=value+line;box.focus();box.setSelectionRange(box.value.length,box.value.length);});});});})();
"""

# Files tab: each kept file row's exclude form becomes a bin icon that asks
# "Leave out <name>?" with Yes and No; Yes submits the form.
FILES_SCRIPT = """
(function(){
[].forEach.call(document.querySelectorAll('form.file-row'),function(f){
var a=f.querySelector('input[name=action]');if(!a||a.value!=='exclude')return;
var n=f.querySelector('input[name=name]');var label=n?n.value:'this file';
var b=f.querySelector('button');if(!b)return;b.innerHTML='__BIN__';b.setAttribute('aria-label','Leave out '+label);
b.addEventListener('click',function(e){e.preventDefault();
askYesNo(f,'Leave out '+label+'?',function(){f.submit();});});});})();
"""


def render_upload(music_tracks, features=None, consent_text=None, storage_html="", credit_html="",
                  credit_warning_html="", brand_logo=DEFAULT_BRAND_LOGO):
    """Return the Upload page with the form wired to POST /upload."""
    limits = f"{storage_html}{credit_html}"
    drop = (
        '<label class="drop" data-drop>'
        '<input class="drop-input" type="file" name="files" multiple accept="video/*,image/*">'
        f'{DROP_ICON}'
        '<span class="drop-title">Add clips and photos</span>'
        '<span class="drop-hint">Drop them here, or tap to pick from your gallery. '
        '<span class="drop-count"></span></span>'
        '<ul class="drop-list" hidden></ul>'
        f'{f"<span class=drop-limits>{limits}</span>" if limits else ""}'
        "</label>"
    )
    name_field = (
        '<label>Project name<input type="text" name="folder" placeholder="kotor-day-2" '
        'autocomplete="off"></label>'
    )
    brief_card = (
        '<div class="card brief-card"><label>Brief'
        f'<textarea class="brief-input" name="brief" rows="4" '
        f'placeholder="{html_escape(BRIEF_PLACEHOLDER)}"></textarea>'
        f'{brief_hints_html()}</label></div>'
    )
    consent = ""
    start_disabled = ""
    if consent_text:
        consent = (
            f'<p class="consent-text">{html_escape(consent_text)}</p>'
            '<label class="consent"><input type="checkbox" name="consent" value="1" required>'
            " I agree</label>"
        )
        start_disabled = " disabled"
    body = (
        "<h1>New video</h1>"
        '<p class="lede">Add the clips of one day, say what you want, and start.</p>'
        '<form class="upload-form" method="post" action="/upload" enctype="multipart/form-data">'
        f"{drop}"
        '<section class="step"><h2>About the day</h2>'
        f"{name_field}{brief_facts_fields_html()}</section>"
        '<section class="step"><h2>What you want</h2>'
        f"{brief_card}</section>"
        '<details class="step options"><summary><span>Options</span>'
        '<span class="options-state">All on Auto</span></summary>'
        f"{render_form_rows(option_fields(music_tracks))}"
        f"{AUTO_HINT}</details>"
        f"{credit_warning_html}"
        f"{consent}"
        f'<button class="go start" type="submit" name="submit" value="start"{start_disabled}>Upload and start</button>'
        '<div class="upload-progress" hidden><progress max="100" value="0"></progress>'
        '<p class="upload-status" aria-live="polite"></p></div>'
        "</form>"
    )
    return render_page("New video", f"<style>{DROP_STYLE}</style>{body}", active="upload",
                       script=page_script(LENGTH_SCRIPT, DROP_SCRIPT, UPLOAD_PROGRESS_SCRIPT,
                                          BRIEF_HINTS_SCRIPT, CONSENT_SCRIPT),
                       features=features, brand_logo=brand_logo)


def render_reedit(name, music_tracks, features=None, feedback_prefill="", files_line="", open_=False,
                  facts=None, version=""):
    """Return the Re-edit form with the same options plus a feedback box."""
    brief_card = (
        '<div class="card brief-card"><label>Brief'
        f'<textarea class="brief-input" name="brief" rows="4" '
        f'placeholder="{html_escape(BRIEF_PLACEHOLDER)}"></textarea>'
        f'{brief_hints_html()}</label></div>'
    )
    fields = option_fields(music_tracks)
    fields.append(("What should change?", '<textarea name="feedback" rows="3" '
                   f'placeholder="drop 0071/s2, tunnel longer">{html_escape(feedback_prefill)}</textarea>'))
    open_attr = " open" if open_ else ""
    version_field = (
        f'<input type="hidden" name="version" value="{html_escape(version)}">' if version else ""
    )
    return (
        f'<details class="reedit"{open_attr}><summary>Re-edit</summary>'
        f"{files_line}"
        f'<form method="post" action="/{html_escape(name)}/re-edit" '
        'enctype="multipart/form-data">'
        f"{version_field}"
        f"{brief_facts_fields_html(facts)}"
        f"{brief_card}"
        f"{render_form_rows(fields)}"
        f"{AUTO_HINT}"
        '<button class="go" type="submit" name="submit" value="reedit">Re-edit</button>'
        "</form></details>"
    )


def parse_path(raw_path):
    """Return the decoded path segments, or None when the path is unsafe."""
    path = urllib.parse.urlsplit(raw_path).path
    path = urllib.parse.unquote(path)
    if "\\" in path or "\x00" in path:
        return None
    segments = [segment for segment in path.split("/") if segment not in ("", ".")]
    if any(segment == ".." for segment in segments):
        return None
    return segments


def query_param(raw_path, key):
    """The first value of a query parameter, or None."""
    values = urllib.parse.parse_qs(urllib.parse.urlsplit(raw_path).query).get(key, [])
    return values[0] if values else None


def parse_tab(raw_path):
    """Return the requested tab key from the query string, falling back to recap."""
    tab = query_param(raw_path, "tab") or "recap"
    return tab if tab in TAB_KEYS else "recap"


def parse_number(raw_path, key):
    """An integer query parameter, or None."""
    value = query_param(raw_path, key)
    if value is not None and value.isdigit() and len(value) <= 4:
        return int(value)
    return None


def parse_flag(raw_path, key):
    """True when the query parameter is present."""
    return query_param(raw_path, key) is not None


def parse_range(value, size):
    """Return (start, end) for a single byte range, or None when it is invalid."""
    value = (value or "").strip()
    if not value.startswith("bytes="):
        return None
    spec = value[len("bytes="):].strip()
    if "," in spec or "-" not in spec:
        return None
    start_text, end_text = spec.split("-", 1)
    if start_text == "":
        if not end_text.isdigit():
            return None
        suffix = int(end_text)
        if suffix <= 0 or size == 0:
            return None
        return max(0, size - suffix), size - 1
    if not start_text.isdigit():
        return None
    start = int(start_text)
    if end_text == "":
        end = size - 1
    else:
        if not end_text.isdigit():
            return None
        end = int(end_text)
    if size == 0 or start > end or start >= size:
        return None
    return start, min(end, size - 1)


class UploadError(RuntimeError):
    """Raised when an upload request is unacceptable."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class MultipartReader:
    """Stream one multipart/form-data body into fields and files on disk."""

    def __init__(self, stream, boundary, max_total_bytes, max_file_bytes, content_length=None):
        self.stream = stream
        self.delimiter = b"--" + boundary
        self.max_total_bytes = max_total_bytes
        self.max_file_bytes = max_file_bytes
        self.content_length = content_length
        self.buffer = b""
        self.consumed = 0
        self.finished = False

    def _read_more(self):
        if self.content_length is not None and self.consumed >= self.content_length:
            return False
        want = UPLOAD_CHUNK
        if self.content_length is not None:
            want = min(want, self.content_length - self.consumed)
        chunk = self.stream.read1(want) if hasattr(self.stream, "read1") else self.stream.read(want)
        if not chunk:
            return False
        self.consumed += len(chunk)
        if self.consumed > self.max_total_bytes:
            raise UploadError(413, "request body too large")
        self.buffer += chunk
        return True

    def _find(self, marker):
        return self.buffer.find(marker)

    def _consume_headers(self):
        while True:
            end = self.buffer.find(b"\r\n\r\n")
            if end >= 0:
                raw = self.buffer[:end]
                self.buffer = self.buffer[end + 4:]
                return raw
            if not self._read_more():
                raise UploadError(400, "truncated multipart headers")

    def _read_part(self, writer=None, limit=None):
        marker = b"\r\n" + self.delimiter
        written = 0
        while True:
            at = self._find(marker)
            if at >= 0:
                payload, self.buffer = self.buffer[:at], self.buffer[at:]
                if writer is not None and payload:
                    writer(payload)
                    written += len(payload)
                return written
            keep = len(marker) - 1
            payload = self.buffer[:-keep] if len(self.buffer) > keep else b""
            if payload:
                self.buffer = self.buffer[-keep:]
                if writer is not None:
                    writer(payload)
                written += len(payload)
                if limit is not None and written > limit:
                    raise UploadError(413, "file too large")
            if not self._read_more():
                raise UploadError(400, "truncated multipart part")

    def _next_part(self):
        """Consume up to and including the CRLF after a boundary; False at the end."""
        while True:
            if self.buffer.startswith(b"\r\n"):
                self.buffer = self.buffer[2:]
                continue
            if self.buffer.startswith(self.delimiter):
                rest = self.buffer[len(self.delimiter):]
                if rest.startswith(b"--"):
                    self.buffer = rest[2:]
                    self.finished = True
                    return False
                if rest.startswith(b"\r\n"):
                    self.buffer = rest[2:]
                    return True
                if not self._read_more():
                    raise UploadError(400, "malformed multipart boundary")
                continue
            if not self._read_more():
                self.finished = True
                return False

    def parts(self):
        """Yield ``(name, filename, data)`` per part; file bodies are read by the caller."""
        while self._next_part():
            headers_raw = self._consume_headers()
            name, filename = parse_part_headers(headers_raw)
            if filename is None:
                chunks = []
                self._read_part(writer=chunks.append, limit=BRIEF_MAX_CHARS * 4)
                yield name, None, b"".join(chunks)
            else:
                yield name, filename, None


def parse_part_headers(raw):
    """Return ``(name, filename)`` from one part's header block."""
    name = None
    filename = None
    for line in raw.split(b"\r\n"):
        if not line.lower().startswith(b"content-disposition:"):
            continue
        text = line.decode("utf-8", "replace")
        for key, value in re.findall(r'(\w+)="([^"]*)"', text):
            if key == "name":
                name = value
            elif key == "filename":
                filename = value
    return name, filename


def stream_to_file(reader, destination, limit):
    """Write one multipart file part to ``destination`` atomically; return its size."""
    temporary = destination.with_name(destination.name + ".part")

    def writer(payload):
        handle.write(payload)

    written = 0
    try:
        with temporary.open("wb") as handle:
            written = reader._read_part(writer=writer, limit=limit)
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()
    return written


def discard_staging(staging):
    """Remove a staging folder and anything left in it."""
    try:
        for child in staging.iterdir():
            child.unlink()
        staging.rmdir()
    except OSError:
        pass


def parse_upload(reader, inbox):
    """Stream one multipart body into a staging folder under the inbox.

    Returns ``(fields, staged, staging)`` where ``staged`` maps each base name
    to its staged path. Field order does not matter: the caller moves the files
    into the project folder once the folder name is known.
    """
    staging = Path(inbox) / f".upload-{os.getpid()}-{time.time_ns():x}"
    staging.mkdir(parents=True, exist_ok=False)
    fields = {}
    staged = {}
    try:
        for name, filename, data in reader.parts():
            if filename is None:
                fields[name] = (data or b"").decode("utf-8", "replace")
                continue
            base = Path(filename.replace("\\", "/")).name
            if not base or Path(base).suffix.lower() not in UPLOAD_EXTENSIONS:
                raise UploadError(400, f"unsupported file name: {base or filename}")
            if base in staged:
                raise UploadError(400, f"duplicate file name: {base}")
            stream_to_file(reader, staging / base, reader.max_file_bytes)
            staged[base] = staging / base
    except UploadError:
        discard_staging(staging)
        raise
    return fields, staged, staging


def parse_fields_only(reader):
    """Return the form fields of a multipart body that must carry no files."""
    fields = {}
    for name, filename, data in reader.parts():
        if filename is None:
            fields[name] = (data or b"").decode("utf-8", "replace")
            continue
        raise UploadError(400, "this form takes no files")
    return fields


def parse_urlencoded(body):
    """Return the form fields of an ``application/x-www-form-urlencoded`` body."""
    fields = {}
    for name, value in urllib.parse.parse_qsl(
        body.decode("utf-8", "replace"), keep_blank_values=True
    ):
        fields[name] = value
    return fields


def move_staged(staged, destination_dir):
    """Move the staged files into ``destination_dir``; refuse to overwrite anything."""
    destination_dir = Path(destination_dir)
    destination_dir.mkdir(parents=True, exist_ok=True)
    moved = []
    for base in sorted(staged):
        target = destination_dir / base
        if target.exists():
            raise UploadError(409, f"already exists: {base}")
        os.replace(staged[base], target)
        moved.append(base)
    return moved


def move_into_inbox(staged, inbox, folder):
    """Move the staged files to ``inbox/folder``; refuse to overwrite anything."""
    destination_dir = inbox / folder
    destination_dir.mkdir(parents=True, exist_ok=True)
    resolved_dir = destination_dir.resolve()
    if inbox.resolve() not in resolved_dir.parents:
        raise UploadError(400, "refused: destination outside the inbox")
    return move_staged(staged, destination_dir)


def write_text_atomic(path, text):
    """Write a small text file atomically."""
    path = Path(path)
    temporary = path.with_name(path.name + ".part")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def read_brief_file(source):
    """The brief stored next to the uploaded files, or an empty string."""
    try:
        return (Path(source) / "brief.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def validate_shot(value):
    """The shot key from a review tap, or a 400 when it is missing or malformed."""
    shot = (value or "").strip()
    if not SHOT_KEY_RE.match(shot):
        raise UploadError(400, "invalid shot key")
    return shot


def validate_kind(value):
    """The expectation kind from a review tap, or a 400 when it is not one of the two."""
    kind = (value or "").strip()
    if kind not in EXPECTATION_KINDS:
        raise UploadError(400, "invalid kind")
    return kind


def validate_note(value):
    """The optional single-line note, or a 400 when it is longer than the cap."""
    note = (value or "").replace("\r", " ").replace("\n", " ").strip()
    if len(note) > NOTE_MAX_CHARS:
        raise UploadError(400, "note too long")
    return note


def load_expectations_document(path):
    """The expectations YAML as a mapping, or an empty mapping when the file is absent."""
    path = Path(path)
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"cannot read expectations: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("expectations must be a mapping")
    return data


def expectation_stamp(now=None):
    """The UTC timestamp for a review note, or the given value as text."""
    if now is None:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(now, datetime):
        return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return str(now)


def must_include_has(rows, shot):
    """True when ``shot`` already appears in any ``any_of`` list of the must_include rows."""
    for row in rows:
        if isinstance(row, str) and row == shot:
            return True
        if isinstance(row, dict) and shot in [str(key) for key in (row.get("any_of") or [])]:
            return True
    return False


def append_expectation(path, kind, shot, note, now=None):
    """Append one review expectation to the YAML file idempotently and return the document."""
    path = Path(path)
    document = load_expectations_document(path)
    stamp = expectation_stamp(now)
    if kind == "must_include":
        rows = document.get("must_include")
        if not isinstance(rows, list):
            rows = []
        if not must_include_has(rows, shot):
            rows.append({"any_of": [shot], "note": note or f"must be in (phone review {stamp})"})
        document["must_include"] = rows
    else:
        rows = document.get("wrong_label")
        if not isinstance(rows, list):
            rows = []
        if not any(isinstance(row, dict) and str(row.get("shot")) == shot for row in rows):
            rows.append({"shot": shot, "note": note or f"wrong label (phone review {stamp})"})
        document["wrong_label"] = rows
    text = (
        "# Written by scripts/serve.py from phone review taps; machine-owned.\n"
        + yaml.safe_dump(document, sort_keys=False, allow_unicode=True, default_flow_style=False)
    )
    write_text_atomic(path, text)
    return document


def load_cut_review_document(path):
    """The cut review YAML as a mapping with a ``review`` list, or an empty one when absent."""
    path = Path(path)
    if not path.is_file():
        return {"review": []}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"cannot read cut review: {exc}") from exc
    if data is None:
        return {"review": []}
    if not isinstance(data, dict):
        raise ValueError("cut review must be a mapping")
    rows = data.get("review")
    if rows is None:
        data["review"] = []
    elif not isinstance(rows, list):
        raise ValueError("cut review rows must be a list")
    return data


def cut_review_actions(path):
    """``{cut id: action}`` from the workspace's cut_review.yaml, or an empty dict."""
    try:
        document = load_cut_review_document(path)
    except ValueError:
        return {}
    actions = {}
    for row in document.get("review") or []:
        if isinstance(row, dict) and row.get("id"):
            actions[str(row["id"])] = row.get("action")
    return actions


def append_cut_review(path, cut_id, action, note, clip, window_in_s, window_out_s, now=None):
    """Record one phone cut review tap idempotently and return the document."""
    path = Path(path)
    document = load_cut_review_document(path)
    row = {
        "id": cut_id,
        "action": action,
        "clip": clip,
        "window_in_s": window_in_s,
        "window_out_s": window_out_s,
        "note": note,
        "reviewed_at": expectation_stamp(now),
    }
    rows = document.get("review") or []
    replaced = False
    updated = []
    for existing in rows:
        if isinstance(existing, dict) and str(existing.get("id")) == cut_id:
            updated.append(row)
            replaced = True
        else:
            updated.append(existing)
    if not replaced:
        updated.append(row)
    document["review"] = updated
    text = (
        "# Written by scripts/serve.py from phone cut review taps; machine-owned.\n"
        + yaml.safe_dump(document, sort_keys=False, allow_unicode=True, default_flow_style=False)
    )
    write_text_atomic(path, text)
    return document


def validate_cut_id(value):
    """The cut id from a review tap, or a 400 when it is missing or malformed."""
    cut_id = (value or "").strip()
    if not CUT_ID_RE.match(cut_id):
        raise UploadError(400, "invalid cut id")
    return cut_id


def validate_cut_action(value):
    """The keep/cut action from a review tap, or a 400 when it is not one of the two."""
    action = (value or "").strip()
    if action not in CUT_ACTIONS:
        raise UploadError(400, "invalid action")
    return action


def validate_rank(value):
    """The candidate rank from a layout tap, or a 400 when it is missing or not a positive integer."""
    text = (value or "").strip()
    if not text.isdigit() or len(text) > 4:
        raise UploadError(400, "invalid rank")
    rank = int(text)
    if rank < 1:
        raise UploadError(400, "invalid rank")
    return rank


def validate_layout(value):
    """The face/split layout from a layout tap, or a 400 when it is not one of the two."""
    layout = (value or "").strip()
    if layout not in SHORTS_LAYOUTS:
        raise UploadError(400, "invalid layout")
    return layout


def format_timecode(seconds):
    """Seconds as ``MM:SS.d``."""
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return ""
    if value < 0:
        value = 0.0
    minutes, rest = divmod(value, 60)
    return f"{int(minutes):02d}:{rest:04.1f}"


def load_sessions_words(directory):
    """The sessions manifest of a workspace, or an empty list."""
    try:
        document = yaml.safe_load((Path(directory) / "sessions.yaml").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return []
    if not isinstance(document, dict):
        return []
    sessions = document.get("sessions")
    return sessions if isinstance(sessions, list) else []


def session_words_for_clip(sessions, clip):
    """The word JSON path of the session whose camera file matches ``clip``, or None."""
    if not clip:
        return None
    target_name = Path(str(clip)).name
    target_stem = Path(str(clip)).stem
    for session in sessions:
        if not isinstance(session, dict):
            continue
        camera = Path(str(session.get("camera") or ""))
        if camera.name == target_name or camera.stem == target_stem:
            return session.get("words")
    return None


def cut_words_text(directory, decision):
    """The words of a cut span as text, from the session's word JSON; empty when unknown."""
    words_path = session_words_for_clip(load_sessions_words(directory), decision.get("clip"))
    if not words_path:
        return ""
    try:
        data = json.loads(Path(words_path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    start = decision.get("window_in_s")
    end = decision.get("window_out_s")
    if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
        return ""
    texts = []
    for segment in data.get("segments") or []:
        for word in segment.get("words") or []:
            text = str(word.get("word", "")).strip()
            if not text:
                continue
            word_start = word.get("start")
            word_end = word.get("end")
            if not isinstance(word_start, (int, float)) or not isinstance(word_end, (int, float)):
                continue
            if start <= (word_start + word_end) / 2.0 < end:
                texts.append(text)
    return " ".join(texts)


def build_cut_preview(workspace, decision, cache):
    """Cut the decision's span plus one second each side into a cached WAV."""
    document = json.loads((Path(workspace) / "edit.json").read_text(encoding="utf-8"))
    sources = document.get("sources") if isinstance(document, dict) else None
    clip = decision.get("clip")
    source = next(
        (row for row in sources or [] if isinstance(row, dict) and row.get("file") == clip),
        None,
    )
    if source is None:
        raise ValueError("source not found")
    media = Path(str(source.get("path") or ""))
    if not media.is_file():
        raise ValueError("media not found")
    start = decision.get("window_in_s")
    end = decision.get("window_out_s")
    if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
        raise ValueError("bad window")
    span_start = max(0.0, float(start) - 1.0)
    span_end = float(end) + 1.0
    duration = source.get("duration_s")
    if isinstance(duration, (int, float)) and duration > 0:
        span_end = min(span_end, float(duration))
    if span_end <= span_start:
        raise ValueError("empty span")
    cache = Path(cache)
    cache.parent.mkdir(parents=True, exist_ok=True)
    temporary = cache.with_name(cache.name + ".part")
    command = [
        "ffmpeg", "-y",
        "-ss", f"{span_start:.3f}",
        "-i", str(media),
        "-t", f"{span_end - span_start:.3f}",
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        "-f", "wav",
        str(temporary),
    ]
    try:
        result = subprocess.run(command, capture_output=True)
        if result.returncode != 0 or not temporary.is_file():
            raise ValueError("ffmpeg failed")
        os.replace(temporary, cache)
    finally:
        if temporary.exists():
            temporary.unlink()


def exact_length(value):
    """A typed length in whole seconds, or None when the box is empty or out of range."""
    try:
        seconds = int(round(float((value or "").strip().replace(",", "."))))
    except ValueError:
        return None
    if LENGTH_MIN_S <= seconds <= LENGTH_MAX_S:
        return seconds
    return None


def build_recap_command(python, source, workspace, brief, fields, music_dir):
    """The recap.py argv for one upload or re-edit."""
    command = [
        python,
        str(REPO_ROOT / "scripts" / "recap.py"),
        "--source",
        str(source),
        "--workspace",
        str(workspace),
        "--brief",
        brief,
        "--json",
    ]
    length = exact_length(fields.get("length_s"))
    if length is None:
        length = LENGTH_CHOICES.get(fields.get("length") or "auto")
    if length is not None and (length or fields.get("length") == "all"):
        command += ["--target-duration-s", str(length)]
    order = ORDER_CHOICES.get(fields.get("order") or "auto")
    if order:
        command += ["--order", order]
    if (fields.get("audio_clean") or "auto") == "no":
        command.append("--no-audio-clean")
    frame_format = FORMAT_CHOICES.get(fields.get("format") or "auto")
    if frame_format:
        command += ["--format", frame_format]
    if (fields.get("speed_ramp") or "auto") == "on":
        command.append("--speed-ramp")
    meta = fields.get("meta") or "auto"
    if meta == "on":
        command.append("--meta")
    elif meta == "off":
        command.append("--no-meta")
    music = fields.get("music") or "auto"
    if music == "auto":
        command += ["--music", "auto"]
        if music_dir is not None:
            command += ["--music-dir", str(Path(music_dir).expanduser().resolve())]
    elif music and music != "none" and music_dir is not None:
        command += ["--music", str(Path(music_dir).expanduser().resolve() / Path(music).name)]
    ambient = fields.get("ambient_under_music_db") or "auto"
    if ambient in AMBIENT_CHOICES and ambient != "auto":
        command += ["--ambient-under-music-db", ambient]
    feedback = (fields.get("feedback") or "").strip()
    if feedback:
        command += ["--feedback", feedback[:BRIEF_MAX_CHARS]]
    if fields.get("submit") == "reedit":
        command.append("--new-edit")
    return command


def start_learn(workspace, notebook):
    """Spawn the notebook learning pass in the background; never raises, never blocks."""
    if notebook is None:
        return None
    workspace = Path(workspace)
    command = [
        sys.executable,
        str(Path(__file__).resolve().parent / "notebook.py"),
        "--workspace", str(workspace),
        "--notebook", str(notebook),
        "--learn",
        "--json",
    ]
    try:
        log = (workspace / "learn.log").open("ab")
    except OSError as exc:
        print(f"[warn] could not open the learn log: {exc}", file=sys.stderr)
        return None
    try:
        handle = subprocess.Popen(
            command,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            cwd=str(REPO_ROOT),
        )
    except OSError as exc:
        log.close()
        print(f"[warn] could not start the learn pass: {exc}", file=sys.stderr)
        return None
    threading.Thread(target=_reap_learn, args=(handle, log), daemon=True).start()
    return handle.pid


def _reap_learn(handle, log):
    try:
        handle.wait()
    finally:
        try:
            log.close()
        except OSError:
            pass


def _reap_recap(handle, workspace, notebook):
    code = handle.wait()
    if code == 0 and notebook is not None:
        start_learn(workspace, notebook)


def _process_start_time(pid):
    """The start time psutil reports for ``pid``, or None when it cannot be read."""
    import psutil

    try:
        return psutil.Process(pid).create_time()
    except psutil.Error:
        return None


class ToolTimeout(Exception):
    """A tool subprocess did not finish inside its timeout."""


def run_tool_command(command, timeout):
    """Run a tool subprocess with a timeout; raise ToolTimeout when it does not finish."""
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ToolTimeout(f"the tool did not finish within {timeout:g} s") from exc


def start_recap(command, workspace, source, options, notebook=None):
    """Spawn the recap in the background, record ``.run.json`` and return the pid."""
    workspace.mkdir(parents=True, exist_ok=True)
    with (workspace / "run.log").open("ab") as log:
        log.write(f"\n{RUN_MARKER} {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n".encode("utf-8"))
        log.flush()
        handle = subprocess.Popen(
            command,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            cwd=str(REPO_ROOT),
        )
    record = {
        "pid": handle.pid,
        "pid_started": _process_start_time(handle.pid),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "label": "recap",
        "source": str(source),
        "options": options,
        "command": command,
    }
    write_text_atomic(workspace / ".run.json", json.dumps(record, indent=2) + "\n")
    threading.Thread(
        target=_reap_recap, args=(handle, workspace, notebook), daemon=True
    ).start()
    return handle.pid


class WorkspaceHandler(http.server.BaseHTTPRequestHandler):
    """Serve the allowlisted pages and the four finished artifacts."""

    server_version = "yt-serve/2.0"

    def do_GET(self):
        self.handle_request(send_body=True)

    def do_HEAD(self):
        self.handle_request(send_body=False)

    def do_POST(self):
        segments = parse_path(self.path)
        features = self.server.features
        if segments == ["upload"]:
            if not feature_on(features, "upload"):
                self.send_not_found()
                return
            self.handle_upload()
            return
        if len(segments) == 2 and segments[1] == "re-edit":
            if not feature_on(features, "recap"):
                self.send_not_found()
                return
            self.handle_reedit(segments[0])
            return
        if len(segments) == 2 and segments[1] == "stop-run":
            if not feature_on(features, "recap"):
                self.send_not_found()
                return
            self.handle_stop_run(segments[0])
            return
        if len(segments) == 2 and segments[1] == "feedback-reply":
            if not feature_on(features, "recap"):
                self.send_not_found()
                return
            self.handle_feedback_reply(segments[0])
            return
        if len(segments) == 2 and segments[1] == "rewrite-meta":
            if not feature_on(features, "recap"):
                self.send_not_found()
                return
            self.handle_rewrite_meta(segments[0])
            return
        if len(segments) == 2 and segments[1] == "expectations":
            if not feature_on(features, "shots"):
                self.send_not_found()
                return
            self.handle_expectations(segments[0])
            return
        if len(segments) == 2 and segments[1] == "drop-shot":
            if not feature_on(features, "recap"):
                self.send_not_found()
                return
            self.handle_drop_shot(segments[0])
            return
        if len(segments) == 2 and segments[1] == "trim-shot":
            if not feature_on(features, "recap"):
                self.send_not_found()
                return
            self.handle_trim_shot(segments[0])
            return
        if len(segments) == 2 and segments[1] == "add-files":
            if not feature_on(features, "recap"):
                self.send_not_found()
                return
            self.handle_add_files(segments[0])
            return
        if len(segments) == 2 and segments[1] == "exclude-file":
            if not feature_on(features, "recap"):
                self.send_not_found()
                return
            self.handle_exclude_file(segments[0])
            return
        if len(segments) == 2 and segments[1] == "notebook-delete":
            if not feature_on(features, "recap"):
                self.send_not_found()
                return
            self.handle_notebook_delete(segments[0])
            return
        if len(segments) == 2 and segments[1] == "cut-review":
            self.handle_cut_review(segments[0])
            return
        if len(segments) == 2 and segments[1] == "shorts-candidates":
            if not feature_on(features, "shorts"):
                self.send_not_found()
                return
            self.handle_shorts_candidates(segments[0])
            return
        if len(segments) == 2 and segments[1] == "delete":
            self.handle_delete_project(segments[0])
            return
        if len(segments) == 2 and segments[1] == "delete-version":
            if not feature_on(features, "recap"):
                self.send_not_found()
                return
            self.handle_delete_version(segments[0])
            return
        if segments == ["costs", "request"]:
            if not feature_on(features, "requests"):
                self.send_not_found()
                return
            self.handle_request_submit()
            return
        self._method_not_allowed()

    def _boundary(self):
        content_type = self.headers.get("Content-Type") or ""
        match = re.search(r'boundary="?([^";]+)"?', content_type)
        if not match or "multipart/form-data" not in content_type:
            return None
        return match.group(1).encode("utf-8")

    def _reader(self):
        boundary = self._boundary()
        if boundary is None:
            raise UploadError(400, "expected multipart/form-data")
        length = int(self.headers.get("Content-Length") or 0)
        if length > self.server.max_total_bytes:
            raise UploadError(413, "request body too large")
        return MultipartReader(
            self.rfile,
            boundary,
            self.server.max_total_bytes,
            self.server.max_file_bytes,
            content_length=length,
        )

    def _check_storage_capacity(self):
        """Refuse an upload that would pass the storage limit, before any byte is written."""
        if self.server.storage_gb is None:
            return
        length = int(self.headers.get("Content-Length") or 0)
        used = storage_usage_bytes(self.server.root, self.server.inbox)
        if used + length > self.server.storage_gb * BYTES_PER_GB:
            raise UploadError(
                413,
                f"storage limit reached: {format_gb(used)} of "
                f"{self.server.storage_gb:g} GB used",
            )

    def _form_fields(self):
        """Read and parse an application/x-www-form-urlencoded body, or raise UploadError."""
        content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if content_type != "application/x-www-form-urlencoded":
            raise UploadError(400, "expected application/x-www-form-urlencoded")
        length = int(self.headers.get("Content-Length") or 0)
        if length > self.server.max_total_bytes:
            raise UploadError(413, "request body too large")
        return parse_urlencoded(self.rfile.read(length))

    def handle_upload(self):
        """Store the uploaded files in the inbox and start the recap."""
        staging = None
        try:
            reader = self._reader()
            self._check_storage_capacity()
            fields, staged, staging = parse_upload(reader, self.server.inbox)
            if not staged:
                raise UploadError(400, "no files uploaded")
            folder = (fields.get("folder") or "").strip()
            if not FOLDER_RE.match(folder):
                raise UploadError(400, "invalid folder name")
            brief = (fields.get("brief") or "").strip()
            if not brief:
                raise UploadError(400, "brief is required")
            if len(brief) > BRIEF_MAX_CHARS:
                raise UploadError(400, "brief too long")
            music = fields.get("music") or "auto"
            if music not in ("auto", "none") and not (
                self.server.music_dir is not None
                and (Path(self.server.music_dir).expanduser() / Path(music).name).is_file()
                and Path(music).suffix.lower() in MUSIC_EXTENSIONS
            ):
                raise UploadError(400, "unknown music track")
            if self.server.consent_text and not fields.get("consent"):
                raise UploadError(400, "consent is required")
            source = self.server.inbox / folder
            if project_status(self.server.root / folder) == "running":
                raise UploadError(409, "already running")
            move_into_inbox(staged, self.server.inbox, folder)
            write_text_atomic(source / "brief.txt", brief + "\n")
        except UploadError as exc:
            if staging is not None:
                discard_staging(staging)
            self.send_error_text(exc.status, exc.message)
            return
        finally:
            if staging is not None and staging.exists():
                discard_staging(staging)
        self._start_for(fields, source, folder)

    def handle_reedit(self, project):
        """Re-run only the edit and the render with the form options and feedback."""
        workspace = self.server.root / project
        if project_status(workspace) == "running":
            self.send_error_text(409, "already running")
            return
        marker = workspace / ".run.json"
        try:
            if not marker.is_file():
                raise UploadError(409, "no recorded source for this project")
            data = json.loads(marker.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise UploadError(409, "unreadable .run.json")
            source = Path(data.get("source") or "")
            if not source.is_dir():
                raise UploadError(409, "recorded source is gone")
            fields = parse_fields_only(self._reader())
        except UploadError as exc:
            self.send_error_text(exc.status, exc.message)
            return
        except (OSError, ValueError):
            self.send_error_text(409, "unreadable .run.json")
            return
        if fields.get("approved"):
            try:
                append_feedback_action(workspace, "approved", fields.get("feedback") or "")
            except OSError:
                pass
        self._start_for(fields, source, project, reedit=True)

    def handle_stop_run(self, project):
        """Stop the run in progress and show the previous version."""
        workspace = self.server.root / project
        if not workspace.is_dir() or not is_project(workspace):
            self.send_error_text(404, "unknown project")
            return
        if project_status(workspace) != "running":
            self.send_error_text(409, "nothing is running")
            return
        stop_run(workspace)
        self.send_redirect(f"/{project}/?tab=recap")

    def handle_feedback_reply(self, project):
        """The chat with the director: one director call answers the message; start no run."""
        workspace = self.server.root / project
        if not workspace.is_dir() or not is_project(workspace):
            self.send_error_text(404, "unknown project")
            return
        try:
            fields = parse_fields_only(self._reader())
        except UploadError as exc:
            self.send_error_text(exc.status, exc.message)
            return
        feedback = (fields.get("feedback") or "").strip()
        if not feedback:
            self.send_error_text(400, "write what should change first")
            return
        command = [
            sys.executable,
            str(Path(__file__).resolve().parent / "llm_director.py"),
            "--workspace", str(workspace),
            "--chat", feedback,
            "--json",
        ]
        version = (fields.get("version") or "").strip()
        if valid_version(version):
            command += ["--version", version]
        result = self.run_tool(command, FEEDBACK_TIMEOUT_S)
        if result is None:
            return
        if result.returncode != 0:
            message = (result.stderr or "").strip().splitlines()[-1:] or ["the director could not answer"]
            self.send_error_text(400 if result.returncode == 2 else 502, message[0])
            return
        try:
            summary = json.loads((result.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            summary = None
        reply = summary.get("reply") if isinstance(summary, dict) else None
        if not isinstance(reply, str) or not reply.strip():
            self.send_error_text(502, "the director gave no answer")
            return
        can_do = normalise_can_do(summary.get("can_do"))
        missing_tool = summary.get("missing_tool")
        missing_tool = missing_tool if isinstance(missing_tool, str) and missing_tool.strip() else None
        if can_do in ("part", "none") and missing_tool is not None and self.server.requests is not None:
            try:
                append_request(
                    self.server.requests,
                    {
                        "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                        "type": "missing_tool",
                        "text": f"{missing_tool}: {feedback}",
                        "contact": "",
                        "backed": False,
                    },
                )
            except OSError:
                pass
        location = f"/{project}/?tab=director"
        if valid_version(version):
            location += f"&v={int(version.lstrip('v'))}"
        self.send_redirect(location + "#chat-latest")

    def handle_rewrite_meta(self, project):
        """Save the four facts and rewrite the shown version's title and description."""
        workspace = self.server.root / project
        if not workspace.is_dir() or not is_project(workspace):
            self.send_error_text(404, "unknown project")
            return
        try:
            fields = parse_fields_only(self._reader())
        except UploadError as exc:
            self.send_error_text(exc.status, exc.message)
            return
        version = (fields.get("version") or "").strip()
        target = workspace / "versions" / version
        if not (valid_version(version) and target.is_dir()):
            target = workspace
            version = ""
        facts = facts_from_fields(fields)
        write_brief_facts(target, facts)
        write_brief_facts(workspace, facts)
        command = [
            sys.executable,
            str(Path(__file__).resolve().parent / "recap_meta.py"),
            "--workspace", str(target),
            "--force",
            "--json",
        ]
        result = self.run_tool(command, META_TIMEOUT_S)
        if result is None:
            return
        if result.returncode != 0:
            message = (result.stderr or "").strip().splitlines()[-1:] or ["the title could not be rewritten"]
            self.send_error_text(400 if result.returncode == 2 else 500, message[0])
            return
        try:
            summary = json.loads((result.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            summary = None
        cost = summary.get("llm_cost_usd") if isinstance(summary, dict) else None
        if cost is None:
            cost = 0.0
        location = f"/{project}/?tab=recap&meta_cost={cost}"
        if version:
            location += f"&v={int(version[1:])}"
        self.send_redirect(location)

    def _edit_drop_request(self, project, build_extra):
        """Shared body of the drop/trim routes: check the project, read the form, run edit_drop.py.

        ``build_extra(fields)`` returns the extra edit_drop.py arguments, or None after
        sending a 400 error.
        """
        workspace = self.server.root / project
        if not (workspace / "versions").is_dir():
            self.send_error_text(404, "no such project")
            return
        if project_status(workspace) == "running":
            self.send_error_text(409, "already running")
            return
        try:
            fields = parse_fields_only(self._reader())
        except UploadError as exc:
            self.send_error_text(exc.status, exc.message)
            return
        extra = build_extra(fields)
        if extra is None:
            return
        command = [sys.executable, str(Path(__file__).resolve().parent / "edit_drop.py"),
                   "--workspace", str(workspace), "--json", *extra]
        version = fields.get("version") or ""
        if valid_version(version):
            command += ["--version", version]
        result = self.run_tool(command, EDIT_DROP_TIMEOUT_S)
        if result is None:
            return
        if result.returncode != 0:
            message = (result.stderr or "").strip().splitlines()[-1:] or ["edit_drop failed"]
            self.send_error_text(400 if result.returncode == 2 else 500, message[0])
            return
        start_learn(workspace, self.server.notebook)
        self.send_redirect(f"/{project}/?tab=recap")

    def handle_drop_shot(self, project):
        """Remove shots from a version with edit_drop.py and show the new version."""
        def build_extra(fields):
            numbers = re.findall(r"\d+", fields.get("shots") or "")
            if not numbers:
                self.send_error_text(400, "give the number of the shot to remove")
                return None
            extra = []
            for number in numbers:
                extra += ["--drop", number]
            return extra

        self._edit_drop_request(project, build_extra)

    def handle_trim_shot(self, project):
        """Make a shot longer or shorter with edit_drop.py and show the new version."""
        def build_extra(fields):
            shot = (fields.get("shot") or "").strip()
            delta = (fields.get("delta") or "").strip()
            if not re.fullmatch(r"\d+", shot) or not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", delta):
                self.send_error_text(400, "give the shot number and the change in seconds")
                return None
            return ["--trim", f"{shot}:{delta}"]

        self._edit_drop_request(project, build_extra)

    def handle_add_files(self, project):
        """Store more files in the project's recorded inbox source folder."""
        workspace = self.server.root / project
        if not workspace.is_dir() or not is_project(workspace):
            self.send_error_text(404, "unknown project")
            return
        if project_status(workspace) == "running":
            self.send_error_text(409, "already running")
            return
        source = recorded_source(workspace)
        if source is None or not source.is_dir():
            self.send_error_text(409, "no recorded source for this project")
            return
        staging = None
        try:
            reader = self._reader()
            self._check_storage_capacity()
            fields, staged, staging = parse_upload(reader, self.server.inbox)
            if not staged:
                raise UploadError(400, "no files uploaded")
            if self.server.consent_text and not fields.get("consent"):
                raise UploadError(400, "consent is required")
            move_staged(staged, source)
        except UploadError as exc:
            if staging is not None:
                discard_staging(staging)
            self.send_error_text(exc.status, exc.message)
            return
        finally:
            if staging is not None and staging.exists():
                discard_staging(staging)
        self.send_redirect(f"/{project}/?tab=files")

    def handle_exclude_file(self, project):
        """Leave a file out of the edit, or bring it back, in the workspace's excluded.json."""
        workspace = self.server.root / project
        if not workspace.is_dir() or not is_project(workspace):
            self.send_error_text(404, "unknown project")
            return
        try:
            fields = self._form_fields()
        except UploadError as exc:
            self.send_error_text(exc.status, exc.message)
            return
        name = (fields.get("name") or "").strip()
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            self.send_error_text(400, "invalid file name")
            return
        action = (fields.get("action") or "exclude").strip() or "exclude"
        if action not in ("exclude", "include"):
            self.send_error_text(400, "invalid action")
            return
        try:
            if action == "include":
                include_name(workspace, name)
            else:
                exclude_name(workspace, name)
        except OSError as exc:
            self.send_error_text(500, f"could not save the file list: {exc}")
            return
        self.send_redirect(f"/{project}/?tab=files")

    def handle_notebook_delete(self, project):
        """Remove one lesson from the instance notebook with notebook.py."""
        workspace = self.server.root / project
        if self.server.notebook is None or not workspace.is_dir() or not is_project(workspace):
            self.send_error_text(404, "unknown project")
            return
        try:
            fields = self._form_fields()
        except UploadError as exc:
            self.send_error_text(exc.status, exc.message)
            return
        lesson_id = (fields.get("id") or "").strip()
        if not lesson_id:
            self.send_error_text(400, "give the lesson id to remove")
            return
        command = [
            sys.executable,
            str(Path(__file__).resolve().parent / "notebook.py"),
            "--notebook", str(self.server.notebook),
            "--remove", lesson_id,
            "--json",
        ]
        result = self.run_tool(command, NOTEBOOK_TIMEOUT_S)
        if result is None:
            return
        if result.returncode != 0:
            message = (result.stderr or "").strip().splitlines()[-1:] or ["the lesson could not be removed"]
            self.send_error_text(400 if result.returncode == 2 else 500, message[0])
            return
        self.send_redirect(f"/{project}/?tab=director#notebook")

    def handle_delete_project(self, project):
        """Delete the workspace and its inbox source; refuse while a run is going."""
        workspace = self.server.root / project
        if not workspace.is_dir() or not is_project(workspace):
            self.send_error_text(404, "unknown project")
            return
        if project_status(workspace) == "running":
            self.send_error_text(409, "already running")
            return
        source = None
        marker = workspace / ".run.json"
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
            source = Path(data.get("source") or "") if isinstance(data, dict) else None
        except (OSError, ValueError):
            source = None
        try:
            if source is not None and self.server.inbox is not None:
                inbox = Path(self.server.inbox).resolve()
                resolved = source.resolve()
                if resolved != inbox and inbox in resolved.parents and resolved.is_dir():
                    shutil.rmtree(resolved)
            shutil.rmtree(workspace)
        except OSError as exc:
            self.send_error_text(500, f"could not delete the project: {exc}")
            return
        self.send_redirect("/")

    def handle_delete_version(self, project):
        """Delete one version folder; refuse the latest and while a run is going."""
        workspace = self.server.root / project
        if not workspace.is_dir() or not is_project(workspace):
            self.send_error_text(404, "unknown project")
            return
        if project_status(workspace) == "running":
            self.send_error_text(409, "already running")
            return
        try:
            fields = self._form_fields()
        except UploadError as exc:
            self.send_error_text(exc.status, exc.message)
            return
        version = (fields.get("version") or "").strip()
        if not valid_version(version):
            self.send_error_text(400, "invalid version")
            return
        versions = list_versions(workspace)
        if not versions:
            self.send_error_text(404, "unknown version")
            return
        if version == versions[-1]["name"]:
            self.send_error_text(409, "cannot delete the latest version")
            return
        root = (workspace / "versions").resolve()
        target = (workspace / "versions" / version).resolve()
        if target.parent != root or not target.is_dir():
            self.send_error_text(404, "unknown version")
            return
        try:
            shutil.rmtree(target)
        except OSError as exc:
            self.send_error_text(500, f"could not delete the version: {exc}")
            return
        start_learn(workspace, self.server.notebook)
        self.send_redirect(f"/{project}/?tab=recap")

    def handle_expectations(self, project):
        """Append one phone-review expectation to the workspace's expectations.yaml."""
        workspace = self.server.root / project
        if not workspace.is_dir() or not is_project(workspace):
            self.send_error_text(404, "unknown project")
            return
        try:
            fields = self._form_fields()
        except UploadError as exc:
            self.send_error_text(exc.status, exc.message)
            return
        try:
            shot = validate_shot(fields.get("shot"))
            kind = validate_kind(fields.get("kind"))
            note = validate_note(fields.get("note"))
        except UploadError as exc:
            self.send_error_text(exc.status, exc.message)
            return
        try:
            append_expectation(workspace / EXPECTATIONS_FILE, kind, shot, note)
        except (OSError, ValueError):
            self.send_error_text(400, "unreadable expectations")
            return
        self.send_json({"ok": True, "shot": shot, "kind": kind, "file": EXPECTATIONS_FILE})

    def handle_cut_review(self, project):
        """Record one phone cut review tap in the workspace's cut_review.yaml."""
        workspace = self.server.root / project
        if not workspace.is_dir() or not is_project(workspace):
            self.send_error_text(404, "unknown project")
            return
        try:
            fields = self._form_fields()
        except UploadError as exc:
            self.send_error_text(exc.status, exc.message)
            return
        try:
            cut_id = validate_cut_id(fields.get("id"))
            action = validate_cut_action(fields.get("action"))
            note = validate_note(fields.get("note"))
        except UploadError as exc:
            self.send_error_text(exc.status, exc.message)
            return
        decision = next((row for row in cut_decisions(workspace) if row["id"] == cut_id), None)
        if decision is None:
            self.send_error_text(400, "unknown cut")
            return
        try:
            append_cut_review(
                workspace / CUT_REVIEW_FILE,
                cut_id,
                action,
                note,
                decision.get("clip"),
                decision.get("window_in_s"),
                decision.get("window_out_s"),
            )
        except (OSError, ValueError):
            self.send_error_text(400, "unreadable cut review")
            return
        self.send_json({"ok": True, "id": cut_id, "action": action, "file": CUT_REVIEW_FILE})

    def handle_shorts_candidates(self, project):
        """Rewrite one Shorts candidate's layout in the workspace's shorts_candidates.json."""
        workspace = self.server.root / project
        if not workspace.is_dir() or not is_project(workspace):
            self.send_error_text(404, "unknown project")
            return
        try:
            fields = self._form_fields()
        except UploadError as exc:
            self.send_error_text(exc.status, exc.message)
            return
        try:
            rank = validate_rank(fields.get("rank"))
            layout = validate_layout(fields.get("layout"))
        except UploadError as exc:
            self.send_error_text(exc.status, exc.message)
            return
        path = workspace / SHORTS_CANDIDATES_FILE
        if not path.is_file():
            self.send_error_text(400, "no shorts candidates")
            return
        if not any(row.get("rank") == rank for row in load_shorts_candidates(workspace)):
            self.send_error_text(400, "unknown rank")
            return
        if layout == "split" and "split" not in shorts_layout_options(workspace):
            self.send_error_text(400, "split is not available for a camera-only project")
            return
        try:
            set_candidate_layout(path, rank, layout)
        except (OSError, ValueError):
            self.send_error_text(400, "unreadable shorts candidates")
            return
        self.send_json({"ok": True, "rank": rank, "layout": layout})

    def handle_request_submit(self):
        """Append one feedback/request JSON line to the requests file and redirect back."""
        if self.server.requests is None:
            self.send_error_text(404, "requests are not set up")
            return
        try:
            fields = self._form_fields()
        except UploadError as exc:
            self.send_error_text(exc.status, exc.message)
            return
        text = (fields.get("text") or "").strip()
        if not text:
            self.send_error_text(400, "text is required")
            return
        if len(text) > REQUESTS_MAX_CHARS:
            self.send_error_text(400, "text too long")
            return
        contact = (fields.get("contact") or "").strip()
        if len(contact) > CONTACT_MAX_CHARS:
            self.send_error_text(400, "contact too long")
            return
        request_type = (fields.get("type") or "Feedback").strip() or "Feedback"
        if request_type not in REQUEST_TYPES:
            self.send_error_text(400, "invalid type")
            return
        backed = (fields.get("backed") or "").strip().lower() in ("1", "on", "true", "yes")
        line = {
            "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "type": request_type,
            "text": text,
            "contact": contact,
            "backed": backed,
        }
        try:
            append_request(self.server.requests, line)
        except OSError:
            self.send_error_text(500, "could not save the request")
            return
        self.send_redirect("/costs?thanks=1")

    def handle_cut_audio(self, project, send_body):
        """Serve a short WAV preview of one cut span, cached under cut_previews/."""
        workspace = self.server.root / project
        if not workspace.is_dir() or not is_project(workspace):
            self.send_error_text(404, "unknown project")
            return
        values = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("id", [])
        raw_id = (values[0] if values else "").strip()
        if not CUT_ID_RE.match(raw_id):
            self.send_error_text(400, "invalid cut id")
            return
        decision = next((row for row in cut_decisions(workspace) if row["id"] == raw_id), None)
        if decision is None:
            self.send_error_text(404, "unknown cut")
            return
        cache = workspace / CUT_PREVIEW_DIR / f"{raw_id}.wav"
        if not cache.is_file():
            try:
                build_cut_preview(workspace, decision, cache)
            except (OSError, ValueError):
                self.send_error_text(404, "cannot build the preview")
                return
        self.send_wav(cache, send_body)

    def _start_for(self, fields, source, folder, reedit=False):
        workspace = self.server.root / folder
        if project_status(workspace) == "running":
            self.send_error_text(409, "already running")
            return
        brief = (fields.get("brief") or "").strip() or read_brief_file(source)
        if not brief:
            self.send_error_text(400, "brief is required")
            return
        facts = facts_from_fields(fields)
        write_brief_facts(source, facts)
        write_brief_facts(self.server.root / folder, facts)
        command = build_recap_command(
            sys.executable, source, workspace, brief, fields, self.server.music_dir
        )
        try:
            start_recap(
                command,
                workspace,
                source,
                fields,
                notebook=self.server.notebook if reedit else None,
            )
        except OSError as exc:
            self.send_error_text(500, f"could not start the recap: {exc}")
            return
        self.send_redirect(f"/{folder}/")

    def run_tool(self, command, timeout):
        """Run a tool subprocess; a timeout is a 504 with plain text."""
        try:
            return run_tool_command(command, timeout)
        except ToolTimeout as exc:
            self.send_error_text(504, str(exc))
            return None

    def send_error_text(self, status, message):
        body = (message + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, payload):
        body = (json.dumps(payload) + "\n").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_redirect(self, location):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _method_not_allowed(self):
        self.send_response(405)
        self.send_header("Allow", "GET, HEAD")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_PUT = _method_not_allowed
    do_DELETE = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_OPTIONS = _method_not_allowed

    def collect_entries(self):
        """Return one list entry per project with its status, artifacts and card facts."""
        root = self.server.root
        entries = []
        for name in discover_projects(root):
            directory = root / name
            status = project_status(directory)
            step = None
            if status == "running":
                report = run_report(directory)
                current = report.get("current")
                if current:
                    step = STATION_PLAIN_NAMES.get(current, current)
            entries.append(
                {
                    "name": name,
                    "status": status,
                    "artifacts": existing_artifacts(directory),
                    "summary": edit_summary(directory),
                    "date": project_date(directory),
                    "poster": (directory / "thumbs" / "poster.jpg").is_file(),
                    "step": step,
                }
            )
        return entries

    def handle_costs_json(self):
        """Serve the ledger totals as JSON for another instance's Costs page."""
        if self.server.ledger is None or not Path(self.server.ledger).is_file():
            self.send_not_found()
            return
        try:
            connection = connect_ledger(self.server.ledger)
            try:
                totals = compute_totals(connection, upkeep_percent=upkeep_percent())
                fixed_notes = [e["note"] for e in list_entries(connection, "fixed_monthly") if e.get("note")]
                donations = [
                    {"date": e["date"], "amount_usd": e["amount_usd"], "note": e.get("note") or ""}
                    for e in list_entries(connection, "donation")
                ]
            finally:
                connection.close()
        except (sqlite3.Error, OSError):
            self.send_error_text(500, "the ledger could not be read")
            return
        self.send_json({"ok": True, **totals, "fixed_notes": fixed_notes, "donations": donations})

    def handle_request(self, send_body):
        """Route one request against the allowlist and write the response."""
        root = self.server.root
        segments = parse_path(self.path)
        if segments is None:
            self.send_not_found()
            return
        features = self.server.features
        if not segments:
            self.send_html(
                render_index(self.collect_entries(), features=features,
                             brand_logo=self.server.brand_logo),
                send_body,
            )
            return
        if segments == ["brand"]:
            self.send_html(render_brand_page(self.server), send_body)
            return
        if segments == ["favicon.svg"]:
            self.send_svg(BRAND_DIR / f"{self.server.brand_logo}.svg", send_body)
            return
        if len(segments) == 2 and segments[0] == "brand" and segments[1] in {
            f"{name}.svg" for name in BRAND_OPTIONS
        }:
            self.send_svg(BRAND_DIR / segments[1], send_body)
            return
        if segments == ["upload"]:
            if not feature_on(features, "upload"):
                self.send_not_found()
                return
            self.send_html(
                render_upload(
                    list_music_tracks(self.server.music_dir),
                    features=features,
                    consent_text=self.server.consent_text,
                    storage_html=storage_line(self.server),
                    credit_html=credit_line(self.server),
                    credit_warning_html=credit_warning(self.server),
                    brand_logo=self.server.brand_logo,
                ),
                send_body,
            )
            return
        if segments == ["costs"]:
            if not feature_on(features, "costs"):
                self.send_not_found()
                return
            self.send_html(
                render_costs(self.server, thanks=parse_flag(self.path, "thanks")), send_body
            )
            return
        if segments == ["costs.json"]:
            if not feature_on(features, "costs"):
                self.send_not_found()
                return
            self.handle_costs_json()
            return
        if len(segments) == 1:
            directory = root / segments[0]
            if not directory.is_dir() or not is_project(directory):
                self.send_not_found()
                return
            self.send_html(
                render_project(
                    segments[0],
                    directory,
                    parse_tab(self.path),
                    list_music_tracks(self.server.music_dir),
                    wanted=parse_number(self.path, "v"),
                    compare_with=parse_number(self.path, "with"),
                    features=features,
                    feedback_prefill=query_param(self.path, "feedback") or "",
                    reedit_open=parse_flag(self.path, "reedit"),
                    consent_text=self.server.consent_text,
                    brand_logo=self.server.brand_logo,
                    meta_cost=query_param(self.path, "meta_cost"),
                    notebook=self.server.notebook,
                ),
                send_body,
            )
            return
        if len(segments) == 2 and segments[1] == "cut-audio":
            self.handle_cut_audio(segments[0], send_body)
            return
        if len(segments) == 2 and segments[1] in ("delete", "delete-version"):
            self._method_not_allowed()
            return
        if len(segments) == 2:
            artifact = segments[1]
            if artifact not in SERVED_FILES:
                self.send_not_found()
                return
            part = ARTIFACT_FEATURES.get(artifact)
            if part is not None and not feature_on(features, part):
                self.send_not_found()
                return
            directory = root / segments[0]
            target = directory / artifact
            if not directory.is_dir() or not target.is_file():
                self.send_not_found()
                return
            if artifact == "shotlog.html":
                self.send_html(shotlog_with_edit(target, directory), send_body)
                return
            self.send_file(target, send_body)
            return
        if len(segments) == 4 and segments[1] == "versions" and valid_version(segments[2]):
            artifact = segments[3]
            part = ARTIFACT_FEATURES.get(artifact)
            if part is not None and not feature_on(features, part):
                self.send_not_found()
                return
            directory = root / segments[0]
            target = directory / "versions" / segments[2] / artifact
            if artifact not in SERVED_FILES or not is_project(directory) or not target.is_file():
                self.send_not_found()
                return
            self.send_file(target, send_body)
            return
        if len(segments) == 3 and segments[1] == "thumbs":
            self.handle_thumb(root / segments[0], segments[2], send_body)
            return
        if (
            len(segments) == 5
            and segments[1] == "versions"
            and valid_version(segments[2])
            and segments[3] == "thumbs"
        ):
            self.handle_thumb(root / segments[0] / "versions" / segments[2], segments[4], send_body)
            return
        self.send_not_found()

    def handle_thumb(self, directory, name, send_body):
        """Serve one project thumbnail (poster or shot-N), or a 404."""
        if not feature_on(self.server.features, "recap") or not THUMB_NAME_RE.match(name):
            self.send_not_found()
            return
        if not is_project(directory):
            self.send_not_found()
            return
        target = Path(directory) / "thumbs" / name
        if not target.is_file():
            self.send_not_found()
            return
        self.send_file(target, send_body)

    def send_not_found(self):
        self.send_response(404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_not_implemented(self):
        body = b"Upload is not wired yet: the next task connects the POST handler.\n"
        self.send_response(501)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, text, send_body):
        data = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            self.wfile.write(data)

    def send_file(self, path, send_body):
        size = path.stat().st_size
        start, end, status = 0, max(size - 1, 0), 200
        range_header = self.headers.get("Range")
        if range_header is not None:
            parsed = parse_range(range_header, size)
            if parsed is None:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end = parsed
            status = 206
        length = end - start + 1 if size else 0
        self.send_response(status)
        self.send_header("Content-Type", content_type_for(path))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if not send_body or not length:
            return
        with path.open("rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def send_bytes(self, path, content_type, send_body):
        """Serve one file's bytes with the given Content-Type."""
        data = Path(path).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            self.wfile.write(data)

    def send_wav(self, path, send_body):
        self.send_bytes(path, "audio/wav", send_body)

    def send_svg(self, path, send_body):
        """Serve one brand SVG from BRAND_DIR, or a 404 when it is missing or outside it."""
        path = Path(path)
        try:
            inside = path.resolve().parent == BRAND_DIR.resolve()
        except OSError:
            inside = False
        if not inside or not path.is_file():
            self.send_not_found()
            return
        self.send_bytes(path, "image/svg+xml", send_body)


class WorkspaceServer(http.server.ThreadingHTTPServer):
    """Threading HTTP server that knows the workspace root, inbox and limits."""

    daemon_threads = True

    def __init__(self, address, root, music_dir, inbox, max_file_bytes, max_total_bytes,
                 ledger=None, requests=None, donation_links=None, features=None, consent_text=None,
                 storage_gb=None, credit_warn_usd=None, project_totals_url=None,
                 brand_logo=DEFAULT_BRAND_LOGO, notebook=None):
        self.root = Path(root)
        self.music_dir = music_dir
        self.inbox = inbox
        self.max_file_bytes = max_file_bytes
        self.max_total_bytes = max_total_bytes
        self.ledger = Path(ledger) if ledger is not None else None
        self.requests = Path(requests) if requests is not None else None
        self.donation_links = donation_links
        self.features = set(features) if features is not None else set(WEB_FEATURES)
        self.consent_text = consent_text
        self.storage_gb = storage_gb
        self.credit_warn_usd = credit_warn_usd if credit_warn_usd is not None else DEFAULT_CREDIT_WARN_USD
        self.project_totals_url = project_totals_url
        self.brand_logo = brand_logo
        self.notebook = Path(notebook) if notebook is not None else None
        super().__init__(address, WorkspaceHandler)


def build_server(root, bind, port, music_dir=None, inbox=None,
                 max_file_bytes=None, max_total_bytes=None,
                 ledger=None, requests=None, donation_links=None,
                 features=None, consent_text=None,
                 storage_gb=None, credit_warn_usd=None, project_totals_url=None,
                 brand_logo=DEFAULT_BRAND_LOGO, notebook=None):
    """Bind ``root`` at ``bind:port`` and return the ready server."""
    return WorkspaceServer(
        (bind, port),
        root,
        music_dir,
        Path(inbox).expanduser().resolve() if inbox is not None else None,
        max_file_bytes if max_file_bytes is not None else DEFAULT_MAX_UPLOAD_MB * 1024 * 1024,
        max_total_bytes if max_total_bytes is not None else DEFAULT_MAX_TOTAL_MB * 1024 * 1024,
        ledger,
        requests,
        donation_links,
        features,
        consent_text,
        storage_gb,
        credit_warn_usd,
        project_totals_url,
        brand_logo,
        notebook,
    )


def build_summary(root, bind, port, projects, status, started, music_dir=None,
                  inbox=None, ledger=None, requests=None, donation_links=None,
                  features=None, consent_text=None,
                  storage_gb=None, credit_warn_usd=None, project_totals_url=None,
                  brand_logo=DEFAULT_BRAND_LOGO, notebook=None):
    """Return the flat summary object shared by ``--json`` and ``--check``."""
    host = f"[{bind}]" if ":" in bind else bind
    base = f"http://{host}:{port}"
    entries = []
    for name in projects:
        directory = Path(root) / name
        artifacts = existing_artifacts(directory)
        entries.append(
            {
                "name": name,
                "url": f"{base}/{name}/",
                "status": project_status(directory),
                "preview": f"{base}/{name}/recap_720p.mp4"
                if "recap_720p.mp4" in artifacts
                else None,
                "vertical": f"{base}/{name}/{VERTICAL_PREVIEW}"
                if VERTICAL_PREVIEW in artifacts
                else None,
                "final": f"{base}/{name}/recap_final.mp4"
                if "recap_final.mp4" in artifacts
                else None,
                "shotlog": f"{base}/{name}/shotlog.html"
                if "shotlog.html" in artifacts
                else None,
                "why": f"{base}/{name}/explain.html" if "explain.html" in artifacts else None,
            }
        )
    return {
        "tool": TOOL,
        "status": status,
        "root": str(root),
        "bind": bind,
        "port": port,
        "url": f"{base}/",
        "projects": entries,
        "music_tracks": len(list_music_tracks(music_dir)),
        "music_library": str(Path(music_dir).expanduser()) if music_dir else None,
        "inbox": str(Path(inbox).expanduser().resolve()) if inbox else None,
        "ledger": str(Path(ledger).expanduser()) if ledger else None,
        "requests": str(Path(requests).expanduser()) if requests else None,
        "notebook": str(notebook) if notebook else None,
        "donation_links": donation_links,
        "features": list(features) if features is not None else list(WEB_FEATURES),
        "consent": bool(consent_text),
        "storage_gb": storage_gb,
        "credit_warn_usd": credit_warn_usd,
        "project_totals_url": project_totals_url,
        "brand_logo": brand_logo,
        "wall_time_s": round(time.monotonic() - started, 3),
        "llm_cost_usd": 0.0,
    }


def print_human(summary):
    """Print the human startup summary, one line per project."""
    print(f"{summary['status']}: {summary['url']}")
    if not summary["projects"]:
        print("  no projects")
        return
    for project in summary["projects"]:
        marks = [
            label
            for key, label in (
                ("preview", "recap"),
                ("final", "final"),
                ("why", "why"),
                ("shotlog", "shotlog"),
            )
            if project[key]
        ]
        print(f"  {project['name']}  {project['status']}  {' '.join(marks)}")


def resolve_root(value):
    """Resolve and validate the workspaces folder, raising ServeError otherwise."""
    root = Path(value).expanduser().resolve()
    if not root.exists():
        raise ServeError(f"workspaces folder not found: {root}")
    if not root.is_dir():
        raise ServeError(f"workspaces is not a directory: {root}")
    return root


def resolve_bind(value):
    """Return the bind address, auto-detecting it and refusing the wildcard."""
    if value is None:
        return detect_bind()
    bind = value.strip()
    if bind in WILDCARD_BINDS:
        raise ServeError("tailnet-only: refusing to bind the wildcard address")
    return bind


def main(argv=None):
    args = build_parser().parse_args(argv)
    started = time.monotonic()
    try:
        root = resolve_root(args.workspaces)
        bind = resolve_bind(args.bind)
        inbox = inbox_path(args.inbox)
        if inbox is None:
            if args.check:
                print(f"[warn] {no_inbox_message('--inbox')}", file=sys.stderr)
            else:
                raise ServeError(no_inbox_message("--inbox"))
        else:
            inbox = inbox.resolve()
        music_dir = music_library(args.music_dir)
        if music_dir is None:
            print(f"[warn] {no_music_library_message('--music-dir')}", file=sys.stderr)
        ledger = costs_db(args.ledger)
        if ledger is None:
            print(f"[warn] {no_costs_message('--ledger')}", file=sys.stderr)
        requests = requests_path(args.requests)
        if requests is None:
            print(f"[warn] {no_requests_message('--requests')}", file=sys.stderr)
        notebook = notebook_path(args.notebook)
        if notebook is None:
            print(f"[warn] {no_notebook_message('--notebook')}", file=sys.stderr)
        donation = donation_links(args.donation_url)
        global EUR_PER_USD
        EUR_PER_USD = usd_to_eur()
        features = web_features(args.features)
        consent = consent_text(args.consent_text)
        storage = storage_gb(args.storage_gb)
        if storage is None:
            print(f"[warn] {no_storage_message('--storage-gb')}", file=sys.stderr)
        warn_usd = credit_warn_usd()
        totals_url = project_totals_url(args.project_totals_url)
        logo = brand_logo(args.brand_logo)
        try:
            server = build_server(
                root,
                bind,
                args.port,
                music_dir,
                inbox,
                args.max_upload_mb * 1024 * 1024,
                args.max_total_mb * 1024 * 1024,
                ledger,
                requests,
                donation,
                features,
                consent,
                storage,
                warn_usd,
                totals_url,
                logo,
                notebook,
            )
        except OSError as exc:
            raise ServeRuntimeError(f"could not bind {bind}:{args.port}: {exc}") from exc
    except ServeRuntimeError as exc:
        return report_error(exc, EXIT_RUNTIME, args.json)
    except (ServeError, ConfigError) as exc:
        return report_error(exc, EXIT_USAGE, args.json)

    port = server.server_address[1]
    projects = discover_projects(root)
    summary = build_summary(
        root, bind, port, projects, "check" if args.check else "serving", started,
        music_dir, inbox, ledger, requests, donation, features, consent,
        storage, warn_usd, totals_url, logo, notebook,
    )
    if args.json:
        print(json.dumps(summary), flush=True)
    else:
        print_human(summary)
        sys.stdout.flush()

    if args.check:
        server.server_close()
        return EXIT_OK

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
