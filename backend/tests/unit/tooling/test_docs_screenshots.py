"""Every docs screenshot is used by a page and has a provenance row.

``docs-site/static/img/screenshots/provenance.tsv`` records, per image file, the shot id, the
pages that show it, the source commit and stack, the capture date and the viewport and theme.
An image no page uses is dead weight that goes stale unseen; an image with no row cannot be
traced to a stack or recaptured. A row for a file that is gone is a stale row.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
SHOTS = REPO / "docs-site" / "static" / "img" / "screenshots"
PROVENANCE = SHOTS / "provenance.tsv"
COLUMNS = ["path", "shot_id", "pages", "source_commit", "stack", "date", "viewport_theme"]
READERS = [REPO / "docs-site" / "docs", REPO / "docs-site" / "src", REPO / "README.md"]
IMAGE_SUFFIXES = {".png", ".gif", ".jpg", ".jpeg", ".webp", ".svg"}
REFERENCE = re.compile(r"/img/screenshots/([A-Za-z0-9_./-]+?\.(?:png|gif|jpe?g|webp|svg))")
README_REFERENCE = re.compile(r"docs-site/static/img/screenshots/([A-Za-z0-9_./-]+)")


def _image_files(root: Path) -> set[str]:
    return {
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES
    }


def _referenced(readers: list[Path]) -> set[str]:
    used: set[str] = set()
    for reader in readers:
        files = (
            [reader] if reader.is_file() else sorted(p for p in reader.rglob("*") if p.is_file())
        )
        for page in files:
            try:
                text = page.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            used.update(REFERENCE.findall(text))
            used.update(README_REFERENCE.findall(text))
    return used


def _provenance_paths(path: Path) -> list[str]:
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter="\t"))
    return [row["path"] for row in rows]


def unused_images(root: Path, readers: list[Path]) -> list[str]:
    return sorted(_image_files(root) - _referenced(readers))


def without_provenance(root: Path, provenance: Path) -> list[str]:
    return sorted(_image_files(root) - set(_provenance_paths(provenance)))


def stale_provenance(root: Path, provenance: Path) -> list[str]:
    return sorted(set(_provenance_paths(provenance)) - _image_files(root))


@pytest.mark.unit
def test_provenance_file_has_the_agreed_columns() -> None:
    header = PROVENANCE.read_text(encoding="utf-8").splitlines()[0].split("\t")
    assert header == COLUMNS


@pytest.mark.unit
def test_every_screenshot_is_used_by_a_page() -> None:
    unused = unused_images(SHOTS, READERS)
    assert not unused, "delete these or show them on a page:\n" + "\n".join(unused)


@pytest.mark.unit
def test_every_screenshot_has_a_provenance_row() -> None:
    missing = without_provenance(SHOTS, PROVENANCE)
    assert not missing, "add a row to provenance.tsv for:\n" + "\n".join(missing)


@pytest.mark.unit
def test_no_provenance_row_names_a_missing_file() -> None:
    stale = stale_provenance(SHOTS, PROVENANCE)
    assert not stale, "remove these rows from provenance.tsv:\n" + "\n".join(stale)


@pytest.mark.unit
def test_the_checks_catch_planted_cases(tmp_path: Path) -> None:
    shots = tmp_path / "shots"
    (shots / "a").mkdir(parents=True)
    (shots / "a" / "used.png").write_bytes(b"x")
    (shots / "a" / "orphan.png").write_bytes(b"x")
    page = tmp_path / "page.md"
    page.write_text("![x](/img/screenshots/a/used.png)\n", encoding="utf-8")
    provenance = tmp_path / "provenance.tsv"
    provenance.write_text(
        "\t".join(COLUMNS) + "\na/used.png\t-\t-\t-\t-\t-\t-\na/gone.png\t-\t-\t-\t-\t-\t-\n",
        encoding="utf-8",
    )
    assert unused_images(shots, [page]) == ["a/orphan.png"]
    assert without_provenance(shots, provenance) == ["a/orphan.png"]
    assert stale_provenance(shots, provenance) == ["a/gone.png"]
