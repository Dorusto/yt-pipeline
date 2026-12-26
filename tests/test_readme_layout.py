import re
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
TOOLS = ROOT / "docs/guides/tools.md"
STATUS = ROOT / "docs/STATUS.md"
SVG = ROOT / "docs/images/web-app.svg"

LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
SKIP_PREFIXES = ("http://", "https://", "#", "mailto:")
VOTE_LINK = (
    "https://github.com/Dorusto/yt-pipeline/issues"
    "?q=is%3Aissue+is%3Aopen+sort%3Areactions-%2B1-desc"
)


def readme_text():
    return README.read_text(encoding="utf-8")


def relative_links(text):
    for target in LINK.findall(text):
        if target.startswith(SKIP_PREFIXES):
            continue
        yield target.split("#", 1)[0]


def test_readme_exists_and_is_short():
    assert README.is_file()
    assert len(readme_text().splitlines()) <= 90


def test_readme_links_to_tools_and_user_guide():
    text = readme_text()
    assert "docs/guides/tools.md" in text
    assert "docs/guides/user-guide.md" in text


def test_readme_relative_links_resolve():
    missing = [target for target in relative_links(readme_text()) if not (ROOT / target).is_file()]
    assert missing == [], f"unresolved README links: {missing}"


def table_rows(text, header):
    lines = text.split(header, 1)[1].splitlines()[2:]
    rows = []
    for line in lines:
        if not line.startswith("|"):
            break
        rows.append([cell.strip() for cell in line.strip("|").split("|")])
    return rows


def test_readme_status_table_and_voting_link():
    section = readme_text().split("## What works today", 1)[1].split("\n## ", 1)[0]
    assert "| Part | Tools | Usable | What is missing |" in section
    assert VOTE_LINK in section


def test_readme_percentages_are_the_checks_passed():
    checks = table_rows(
        STATUS.read_text(encoding="utf-8"),
        "| Part | Tests | Accepted | Published | No known fault | Elsewhere | Usable |",
    )
    assert checks
    for part, *answers, usable in checks:
        assert all(answer.split()[0] in ("yes", "no") for answer in answers), part
        assert usable == f"{20 * answers.count('yes')} %", part
    readme = table_rows(readme_text(), "| Part | Tools | Usable | What is missing |")
    assert [(row[0], row[2]) for row in readme] == [(row[0], row[-1]) for row in checks]


def test_readme_names_tools_that_exist():
    for _, tools, _, _ in table_rows(readme_text(), "| Part | Tools | Usable | What is missing |"):
        for tool in re.findall(r"`([a-z_]+)`", tools):
            assert (ROOT / f"scripts/{tool}.py").is_file(), tool


def test_tools_reference_exists_and_is_long():
    assert TOOLS.is_file()
    assert len(TOOLS.read_text(encoding="utf-8").splitlines()) > 100


def test_web_app_svg_parses():
    assert SVG.is_file()
    ET.parse(SVG)
