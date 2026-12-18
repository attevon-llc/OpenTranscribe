"""The modes and safety rules of ``scripts/dev/apply-move-map.py`` (ROOT-2 step 2).

Every later move (BE-6, FE-2, TST-8, ROOT-3, DOC-2) is applied with this tool, on branches
that are merged into each other, so the rules below matter more than any single rewrite:

- ``--rows`` can run twice, and finishes a half-done job (``test_a_second_run_...``);
- ``--check`` judges only rows that are applied on this branch (``test_check_ignores_...``);
- references are found in what is tracked NOW, not in a list made when the ledger was written
  (``test_a_file_added_after_...``);
- a row in a state the tool does not understand stops it before anything changes.

The reference forms themselves, one case each, are in ``test_apply_move_map_forms.py``. Every
test runs the real tool on a throwaway git tree (``_move_map_tree.Tree``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.tooling._move_map_tree import HEADER
from tests.unit.tooling._move_map_tree import INVENTORY
from tests.unit.tooling._move_map_tree import ITEM
from tests.unit.tooling._move_map_tree import REPO_ROOT
from tests.unit.tooling._move_map_tree import Tree
from tests.unit.tooling._move_map_tree import tool

OLD, NEW = "scripts/foo.sh", "scripts/dev/foo.sh"
CALLER = "opentr.sh"


@pytest.fixture
def tree(tmp_path: Path) -> Tree:
    """One script, one file that calls it, one ledger row that moves the script; committed."""
    made = Tree(tmp_path)
    made.write({OLD: "echo foo\n", CALLER: f"bash {OLD}\n"})
    made.ledger({OLD: NEW})
    made.git("commit", "--quiet", "--message", "start")
    return made


# --- --rows: apply -------------------------------------------------------------------------


def test_rows_moves_the_file_with_git_and_rewrites_its_callers(tree: Tree) -> None:
    code, printed = tree.run("--rows", ITEM)

    assert code == 0
    assert tree.renames() == [f"{OLD} -> {NEW}"]
    assert tree.read(CALLER) == f"bash {NEW}\n"
    assert f"{ITEM}: 1 moved, 0 already applied, 1 files rewritten" in printed


def test_a_second_run_moves_nothing_and_still_rewrites_a_leftover_reference(tree: Tree) -> None:
    """Requirement (a): rows already applied (old path gone, new path present) are idempotent."""
    tree.run("--rows", ITEM)
    tree.git("commit", "--quiet", "--all", "--message", "applied")
    tree.write({"docs/late.md": f"Run `{OLD}`.\n"})  # e.g. merged in from a sibling branch

    code, printed = tree.run("--rows", ITEM)

    assert code == 0
    assert tree.renames() == [], "no git mv on the second run"
    assert f"{ITEM}: 0 moved, 1 already applied, 1 files rewritten" in printed
    assert tree.read("docs/late.md") == f"Run `{NEW}`.\n"
    assert tree.read(CALLER) == f"bash {NEW}\n", "what the first run wrote is not rewritten twice"


@pytest.mark.parametrize("settings", [".claude/settings.json", ".claude/settings.local.json"])
def test_the_owners_claude_settings_are_never_rewritten(tree: Tree, settings: str) -> None:
    """The owner's permission files name script paths in allow/deny rules; only the owner edits them."""
    text = f'{{"permissions": {{"allow": ["Bash({OLD}:*)"]}}}}\n'
    tree.write({settings: text})

    tree.run("--rows", ITEM)

    assert tree.read(settings) == text
    assert tree.read(CALLER) == f"bash {NEW}\n", "the other callers are still rewritten"


def test_a_file_added_after_the_ledger_was_written_is_rewritten(tree: Tree) -> None:
    """Requirement (c): the tool reads ``git ls-files`` at run time; the ledger lists moves only."""
    tree.write({"backend/tests/unit/test_new.py": f'SCRIPT = "{OLD}"\n'})

    tree.run("--rows", ITEM)

    assert tree.read("backend/tests/unit/test_new.py") == f'SCRIPT = "{NEW}"\n'


def test_rows_applies_only_the_named_work_item(tree: Tree) -> None:
    tree.write({"scripts/bar.sh": ""})
    tree.ledger({"scripts/bar.sh": "scripts/dev/bar.sh"}, name="move-map.docs.tsv", item="LANE-2")

    tree.run("--rows", ITEM)

    assert {OLD, "scripts/dev/bar.sh"}.isdisjoint(tree.tracked())
    assert {NEW, "scripts/bar.sh"} <= tree.tracked()


