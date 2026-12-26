import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

import thumbnail
from common.llm import MockClient
from common.schema import validate
from fs_probe import safe_is_file

ROOT = Path(__file__).resolve().parents[1]

try:
    import psd_tools
except ImportError as exc:
    raise AssertionError(
        f"psd-tools is a hard requirement of thumbnail.py --psd; install it with pip install psd-tools ({exc})"
    ) from exc
from psd_tools import PSDImage
from common.exit_codes import EXIT_OK, EXIT_ATTENTION, EXIT_USAGE, EXIT_RUNTIME


def _rembg_model_present():
    try:
        import rembg  # noqa: F401
    except Exception:
        return False
    candidates = [
        Path.home() / ".u2net" / "birefnet-portrait.onnx",
        Path.home() / ".rembg" / "models" / "birefnet-portrait" / "birefnet-portrait.onnx",
    ]
    return any(safe_is_file(candidate) for candidate in candidates)


def synthetic_portrait(path, width=800, height=1000):
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    skin = (240, 190, 150, 255)
    clothes = (40, 90, 120, 255)
    draw.ellipse((300, 40, 520, 260), fill=skin)
    draw.rectangle((280, 240, 540, 980), fill=clothes)
    draw.rectangle((120, 260, 300, 700), fill=clothes)
    draw.rectangle((520, 260, 700, 700), fill=clothes)
    image.save(path, format="PNG")
    return path


def synthetic_frame(path, width=640, height=480):
    gradient = np.linspace(30, 220, height, dtype=np.uint8)
    rows = np.repeat(gradient[:, None], width, axis=1)
    Image.fromarray(np.stack([rows, rows, rows], axis=2), "RGB").save(path, format="JPEG")
    return path


def base_args(photo, out):
    return [
        "--photo", str(photo),
        "--title", "AI-UL MEU",
        "--keyword", "RULEAZĂ ACASĂ",
        "--theme", "tech",
        "--out", str(out),
    ]


