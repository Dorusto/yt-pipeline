#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Render a branded 1280x720 YouTube thumbnail from a portrait photo and a title.

The look comes from the brand kit (``brand.json``, validated against
``schemas/brand.schema.json``): palette, fonts, layout baselines, drop shadow,
portrait cut-out and placement, the generated-background recipe and per-theme
colour roles. The portrait is cut out with rembg (``birefnet-portrait``, lazy
import) or, with ``--skip-cutout``, the photo's own alpha; the outer glow is
screen-blended onto the background before the portrait is composited. The
portrait sits on either side (``--portrait-side``) with the text block on the
other one, and a photo background is darkened behind the text. With
``--psd`` the same render is also written as a layered ``thumbnail.psd``
(psd-tools, rasterized text layers).

``--languages`` adds one ``thumbnail_<CODE>.jpg`` per language other than the
main publish language, from the same cut-out, background and layout with the
title, keyword and kicker translated. The text comes from ``--texts``; only a
language missing there is translated by the ``translate`` model role. Without
``--languages`` no model is called and ``llm_cost_usd`` is 0.0.

Usage:
    python scripts/thumbnail.py --photo IN.jpg --title "AI-UL MEU" --keyword "RULEAZĂ ACASĂ" \
        --kicker "// homelab · automatizări" --theme tech --out DIR [--psd] [--json]
    python scripts/thumbnail.py --photo IN.jpg --concepts thumbnail_concepts.json --pick 1 \
        --out DIR [--psd] [--json]
    python scripts/thumbnail.py --photo IN.jpg --concepts thumbnail_concepts.json --pick 1 \
        --languages en,de [--texts thumbnail_texts.json] --out DIR [--json]
"""

import argparse
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import common  # noqa: F401
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from common.brand import BrandError, parse_hex_color
from common.brand import load_brand as load_brand_kit
from common.brand import resolve_font as resolve_font_kit
from common.schema import SchemaError, validate_or_raise
from common.config import ConfigError, load_config
from common.language import language_name, publish_languages
from common.llm import LLMError, make_client
from common.exit_codes import EXIT_OK, EXIT_ATTENTION, EXIT_USAGE, EXIT_RUNTIME
from common.errors import report_error

TOOL = "scripts/thumbnail.py"
FONT_KEYS = ("title", "kicker", "tag")
TITLE_FLOOR_PX = 40
TITLE_STEP_PX = 4
KEYWORD_FLOOR_PX = 48
KEYWORD_STEP_PX = 4
KICKER_FLOOR_PX = 16
KICKER_STEP_PX = 2
SHRINK_FLOOR_PX = 8
"""Smallest size a translated line is shrunk to before the render is refused."""
JPEG_QUALITY = 92
EDGE_FADE_PX = 32
"""Canvas px over which a cut-out edge cut by the source photo frame fades out."""
GLOW_REACH_SIGMAS = 3
"""Glow blur radii of transparent padding, beyond the dilation, around the cut-out."""
HEAD_ZONE_FRACTION = 0.25
"""Top share of the subject's height treated as the head that text must not cover."""
HEAD_IN_TEXT = "the head still reaches into the text block; use a photo with more room around it"
TEXT_SHADE_OPACITY = 0.35
"""Extra darkening of a photo background behind the text block."""
TEXT_SHADE_RAMP_PX = 240
"""Width over which that darkening builds up before the text block."""


class ThumbnailRuntimeError(RuntimeError):
    """Raised when the cut-out model is missing or fails."""


class ThumbnailError(RuntimeError):
    """Raised when the thumbnail cannot be rendered from the given inputs."""