def test_under_narrows_the_rows_to_one_folder(tree: Tree) -> None:
    tree.write({"frontend/src/a.ts": ""})
    tree.ledger({OLD: NEW, "frontend/src/a.ts": "frontend/src/lib/a.ts"})

    tree.run("--rows", ITEM, "--under", "frontend/")

    assert {OLD, "frontend/src/lib/a.ts"} <= tree.tracked()


def test_under_does_not_take_a_row_that_moves_into_the_folder(tree: Tree) -> None:
    tree.ledger({OLD: "frontend/foo.sh"})

    _, printed = tree.run("--rows", ITEM, "--under", "frontend/")

    assert OLD in tree.tracked()
    assert f"{ITEM}: 0 moved" in printed


def test_the_tool_and_its_tests_keep_their_example_paths(tree: Tree) -> None:
    examples = {
        "scripts/dev/move_map/refs.py": f'"""Example: {OLD}."""\n',
        "scripts/dev/apply-move-map.py": f"# {OLD}\n",
        "backend/tests/unit/tooling/test_apply_move_map_forms.py": f'CASE = "{OLD}"\n',
        "backend/tests/unit/tooling/_move_map_tree.py": f'CASE = "{OLD}"\n',
    }
    tree.write(examples)

    tree.run("--rows", ITEM)

    assert {path: tree.read(path) for path in examples} == examples
    assert tree.run("--check")[0] == 0


def test_dry_run_prints_the_plan_and_changes_nothing(tree: Tree) -> None:
    code, printed = tree.run("--rows", ITEM, "--dry-run")

    assert code == 0
    assert f"move {OLD} -> {NEW}" in printed
    assert f"rewrite {CALLER}" in printed
    assert tree.git("status", "--porcelain") == ""


def test_a_delete_row_is_printed_and_the_file_is_left_for_the_work_item(tree: Tree) -> None:
    tree.ledger({OLD: "DELETE"})

    code, printed = tree.run("--rows", ITEM)

    assert code == 0
    assert f"NOT DELETED {OLD}" in printed
    assert OLD in tree.tracked()


def test_the_plan_the_ledger_and_the_changelog_are_never_rewritten(tree: Tree) -> None:
    history = {
        "docs/design/repo-hardening/04-plan.md": f"ROOT-3 moves {OLD}.\n",
        "CHANGELOG.md": f"- added {OLD}\n",
        "backend/tests/parity/ledger/fe-2.tsv": f"{OLD}\tmoved\n",
        # A byte-for-byte copy of the legal repo, pinned by MANIFEST.json's sha256.
        "backend/app/legal/documents/data-flows-annex.md": f"Source: `{OLD}`.\n",
    }
    tree.write(history)
    ledger_before = tree.read(f"{INVENTORY}/move-map.tsv")

    tree.run("--rows", ITEM)

    assert {path: tree.read(path) for path in history} == history
    assert tree.read(f"{INVENTORY}/move-map.tsv") == ledger_before


def test_a_file_that_is_not_text_is_left_alone(tree: Tree) -> None:
    (tree.root / "logo.png").write_bytes(b"\x89PNG\xff" + OLD.encode())
    tree.git("add", "--all")

    code, _ = tree.run("--rows", ITEM)

    assert code == 0
    assert (tree.root / "logo.png").read_bytes() == b"\x89PNG\xff" + OLD.encode()


@pytest.mark.parametrize(
    ("extra_file", "problem"),
    [
        pytest.param(NEW, "both it and its new path", id="old and new both tracked"),
        pytest.param(None, "neither it nor its new path", id="old and new both missing"),
    ],
)
def test_a_row_in_a_state_the_tool_cannot_explain_stops_it_before_any_change(
    tree: Tree, extra_file: str | None, problem: str
) -> None:
    if extra_file:
        tree.write({extra_file: ""})
    else:
        tree.git("rm", "--quiet", OLD)
    tree.git("commit", "--quiet", "--message", "odd state")

    code, printed = tree.run("--rows", ITEM)

    assert code == 2
    assert f"{OLD}: {problem}" in printed
    assert tree.git("status", "--porcelain") == ""
    assert tree.read(CALLER) == f"bash {OLD}\n"