def write_concepts(path):
    document = {
        "schema_version": "0.1",
        "generated_at": "2026-10-23T00:00:00+00:00",
        "tool": "scripts/thumbnail_concepts.py",
        "title": "AI-UL MEU",
        "concepts": [
            {
                "name": "Bucurie",
                "pose": "mâinile ridicate, cadru strâns",
                "emotion": "bucurie reală",
                "text": {"title": "AI-UL MEU", "keyword": "RULEAZĂ ACASĂ", "kicker": "// homelab"},
                "theme": "tech",
                "source": {"kind": "clip_frame", "timecode": "00:00:02"},
            },
            {
                "name": "Surpriză",
                "pose": "privire în cameră, zâmbet larg",
                "emotion": "surpriză",
                "text": {"title": "MERGE SINGUR", "keyword": "ACASĂ", "kicker": "// vlog"},
                "theme": "creator",
                "source": {"kind": "new_photo"},
            },
        ],
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_concepts_pick_fills_text(tmp_path, capsys):
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    frame = synthetic_frame(tmp_path / "gradient_frame.jpg")
    concepts = write_concepts(tmp_path / "thumbnail_concepts.json")
    out = tmp_path / "out"
    code = thumbnail.main([
        "--photo", str(photo), "--concepts", str(concepts), "--pick", "2",
        "--background", str(frame), "--out", str(out), "--skip-cutout", "--json",
    ])
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["title"] == "MERGE SINGUR"
    assert summary["keyword"] == "ACASĂ"
    assert summary["kicker"] == "// vlog"
    assert summary["theme"] == "creator"
    assert summary["concepts_file"] == str(concepts)
    assert summary["concept"] == 2
    assert (out / "thumbnail.jpg").is_file()


def test_concepts_with_title_is_argparse_error(tmp_path):
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    concepts = write_concepts(tmp_path / "thumbnail_concepts.json")
    with pytest.raises(SystemExit) as exc:
        thumbnail.main([
            "--photo", str(photo), "--concepts", str(concepts),
            "--title", "AI-UL MEU", "--out", str(tmp_path / "out"),
        ])
    assert exc.value.code == 2


def test_pick_out_of_range_exits_2(tmp_path, capsys):
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    concepts = write_concepts(tmp_path / "thumbnail_concepts.json")
    code = thumbnail.main([
        "--photo", str(photo), "--concepts", str(concepts), "--pick", "9",
        "--out", str(tmp_path / "out"), "--skip-cutout",
    ])
    assert code == EXIT_USAGE
    err = capsys.readouterr().err
    assert "1..2" in err
    assert "Traceback" not in err


def test_brand_json_validates_against_schema():
    brand = json.loads((ROOT / "brand.json").read_text(encoding="utf-8"))
    assert validate(brand, "brand") == []


def test_tech_render_from_synthetic_portrait(tmp_path):
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    out = tmp_path / "out-tech"
    code = thumbnail.main(base_args(photo, out) + ["--kicker", "// homelab · automatizări", "--skip-cutout"])
    assert code == 0
    jpg = out / "thumbnail.jpg"
    assert jpg.is_file()
    image = Image.open(jpg)
    assert image.size == (1280, 720)
    assert image.mode == "RGB"


def test_creator_render_with_background(tmp_path):
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    frame = synthetic_frame(tmp_path / "gradient_frame.jpg")
    out = tmp_path / "out-creator"
    code = thumbnail.main([
        "--photo", str(photo), "--title", "AI-UL MEU", "--keyword", "RULEAZĂ ACASĂ",
        "--theme", "creator", "--background", str(frame), "--out", str(out), "--skip-cutout",
    ])
    assert code == 0
    image = Image.open(out / "thumbnail.jpg")
    assert image.size == (1280, 720)
    assert image.mode == "RGB"


def test_creator_without_background_fails(tmp_path, capsys):
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    out = tmp_path / "out-creator"
    code = thumbnail.main([
        "--photo", str(photo), "--title", "AI-UL MEU", "--keyword", "RULEAZĂ ACASĂ",
        "--theme", "creator", "--out", str(out), "--skip-cutout",
    ])
    assert code == EXIT_USAGE
    captured = capsys.readouterr()
    assert "[error]" in captured.err
    assert "--background" in captured.err
    assert not (out / "thumbnail.jpg").exists()


def test_psd_layers_without_kicker(tmp_path):
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    out = tmp_path / "out"
    code = thumbnail.main(base_args(photo, out) + ["--skip-cutout", "--psd"])
    assert code == 0
    psd_path = out / "thumbnail.psd"
    assert psd_path.is_file()
    psd = PSDImage.open(psd_path)
    assert [layer.name for layer in psd] == ["background", "portrait", "title", "keyword", "tag"]
    assert psd.size == (1280, 720)
    composite = psd.composite()
    assert composite.size == (1280, 720)


def test_psd_layers_with_kicker(tmp_path):
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    out = tmp_path / "out"
    code = thumbnail.main(base_args(photo, out) + ["--kicker", "// homelab · automatizări", "--skip-cutout", "--psd"])
    assert code == 0
    psd = PSDImage.open(out / "thumbnail.psd")
    assert [layer.name for layer in psd] == [
        "background", "portrait", "title", "keyword", "kicker", "tag",
    ]
    assert psd.size == (1280, 720)
    assert psd.composite().size == (1280, 720)


def test_json_summary_keys_and_keyword_fit(tmp_path, capsys):
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    out = tmp_path / "out"
    code = thumbnail.main([
        "--photo", str(photo), "--title", "AI-UL MEU",
        "--keyword", "RULEAZĂ ACASĂ PÂNĂ DIMINEAȚA",
        "--theme", "tech", "--out", str(out), "--skip-cutout", "--json",
    ])
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["tool"] == "scripts/thumbnail.py"
    assert summary["theme"] == "tech"
    assert summary["psd"] is None
    assert summary["psd_writer"] == "psd-tools"
    assert summary["cutout_used"] is False
    assert summary["cutout_model"] == "birefnet-portrait"
    assert summary["llm_cost_usd"] == 0.0
    assert summary["wall_time_s"] >= 0
    assert set(summary["subject_bbox_px"]) == {"left", "top", "width", "height"}
    assert 1 <= len(summary["keyword_lines"]) <= 2
    brand = json.loads((ROOT / "brand.json").read_text(encoding="utf-8"))
    font = ImageFont.truetype(str(ROOT / brand["fonts"]["title"]["path"]), summary["font_size_keyword_px"])
    tracking = brand["fonts"]["title"]["tracking_em"] * summary["font_size_keyword_px"]
    column = brand["layout"]["text_right_x"] - brand["layout"]["text_x"]
    fits = all(
        thumbnail.tracked_width(line, font, tracking) <= column
        for line in summary["keyword_lines"]
    )
    assert fits or summary["warnings"]


def test_keyword_two_lines_with_comma_below_do_not_touch():
    brand = json.loads((ROOT / "brand.json").read_text(encoding="utf-8"))
    brand["shadow"] = None
    font_path = str(ROOT / brand["fonts"]["title"]["path"])
    column = brand["layout"]["text_right_x"] - brand["layout"]["text_x"]
    theme = brand["themes"]["tech"]
    element, size, lines, warnings = thumbnail.render_keyword(
        "A IEȘIT HAOS", brand, font_path, theme, column
    )
    assert len(lines) == 2
    assert "Ș" in lines[0]
    font = thumbnail.load_font(font_path, size)
    tracking = brand["fonts"]["title"]["tracking_em"] * size
    leading = thumbnail.keyword_leading(lines, font, tracking, brand["layout"]["keyword_leading_px"])
    bands = [thumbnail.line_ink_band(line, font, tracking) for line in lines]
    gap = leading + bands[1][0] - bands[0][1] - 1
    assert gap >= 2
    alpha = np.asarray(element["image"].getchannel("A"))
    ink_rows = np.where((alpha > 0).any(axis=1))[0]
    expected_top = min(bands[0][0], leading + bands[1][0])
    expected_bottom = max(bands[0][1], leading + bands[1][1])
    assert ink_rows[-1] - ink_rows[0] == expected_bottom - expected_top


def ink_right(image, offset, rows=None):
    alpha = np.asarray(image.getchannel("A"))
    if rows is not None:
        alpha = alpha[rows[0] - offset[1]:rows[1] - offset[1] + 1]
    return offset[0] + int(np.where((alpha > 0).any(axis=0))[0][-1]) + 1


@pytest.mark.parametrize("title, keyword", [
    ("AI-UL MEA", "AUTOMATIZAT AI"),
    ("PROIECTUL MEU ACUM GATA", "DIGITAL CONTRACT"),
    ("TOTUL", "SERVERUL MINUNAT"),
    ("IARĂȘ", "CUMPĂRĂTURI IAȘ"),
    ("TOȚ", "ÎNVĂȚĂMÂNTUL TOȚ"),
    ("MAMĂ", "BUCĂTĂRIA MEA ȚIȚĂ"),
])
def test_align_right_ends_every_line_at_text_right_x(title, keyword):
    brand = json.loads((ROOT / "brand.json").read_text(encoding="utf-8"))
    brand["shadow"] = None
    font_path = str(ROOT / brand["fonts"]["title"]["path"])
    layout = brand["layout"]
    column = layout["text_right_x"] - layout["text_x"]
    element, _, _ = thumbnail.render_title(title, brand, font_path, column, "right")
    assert abs(ink_right(element["image"], element["offset"]) - layout["text_right_x"]) <= 1

    element, size, lines, _ = thumbnail.render_keyword(
        keyword, brand, font_path, brand["themes"]["tech"], column, "right"
    )
    assert len(lines) == 2
    font = thumbnail.load_font(font_path, size)
    tracking = brand["fonts"]["title"]["tracking_em"] * size
    widths = [thumbnail.tracked_width(line, font, tracking) for line in lines]
    assert abs(widths[0] - widths[1]) > 40
    leading = thumbnail.keyword_leading(lines, font, tracking, layout["keyword_leading_px"])
    for index, line in enumerate(lines):
        top, bottom = thumbnail.line_ink_band(line, font, tracking)
        baseline = layout["keyword_baseline_y"] + index * leading
        right = ink_right(element["image"], element["offset"], (baseline + top, baseline + bottom))
        assert abs(right - layout["text_right_x"]) <= 1


def test_align_right_moves_only_title_and_keyword(tmp_path, capsys):
    brand = json.loads((ROOT / "brand.json").read_text(encoding="utf-8"))
    brand["shadow"]["opacity"] = 0
    for spec in brand["fonts"].values():
        spec["path"] = str(ROOT / spec["path"])
    brand_path = tmp_path / "brand.json"
    brand_path.write_text(json.dumps(brand), encoding="utf-8")
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    layers = {}
    for align in ("left", "right"):
        out = tmp_path / align
        assert thumbnail.main(base_args(photo, out) + [
            "--kicker", "// homelab", "--skip-cutout", "--psd", "--json",
            "--brand", str(brand_path), "--align", align,
        ]) == 0
        assert json.loads(capsys.readouterr().out)["align"] == align
        layers[align] = {layer.name: layer for layer in PSDImage.open(out / "thumbnail.psd")}
    for name in ("kicker", "tag"):
        assert layers["right"][name].bbox == layers["left"][name].bbox
    for name in ("title", "keyword"):
        left, right = layers["left"][name].bbox, layers["right"][name].bbox
        assert abs(right[2] - brand["layout"]["text_right_x"]) <= 1
        assert (right[1], right[3]) == (left[1], left[3])


def test_align_left_is_the_default(tmp_path):
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    common_args = ["--kicker", "// homelab", "--skip-cutout"]
    assert thumbnail.main(base_args(photo, tmp_path / "default") + common_args) == 0
    assert thumbnail.main(base_args(photo, tmp_path / "left") + common_args + ["--align", "left"]) == 0
    assert (tmp_path / "default" / "thumbnail.jpg").read_bytes() == (tmp_path / "left" / "thumbnail.jpg").read_bytes()


def test_missing_font_fails_naming_path_and_key(tmp_path, capsys):
    brand = json.loads((ROOT / "brand.json").read_text(encoding="utf-8"))
    brand["fonts"]["title"]["path"] = "assets/fonts/DoesNotExist.ttf"
    brand_path = tmp_path / "brand.json"
    brand_path.write_text(json.dumps(brand), encoding="utf-8")
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    code = thumbnail.main(base_args(photo, tmp_path / "out") + ["--skip-cutout", "--brand", str(brand_path)])
    assert code == EXIT_USAGE
    captured = capsys.readouterr()
    assert "[error]" in captured.err
    assert "DoesNotExist.ttf" in captured.err
    assert "fonts.title" in captured.err


def test_invalid_brand_canvas_fails_via_schema(tmp_path, capsys):
    brand = json.loads((ROOT / "brand.json").read_text(encoding="utf-8"))
    brand["canvas"]["width"] = 100
    brand_path = tmp_path / "brand.json"
    brand_path.write_text(json.dumps(brand), encoding="utf-8")
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    code = thumbnail.main(base_args(photo, tmp_path / "out") + ["--skip-cutout", "--brand", str(brand_path)])
    assert code == EXIT_USAGE
    captured = capsys.readouterr()
    assert "[error]" in captured.err
    assert "brand" in captured.err


def test_invalid_brand_color_fails_via_schema(tmp_path, capsys):
    brand = json.loads((ROOT / "brand.json").read_text(encoding="utf-8"))
    brand["colors"]["cool"] = "#5FD3C"
    brand_path = tmp_path / "brand.json"
    brand_path.write_text(json.dumps(brand), encoding="utf-8")
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    code = thumbnail.main(base_args(photo, tmp_path / "out") + ["--skip-cutout", "--brand", str(brand_path)])
    assert code == EXIT_USAGE
    assert "[error]" in capsys.readouterr().err


def test_rerun_overwrites_both_outputs(tmp_path):
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    out = tmp_path / "out"
    command = base_args(photo, out) + ["--kicker", "// homelab · automatizări", "--skip-cutout", "--psd"]
    assert thumbnail.main(command) == 0
    assert thumbnail.main(command) == 0
    assert (out / "thumbnail.jpg").is_file()
    assert (out / "thumbnail.psd").is_file()
    assert not list(out.glob("*.tmp"))


@pytest.mark.skipif(
    not _rembg_model_present(),
    reason="rembg or the birefnet-portrait model (~/.u2net/ or ~/.rembg/models/) is not present",
)
def test_rembg_cutout_integration(tmp_path, capsys):
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    out = tmp_path / "out"
    result = subprocess.run(
        [
            sys.executable, str(ROOT / "scripts" / "thumbnail.py"),
            "--photo", str(photo), "--title", "AI-UL MEU", "--keyword", "RULEAZĂ ACASĂ",
            "--theme", "tech", "--out", str(out), "--json",
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )
    if result.returncode in (137, -9):
        pytest.skip("the birefnet-portrait cut-out was OOM-killed on this machine")
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["cutout_used"] is True
    image = Image.open(out / "thumbnail.jpg")
    assert image.size == (1280, 720)
    assert image.mode == "RGB"


def test_psd_tools_is_available():
    assert psd_tools.__version__


def cut_portrait(path, edge):
    image = Image.new("RGBA", (800, 1000), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    skin = (240, 190, 150, 255)
    clothes = (40, 90, 120, 255)
    if edge == "top":
        draw.rectangle((280, 0, 540, 260), fill=skin)
        draw.rectangle((220, 240, 600, 999), fill=clothes)
    else:
        draw.ellipse((300, 120, 520, 340), fill=skin)
        draw.rectangle((280, 320, 540, 999), fill=clothes)
        draw.rectangle((0, 420, 300, 800) if edge == "left" else (520, 420, 799, 800), fill=clothes)
    image.save(path, format="PNG")
    return path


def portrait_layer_alpha(out):
    layer = {item.name: item for item in PSDImage.open(out / "thumbnail.psd")}["portrait"]
    canvas = np.zeros((720, 1280))
    alpha = np.asarray(layer.composite(viewport=layer.bbox).getchannel("A"), dtype=np.float64)
    left, top = layer.left, layer.top
    x0, y0 = max(0, left), max(0, top)
    x1, y1 = min(1280, left + alpha.shape[1]), min(720, top + alpha.shape[0])
    canvas[y0:y1, x0:x1] = alpha[y0 - top:y1 - top, x0 - left:x1 - left]
    return canvas


@pytest.mark.parametrize("edge, side", [("top", "left"), ("top", "right"), ("right", "left"), ("left", "right")])
def test_cut_edge_and_glow_have_no_straight_line(tmp_path, edge, side):
    photo = cut_portrait(tmp_path / "cut.png", edge)
    out = tmp_path / "out"
    assert thumbnail.main(base_args(photo, out) + ["--skip-cutout", "--psd", "--portrait-side", side]) == 0
    alpha = portrait_layer_alpha(out)
    if edge == "top":
        column = alpha[:400, int(np.argmax((alpha[:400] > 250).sum(axis=0)))]
        profile = column[:int(np.argmax(column > 250)) + 1]
    else:
        row = alpha[500] if edge == "left" else alpha[500][::-1]
        profile = row[:int(np.argmax(row > 250)) + 1]
    assert profile[0] == 0
    assert np.abs(np.diff(profile)).max() < 20


def test_fade_edges_ramps_only_the_named_edge():
    image = Image.new("RGBA", (100, 100), (10, 20, 30, 255))
    faded = thumbnail.fade_edges(image, {"top"}, 20)
    alpha = np.asarray(faded.getchannel("A"))
    assert alpha[0].max() == 0
    assert 100 < alpha[10, 50] < 155
    assert alpha[20:].min() == 255
    assert np.asarray(faded)[..., :3].tolist() == np.asarray(image)[..., :3].tolist()


def test_touched_edges_ignores_a_subject_inside_the_frame(tmp_path):
    inside = Image.open(synthetic_portrait(tmp_path / "inside.png"))
    assert thumbnail.touched_edges(inside, 40) == set()
    for edge in ("top", "left", "right"):
        cut = Image.open(cut_portrait(tmp_path / f"{edge}.png", edge))
        assert thumbnail.touched_edges(cut, 40) == {edge}


@pytest.mark.parametrize("side, block", [("left", (700, 1240)), ("right", (40, 580))])
@pytest.mark.parametrize("align", ["left", "center", "right"])
def test_text_stays_in_the_block_opposite_the_portrait(tmp_path, capsys, side, block, align):
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    out = tmp_path / "out"
    assert thumbnail.main(base_args(photo, out) + [
        "--kicker", "// homelab", "--skip-cutout", "--psd", "--json",
        "--portrait-side", side, "--align", align,
    ]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert (summary["portrait_side"], summary["align"]) == (side, align)
    subject_centre = summary["subject_bbox_px"]["left"] + summary["subject_bbox_px"]["width"] / 2
    assert (subject_centre < 640) == (side == "left")
    layers = {layer.name: layer for layer in PSDImage.open(out / "thumbnail.psd")}
    shadow_px = 45
    for name in ("title", "keyword", "kicker"):
        left, _, right, _ = layers[name].bbox
        assert left >= block[0] - shadow_px and right <= block[1] + shadow_px
    kicker = layers["kicker"].bbox
    if align == "center":
        assert abs((kicker[0] + kicker[2]) / 2 - sum(block) / 2) <= 3
    else:
        assert abs(kicker[0] - block[0]) <= 4
    tag = layers["tag"].bbox
    assert tag[0] >= 1000 if side == "left" else tag[2] <= 280


@pytest.mark.parametrize("side", ["left", "right"])
def test_center_centres_the_ink_of_every_line(side):
    brand = json.loads((ROOT / "brand.json").read_text(encoding="utf-8"))
    brand["shadow"] = None
    layout = thumbnail.side_layout(brand["layout"], side, 1280)
    brand["layout"] = layout
    font_path = str(ROOT / brand["fonts"]["title"]["path"])
    column = layout["text_right_x"] - layout["text_x"]
    centre = (layout["text_x"] + layout["text_right_x"]) / 2
    element, _, _ = thumbnail.render_title("AI-UL MEA", brand, font_path, column, "center")
    left, right = element["offset"][0], element["offset"][0] + element["image"].width
    assert abs((left + right) / 2 - centre) <= 1
    element, size, lines, _ = thumbnail.render_keyword(
        "AUTOMATIZAT AI", brand, font_path, brand["themes"]["tech"], column, "center"
    )
    font = thumbnail.load_font(font_path, size)
    tracking = brand["fonts"]["title"]["tracking_em"] * size
    leading = thumbnail.keyword_leading(lines, font, tracking, layout["keyword_leading_px"])
    alpha = np.asarray(element["image"].getchannel("A"))
    for index, line in enumerate(lines):
        top, bottom = thumbnail.line_ink_band(line, font, tracking)
        first = layout["keyword_baseline_y"] + index * leading + top - element["offset"][1]
        columns = np.where((alpha[first:first + bottom - top + 1] > 0).any(axis=0))[0]
        assert abs(element["offset"][0] + (columns[0] + columns[-1] + 1) / 2 - centre) <= 1


@pytest.mark.parametrize("side", ["left", "right"])
def test_a_head_reaching_the_text_block_moves_the_portrait_out(tmp_path, capsys, side):
    image = Image.new("RGBA", (1500, 800), (0, 0, 0, 0))
    ImageDraw.Draw(image).ellipse((50, 40, 1450, 760), fill=(240, 190, 150, 255))
    photo = tmp_path / "wide.png"
    image.save(photo)
    out = tmp_path / "out"
    assert thumbnail.main(base_args(photo, out) + ["--skip-cutout", "--json", "--portrait-side", side]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert any("head" in warning for warning in summary["warnings"])


def portrait_run(tmp_path, capsys, name, *extra):
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    out = tmp_path / name
    assert thumbnail.main(base_args(photo, out) + ["--skip-cutout", "--psd", "--json", *extra]) == 0
    layer = {item.name: item for item in PSDImage.open(out / "thumbnail.psd")}["portrait"]
    return json.loads(capsys.readouterr().out), (layer.left, layer.top), out


def test_the_portrait_shift_moves_the_person_and_the_glow(tmp_path, monkeypatch, capsys):
    fake_model(monkeypatch)
    texts = tmp_path / "texts.json"
    texts.write_text(json.dumps({"en": {"title": "MY AI", "keyword": "AT HOME"}}), encoding="utf-8")
    languages = ("--languages", "en", "--texts", str(texts))
    plain, plain_layer, plain_out = portrait_run(tmp_path, capsys, "plain", *languages)
    moved, moved_layer, moved_out = portrait_run(
        tmp_path, capsys, "moved", *languages, "--portrait-shift-x", "60", "--portrait-shift-y", "-25"
    )
    before, after = plain["subject_bbox_px"], moved["subject_bbox_px"]
    assert (after["left"] - before["left"], after["top"] - before["top"]) == (60, -25)
    assert (after["width"], after["height"]) == (before["width"], before["height"])
    assert (moved_layer[0] - plain_layer[0], moved_layer[1] - plain_layer[1]) == (60, -25)
    assert moved["warnings"] == plain["warnings"]
    skin = np.array([240, 190, 150])
    for name in ("thumbnail.jpg", "thumbnail_EN.jpg"):
        rows = [
            np.argwhere((np.abs(np.asarray(Image.open(out / name)).astype(int) - skin) < 12).all(axis=2)).mean(axis=0)
            for out in (plain_out, moved_out)
        ]
        assert np.abs(rows[1] - rows[0] - (-25, 60)).max() < 2


def test_a_zero_portrait_shift_changes_nothing(tmp_path, capsys):
    plain, _, plain_out = portrait_run(tmp_path, capsys, "plain")
    zero, _, zero_out = portrait_run(
        tmp_path, capsys, "zero", "--portrait-shift-x", "0", "--portrait-shift-y", "0"
    )
    assert zero["subject_bbox_px"] == plain["subject_bbox_px"]
    assert (zero_out / "thumbnail.jpg").read_bytes() == (plain_out / "thumbnail.jpg").read_bytes()


@pytest.mark.parametrize("side, shift", [("left", 500), ("right", -500)])
def test_a_portrait_shift_into_the_text_warns_and_still_wins(tmp_path, capsys, side, shift):
    plain, _, _ = portrait_run(tmp_path, capsys, "plain", "--portrait-side", side)
    moved, _, _ = portrait_run(
        tmp_path, capsys, "moved", "--portrait-side", side, "--portrait-shift-x", str(shift)
    )
    assert moved["subject_bbox_px"]["left"] - plain["subject_bbox_px"]["left"] == shift
    assert any("portrait shift" in warning for warning in moved["warnings"])
    assert not any("portrait shift" in warning for warning in plain["warnings"])
    photo = tmp_path / "cartoon_portrait.png"
    shifted = ["--skip-cutout", "--portrait-side", side, "--portrait-shift-x", str(shift)]
    assert thumbnail.main(base_args(photo, tmp_path / "human") + shifted) == 0
    assert "portrait shift" in capsys.readouterr().err


def test_clear_face_shifts_by_the_overlap():
    head = Image.new("RGBA", (200, 400), (0, 0, 0, 255))
    layout = {"text_x": 700, "text_right_x": 580}
    rect, warnings = thumbnail.clear_face(head, (550, 100, 750, 500), layout, "left", 1280, 40)
    assert rect == (500, 100, 700, 500) and len(warnings) == 1
    rect, warnings = thumbnail.clear_face(head, (530, 100, 730, 500), layout, "right", 1280, 40)
    assert rect == (580, 100, 780, 500) and len(warnings) == 1
    rect, warnings = thumbnail.clear_face(head, (100, 100, 300, 500), layout, "left", 1280, 40)
    assert rect == (100, 100, 300, 500) and warnings == []


@pytest.mark.parametrize("side", ["left", "right"])
def test_photo_background_is_darker_only_behind_the_text(tmp_path, side):
    brand = json.loads((ROOT / "brand.json").read_text(encoding="utf-8"))
    frame = tmp_path / "flat.png"
    Image.new("RGB", (1280, 720), (200, 200, 200)).save(frame)
    theme = brand["themes"]["creator"]
    shaded = thumbnail.build_background(str(frame), theme, brand, 1280, 720, side)
    plain = thumbnail.photo_background(frame, brand, 1280, 720)
    ratio = shaded[360].mean(axis=1) / plain[360].mean(axis=1)
    text_edge, other_edge = (ratio[1279], ratio[0]) if side == "left" else (ratio[0], ratio[1279])
    assert text_edge == pytest.approx(1 - thumbnail.TEXT_SHADE_OPACITY, abs=0.01)
    assert other_edge == pytest.approx(1.0)
    assert np.abs(np.diff(ratio)).max() < 0.01


def test_brand_keys_set_the_layout_and_flags_override(tmp_path, capsys):
    brand = json.loads((ROOT / "brand.json").read_text(encoding="utf-8"))
    brand["layout"]["portrait_side"] = "right"
    brand["layout"]["text_align"] = "center"
    for spec in brand["fonts"].values():
        spec["path"] = str(ROOT / spec["path"])
    brand_path = tmp_path / "brand.json"
    brand_path.write_text(json.dumps(brand), encoding="utf-8")
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    command = base_args(photo, tmp_path / "out") + ["--skip-cutout", "--json", "--brand", str(brand_path)]
    assert thumbnail.main(command) == 0
    summary = json.loads(capsys.readouterr().out)
    assert (summary["portrait_side"], summary["align"]) == ("right", "center")
    assert thumbnail.main(command + ["--portrait-side", "left", "--align", "left"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert (summary["portrait_side"], summary["align"]) == ("left", "left")
    del brand["layout"]["portrait_side"], brand["layout"]["text_align"]
    brand_path.write_text(json.dumps(brand), encoding="utf-8")
    assert thumbnail.main(command) == 0
    summary = json.loads(capsys.readouterr().out)
    assert (summary["portrait_side"], summary["align"]) == ("left", "left")


LANG_CONFIG = {"models": {"translate": "test/translate"}, "llm_budget_usd": None, "llm_backend": "mock"}


def fake_model(monkeypatch, answer=None, cost=0.0):
    """Replace the model backend; returns the list of prompts it was given."""
    calls = []

    class Recorder(MockClient):
        def _create(self, model, messages, **kwargs):
            calls.append((model, messages[0]["content"]))
            return super()._create(model, messages, **kwargs)

    def make_client():
        assert answer is not None, "no model call was expected"
        return Recorder(text=json.dumps(answer), config=LANG_CONFIG, cost_per_call=cost)

    monkeypatch.setattr(thumbnail, "make_client", make_client)
    monkeypatch.setattr(thumbnail, "load_config", lambda: LANG_CONFIG)
    return calls


def language_args(tmp_path, out, kicker="// homelab"):
    photo = synthetic_portrait(tmp_path / "cartoon_portrait.png")
    return base_args(photo, out) + ["--kicker", kicker, "--skip-cutout", "--json"]


def texts_file(tmp_path, document):
    path = tmp_path / "texts.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return str(path)


EN_TEXT = {"title": "MY OWN AI", "keyword": "RUNS AT HOME", "kicker": "// homelab"}


def test_texts_by_hand_render_each_language_without_a_model_call(tmp_path, monkeypatch, capsys):
    fake_model(monkeypatch)
    plain = tmp_path / "plain"
    assert thumbnail.main(language_args(tmp_path, plain)) == EXIT_OK
    plain_summary = json.loads(capsys.readouterr().out)
    assert "localized" not in plain_summary and "language" not in plain_summary

    out = tmp_path / "out"
    texts = texts_file(tmp_path, {"EN": EN_TEXT, "de": {"title": "MEINE KI", "keyword": "LÄUFT DAHEIM", "kicker": ""}})
    code = thumbnail.main(language_args(tmp_path, out) + ["--languages", "ro,en,de", "--texts", texts, "--psd"])
    assert code == EXIT_OK
    summary = json.loads(capsys.readouterr().out)
    assert summary["language"] == "ro"
    assert summary["llm_cost_usd"] == 0.0
    assert sorted(path.name for path in out.iterdir()) == [
        "thumbnail.jpg", "thumbnail.psd", "thumbnail_DE.jpg", "thumbnail_DE.psd",
        "thumbnail_EN.jpg", "thumbnail_EN.psd",
    ]
    assert list(summary["localized"]) == ["en", "de"]
    assert summary["localized"]["de"]["kicker"] == ""
    assert "kicker" not in [layer.name for layer in PSDImage.open(out / "thumbnail_DE.psd")]
    assert summary["localized"]["en"]["keyword"] == "RUNS AT HOME"
    # The main output does not change, and the languages differ from it only in the text.
    assert (out / "thumbnail.jpg").read_bytes() == (plain / "thumbnail.jpg").read_bytes()
    main_pixels = np.asarray(Image.open(out / "thumbnail.jpg"), dtype=int)
    en_pixels = np.asarray(Image.open(out / "thumbnail_EN.jpg"), dtype=int)
    changed = np.abs(main_pixels - en_pixels).max(axis=2) > 24
    assert changed.any()
    brand = json.loads((ROOT / "brand.json").read_text(encoding="utf-8"))
    assert not changed[:, :brand["layout"]["text_x"] - 24].any()


def test_only_the_missing_language_is_translated(tmp_path, monkeypatch, capsys):
    calls = fake_model(
        monkeypatch, {"de": {"title": "MEINE KI", "keyword": "LÄUFT DAHEIM", "kicker": "// zuhause"}}, cost=0.001
    )
    out = tmp_path / "out"
    texts = texts_file(tmp_path, {"en": EN_TEXT})
    code = thumbnail.main(language_args(tmp_path, out) + ["--languages", "en,de", "--texts", texts])
    assert code == EXIT_OK
    summary = json.loads(capsys.readouterr().out)
    assert summary["llm_cost_usd"] == 0.001
    assert summary["localized"]["de"]["keyword"] == "LÄUFT DAHEIM"
    assert len(calls) == 1
    model, prompt = calls[0]
    assert model == "test/translate"
    assert '"de" (German)' in prompt and '"en"' not in prompt
    assert "RULEAZĂ ACASĂ" in prompt


@pytest.mark.parametrize("answer", [
    {},
    {"en": {"title": "MY OWN AI", "keyword": ""}},
    {"en": {"title": "MY OWN AI", "keyword": "AT HOME", "kicker": ""}},
])
def test_an_unusable_translation_writes_nothing(tmp_path, monkeypatch, capsys, answer):
    fake_model(monkeypatch, answer)
    out = tmp_path / "out"
    code = thumbnail.main(language_args(tmp_path, out) + ["--languages", "en"])
    assert code == EXIT_RUNTIME
    assert "--texts" in capsys.readouterr().out
    assert not out.exists()


def test_long_translation_is_shrunk_with_a_warning_and_not_cut(tmp_path, monkeypatch, capsys):
    fake_model(monkeypatch)
    out = tmp_path / "out"
    long_text = {
        "title": "AN EXCEEDINGLY LONG TITLE THAT NO COLUMN COULD EVER HOLD",
        "keyword": "DONAUDAMPFSCHIFFFAHRTSGESELLSCHAFTSKAPITÄN",
        "kicker": "// " + "a very long kicker " * 3,
    }
    texts = texts_file(tmp_path, {"de": long_text})
    code = thumbnail.main(language_args(tmp_path, out) + ["--languages", "de", "--texts", texts])
    assert code == EXIT_OK
    summary = json.loads(capsys.readouterr().out)
    for element in ("title", "keyword", "kicker"):
        assert any(w.startswith(f"de: {element} does not fit") for w in summary["warnings"]), summary["warnings"]
    entry = summary["localized"]["de"]
    assert entry["keyword_lines"] == [long_text["keyword"]]
    assert entry["font_size_keyword_px"] < thumbnail.KEYWORD_FLOOR_PX


def test_text_that_cannot_fit_writes_nothing(tmp_path, monkeypatch, capsys):
    fake_model(monkeypatch)
    out = tmp_path / "out"
    texts = texts_file(tmp_path, {"en": dict(EN_TEXT, keyword="X" * 400)})
    code = thumbnail.main(language_args(tmp_path, out) + ["--languages", "en", "--texts", texts])
    assert code == EXIT_USAGE
    assert "en: keyword does not fit" in capsys.readouterr().out
    assert not out.exists()


def test_only_the_asked_languages_are_written(tmp_path, monkeypatch, capsys):
    fake_model(monkeypatch)
    out = tmp_path / "out"
    out.mkdir()
    (out / "thumbnail_DE.jpg").write_bytes(b"made by hand")
    texts = texts_file(tmp_path, {"en": EN_TEXT, "de": EN_TEXT})
    code = thumbnail.main(language_args(tmp_path, out) + ["--languages", "en", "--texts", texts])
    assert code == EXIT_OK
    assert (out / "thumbnail_DE.jpg").read_bytes() == b"made by hand"
    assert any("'de'" in w for w in json.loads(capsys.readouterr().out)["warnings"])


@pytest.mark.parametrize("extra", [
    ["--languages", "english"],
    ["--languages", ""  ","],
    ["--languages", "en", "--texts", "/nonexistent/texts.json"],
])
def test_bad_language_input_exits_2(tmp_path, monkeypatch, capsys, extra):
    fake_model(monkeypatch)
    out = tmp_path / "out"
    assert thumbnail.main(language_args(tmp_path, out) + extra) == EXIT_USAGE
    assert not out.exists()


def test_texts_file_without_the_kicker_exits_2(tmp_path, monkeypatch):
    fake_model(monkeypatch)
    texts = texts_file(tmp_path, {"en": {"title": "MY OWN AI", "keyword": "AT HOME"}})
    out = tmp_path / "out"
    assert thumbnail.main(language_args(tmp_path, out) + ["--languages", "en", "--texts", texts]) == EXIT_USAGE


def test_texts_without_languages_is_argparse_error(tmp_path):
    with pytest.raises(SystemExit) as exc:
        thumbnail.main(language_args(tmp_path, tmp_path / "out") + ["--texts", "texts.json"])
    assert exc.value.code == 2
