"""The user contracts an upgrade must keep (plan 04, C2, C3, C4, C10).

``snapshots/contracts/v0.6.1.txt`` is the surface the last release gave its users, read from the
v0.6.1 tag by ``scripts/release-tests/lib/contract_surface.py``; ``current.txt`` is the surface
this tree had when it was last refreshed. An entry that is in a snapshot and not in the tree
fails here: a removed subcommand or flag, an installer name, a renamed volume. New entries are
fine (a contract grows). Refresh ``current.txt`` with:

    backend/venv/bin/python scripts/release-tests/lib/contract_surface.py --tree . \
        > backend/tests/unit/snapshots/contracts/current.txt
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import common_text

ROOT = Path(__file__).resolve().parents[4]
SNAPSHOTS = ROOT / "backend" / "tests" / "unit" / "snapshots" / "contracts"
_EXTRACTOR = ROOT / "scripts" / "release-tests" / "lib" / "contract_surface.py"


def _load():
    spec = importlib.util.spec_from_file_location("_contract_surface_under_test", _EXTRACTOR)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cs = _load()


def _text(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def _tree_surface(edit: tuple[str, str] | None = None) -> set[str]:
    """The surface of this tree, after an (old, new) text edit applied to every file it is in."""
    files = {
        "manager": "opentranscribe.sh",
        "common": "scripts/lib/common.sh",
        "setup": "setup-opentranscribe.sh",
        "compose": "docker-compose.yml",
    }
    text = {role: _text(path) for role, path in files.items()}
    text["common"] = common_text()
    if edit:
        old, new = edit
        assert any(old in body for body in text.values()), f"{old!r} is in no file: nothing edited"
        text = {role: body.replace(old, new) for role, body in text.items()}
    return set(cs.surface(text["manager"], text["common"], text["setup"], text["compose"]))


def _snapshot(name: str) -> list[str]:
    return (SNAPSHOTS / name).read_text(encoding="utf-8").splitlines()


@pytest.fixture(scope="module")
def tree() -> set[str]:
    return _tree_surface()


@pytest.mark.parametrize("name", ["v0.6.1.txt", "current.txt"])
def test_every_snapshot_entry_is_still_in_the_tree(name, tree):
    missing = sorted(set(_snapshot(name)) - tree)
    assert not missing, f"{name}: removed from the tree: {missing}"


@pytest.mark.parametrize("name", ["v0.6.1.txt", "current.txt"])
def test_a_snapshot_covers_every_contract_it_names(name):
    kinds = {line.split(".", 1)[0] for line in _snapshot(name)}
    assert kinds == {"c2", "c3", "c4", "c10"}
    entry_kinds = {line.split(" ", 1)[0] for line in _snapshot(name)}
    assert {
        "c2.subcommand",
        "c2.flag",
        "c3.flag",
        "c3.env",
        "c4.base-file",
        "c10.volume",
        "c10.bind",
    } <= entry_kinds


@pytest.mark.parametrize("name", ["v0.6.1.txt", "current.txt"])
def test_a_snapshot_is_sorted_and_has_no_duplicate(name):
    lines = _snapshot(name)
    assert lines == sorted(set(lines))


def test_the_last_release_surface_is_still_the_one_users_relied_on(tree):
    old = set(_snapshot("v0.6.1.txt"))
    assert {"c2.subcommand update-full", "c2.flag --rollback", "c10.volume postgres_data"} <= old
    assert {"c3.flag --lite", "c3.env OPENTRANSCRIBE_UNATTENDED"} <= old


# Red then green: each edit removes one contract entry from a copy of the tree's text, and the
# check names it.
@pytest.mark.parametrize(
    ("edit", "entry"),
    [
        (("--rollback", "--rollbak"), "c2.flag --rollback"),
        (("    update-full)", "    update-all)"), "c2.subcommand update-full"),
        (("--lite)", "--light)"), "c3.flag --lite"),
        (("OPENTRANSCRIBE_UNATTENDED", "OPENTRANSCRIBE_QUIET"), "c3.env OPENTRANSCRIBE_UNATTENDED"),
        (("postgres_data", "pg_data"), "c10.volume postgres_data"),
    ],
)
def test_removing_one_contract_entry_is_reported(edit, entry):
    broken = _tree_surface(edit)
    assert entry in set(_snapshot("v0.6.1.txt"))
    assert entry not in broken
    assert entry in sorted(set(_snapshot("v0.6.1.txt")) - broken)
