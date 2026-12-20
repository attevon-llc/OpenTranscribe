"""Every docs screenshot is used by a page and has a provenance row.

``docs-site/static/img/screenshots/provenance.tsv`` records, per image file, the shot id, the
pages that show it, the source commit and stack, the capture date and the viewport and theme.
An image no page uses is dead weight that goes stale unseen; an image with no row cannot be
traced to a stack or recaptured. A row for a file that is gone is a stale row.
"""

from __future__ import annotations

import csv
import re
import tomllib
from pathlib import Path
from typing import cast

import pytest

REPO = Path(__file__).resolve().parents[4]
SHOTS = REPO / "docs-site" / "static" / "img" / "screenshots"
PROVENANCE = SHOTS / "provenance.tsv"
COLUMNS = [
    "path",
    "shot_id",
    "pages",
    "source_commit",
    "stack",
    "date",
    "viewport_theme",
    "commit",
    "seed_bundle",
    "utc",
]
#: The one image that lives outside screenshots/ (the hero GIF), named relative to it.
OUTSIDE_FOLDER = {"../opentranscribe-workflow.gif"}
MANIFEST = SHOTS / "shots.toml"
DOCS = REPO / "docs-site" / "docs"
MANIFEST_FIELDS = {"id", "file", "pages", "route", "actions", "theme", "crop", "requires"}
REQUIRES = {"none", "llm", "watch", "mic", "grafana", "share"}
MARKER = re.compile(r"\{/\*shot:\s*([A-Za-z0-9_-]+)\s*\*/\}")
#: Columns the capture run adds to provenance.tsv (empty on rows not yet recaptured).
CAPTURE_COLUMNS = ("commit", "seed_bundle", "utc")
DEMO_BUNDLE = "demo-bundle"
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
    stale = []
    for path in set(_provenance_paths(provenance)) - _image_files(root):
        if path in OUTSIDE_FOLDER and (root / path).resolve().is_file():
            continue
        stale.append(path)
    return sorted(stale)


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


def _provenance_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle, delimiter="\t"))


def _manifest(path: Path) -> list[dict[str, object]]:
    return cast("list[dict[str, object]]", tomllib.loads(path.read_text(encoding="utf-8"))["shot"])


def _page_text(docs: Path, page: str) -> str | None:
    target = (docs.parent / page[3:]) if page.startswith("../") else docs / page
    return target.read_text(encoding="utf-8") if target.is_file() else None


def manifest_page_mismatches(manifest: Path, docs: Path) -> list[str]:
    """Entries naming a page that shows neither the image nor the entry's marker."""
    bad: list[str] = []
    for shot in _manifest(manifest):
        name = Path(str(shot["file"])).name
        for page in cast("list[str]", shot["pages"]):
            text = _page_text(docs, page)
            shown = text is not None and (name in text or str(shot["id"]) in MARKER.findall(text))
            if not shown:
                bad.append(f"{shot['id']} -> {page}")
    return sorted(bad)


def remaining_markers(docs: Path) -> list[str]:
    found: list[str] = []
    for page in sorted(docs.rglob("*.md*")):
        found += [
            f"{page.relative_to(docs).as_posix()}: {m}"
            for m in MARKER.findall(page.read_text("utf-8"))
        ]
    return found


def not_neutral(rows: list[dict[str, str]]) -> list[str]:
    """Rows without a capture stamp: seed bundle is the demo bundle, commit and UTC set."""
    return sorted(
        row["path"]
        for row in rows
        if not (
            row.get("seed_bundle", "").startswith(DEMO_BUNDLE)
            and row.get("commit")
            and row.get("utc")
        )
    )


@pytest.mark.unit
def test_manifest_has_one_complete_entry_per_provenance_row() -> None:
    shots = _manifest(MANIFEST)
    assert all(set(s) == MANIFEST_FIELDS for s in shots)
    assert all(s["requires"] in REQUIRES for s in shots)
    files = {str(s["file"]) for s in shots}
    missing = sorted(set(_provenance_paths(PROVENANCE)) - files)
    assert not missing, "add a shots.toml entry for:\n" + "\n".join(missing)
    ids = [s["id"] for s in shots]
    assert len(ids) == len(set(ids)), "duplicate manifest ids"