def build_parser():
    parser = argparse.ArgumentParser(
        prog="thumbnail.py",
        description=(
            "Render a branded 1280x720 YouTube thumbnail from a portrait photo and a "
            "title, following the brand kit (brand.json). Two themes: tech (generated "
            "dark background) and creator (photo background, required)."
        ),
        epilog=(
            "examples:\n"
            "  python scripts/thumbnail.py --photo photo.jpg --title \"AI-UL MEU\" "
            "--keyword \"RULEAZĂ ACASĂ\" --kicker \"// homelab · automatizări\" --theme tech --out thumb/\n"
            "  python scripts/thumbnail.py --photo photo.jpg --title \"AI-UL MEU\" "
            "--keyword \"RULEAZĂ ACASĂ\" --theme creator --background frame.jpg --out thumb/ --psd\n"
            "  python scripts/thumbnail.py --photo photo.png --title \"T\" --keyword \"K\" "
            "--theme tech --out thumb/ --skip-cutout --json\n"
            "  python scripts/thumbnail.py --photo photo.jpg --title \"AI-UL MEU\" "
            "--keyword \"RULEAZĂ ACASĂ\" --theme tech --align right --out thumb/\n"
            "  python scripts/thumbnail.py --photo photo.jpg --title \"AI-UL MEU\" "
            "--keyword \"RULEAZĂ ACASĂ\" --theme tech --portrait-side right --align center --out thumb/\n"
            "  python scripts/thumbnail.py --photo photo.jpg --concepts thumbnail_concepts.json "
            "--languages en,de --texts thumbnail_texts.json --out thumb/\n"
            "\n"
            "--texts file: {\"en\": {\"title\": \"MY OWN AI\", \"keyword\": \"RUNS AT HOME\", "
            "\"kicker\": \"// homelab\"}}\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--photo", required=True, help="input portrait photo (jpg/png), read-only")
    parser.add_argument("--title", default=None, help="title line (e.g. AI-UL MEU)")
    parser.add_argument("--keyword", default=None, help="big accented words (e.g. RULEAZĂ ACASĂ), may wrap to 2 lines")
    parser.add_argument("--kicker", default=None, help="small line above the title (e.g. // homelab · automatizări)")
    parser.add_argument("--theme", default=None, choices=("tech", "creator"), help="brand theme")
    parser.add_argument(
        "--align", default=None, choices=("left", "center", "right"),
        help="text alignment in the text block (default: brand layout.text_align, else left); "
             "center also centres the kicker",
    )
    parser.add_argument(
        "--portrait-side", default=None, choices=("left", "right"),
        help="side of the portrait, the text takes the other (default: brand layout.portrait_side, else left)",
    )
    parser.add_argument(
        "--portrait-shift-x", type=int, default=0, metavar="PX",
        help="move the portrait this many pixels right, negative left, on the 1280x720 canvas (default 0)",
    )
    parser.add_argument(
        "--portrait-shift-y", type=int, default=0, metavar="PX",
        help="move the portrait this many pixels down, negative up, on the 1280x720 canvas (default 0)",
    )
    parser.add_argument("--concepts", default=None, help="a thumbnail_concepts.json to take title/keyword/kicker/theme from")
    parser.add_argument("--pick", type=int, default=1, help="1-based concept to use from --concepts (default 1)")
    parser.add_argument(
        "--languages", default=None,
        help="comma-separated language codes (e.g. en,de): one thumbnail_<CODE>.jpg each besides thumbnail.jpg; "
             "the main publish language is thumbnail.jpg itself",
    )
    parser.add_argument(
        "--texts", default=None,
        help="JSON file with the text per language, {code: {title, keyword, kicker}}; "
             "a language not in it is translated by the translate model role",
    )
    parser.add_argument("--background", default=None, help="frame for the background (required for creator, optional for tech)")
    parser.add_argument("--out", required=True, help="output directory (created if missing)")
    parser.add_argument("--psd", action="store_true", help="also write thumbnail.psd with one separate layer per element")
    parser.add_argument("--brand", default=None, help="brand kit JSON (default: brand.json at the repo root)")
    parser.add_argument("--skip-cutout", action="store_true", help="use the photo's own alpha as the cut-out, no rembg")
    parser.add_argument("--json", action="store_true", help="print the machine-readable summary object instead of the human line")
    return parser


def hex_to_rgb(value):
    return parse_hex_color(value)


def load_brand(path):
    try:
        return load_brand_kit(path)
    except BrandError as exc:
        raise ThumbnailError(str(exc))


def resolve_font(brand, brand_dir, key):
    try:
        return str(resolve_font_kit(brand, brand_dir, key))
    except BrandError as exc:
        raise ThumbnailError(str(exc))


_font_cache = {}


def load_font(path, size_px):
    key = (path, round(float(size_px), 3))
    if key not in _font_cache:
        try:
            _font_cache[key] = ImageFont.truetype(path, int(round(size_px)))
        except OSError as exc:
            raise ThumbnailError(f"cannot load font {path} at {size_px} px: {exc}") from exc
    return _font_cache[key]


def open_image(path):
    image_path = Path(path).expanduser()
    if not image_path.is_file():
        raise ThumbnailError(f"image not found: {image_path}")
    try:
        image = Image.open(image_path)
        image.load()
    except (OSError, ValueError) as exc:
        raise ThumbnailError(f"cannot read image {image_path}: {exc}") from exc
    return image


def tracked_width(text, font, tracking_px):
    if not text:
        return 0.0
    return sum(font.getlength(char) for char in text) + tracking_px * (len(text) - 1)


def draw_tracked(draw, xy, text, font, fill, tracking_px):
    pen_x, baseline = xy
    for char in text:
        draw.text((pen_x, baseline), char, font=font, fill=fill, anchor="ls")
        pen_x += font.getlength(char) + tracking_px


def line_ink_box(line, font, tracking_px):
    """Ink box of one tracked line relative to its pen origin on the baseline, or None.

    ``(left, top, right, bottom)``, with right and bottom exclusive.
    """
    ascent, descent = font.getmetrics()
    margin = 16
    baseline = ascent + margin
    width = int(math.ceil(tracked_width(line, font, tracking_px))) + 2 * margin
    height = ascent + descent + 2 * margin
    probe = Image.new("L", (max(1, width), max(1, height)), 0)
    draw_tracked(ImageDraw.Draw(probe), (margin, baseline), line, font, 255, tracking_px)
    bbox = probe.getbbox()
    if bbox is None:
        return None
    return bbox[0] - margin, bbox[1] - baseline, bbox[2] - margin, bbox[3] - baseline


def line_ink_band(line, font, tracking_px):
    """Ink extent of one tracked line relative to its baseline: ``(top, bottom)`` inclusive."""
    box = line_ink_box(line, font, tracking_px)
    if box is None:
        return 0, 0
    return box[1], box[3] - 1


def line_origin_x(line, font, tracking_px, layout, align):
    """Pen x of a line in the text block ``text_x``..``text_right_x``.

    Left starts the pen at ``text_x``; right and center place the ink of the line.
    """
    if align != "left":
        box = line_ink_box(line, font, tracking_px)
        if box is not None:
            if align == "right":
                return layout["text_right_x"] - box[2]
            return (layout["text_x"] + layout["text_right_x"] - box[0] - box[2]) // 2
    return layout["text_x"]


def keyword_leading(lines, font, tracking_px, base_leading, min_gap_px=2):
    """Effective leading keeping at least ``min_gap_px`` clear rows between consecutive lines."""
    if len(lines) < 2:
        return base_leading
    bands = [line_ink_band(line, font, tracking_px) for line in lines]
    required = max(
        min_gap_px + 1 - bands[index + 1][0] + bands[index][1]
        for index in range(len(lines) - 1)
    )
    return max(base_leading, math.ceil(required))


def fit_title(text, font_path, spec, column_width):
    size = int(spec["size_px"])
    tracking_em = spec["tracking_em"]
    while size > TITLE_FLOOR_PX and tracked_width(text, load_font(font_path, size), tracking_em * size) > column_width:
        size -= TITLE_STEP_PX
    warnings = []
    if tracked_width(text, load_font(font_path, size), tracking_em * size) > column_width:
        warnings.append(
            f"title does not fit {column_width:g} px at the {TITLE_FLOOR_PX} px floor; drawn anyway"
        )
    return size, warnings


def greedy_wrap(words, font, tracking_px, max_width):
    lines = []
    current = []
    for word in words:
        candidate = " ".join([*current, word])
        if not current or tracked_width(candidate, font, tracking_px) <= max_width:
            current.append(word)
        else:
            lines.append(" ".join(current))
            current = [word]
    if current:
        lines.append(" ".join(current))
    return lines


def hard_split_lines(text, font, tracking_px, max_width, max_lines):
    lines = []
    remaining = text
    while remaining and len(lines) < max_lines:
        take = len(remaining)
        while take > 1 and tracked_width(remaining[:take], font, tracking_px) > max_width:
            take -= 1
        chunk = remaining[:take]
        if len(lines) < max_lines - 1:
            space = chunk.rfind(" ")
            if space > 0:
                chunk = chunk[:space]
        lines.append(chunk)
        remaining = remaining[len(chunk):].lstrip()
    if remaining:
        if lines:
            lines[-1] = f"{lines[-1]} {remaining}"
        else:
            lines.append(remaining)
    return lines


def fit_keyword(text, font_path, spec, tracking_em, column_width, max_lines):
    words = text.split()
    size = int(spec["size_px"])
    warnings = []
    floor = min(KEYWORD_FLOOR_PX, int(spec["size_px"]))
    while size > floor:
        font = load_font(font_path, size)
        lines = greedy_wrap(words, font, tracking_em * size, column_width)
        if len(lines) <= max_lines and all(
            tracked_width(line, font, tracking_em * size) <= column_width for line in lines
        ):
            return lines, size, warnings
        size -= KEYWORD_STEP_PX
    size = floor
    font = load_font(font_path, size)
    lines = greedy_wrap(words, font, tracking_em * size, column_width)
    if len(lines) <= max_lines and all(
        tracked_width(line, font, tracking_em * size) <= column_width for line in lines
    ):
        return lines, size, warnings
    lines = hard_split_lines(text, font, tracking_em * size, column_width, max_lines)
    warnings.append(f"keyword hard-split at the {size} px floor to fit {column_width:g} px")
    return lines, size, warnings


def fit_kicker(text, font_path, spec, column_width):
    size = int(spec["size_px"])
    while size > KICKER_FLOOR_PX and load_font(font_path, size).getlength(text) > column_width:
        size -= KICKER_STEP_PX
    return size


def shrink_until(name, start_px, fits):
    """The first size from ``start_px`` down at which ``fits`` holds; a translation is never cut."""
    for size in range(int(start_px), SHRINK_FLOOR_PX - 1, -1):
        if fits(size):
            return size
    raise ThumbnailError(f"{name} does not fit its column even at {SHRINK_FLOOR_PX} px; give a shorter text")


def shrink_line(name, text, font_path, tracking_em, start_px, column_width):
    size = shrink_until(
        name, start_px,
        lambda px: tracked_width(text, load_font(font_path, px), tracking_em * px) <= column_width,
    )
    return size, f"{name} does not fit {column_width:g} px at its normal smallest size; shrunk to {size} px"


def shrink_keyword(text, font_path, tracking_em, start_px, column_width, max_lines):
    """Whole-word wrap of the keyword below the normal floor: ``(lines, size, warning)``."""
    def wrap(px):
        return greedy_wrap(text.split(), load_font(font_path, px), tracking_em * px, column_width)

    def fits(px):
        lines = wrap(px)
        return len(lines) <= max_lines and all(
            tracked_width(line, load_font(font_path, px), tracking_em * px) <= column_width for line in lines
        )

    size = shrink_until("keyword", start_px, fits)
    warning = f"keyword does not fit {column_width:g} px at its normal smallest size; shrunk to {size} px"
    return wrap(size), size, warning


def blend_blob(image, xx, yy, center, radii, color, weight):
    import numpy as np

    distance = np.sqrt(((xx - center[0]) / radii[0]) ** 2 + ((yy - center[1]) / radii[1]) ** 2)
    weight_map = np.clip(1.0 - distance, 0.0, 1.0) ** 2 * weight
    image *= (1.0 - weight_map)[..., None]
    image += np.asarray(color, dtype=np.float64) * weight_map[..., None]


def blend_grid(image, xx, yy, grid, color):
    import numpy as np

    step = int(grid["step_px"])
    line_px = int(grid["line_px"])
    lines = ((xx % step) < line_px) | ((yy % step) < line_px)
    alpha = np.clip((xx - grid["x_start"]) / grid["x_ramp"], 0.0, 1.0) * grid["opacity"] * lines
    image *= (1.0 - alpha)[..., None]
    image += np.asarray(color, dtype=np.float64) * alpha[..., None]


def apply_vignette(image, xx, yy, width, height, vignette):
    import numpy as np

    distance = np.sqrt(
        ((xx - width / 2) / (width * vignette["scale"])) ** 2
        + ((yy - height / 2) / (height * vignette["scale"])) ** 2
    )
    factor = np.clip(vignette["base"] - vignette["falloff"] * distance, vignette["floor"], 1.0)
    image *= factor[..., None]


def apply_grain(image, grain):
    import numpy as np

    rng = np.random.default_rng(grain["seed"])
    image += rng.normal(0.0, grain["sigma"], image.shape)
    np.clip(image, 0.0, 255.0, out=image)


def generated_background(brand, width, height):
    import numpy as np

    generated = brand["background"]["generated"]
    colors = brand["colors"]
    image = np.full((height, width, 3), hex_to_rgb(colors["night"]), dtype=np.float64)
    yy, xx = np.mgrid[0:height, 0:width]
    for key in ("warm_glow", "cool_glow"):
        blob = generated[key]
        blend_blob(
            image, xx, yy, blob["center"], blob["radii"],
            hex_to_rgb(colors[key.removesuffix("_glow")]), blob["weight"],
        )
    grid = generated["grid"]
    blend_grid(image, xx, yy, grid, hex_to_rgb(colors[grid["color_role"]]))
    apply_vignette(image, xx, yy, width, height, generated["vignette"])
    apply_grain(image, generated["grain"])
    return image


def cover_scale(image, width, height):
    frame_w, frame_h = image.size
    scale = max(width / frame_w, height / frame_h)
    scaled = image.resize(
        (max(1, round(frame_w * scale)), max(1, round(frame_h * scale))), Image.LANCZOS
    )
    left = (scaled.width - width) // 2
    top = (scaled.height - height) // 2
    return scaled.crop((left, top, left + width, top + height))


def photo_background(path, brand, width, height):
    import numpy as np

    frame = open_image(path).convert("RGB")
    image = np.asarray(cover_scale(frame, width, height), dtype=np.float64)
    image *= brand["background"]["photo"]["brightness"]
    generated = brand["background"]["generated"]
    yy, xx = np.mgrid[0:height, 0:width]
    apply_vignette(image, xx, yy, width, height, generated["vignette"])
    apply_grain(image, generated["grain"])
    return image


def side_layout(layout, side, width):
    """The brand layout for a portrait side: ``right`` mirrors the text block and the tag."""
    if side == "left":
        return layout
    return dict(
        layout,
        text_x=width - layout["text_right_x"],
        text_right_x=width - layout["text_x"],
        tag_right_x=width - layout["tag_right_x"],
    )


def shade_text_side(image, layout, side):
    """Darken a photo background behind the text block, which is opposite ``side``."""
    import numpy as np

    x = np.arange(image.shape[1], dtype=np.float64)
    if side == "left":
        depth = x - (layout["text_x"] - TEXT_SHADE_RAMP_PX)
    else:
        depth = (layout["text_right_x"] + TEXT_SHADE_RAMP_PX) - x
    ramp = np.clip(depth / TEXT_SHADE_RAMP_PX, 0.0, 1.0)
    image *= (1.0 - TEXT_SHADE_OPACITY * ramp)[None, :, None]


def build_background(background_path, theme, brand, width, height, side="left"):
    if background_path:
        image = photo_background(Path(background_path), brand, width, height)
        shade_text_side(image, side_layout(brand["layout"], side, width), side)
        return image
    if theme["background"] == "photo":
        raise ThumbnailError(
            f"--background is required for this theme (theme background is photo); "
            f"pass a frame or use --theme tech"
        )
    return generated_background(brand, width, height)


def cutout_portrait(photo_image, model_name):
    try:
        from rembg import new_session, remove
    except ImportError as exc:
        raise ThumbnailRuntimeError(
            "rembg is not installed: pip install rembg (or re-run with --skip-cutout)"
        ) from exc
    session = new_session(model_name)
    return remove(photo_image, session=session)


def harden_alpha(portrait_rgba, spec):
    import numpy as np

    alpha = np.asarray(portrait_rgba.getchannel("A"))
    hardened = np.where(alpha > spec["harden_threshold"], 255, 0).astype(np.uint8)
    mask = Image.fromarray(hardened, "L")
    mask = mask.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(1.5))
    result = portrait_rgba.copy()
    result.putalpha(mask)
    return result


