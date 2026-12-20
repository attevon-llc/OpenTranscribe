"""``ot-pipeline check``: changed paths select legs through scripts/pipeline/impact.toml.

The map is planted into real paths of a scratch git repository (the commits since the base, the
dirty tree and untracked files all count), and the shipped ``legs.toml`` is checked against the map
so a new check leg cannot be left out of it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.tooling._pipeline_pkg import CLI
from tests.unit.tooling._pipeline_pkg import PIPELINE
from tests.unit.tooling._pipeline_pkg import ROOT
from tests.unit.tooling._pipeline_pkg import load
from tests.unit.tooling._pipeline_pkg import write_table

impact = load("impact")
model = load("model")
HOOKS = {"check-hooks"}


def _select(*paths: str) -> set[str]:
    chosen: set[str] = impact.load().select(list(paths))
    return chosen


def test_an_engine_source_change_selects_only_the_engine_legs() -> None:
    """The engine's checks are its pre-commit hooks (fmt, clippy, test ...), which check-hooks runs."""
    assert _select("engine/crates/x/src/lib.rs") == HOOKS


def test_a_lock_file_selects_the_whole_area() -> None:
    assert _select("frontend/package-lock.json") == HOOKS | {"check-vitest"}
    assert _select("backend/requirements.txt") == HOOKS | {"check-backend", "1.8"}
    assert _select("engine/Cargo.lock") == HOOKS


def test_a_global_path_with_no_area_selects_every_area() -> None:
    assert _select(".pre-commit-config.yaml") == impact.load().known_legs()
    assert {"check-backend", "check-vitest", "1.6"} <= _select("scripts/lib/x.sh")


def test_a_path_that_matches_nothing_selects_its_top_folders_full_set() -> None:
    assert _select("backend/unlisted.cfg") == HOOKS | {"check-backend", "1.8"}
    assert _select("deploy/unlisted.txt") == HOOKS | {"1.6", "1.11"}


def test_a_path_outside_every_folder_runs_the_hooks_only() -> None:
    assert _select("LICENSE") == HOOKS


def test_docs_are_covered_by_the_hooks_alone() -> None:
    assert _select("docs-site/docs/a.md", "README.md") == HOOKS


def test_a_narrow_rule_does_not_pull_the_whole_area() -> None:
    assert _select("deploy/helm/values.yaml") == HOOKS | {"1.11"}
    assert _select("frontend/src/lib/a.ts") == HOOKS | {"check-vitest"}


def test_nothing_changed_selects_nothing() -> None:
    assert _select() == set()


def test_double_star_crosses_folders_and_star_does_not() -> None:
    assert impact.matches("a/b/c/conftest.py", "**/conftest.py")
    assert impact.matches("conftest.py", "**/conftest.py")
    assert impact.matches("backend/requirements-dev.txt", "backend/requirements*.txt")
    assert not impact.matches("backend/x/requirements.txt", "backend/requirements*.txt")


def _repo(tmp_path: Path) -> Path:
    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    git("init", "-q", "-b", "main")
    (tmp_path / "engine").mkdir()
    (tmp_path / "engine/a.rs").write_text("1\n", encoding="utf-8")
    (tmp_path / "keep.md").write_text("1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    return tmp_path


def test_changed_paths_count_commits_dirty_edits_untracked_and_deletions(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()
    (repo / "engine/a.rs").write_text("2\n", encoding="utf-8")
    (repo / "new.txt").write_text("x\n", encoding="utf-8")
    (repo / "keep.md").unlink()
    paths = impact.changed_paths(repo, base)
    assert paths == ["engine/a.rs", "keep.md", "new.txt"]
    assert impact.existing(paths, repo) == ["engine/a.rs", "new.txt"]


def test_every_check_leg_is_in_the_map_and_none_is_a_placeholder() -> None:
    """D-017: a leg that can never run (``pending``) is dead code, not a check."""
    table = model.load(PIPELINE / "legs.toml")
    loaded = impact.load()
    known = loaded.known_legs()
    check = list(table.in_mode("check"))
    assert {leg.id for leg in check} >= {"check-hooks", "check-backend", "check-vitest"}
    assert [leg.id for leg in check if leg.id not in known] == []
    assert [leg.id for leg in check if leg.pending] == []
    assert known <= set(table.legs) | {impact.HOOKS_LEG}, known - set(table.legs)


@pytest.mark.parametrize("leg", ["check-hooks", "check-vitest"])
def test_the_file_list_commands_use_the_impact_script(leg: str) -> None:
    table = model.load(PIPELINE / "legs.toml")
    assert "scripts/pipeline/impact.py files" in table.legs[leg].command


def test_check_leaves_the_result_store_untouched(tmp_path: Path) -> None:
    legs = write_table(
        tmp_path / "legs.toml",
        """
        [[leg]]
        id = "first"
        command = "true"
        modes = ["check"]
        expected_s = 1
        timeout_s = 10
        """,
    )
    store = tmp_path / "store"
    coord = tmp_path / "coord"
    coord.mkdir()
    env = dict(os.environ, OT_RESULT_CACHE_DIR=str(store), OT_HOST_COORD_DIR=str(coord))
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            str(CLI),
            "check",
            "--only",
            "first",
            "--legs",
            str(legs),
            "--out",
            str(tmp_path / "out"),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert not store.exists()


def test_a_leg_the_map_does_not_name_is_never_filtered_out() -> None:
    loaded = impact.load()
    ids = ["check-backend", "check-hooks", "my-own-leg"]
    assert impact.restrict(ids, ["frontend/src/a.ts"], loaded) == ["check-hooks", "my-own-leg"]
    assert impact.restrict(ids, [], loaded) == ["my-own-leg"]