@pytest.mark.unit
def test_the_four_sharing_shots_are_in_the_manifest() -> None:
    sharing = {str(s["id"]): s for s in _manifest(MANIFEST) if s["requires"] == "share"}
    assert set(sharing) == {
        "sharing-groups",
        "sharing-shared-collection",
        "sharing-shared-speakers",
        "sharing-shared-prompts",
    }


@pytest.mark.unit
def test_every_manifest_page_shows_its_shot() -> None:
    bad = manifest_page_mismatches(MANIFEST, DOCS)
    assert not bad, "the page does not show the shot:\n" + "\n".join(bad)


@pytest.mark.unit
def test_an_image_without_a_provenance_row_fails(tmp_path: Path) -> None:
    rows = PROVENANCE.read_text(encoding="utf-8").splitlines()
    scratch = tmp_path / "provenance.tsv"
    scratch.write_text("\n".join(rows[:1] + rows[2:]) + "\n", encoding="utf-8")
    assert without_provenance(SHOTS, scratch) == [rows[1].split("\t")[0]]


@pytest.mark.unit
def test_a_manifest_entry_naming_a_page_that_does_not_show_it_fails(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("![x](/img/screenshots/c/one.png)\n{/*shot: two*/}\n")
    (docs / "b.md").write_text("nothing here\n")
    manifest = tmp_path / "shots.toml"
    manifest.write_text(
        "\n".join(
            f'[[shot]]\nid = "{i}"\nfile = "c/{i}.png"\npages = ["{p}"]\nroute = "/"\n'
            'actions = []\ntheme = "dark"\ncrop = ""\nrequires = "none"\n'
            for i, p in (("one", "a.md"), ("two", "a.md"), ("one", "b.md"))
        ),
        encoding="utf-8",
    )
    assert manifest_page_mismatches(manifest, docs) == ["one -> b.md"]


@pytest.mark.unit
@pytest.mark.xfail(
    strict=True,
    reason="docs shots not captured yet; the capture commit removes this mark",
)
def test_no_shot_marker_remains() -> None:
    markers = remaining_markers(DOCS)
    assert not markers, "capture these and replace the marker with the image:\n" + "\n".join(
        markers
    )


@pytest.mark.unit
@pytest.mark.xfail(
    strict=True,
    reason="docs shots not captured yet; the capture commit removes this mark",
)
def test_every_image_was_captured_from_the_demo_bundle() -> None:
    bad = not_neutral(_provenance_rows(PROVENANCE))
    assert not bad, "stamp commit, seed bundle and UTC by recapturing:\n" + "\n".join(bad)


@pytest.mark.unit
def test_the_neutral_data_check_catches_a_live_data_stamp() -> None:
    good = {"path": "a.png", "seed_bundle": "demo-bundle-1", "commit": "abc", "utc": "t"}
    live = {"path": "b.png", "seed_bundle": "live-nas", "commit": "abc", "utc": "t"}
    unstamped = {"path": "c.png"}
    assert not_neutral([good, live, unstamped]) == ["b.png", "c.png"]


@pytest.mark.unit
def test_a_row_outside_the_folder_must_name_the_known_gif_and_exist(tmp_path: Path) -> None:
    shots = tmp_path / "img" / "screenshots"
    shots.mkdir(parents=True)
    provenance = tmp_path / "provenance.tsv"
    rows = "\n".join(
        f"{p}\t-\t-\t-\t-\t-\t-" for p in ("../opentranscribe-workflow.gif", "../other.gif")
    )
    provenance.write_text("\t".join(COLUMNS[:7]) + "\n" + rows + "\n", encoding="utf-8")
    assert stale_provenance(shots, provenance) == ["../opentranscribe-workflow.gif", "../other.gif"]
    (tmp_path / "img" / "opentranscribe-workflow.gif").write_bytes(b"x")
    (tmp_path / "img" / "other.gif").write_bytes(b"x")
    assert stale_provenance(shots, provenance) == ["../other.gif"]
