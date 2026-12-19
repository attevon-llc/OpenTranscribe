"""``scripts/guards/check_move_ledgers.py``: a file added or deleted without a ledger row fails.

Each case runs the real script on a throwaway git tree (``_move_map_tree.Tree``), then, last, pins
that the commit hook is wired and that this repository's own ledgers pass.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import yaml

from tests.unit.tooling._move_map_tree import INVENTORY
from tests.unit.tooling._move_map_tree import REPO_ROOT
from tests.unit.tooling._move_map_tree import Tree

SCRIPT = REPO_ROOT / "scripts/guards/check_move_ledgers.py"
HEADER9 = (
    "old_path\tnew_path\taction\twork_item\tcontract_row\tself_paths\tstatus\treason\tverified"
)
KEEP = "scripts/a.sh"
ADDED = "scripts/dev/b.sh"
GONE = "scripts/gone.sh"


def run(tree: Tree, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(tree.root), *arguments],
        capture_output=True,
        text=True,
        check=False,
    )


def ledger_lines(tree: Tree) -> list[str]:
    return tree.read(f"{INVENTORY}/move-map.tsv").splitlines()[1:]


def make(tmp_path: Path) -> Tree:
    """A committed tree: one kept script, one script a ``move`` row still names but is gone."""
    tree = Tree(tmp_path)
    tree.write({KEEP: "", ".keep": ""})
    tree.write(
        {
            f"{INVENTORY}/move-map.tsv": HEADER9
            + f"\n{KEEP}\tkeep\tkeep\t-\t-\t-\tkeep\t-\t-\n"
            + f"{GONE}\tscripts/dev/gone.sh\tmove\tW-1\t-\t-\tproposed\t-\t-\n"
        }
    )
    return tree


def test_an_added_file_with_no_row_and_a_deleted_file_with_a_move_row_are_reported(
    tmp_path: Path,
) -> None:
    tree = make(tmp_path)
    tree.write({ADDED: ""})

    done = run(tree)

    assert done.returncode == 1
    assert f"{ADDED}: tracked, no ledger row" in done.stdout
    assert f"{GONE}: a move row" in done.stdout
    assert "check_move_ledgers.py --write" in done.stdout


def test_write_adds_a_keep_row_and_turns_the_stale_row_into_a_delete_row(tmp_path: Path) -> None:
    tree = make(tmp_path)
    tree.write({ADDED: ""})

    done = run(tree, "--write")

    assert done.returncode == 0, done.stdout
    rows = [line.split("\t") for line in ledger_lines(tree)]
    assert [r[0] for r in rows] == [KEEP, ADDED, GONE], "the new row lands in its sorted place"
    by_old = {r[0]: r for r in rows}
    assert by_old[ADDED][1:3] == ["keep", "keep"] and len(by_old[ADDED]) == 9
    assert by_old[GONE][1:4] == ["DELETE", "DELETE", "W-1"], "the work item survives"
    assert run(tree).returncode == 0
    assert run(tree, "--write").returncode == 0, "a second write changes nothing"


def test_a_row_that_is_applied_or_a_delete_is_left_alone(tmp_path: Path) -> None:
    tree = make(tmp_path)
    tree.write({"scripts/dev/gone.sh": ""})  # the move happened: new path tracked, old gone
    before = ledger_lines(tree)

    assert run(tree, "--write").returncode == 0
    assert ledger_lines(tree) == before


def test_staged_does_nothing_until_a_path_is_added_or_deleted(tmp_path: Path) -> None:
    tree = make(tmp_path)
    tree.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-m", "start")
    assert run(tree).returncode == 1, "the stale row is a finding"
    assert run(tree, "--staged").returncode == 0, "nothing staged: the hook is a no-op"

    tree.write({ADDED: ""})

    assert run(tree, "--staged").returncode == 1


def test_the_backend_tests_tree_is_checked_but_written_by_its_own_rule(tmp_path: Path) -> None:
    tree = make(tmp_path)
    tree.write({"backend/tests/unit/test_x.py": ""})

    done = run(tree, "--write")

    assert done.returncode == 1
    assert "backend/tests/unit/test_x.py: tracked, no ledger row" in done.stdout
    assert "_tests_move_rule.py --write" in done.stdout


def test_the_hook_is_wired_to_run_the_check_on_staged_additions() -> None:
    config = yaml.safe_load((REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    hooks = {h["id"]: h for repo in config["repos"] for h in repo["hooks"]}
    hook = hooks["guard-move-ledgers"]

    assert hook["entry"] == "backend/venv/bin/python scripts/guards/check_move_ledgers.py --staged"
    assert hook["language"] == "system"
    assert hook["pass_filenames"] is False
    assert hook["stages"] == ["pre-commit"]
    for tree in ("scripts", "backend/app", "frontend/src", "backend/tests"):
        assert tree in hook["files"]
    assert SCRIPT.is_file()


def test_this_repositorys_ledgers_pass() -> None:
    done = subprocess.run(
        [sys.executable, str(SCRIPT)], cwd=REPO_ROOT, capture_output=True, text=True, check=False
    )

    assert done.returncode == 0, done.stdout