def test_a_glob_that_matches_fewer_files_after_the_move_is_reported(tmp_path: Path) -> None:
    tree = Tree(tmp_path)
    icons = {f"frontend/src/icons/{name}.svelte": "" for name in ("A", "B")}
    registry = "export const icons = import.meta.glob('./icons/*.svelte');\n"
    tree.write(icons | {"frontend/src/registry.ts": registry})
    tree.ledger({"frontend/src/icons/B.svelte": "frontend/src/ui/B.svelte"})

    _, printed = tree.run("--rows", ITEM)

    expected = (
        "GLOB frontend/src/registry.ts: import.meta.glob('./icons/*.svelte') matched 2 files, now 1"
    )
    assert expected in printed
    assert tree.read("frontend/src/registry.ts") == registry, (
        "a pattern is reported, never rewritten"
    )


# --- --check -------------------------------------------------------------------------------


def test_check_ignores_a_row_whose_old_path_still_exists(tree: Tree) -> None:
    """Requirement (b): other lanes apply their rows on sibling branches; here they are pending."""
    code, printed = tree.run("--check")

    assert tree.read(CALLER) == f"bash {OLD}\n", "the reference to the unmoved file is correct"
    assert code == 0
    assert printed == "no leftover reference to 0 applied rows\n"


def test_check_passes_after_rows_and_reports_a_reference_added_later(tree: Tree) -> None:
    tree.run("--rows", ITEM)
    assert tree.run("--check") == (0, "no leftover reference to 1 applied rows\n")

    tree.write({"docs/late.md": f"line one\nRun `{OLD}`.\n"})
    code, printed = tree.run("--check")

    assert code == 1
    assert printed == f"docs/late.md:2: Run `{OLD}`.  ->  Run `{NEW}`.\n"
    assert tree.read("docs/late.md") == f"line one\nRun `{OLD}`.\n", "--check writes nothing"


LEFTOVER_FORMS = [
    pytest.param(
        {"backend/app/services/foo.py": "backend/app/services/llm/foo.py"},
        "backend/app/api/late.py",
        "from app.services import foo\n",
        id="the parent import form, which no text search for the old module finds",
    ),
    pytest.param(
        {"backend/app/services/foo.py": "backend/app/services/llm/foo.py"},
        "backend/app/services/late.py",
        "from .foo import X\n",
        id="a relative import",
    ),
    pytest.param(
        {"frontend/src/lib/axios.ts": "frontend/src/lib/api/axios.ts"},
        "frontend/src/late.test.ts",
        "const ALLOWED = ['lib/axios.ts'];\n",
        id="a path string relative to src/",
    ),
    pytest.param(
        {"scripts/foo.sh": "scripts/dev/foo.sh"},
        "backend/tests/unit/test_late.py",
        'SCRIPT = ROOT / "scripts" / "foo.sh"\n',
        id="a path joined from parts",
    ),
    pytest.param(
        {"scripts/perf/load/tools/ab.py": "scripts/bench/perf/load/tools/ab.py"},
        "backend/tests/unit/test_late.py",
        'TOOL = ROOT / "scripts" / "perf/load/tools/ab.py"\n',
        id="a path joined from a folder and a part that holds slashes",
    ),
]


@pytest.mark.parametrize(("moves", "late_file", "text"), LEFTOVER_FORMS)
def test_check_reports_a_leftover_in_each_form_that_rows_can_rewrite(
    tmp_path: Path, moves: dict[str, str], late_file: str, text: str
) -> None:
    tree = Tree(tmp_path)
    tree.write(dict.fromkeys(moves, ""))
    tree.ledger(moves)
    tree.run("--rows", ITEM)
    tree.write({late_file: text})

    code, printed = tree.run("--check")

    assert code == 1
    assert printed.startswith(f"{late_file}:1: {text.strip()}  ->  ")


def test_check_reports_a_reference_to_a_deleted_file(tree: Tree) -> None:
    tree.ledger({OLD: "DELETE"})
    tree.git("rm", "--quiet", OLD)

    code, printed = tree.run("--check")

    assert code == 1
    assert printed.startswith(f"{CALLER}:1: bash {OLD}  ->  ")


# --- files that find others from their own location ----------------------------------------