def touched_edges(portrait_rgba, alpha_min):
    """The source frame edges (top, left, right) that cut through the subject."""
    import numpy as np

    alpha = np.asarray(portrait_rgba.getchannel("A"))
    borders = {"top": alpha[0, :], "left": alpha[:, 0], "right": alpha[:, -1]}
    return {name for name, border in borders.items() if (border > alpha_min).any()}


def fade_edges(image, edges, fade_px=EDGE_FADE_PX):
    """Ramp the alpha from 0 at each named edge up to its own value ``fade_px`` inwards."""
    import numpy as np

    if not edges:
        return image
    alpha = np.array(image.getchannel("A"), dtype=np.float64)
    height, width = alpha.shape
    step = np.clip(np.arange(max(width, height)) / fade_px, 0.0, 1.0)
    ramp = step * step * (3.0 - 2.0 * step)
    if "top" in edges:
        alpha *= ramp[:height][:, None]
    if "left" in edges:
        alpha *= ramp[:width][None, :]
    if "right" in edges:
        alpha *= ramp[:width][::-1][None, :]
    result = image.copy()
    result.putalpha(Image.fromarray(np.round(alpha).astype(np.uint8), "L"))
    return result


def pad_for_glow(placed_rgba, rect, glow_spec):
    """Add transparent room on the top and sides so the glow never stops at the cut-out bounds.

    The bottom is not padded: there the person is cut by the canvas edge.
    """
    dilate_px = max(1, round(glow_spec["spread"] * glow_spec["size_px"]))
    pad = dilate_px + math.ceil(GLOW_REACH_SIGMAS * glow_spec["size_px"])
    padded = Image.new("RGBA", (placed_rgba.width + 2 * pad, placed_rgba.height + pad), (0, 0, 0, 0))
    padded.paste(placed_rgba, (pad, pad))
    return padded, (rect[0] - pad, rect[1] - pad, rect[2] + pad, rect[3])


