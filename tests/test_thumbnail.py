import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

import thumbnail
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