DOWN_ONE = {"backend/tests/unit/test_x.py": "backend/tests/unit/tooling/test_x.py"}
SELF_PATH_FORMS = [
    pytest.param(
        "ROOT = Path(__file__).resolve().parents[3]\n",
        "ROOT = Path(__file__).resolve().parents[4]\n",
        id="parents[N] moves by the depth change",
    ),
    pytest.param(
        "ROOT = Path(__file__).resolve().parent.parent.parent\n",
        "ROOT = Path(__file__).resolve().parent.parent.parent.parent\n",
        id="a .parent chain grows by the depth change",
    ),
    pytest.param(
        "HERE = Path(__file__).parent\nALSO = Path(__file__).resolve().parents[0]\n",
        "HERE = Path(__file__).parent\nALSO = Path(__file__).resolve().parents[0]\n",
        id="the file's own folder is left: only a reader knows if its neighbours moved too",
    ),
    pytest.param(
        "ROOT = SOMETHING.parents[3]\nUP = other.parent.parent\n",
        "ROOT = SOMETHING.parents[3]\nUP = other.parent.parent\n",
        id="parents and .parent of anything but __file__ are left",
    ),
]


@pytest.mark.parametrize(("before", "after"), SELF_PATH_FORMS)
def test_a_moving_python_file_keeps_pointing_at_the_same_folder(
    tmp_path: Path, before: str, after: str
) -> None:
    tree = Tree(tmp_path)
    tree.write({"backend/tests/unit/test_x.py": before})
    tree.ledger(DOWN_ONE)

    tree.run("--rows", ITEM)
    assert tree.read("backend/tests/unit/tooling/test_x.py") == after

    tree.run("--rows", ITEM)
    assert tree.read("backend/tests/unit/tooling/test_x.py") == after, "a second run shifts nothing"


def test_a_file_that_leaves_the_folder_it_pointed_at_is_not_rewritten(tmp_path: Path) -> None:
    """``parents[1]`` of ``a/b/x.py`` is ``a``; under ``c/`` no index means ``a`` any more."""
    tree = Tree(tmp_path)
    text = "FOLDER = Path(__file__).resolve().parents[1]\n"
    tree.write({"a/b/x.py": text})
    tree.ledger({"a/b/x.py": "c/x.py"})

    tree.run("--rows", ITEM)

    assert tree.read("c/x.py") == text


def test_self_paths_lists_the_lines_a_person_must_read(tmp_path: Path) -> None:
    tree = Tree(tmp_path)
    tree.write(
        {
            "scripts/foo.sh": 'DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\nsource "$DIR/common.sh"\necho done\n',
            "scripts/tool.py": "import os\nHERE = os.path.dirname(__file__)\n",
            "scripts/plain.py": "print(1)\n",
            "scripts/stays.sh": 'cd "$(dirname "$0")"\n',
        }
    )
    tree.ledger(
        {
            "scripts/foo.sh": "scripts/dev/foo.sh",
            "scripts/tool.py": "scripts/dev/tool.py",
            "scripts/plain.py": "scripts/dev/plain.py",
            "scripts/stays.sh": "scripts/renamed.sh",
        }
    )

    code, printed = tree.run("--self-paths", "--rows", ITEM)

    assert code == 0
    assert printed.splitlines() == [
        'scripts/foo.sh:1: DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"',
        'scripts/foo.sh:2: source "$DIR/common.sh"',
        "scripts/tool.py:2: HERE = os.path.dirname(__file__)",
        "scripts/plain.py: none",
    ], "one line per own-location line; a file renamed inside its folder is not listed"


# --- the ledger ----------------------------------------------------------------------------

LEDGER_NAMES = ["move-map.tsv", "move-map.backend.tsv", "move-map.docs.tsv", "move-map.tests.tsv"]


@pytest.mark.parametrize("name", LEDGER_NAMES)
@pytest.mark.parametrize(
    "header",
    [
        pytest.param(HEADER.replace("_", " "), id="spaces for underscores"),
        pytest.param(HEADER.replace("\taction", ""), id="no action column"),
        pytest.param(HEADER.replace("status\treason", "reason\tstatus"), id="columns out of order"),
        pytest.param(HEADER + "\tnotes", id="an extra column that is not verified"),
    ],
)
def test_every_ledger_file_must_have_the_one_header(tree: Tree, name: str, header: str) -> None:
    tree.write({f"{INVENTORY}/{name}": header + "\n"})

    code, printed = tree.run("--check")

    assert code == 2
    assert printed.startswith(f"{name}: header must be ")