def clear_face(placed_rgba, rect, layout, side, width, alpha_min):
    """Move the portrait towards its own side while its head reaches into the text block.

    Returns the placed rect and a list of warnings.
    """
    import numpy as np

    subject = np.asarray(placed_rgba.getchannel("A")) > alpha_min
    rows = np.where(subject.any(axis=1))[0]
    if not rows.size:
        return rect, []
    head_bottom = rows[0] + max(1, round((rows[-1] - rows[0] + 1) * HEAD_ZONE_FRACTION))
    columns = np.where(subject[rows[0]:head_bottom].any(axis=0))[0]
    head_left, head_right = rect[0] + int(columns[0]), rect[0] + int(columns[-1]) + 1
    if side == "left":
        overlap, room = head_right - layout["text_x"], max(0, head_left)
        direction = -1
    else:
        overlap, room = layout["text_right_x"] - head_left, max(0, width - head_right)
        direction = 1
    if overlap <= 0:
        return rect, []
    shift = min(math.ceil(overlap), room)
    moved = (rect[0] + direction * shift, rect[1], rect[2] + direction * shift, rect[3])
    warnings = []
    if shift:
        warnings.append(f"portrait moved {shift} px towards the {side} edge to keep the text off the head")
    if shift < overlap:
        warnings.append(HEAD_IN_TEXT)
    return moved, warnings


def shift_portrait(placed_rgba, rect, dx, dy, layout, side, width, alpha_min, warnings):
    """Move the placed portrait as asked, last, and check its head against the text block again."""
    if not dx and not dy:
        return rect, warnings
    rect = (rect[0] + dx, rect[1] + dy, rect[2] + dx, rect[3] + dy)
    warnings = [warning for warning in warnings if warning != HEAD_IN_TEXT]
    if clear_face(placed_rgba, rect, layout, side, width, alpha_min)[1]:
        warnings.append("with the portrait shift the head reaches into the text block")
    return rect, warnings


