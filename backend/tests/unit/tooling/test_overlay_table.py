"""``deploy/compose/overlays.tsv`` names every compose overlay once (ROOT-2, decision D2 item 8).

The table says, for each overlay, what selects it (``flag``), which of the three kinds it is
(``kind``: a mode overlay, an optional service set, a dev or test set), the stacks it can join
(``modes``) and whether an install downloads it (``shipped``: it is a row of
``release-manifest.txt``). A compose file missing from the table, a row whose file is gone, a
file in the wrong folder for its kind and a shipped flag that disagrees with the manifest each
fail here.
"""

from __future__ import annotations

import csv
import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
TABLE = REPO_ROOT / "deploy" / "compose" / "overlays.tsv"
COLUMNS = ["flag", "file", "kind", "modes", "shipped"]
#: kind -> the folder decision D2 gives it
FOLDER = {
    "mode": "deploy/compose",
    "service": "deploy/compose/services",
    "dev": "deploy/compose/dev",
}
MODES = {"dev", "prod", "offline"}


def rows(table: Path = TABLE) -> list[dict[str, str]]:
    with table.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        assert reader.fieldnames == COLUMNS, reader.fieldnames
        return list(reader)


def tracked_overlays(root: Path = REPO_ROOT) -> list[str]:
    """Every tracked YAML file under ``deploy/compose/``."""
    listing = subprocess.run(
        ["git", "ls-files", "deploy/compose"], cwd=root, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    return sorted(path for path in listing if path.endswith((".yml", ".yaml")))


def unlisted(tracked: list[str], table: list[dict[str, str]]) -> list[str]:
    """Tracked overlays with no row, then rows listed more than once."""
    listed = [row["file"] for row in table]
    missing = [path for path in tracked if path not in listed]
    return missing + sorted({f"twice: {path}" for path in listed if listed.count(path) > 1})


def manifest_overlays(manifest: Path) -> list[str]:
    """The compose overlays ``release-manifest.txt`` lists (the base file is not an overlay)."""
    found = []
    for line in manifest.read_text(encoding="utf-8").splitlines():
        path = line.split("\t")[0].strip()
        if path and not path.startswith("#") and path.startswith("deploy/compose/"):
            found.append(path)
    return sorted(found)


def test_every_compose_overlay_is_in_the_table_once() -> None:
    tracked = tracked_overlays()
    assert len(tracked) > 30, "git ls-files returned too few overlays to be the real tree"
    assert unlisted(tracked, rows()) == []


def test_a_compose_file_missing_from_the_table_is_reported() -> None:
    table = [{"file": "deploy/compose/docker-compose.prod.yml"}] * 2
    tracked = [
        "deploy/compose/docker-compose.prod.yml",
        "deploy/compose/dev/docker-compose.new.yml",
    ]
    assert unlisted(tracked, table) == [
        "deploy/compose/dev/docker-compose.new.yml",
        "twice: deploy/compose/docker-compose.prod.yml",
    ]


def test_every_row_names_a_file_that_exists_in_the_folder_of_its_kind() -> None:
    wrong = []
    for row in rows():
        path = REPO_ROOT / row["file"]
        if not path.is_file():
            wrong.append(f"{row['file']}: no such file")
        elif str(Path(row["file"]).parent) != FOLDER.get(row["kind"]):
            wrong.append(f"{row['file']}: kind {row['kind']!r} lives in {FOLDER.get(row['kind'])}")
        elif not Path(row["file"]).name.startswith("docker-compose."):
            wrong.append(f"{row['file']}: the name must keep the docker-compose. prefix")
    assert wrong == []


def test_every_row_has_a_selector_and_known_modes() -> None:
    wrong = [
        row["file"]
        for row in rows()
        if not row["flag"] or not row["modes"] or set(row["modes"].split(",")) - MODES
    ]
    assert wrong == []
    assert {row["shipped"] for row in rows()} == {"yes", "no"}


def test_the_shipped_rows_are_the_compose_rows_of_the_release_manifest() -> None:
    shipped = sorted(row["file"] for row in rows() if row["shipped"] == "yes")
    assert shipped == manifest_overlays(REPO_ROOT / "release-manifest.txt")


def test_every_overlay_is_named_by_a_launcher() -> None:
    """A row no launcher can select is a dead file: each path appears in a CLI or its library."""
    sources = [
        REPO_ROOT / "opentr.sh",
        *sorted((REPO_ROOT / "scripts" / "cli").glob("opentr-*.sh")),
        REPO_ROOT / "opentranscribe.sh",
        REPO_ROOT / "scripts" / "ops" / "opentr-offline.sh",
        REPO_ROOT / "scripts" / "bench" / "run_benchmark.py",
        *sorted((REPO_ROOT / "scripts" / "lib").glob("*.sh")),
        # the rehearsal scenarios launch their own test overlays (offline-install adds the internal network)
        *sorted((REPO_ROOT / "scripts" / "release-tests").glob("test-*.sh")),
    ]
    text = "\n".join(path.read_text(encoding="utf-8") for path in sources)
    for slot in "abc":  # embeddings-overlay.sh builds the slot's file name from the slot letter
        text = text.replace(
            "docker-compose.embeddings-gpu-$slot.yml", f"docker-compose.embeddings-gpu-{slot}.yml"
        )
    # opentr.sh reads a row's file from this table by the row's selector (CLI-1), so a row whose
    # selector the dev launcher names is selectable too.
    cli = "\n".join(
        path.read_text(encoding="utf-8")
        for path in [REPO_ROOT / "opentr.sh", *(REPO_ROOT / "scripts" / "cli").glob("opentr-*.sh")]
    )
    selectors = set(re.findall(r"overlay_file_or_die \w+ (\S+)", cli))
    selectors |= set(re.findall(r'^\s*"WITH_\w+\|(--[\w-]+)\|\w+"$', cli, re.M))
    by_selector = {row["file"] for row in rows() if selectors & set(row["flag"].split("|"))}
    assert [
        r["file"] for r in rows() if r["file"] not in text and r["file"] not in by_selector
    ] == []