def test_a_ledger_file_may_add_the_verified_column(tree: Tree) -> None:
    row = f"docs/a.md\tdocs/guide/a.md\tmove\t{ITEM}\t-\t-\tproposed\t-\tconfirmed"
    tree.write({"docs/a.md": "", f"{INVENTORY}/move-map.docs.tsv": f"{HEADER}\tverified\n{row}\n"})

    code, _ = tree.run("--rows", ITEM)

    assert code == 0
    assert "docs/guide/a.md" in tree.tracked()


@pytest.mark.parametrize(
    ("second_ledger", "problem"),
    [
        pytest.param(
            {OLD: "scripts/other/foo.sh"}, f"{OLD}: twice as old_path", id="one path, two rows"
        ),
        pytest.param(
            {"scripts/bar.sh": OLD},
            f"scripts/bar.sh: new_path {OLD} is the old_path of another row",
            id="a target that another row moves away",
        ),
        pytest.param(
            {"scripts/bar.sh": NEW},
            f"{NEW}: the target of both",
            id="two rows, one target",
        ),
    ],
)
def test_the_rules_hold_across_all_ledger_files(
    tree: Tree, second_ledger: dict[str, str], problem: str
) -> None:
    tree.write({"scripts/bar.sh": ""})
    tree.ledger(second_ledger, name="move-map.tests.tsv")

    code, printed = tree.run("--rows", ITEM)

    assert code == 2
    assert problem in printed
    assert OLD in tree.tracked(), "nothing was moved"


@pytest.mark.parametrize(
    "row",
    [
        pytest.param(f"a.md\tb.md\trename\t{ITEM}\t-\t-\tproposed\t-", id="an unknown action"),
        pytest.param(f"a.md\tb.md\tkeep\t{ITEM}\t-\t-\tkeep\t-", id="a keep row with a new path"),
        pytest.param(f"a.md\ta.md\tmove\t{ITEM}\t-\t-\tproposed\t-", id="a move onto itself"),
        pytest.param(f"a.md\tb.md\tmove\t{ITEM}", id="too few columns"),
    ],
)
def test_a_malformed_row_is_refused(tree: Tree, row: str) -> None:
    tree.write({f"{INVENTORY}/move-map.docs.tsv": f"{HEADER}\n{row}\n"})

    code, printed = tree.run("--check")

    assert code == 2
    assert printed.startswith("move-map.docs.tsv:2: ")


# --- --coverage ----------------------------------------------------------------------------


def test_coverage_wants_one_row_for_every_tracked_path_of_the_tree(tree: Tree) -> None:
    tree.write({"scripts/unlisted.sh": "", "docs/outside-the-tree.md": ""})
    tree.ledger({OLD: NEW, "scripts/gone.sh": "keep"})

    code, printed = tree.run("--coverage", "scripts")

    assert code == 1
    assert printed.splitlines() == [
        "scripts/unlisted.sh: tracked, no ledger row",
        "scripts/gone.sh: a keep row (move-map.tsv) for a path that is not tracked",
    ]


def test_coverage_holds_before_and_after_the_rows_are_applied(tree: Tree) -> None:
    assert tree.run("--coverage", "scripts") == (0, "scripts: every tracked path has one row\n")

    tree.run("--rows", ITEM)

    assert tree.run("--coverage", "scripts") == (0, "scripts: every tracked path has one row\n")


# --- this repository's own ledger ----------------------------------------------------------


def test_the_real_ledger_files_load_under_the_rules() -> None:
    rows = tool("ledger").load(REPO_ROOT / INVENTORY)

    assert len(rows) > 8000, "the ledger is all but empty"
    assert {row.source for row in rows} >= {
        "move-map.tsv",
        "move-map.backend.tsv",
        "move-map.tests.tsv",
    }


@pytest.mark.parametrize("name", ["scripts", "backend/app", "frontend/src", "backend/tests"])
def test_every_tracked_path_of_the_four_trees_has_a_ledger_row(name: str) -> None:
    ledger = tool("ledger")

    assert ledger.coverage_problems(ledger.load(REPO_ROOT / INVENTORY), REPO_ROOT, name) == []


def test_into_narrows_the_rows_to_one_destination_folder(tree: Tree) -> None:
    """Loose files that go to different folders are applied one destination per commit."""
    tree.write({"scripts/bar.sh": ""})
    tree.ledger({OLD: NEW, "scripts/bar.sh": "scripts/ops/bar.sh"})

    _, printed = tree.run("--rows", ITEM, "--into", "scripts/ops/")

    assert {OLD, "scripts/ops/bar.sh"} <= tree.tracked()
    assert f"{ITEM}: 1 moved" in printed