def place_portrait(portrait_rgba, brand, side="left"):
    import numpy as np

    spec = brand["portrait"]
    alpha = np.asarray(portrait_rgba.getchannel("A"))
    subject = alpha > spec["alpha_subject_min"]
    if not subject.any():
        raise ThumbnailError(
            f"no subject in photo: no pixel with alpha > {spec['alpha_subject_min']}"
        )
    ys, xs = np.where(subject)
    x0, x1 = int(xs.min()), int(xs.max())
    y0, y1 = int(ys.min()), int(ys.max())
    mean_alpha = float(alpha[y0:y1 + 1, x0:x1 + 1].mean())
    if mean_alpha < spec["harden_mean_min"]:
        portrait_rgba = harden_alpha(portrait_rgba, spec)
    edges = touched_edges(portrait_rgba, spec["alpha_subject_min"])
    margin = int(spec["margin_px"])
    crop_box = (
        max(0, x0 - margin),
        max(0, y0 - margin),
        min(portrait_rgba.width, x1 + 1 + margin),
        min(portrait_rgba.height, y1 + 1 + int(spec["bottom_margin_px"])),
    )
    crop = portrait_rgba.crop(crop_box)
    subject_height = y1 - y0 + 1
    scale = (spec["subject_bottom_y"] - spec["subject_top_y"]) / subject_height
    scaled_size = (max(1, round(crop.width * scale)), max(1, round(crop.height * scale)))
    scaled = fade_edges(crop.resize(scaled_size, Image.LANCZOS), edges)
    subject_left_in_crop = (x0 - crop_box[0]) * scale
    subject_bottom_in_crop = (y1 + 1 - crop_box[1]) * scale
    if side == "left":
        left = round(spec["subject_left_x"] - subject_left_in_crop)
    else:
        subject_right_in_crop = (x1 + 1 - crop_box[0]) * scale
        left = round(brand["canvas"]["width"] - spec["subject_left_x"] - subject_right_in_crop)
    top = round(spec["subject_bottom_y"] - subject_bottom_in_crop)
    return scaled, (left, top, left + scaled_size[0], top + scaled_size[1])


def build_glow_mask(placed_rgba, glow_spec):
    dilate_px = max(1, round(glow_spec["spread"] * glow_spec["size_px"]))
    kernel = 2 * dilate_px + 1
    mask = placed_rgba.getchannel("A").filter(ImageFilter.MaxFilter(kernel))
    mask = mask.filter(ImageFilter.GaussianBlur(glow_spec["size_px"]))
    return mask.point(lambda value: round(value * glow_spec["opacity"]))


def paste_layer(canvas, layer, left, top):
    canvas_w, canvas_h = canvas.size
    layer_w, layer_h = layer.size
    dst_left, dst_top = max(0, left), max(0, top)
    dst_right, dst_bottom = min(canvas_w, left + layer_w), min(canvas_h, top + layer_h)
    if dst_right <= dst_left or dst_bottom <= dst_top:
        return
    src_box = (dst_left - left, dst_top - top, dst_right - left, dst_bottom - top)
    canvas.alpha_composite(layer.crop(src_box), (dst_left, dst_top))


def screen_blend(canvas, mask, color, left, top):
    import numpy as np

    canvas_w, canvas_h = canvas.size
    mask_w, mask_h = mask.size
    dst_left, dst_top = max(0, left), max(0, top)
    dst_right, dst_bottom = min(canvas_w, left + mask_w), min(canvas_h, top + mask_h)
    if dst_right <= dst_left or dst_bottom <= dst_top:
        return
    src_box = (dst_left - left, dst_top - top, dst_right - left, dst_bottom - top)
    alpha = np.asarray(mask.crop(src_box), dtype=np.float64) / 255.0
    region = np.array(canvas.crop((dst_left, dst_top, dst_right, dst_bottom)), dtype=np.float64)
    rgb = region[..., :3]
    color_arr = np.asarray(color, dtype=np.float64)
    screen = 255.0 - (255.0 - rgb) * (255.0 - color_arr) / 255.0
    rgb[...] = (1.0 - alpha[..., None]) * rgb + alpha[..., None] * screen
    canvas.paste(Image.fromarray(np.clip(region, 0, 255).astype(np.uint8), "RGBA"), (dst_left, dst_top))


def shadow_offset(spec):
    angle = math.radians(spec["angle_deg"] + 180)
    dx = spec["distance_px"] * math.cos(angle)
    dy = -spec["distance_px"] * math.sin(angle)
    return dx, dy


def render_text_layer(size, glyphs, color, shadow):
    """Rasterize one text element; ``glyphs(draw, dx, dy, fill)`` draws the glyphs."""
    width, height = size
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    if shadow is not None:
        dx, dy = shadow_offset(shadow)
        silhouette = Image.new("L", (width, height), 0)
        glyphs(ImageDraw.Draw(silhouette), dx, dy, 255)
        silhouette = silhouette.filter(ImageFilter.GaussianBlur(shadow["blur_px"]))
        shadow_rgba = Image.new("RGBA", (width, height), hex_to_rgb(shadow["color"]) + (0,))
        shadow_rgba.putalpha(silhouette.point(lambda value: round(value * shadow["opacity"])))
        layer.alpha_composite(shadow_rgba)
    glyphs(ImageDraw.Draw(layer), 0.0, 0.0, color)
    bbox = layer.getbbox()
    if bbox is None:
        return None, None
    return layer.crop(bbox), (bbox[0], bbox[1])


def render_title(text, brand, font_path, column_width, align="left", shrink=False):
    spec = brand["fonts"]["title"]
    size, warnings = fit_title(text, font_path, spec, column_width)
    if shrink and warnings:
        size, warning = shrink_line("title", text, font_path, spec["tracking_em"], size, column_width)
        warnings = [warning]
    font = load_font(font_path, size)
    tracking_px = spec["tracking_em"] * size
    origin_x = line_origin_x(text, font, tracking_px, brand["layout"], align)
    baseline = brand["layout"]["title_baseline_y"]
    color = hex_to_rgb(brand["colors"]["ink"])

    def glyphs(draw, dx, dy, fill):
        draw_tracked(draw, (origin_x + dx, baseline + dy), text, font, fill, tracking_px)

    image, offset = render_text_layer(
        (brand["canvas"]["width"], brand["canvas"]["height"]), glyphs, color, brand["shadow"]
    )
    return {"name": "title", "image": image, "offset": offset}, size, warnings


def render_keyword(text, brand, font_path, theme, column_width, align="left", shrink=False):
    spec = brand["fonts"]["title"]
    tracking_em = spec["tracking_em"]
    max_lines = brand["layout"]["keyword_max_lines"]
    lines, size, warnings = fit_keyword(text, font_path, spec, tracking_em, column_width, max_lines)
    if shrink and warnings:
        lines, size, warning = shrink_keyword(text, font_path, tracking_em, size, column_width, max_lines)
        warnings = [warning]
    font = load_font(font_path, size)
    tracking_px = tracking_em * size
    origins = [line_origin_x(line, font, tracking_px, brand["layout"], align) for line in lines]
    baseline = brand["layout"]["keyword_baseline_y"]
    leading = keyword_leading(lines, font, tracking_px, brand["layout"]["keyword_leading_px"])
    color = hex_to_rgb(brand["colors"][theme["keyword"]])

    def glyphs(draw, dx, dy, fill):
        for index, line in enumerate(lines):
            draw_tracked(draw, (origins[index] + dx, baseline + index * leading + dy), line, font, fill, tracking_px)

    image, offset = render_text_layer(
        (brand["canvas"]["width"], brand["canvas"]["height"]), glyphs, color, brand["shadow"]
    )
    return {"name": "keyword", "image": image, "offset": offset}, size, lines, warnings


def render_kicker(text, brand, font_path, theme, column_width, align="left", warnings=None):
    """The kicker element; a ``warnings`` list asks for a translation to be kept inside the column."""
    if not text:
        return None
    spec = brand["fonts"]["kicker"]
    size = fit_kicker(text, font_path, spec, column_width)
    if warnings is not None and load_font(font_path, size).getlength(text) > column_width:
        size, warning = shrink_line("kicker", text, font_path, 0, size, column_width)
        warnings.append(warning)
    font = load_font(font_path, size)
    origin_x = brand["layout"]["text_x"]
    if align == "center":
        origin_x = line_origin_x(text, font, 0, brand["layout"], align)
    baseline = brand["layout"]["kicker_baseline_y"]
    color = hex_to_rgb(brand["colors"][theme["kicker"]])

    def glyphs(draw, dx, dy, fill):
        draw.text((origin_x + dx, baseline + dy), text, font=font, fill=fill, anchor="ls")

    image, offset = render_text_layer(
        (brand["canvas"]["width"], brand["canvas"]["height"]), glyphs, color, None
    )
    return {"name": "kicker", "image": image, "offset": offset}


def render_tag(brand, font_path, side="left"):
    spec = brand["fonts"]["tag"]
    size = int(spec["size_px"])
    font = load_font(font_path, size)
    right_x = brand["layout"]["tag_right_x"]
    baseline = brand["layout"]["tag_baseline_y"]
    color = hex_to_rgb(brand["colors"]["muted"])
    text = brand["tag_text"]

    anchor = "rs" if side == "left" else "ls"

    def glyphs(draw, dx, dy, fill):
        draw.text((right_x + dx, baseline + dy), text, font=font, fill=fill, anchor=anchor)

    image, offset = render_text_layer(
        (brand["canvas"]["width"], brand["canvas"]["height"]), glyphs, color, None
    )
    return {"name": "tag", "image": image, "offset": offset}


def bake_glow_into_portrait(placed_rgba, glow_mask, glow_color):
    layer = Image.new("RGBA", placed_rgba.size, tuple(glow_color) + (0,))
    layer.putalpha(glow_mask)
    layer.alpha_composite(placed_rgba)
    return layer


def build_psd(brand, background_image, placed_rgba, placed_rect, glow_mask, glow_color, text_elements):
    from psd_tools import PSDImage

    width = brand["canvas"]["width"]
    height = brand["canvas"]["height"]
    psd = PSDImage.new("RGB", (width, height), color=hex_to_rgb(brand["colors"]["night"]))
    psd.append(psd.create_pixel_layer(background_image.convert("RGBA"), name="background", top=0, left=0))
    portrait_layer = bake_glow_into_portrait(placed_rgba, glow_mask, glow_color)
    psd.append(psd.create_pixel_layer(
        portrait_layer, name="portrait", top=placed_rect[1], left=placed_rect[0]
    ))
    for element in text_elements:
        psd.append(psd.create_pixel_layer(
            element["image"], name=element["name"],
            top=element["offset"][1], left=element["offset"][0],
        ))
    return psd


def atomic_write(path, writer):
    temporary = path.with_name(path.name + ".tmp")
    try:
        writer(temporary)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def human_summary(summary):
    cutout = f"rembg {summary['cutout_model']}" if summary["cutout_used"] else "photo alpha"
    return (
        f"thumbnail: {summary['thumbnail']} (theme {summary['theme']}, "
        f"title {summary['font_size_title_px']} px, keyword {summary['font_size_keyword_px']} px, "
        f"cutout {cutout}, {summary['wall_time_s']:.2f} s)"
    )


def load_concepts(path, pick):
    """Read a ``thumbnail_concepts.json``, validate it and return the picked concept."""
    concepts_path = Path(path).expanduser()
    try:
        text = concepts_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ThumbnailError(f"concepts file not found: {concepts_path}")
    except OSError as exc:
        raise ThumbnailError(f"cannot read concepts file '{concepts_path}': {exc}")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ThumbnailError(f"concepts file '{concepts_path}' is not valid JSON: {exc}")
    try:
        validate_or_raise(document, "thumbnail_concepts")
    except SchemaError as exc:
        raise ThumbnailError(
            f"concepts file '{concepts_path}' is not valid thumbnail_concepts.json: {exc}"
        )
    concepts = document["concepts"]
    if not 1 <= pick <= len(concepts):
        raise ThumbnailError(f"--pick {pick} is outside 1..{len(concepts)}")
    return concepts[pick - 1]


def parse_languages(value):
    """The codes of ``--languages``, lower-case, in order, without repeats."""
    codes = list(dict.fromkeys(code.strip().lower() for code in value.split(",") if code.strip()))
    bad = [code for code in codes if not re.fullmatch(r"[a-z]{2,3}", code)]
    if bad or not codes:
        raise ThumbnailError(f"--languages takes comma-separated language codes such as en,de, not '{value}'")
    return codes


def text_entry(entry, with_kicker):
    """``{title, keyword, kicker}`` from one language's entry, or None when a needed text is missing.

    An empty ``kicker`` string drops the kicker of that language.
    """
    if not isinstance(entry, dict):
        return None
    keys = ("title", "keyword", "kicker") if with_kicker else ("title", "keyword")
    if not all(isinstance(entry.get(key), str) for key in keys):
        return None
    text = {key: " ".join(entry[key].split()) for key in keys}
    if not text["title"] or not text["keyword"]:
        return None
    text.setdefault("kicker", "")
    return text


def load_texts(path, codes, with_kicker):
    """``(texts, warnings)`` from a ``--texts`` file, for the asked languages it names."""
    texts_path = Path(path).expanduser()
    try:
        document = json.loads(texts_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ThumbnailError(f"cannot read texts file '{texts_path}': {exc}")
    if not isinstance(document, dict):
        raise ThumbnailError(f"texts file '{texts_path}' must be an object of language code to texts")
    texts = {}
    warnings = []
    for key, entry in document.items():
        code = key.lower()
        if code not in codes:
            warnings.append(f"texts file has '{key}', which --languages does not ask for; not used")
            continue
        texts[code] = text_entry(entry, with_kicker)
        if texts[code] is None:
            needed = "title, keyword and kicker" if with_kicker else "title and keyword"
            raise ThumbnailError(f"texts file '{texts_path}': '{key}' needs the strings {needed}")
        if isinstance(entry.get("kicker"), str):
            texts[code]["kicker"] = " ".join(entry["kicker"].split())
    return texts, warnings


def translate_texts(source, text, codes):
    """Translate the thumbnail text into ``codes`` with one call; return ``(texts, cost_usd)``."""
    wanted = {key: value for key, value in text.items() if value}
    targets = ", ".join(f'"{code}" ({language_name(code)})' for code in codes)
    prompt = (
        f"Translate the text of a YouTube thumbnail from {language_name(source)} into: {targets}.\n"
        "Rules:\n"
        "- Keep each text about as short as the original; it is drawn in very large letters\n"
        "- Keep the capitalisation style, the symbols such as // and names as they are\n"
        "- The keyword completes the title; translate them so they still read together\n"
        "Answer with only a JSON object: language code to an object with the same keys as the input.\n\n"
        f"{json.dumps(wanted, ensure_ascii=False)}"
    )
    answer = make_client().complete_json("translate", [{"role": "user", "content": prompt}], temperature=0.3)
    data = answer.data if isinstance(answer.data, dict) else {}
    texts = {code: text_entry(data.get(code), bool(text["kicker"])) for code in codes}
    # Only a text given by hand may drop the kicker.
    missing = [
        code for code, value in texts.items()
        if value is None or (text["kicker"] and not value["kicker"])
    ]
    if missing:
        raise ThumbnailRuntimeError(
            f"the model gave no usable text for {', '.join(missing)}; give it with --texts"
        )
    return texts, answer.cost_usd


def localized_texts(args):
    """``(main_code, {code: text}, warnings, cost_usd)`` for the languages besides the main one."""
    codes = parse_languages(args.languages)
    main_code = publish_languages(load_config())[0]
    codes = [code for code in codes if code != main_code]
    source = {"title": args.title, "keyword": args.keyword, "kicker": args.kicker or ""}
    texts, warnings = ({}, [])
    if args.texts:
        texts, warnings = load_texts(args.texts, codes, bool(source["kicker"]))
    missing = [code for code in codes if code not in texts]
    cost = 0.0
    if missing:
        translated, cost = translate_texts(main_code, source, missing)
        texts.update(translated)
    return main_code, {code: texts[code] for code in codes}, warnings, cost


def render(args, started, concepts_file=None, concept_index=None):
    import numpy as np

    brand, brand_path = load_brand(args.brand)
    width = brand["canvas"]["width"]
    height = brand["canvas"]["height"]
    theme = brand["themes"][args.theme]
    brand_dir = brand_path.parent
    font_paths = {key: resolve_font(brand, brand_dir, key) for key in FONT_KEYS}
    column_width = brand["layout"]["text_right_x"] - brand["layout"]["text_x"]
    warnings = []
    side = args.portrait_side or brand["layout"].get("portrait_side", "left")
    align = args.align or brand["layout"].get("text_align", "left")

    background = build_background(args.background, theme, brand, width, height, side)
    brand = dict(brand, layout=side_layout(brand["layout"], side, width))

    photo_path = Path(args.photo).expanduser()
    photo = open_image(photo_path)
    if args.skip_cutout:
        portrait = photo.convert("RGBA")
        cutout_used = False
    else:
        portrait = cutout_portrait(photo, brand["portrait"]["cutout_model"])
        cutout_used = True
    placed_rgba, placed_rect = place_portrait(portrait, brand, side)
    placed_rect, face_warnings = clear_face(
        placed_rgba, placed_rect, brand["layout"], side, width,
        brand["portrait"]["alpha_subject_min"],
    )
    placed_rect, face_warnings = shift_portrait(
        placed_rgba, placed_rect, args.portrait_shift_x, args.portrait_shift_y, brand["layout"],
        side, width, brand["portrait"]["alpha_subject_min"], face_warnings,
    )
    warnings.extend(face_warnings)

    glow_color = hex_to_rgb(brand["colors"][theme["glow"]])
    glow_rgba, glow_rect = pad_for_glow(placed_rgba, placed_rect, brand["glow"])
    glow_mask = build_glow_mask(glow_rgba, brand["glow"])

    background_image = Image.fromarray(np.clip(background, 0, 255).astype(np.uint8), "RGB")
    canvas = background_image.convert("RGBA")
    screen_blend(canvas, glow_mask, glow_color, glow_rect[0], glow_rect[1])
    paste_layer(canvas, glow_rgba, glow_rect[0], glow_rect[1])

    tag_element = render_tag(brand, font_paths["tag"], side)

    # Asked after the photo and background are read, so a bad input costs no model call.
    main_code, localized, cost = None, {}, 0.0
    if args.languages:
        main_code, localized, text_warnings, cost = localized_texts(args)
        warnings.extend(text_warnings)

    def compose(title, keyword, kicker, translated):
        """Draw one language's text on a copy of the shared background and portrait."""
        title_element, title_size, title_warnings = render_title(
            title, brand, font_paths["title"], column_width, align, shrink=translated
        )
        keyword_element, keyword_size, keyword_lines, keyword_warnings = render_keyword(
            keyword, brand, font_paths["title"], theme, column_width, align, shrink=translated
        )
        kicker_warnings = []
        kicker_element = render_kicker(
            kicker, brand, font_paths["kicker"], theme, column_width, align,
            warnings=kicker_warnings if translated else None,
        )
        text_elements = [
            element for element in (title_element, keyword_element, kicker_element, tag_element)
            if element is not None and element["image"] is not None
        ]
        image = canvas.copy()
        for element in text_elements:
            paste_layer(image, element["image"], element["offset"][0], element["offset"][1])
        return {
            "flat": image.convert("RGB"),
            "text_elements": text_elements,
            "font_size_title_px": title_size,
            "font_size_keyword_px": keyword_size,
            "keyword_lines": keyword_lines,
            "warnings": title_warnings + keyword_warnings + kicker_warnings,
        }

    # Everything is drawn before anything is written, so a text that cannot fit leaves no half set.
    main = compose(args.title, args.keyword, args.kicker, False)
    warnings.extend(main["warnings"])
    others = {}
    for code, text in localized.items():
        try:
            others[code] = compose(text["title"], text["keyword"], text["kicker"], True)
        except ThumbnailError as exc:
            raise ThumbnailError(f"{code}: {exc}")
        warnings.extend(f"{code}: {warning}" for warning in others[code]["warnings"])

    out_dir = Path(args.out).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    def write(stem, image):
        thumbnail_path = out_dir / f"{stem}.jpg"
        atomic_write(
            thumbnail_path,
            lambda target: image["flat"].save(target, format="JPEG", quality=JPEG_QUALITY),
        )
        psd_path = None
        if args.psd:
            psd_path = out_dir / f"{stem}.psd"
            psd = build_psd(
                brand, background_image, glow_rgba, glow_rect, glow_mask, glow_color, image["text_elements"]
            )
            atomic_write(psd_path, lambda target: psd.save(target))
        return str(thumbnail_path), str(psd_path) if psd_path else None

    thumbnail_path, psd_path = write("thumbnail", main)
    extra = {}
    if args.languages:
        files = {}
        for code, image in others.items():
            path, psd = write(f"thumbnail_{code.upper()}", image)
            files[code] = {
                "thumbnail": path,
                "psd": psd,
                **localized[code],
                "font_size_title_px": image["font_size_title_px"],
                "font_size_keyword_px": image["font_size_keyword_px"],
                "keyword_lines": image["keyword_lines"],
            }
        extra = {"language": main_code, "localized": files}

    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z"),
        "tool": TOOL,
        "photo": str(photo_path),
        "title": args.title,
        "keyword": args.keyword,
        "kicker": args.kicker or "",
        "theme": args.theme,
        "align": align,
        "portrait_side": side,
        "concepts_file": concepts_file,
        "concept": concept_index,
        "brand": str(brand_path),
        "out_dir": str(out_dir),
        "thumbnail": thumbnail_path,
        "psd": psd_path,
        "cutout_used": cutout_used,
        "cutout_model": brand["portrait"]["cutout_model"],
        "psd_writer": "psd-tools",
        "font_size_title_px": main["font_size_title_px"],
        "font_size_keyword_px": main["font_size_keyword_px"],
        "keyword_lines": main["keyword_lines"],
        "subject_bbox_px": {
            "left": placed_rect[0],
            "top": placed_rect[1],
            "width": placed_rect[2] - placed_rect[0],
            "height": placed_rect[3] - placed_rect[1],
        },
        "warnings": warnings,
        "wall_time_s": round(time.monotonic() - started, 2),
        "llm_cost_usd": cost,
        **extra,
    }


def main(argv=None):
    started = time.monotonic()
    parser = build_parser()
    args = parser.parse_args(argv)
    concepts_file = None
    concept_index = None
    if args.concepts:
        if (
            args.title is not None
            or args.keyword is not None
            or args.kicker is not None
            or args.theme is not None
        ):
            parser.error(
                "--concepts cannot be combined with --title, --keyword, --kicker or --theme"
            )
        concepts_file = str(Path(args.concepts).expanduser())
        concept_index = args.pick
        try:
            concept = load_concepts(args.concepts, args.pick)
        except ThumbnailError as exc:
            return report_error(exc, EXIT_USAGE, args.json)
        args.title = concept["text"]["title"]
        args.keyword = concept["text"]["keyword"]
        args.kicker = concept["text"]["kicker"]
        args.theme = concept["theme"]
    else:
        missing = [
            name
            for name, value in (("--title", args.title), ("--keyword", args.keyword), ("--theme", args.theme))
            if value is None
        ]
        if missing:
            parser.error("the following arguments are required: " + ", ".join(missing))
    if args.texts and not args.languages:
        parser.error("--texts needs --languages")
    try:
        summary = render(args, started, concepts_file, concept_index)
    except (ThumbnailRuntimeError, LLMError) as exc:
        return report_error(exc, EXIT_RUNTIME, args.json)
    except (ThumbnailError, ConfigError, OSError) as exc:
        return report_error(exc, EXIT_USAGE, args.json)
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(human_summary(summary))
        for code, entry in summary.get("localized", {}).items():
            print(f"thumbnail {code}: {entry['thumbnail']} "
                  f"({entry['title']} / {entry['keyword']} / {entry['kicker']})")
        shown = args.languages or args.portrait_shift_x or args.portrait_shift_y
        for warning in summary["warnings"] if shown else []:
            print(f"[warning] {warning}", file=sys.stderr)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
