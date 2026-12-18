"""Reference forms ``apply-move-map.py`` used to miss in silence (review item 6).

Each is rewritten where the file itself says which file is meant, and otherwise printed as a
``REVIEW`` line by ``--rows`` and reported by ``--check``: a shell path through
``$SCRIPT_DIR``, a path written as a regular expression, a path inside a container, and a
``.parent`` chain on a name that holds ``Path(__file__)``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.tooling._move_map_tree import ITEM
from tests.unit.tooling._move_map_tree import Tree
from tests.unit.tooling._move_map_tree import after_move

LIB = {"scripts/lib/foo.sh": "scripts/dev/foo.sh"}
OWN_DIR = 'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
ROOT_DIR = 'REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"\n'


def test_a_shell_path_through_the_scripts_own_folder_is_rewritten(tmp_path: Path) -> None:
    holder = "scripts/run.sh"
    before = (
        OWN_DIR + ROOT_DIR + 'source "$SCRIPT_DIR/lib/foo.sh"\n'
        'source "${SCRIPT_DIR}/lib/foo.sh"\n'
        'bash "$(dirname "$0")/lib/foo.sh"\n'
        'bash "$SCRIPT_DIR/../scripts/lib/foo.sh"\n'
        'bash "$REPO_ROOT/scripts/lib/foo.sh"\n'
        'bash "$SCRIPT_DIR/scripts/lib/foo.sh"\n'
    )
    after = (
        OWN_DIR + ROOT_DIR + 'source "$SCRIPT_DIR/dev/foo.sh"\n'
        'source "${SCRIPT_DIR}/dev/foo.sh"\n'
        'bash "$(dirname "$0")/dev/foo.sh"\n'
        'bash "$SCRIPT_DIR/dev/foo.sh"\n'
        'bash "$REPO_ROOT/scripts/dev/foo.sh"\n'
        'bash "$SCRIPT_DIR/scripts/lib/foo.sh"\n'
    )
    assert after_move(tmp_path, LIB, {holder: before}, holder) == after, (
        "the last line is scripts/scripts/lib/foo.sh, another file"
    )


def test_a_moving_shell_script_keeps_pointing_at_the_same_files(tmp_path: Path) -> None:
    moves = {"scripts/run.sh": "scripts/dev/run.sh"}
    before = OWN_DIR + ROOT_DIR + 'source "$SCRIPT_DIR/lib/log.sh"\n"$REPO_ROOT/opentr.sh" status\n'
    after = (
        OWN_DIR
        + 'REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"\n'
        + 'source "$SCRIPT_DIR/../lib/log.sh"\n"$REPO_ROOT/opentr.sh" status\n'
    )
    others = {"scripts/lib/log.sh": "", "opentr.sh": "", "scripts/run.sh": before}
    tree = Tree(tmp_path)
    tree.write(others)
    tree.ledger(moves)

    tree.run("--rows", ITEM)
    assert tree.read("scripts/dev/run.sh") == after

    tree.run("--rows", ITEM)
    assert tree.read("scripts/dev/run.sh") == after, "a second run shifts nothing"


def test_a_shell_path_through_a_folder_the_file_does_not_define_is_reported(
    tmp_path: Path,
) -> None:
    """A sourced library uses its caller's ``$SCRIPT_DIR``: the tool cannot know the folder."""
    tree = Tree(tmp_path)
    text = 'source "$SCRIPT_DIR/lib/foo.sh"\n'
    tree.write(dict.fromkeys(LIB, "") | {"scripts/lib/common.sh": text})
    tree.ledger(LIB)

    _, printed = tree.run("--rows", ITEM)
    code, checked = tree.run("--check")

    line = (
        "scripts/lib/common.sh:1: $SCRIPT_DIR/lib/foo.sh may name scripts/lib/foo.sh, "
        "now scripts/dev/foo.sh ($SCRIPT_DIR is not set in this file)"
    )
    assert f"REVIEW {line}" in printed
    assert tree.read("scripts/lib/common.sh") == text
    assert (code, checked) == (1, f"{line}\n")


def test_a_path_written_as_a_regular_expression_is_rewritten(tmp_path: Path) -> None:
    moves = {"scripts/audit-tests.py": "scripts/dev/audit-tests.py"}
    holder = ".pre-commit-config.yaml"
    before = "  files: ^(scripts/audit-tests\\.py|backend/tests/.*\\.py)$\n"
    after = "  files: ^(scripts/dev/audit-tests\\.py|backend/tests/.*\\.py)$\n"
    assert after_move(tmp_path, moves, {holder: before}, holder) == after


CONTAINER = {"backend/scripts/foo.py": "backend/scripts/tools/foo.py"}
COMPOSE = "services:\n  api:\n    command: python /app/scripts/foo.py\n"


def test_a_container_path_is_rewritten_when_one_host_file_can_be_meant(tmp_path: Path) -> None:
    after = COMPOSE.replace("/app/scripts/foo.py", "/app/scripts/tools/foo.py")
    assert (
        after_move(tmp_path, CONTAINER, {"docker-compose.yml": COMPOSE}, "docker-compose.yml")
        == after
    )


def test_a_container_path_that_two_host_files_could_be_is_reported(tmp_path: Path) -> None:
    """``./backend:/app`` and ``./scripts:/app/scripts`` both exist: which file is it?"""
    tree = Tree(tmp_path)
    tree.write(dict.fromkeys(CONTAINER, "") | {"scripts/foo.py": "", "docker-compose.yml": COMPOSE})
    tree.ledger(CONTAINER)

    _, printed = tree.run("--rows", ITEM)
    code, checked = tree.run("--check")

    line = (
        "docker-compose.yml:3: /app/scripts/foo.py may name backend/scripts/foo.py, "
        "now backend/scripts/tools/foo.py (scripts/foo.py is mounted there too)"
    )
    assert f"REVIEW {line}" in printed
    assert tree.read("docker-compose.yml") == COMPOSE
    assert (code, checked) == (1, f"{line}\n")


DOWN_ONE = {"backend/tests/unit/test_x.py": "backend/tests/unit/tooling/test_x.py"}
NAMED = (
    "HERE = Path(__file__).resolve().parent\n"
    "ROOT = HERE.parent.parent.parent\n"
    "BACKEND = Path(__file__).resolve().parents[0].parent.parent\n"
    "ALSO = Path(HERE).parents[2]\n"
    "DATA = HERE / 'data'\n"
    "ABOVE = ROOT.parent\n"
    "def other(HERE):\n"
    "    return HERE.parent.parent\n"
)
NAMED_AFTER = (
    "HERE = Path(__file__).resolve().parent\n"
    "ROOT = HERE.parent.parent.parent.parent\n"
    "BACKEND = Path(__file__).resolve().parents[0].parent.parent.parent\n"
    "ALSO = Path(HERE).parents[3]\n"
    "DATA = HERE / 'data'\n"
    "ABOVE = ROOT.parent\n"
    "def other(HERE):\n"
    "    return HERE.parent.parent\n"
)


def test_a_parent_chain_on_a_name_that_holds_the_files_folder_is_shifted(tmp_path: Path) -> None:
    """``ROOT`` is shifted where it is assigned, so ``ROOT.parent`` is not; a parameter is not ``HERE``."""
    tree = Tree(tmp_path)
    tree.write({"backend/tests/unit/test_x.py": NAMED})
    tree.ledger(DOWN_ONE)

    _, listed = tree.run("--self-paths", "--rows", ITEM)
    tree.run("--rows", ITEM)

    assert tree.read("backend/tests/unit/tooling/test_x.py") == NAMED_AFTER
    assert listed.splitlines() == [
        f"backend/tests/unit/test_x.py:{number}: {line}"
        for number, line in enumerate(NAMED.splitlines()[:4], start=1)
    ] + ["backend/tests/unit/test_x.py:8: return HERE.parent.parent"]


@pytest.mark.parametrize("form", ["HERE.parent.parent", "os.path.dirname(HERE)"])
def test_self_paths_lists_a_parent_of_a_name_that_holds_the_files_folder(
    tmp_path: Path, form: str
) -> None:
    tree = Tree(tmp_path)
    tree.write({"scripts/tool.py": f"HERE = Path(__file__).parent\nprint(1)\nUP = {form}\n"})
    tree.ledger({"scripts/tool.py": "scripts/dev/tool.py"})

    _, listed = tree.run("--self-paths", "--rows", ITEM)

    assert listed.splitlines() == [
        "scripts/tool.py:1: HERE = Path(__file__).parent",
        f"scripts/tool.py:3: UP = {form}",
    ]


WINDOWS = {
    "docker-compose.offline.yml": "deploy/compose/docker-compose.offline.yml",
    "windows-installer/run.bat": "deploy/windows-installer/run.bat",
}


def test_a_later_part_of_a_backslash_path_is_not_a_path_from_the_root(tmp_path: Path) -> None:
    """``config\\docker-compose.offline.yml`` is the installed file, not the one in the tree."""
    holder = "windows-installer/install.bat"
    before = (
        'docker compose -f "%INSTALL_DIR%config\\docker-compose.offline.yml" ps\n'
        "echo docker compose -f config\\docker-compose.offline.yml down\n"
        'path = "config\\\\docker-compose.offline.yml"\n'
        "REM built from docker-compose.offline.yml\n"
    )
    after = before.replace(
        "from docker-compose.offline.yml", "from deploy/compose/docker-compose.offline.yml"
    )
    assert after_move(tmp_path, WINDOWS, {holder: before}, holder) == after


def test_a_whole_backslash_path_is_rewritten_with_its_separator(tmp_path: Path) -> None:
    holder = "docs/windows.md"
    before = (
        "Run `windows-installer\\run.bat` from the checkout.\n"
        'subprocess.run("windows-installer\\\\run.bat")\n'
        "files: ^windows-installer/run\\.bat$\n"
    )
    after = (
        "Run `deploy\\windows-installer\\run.bat` from the checkout.\n"
        'subprocess.run("deploy\\\\windows-installer\\\\run.bat")\n'
        "files: ^deploy/windows-installer/run\\.bat$\n"
    )
    assert after_move(tmp_path, WINDOWS, {holder: before}, holder) == after


def test_an_import_that_names_no_moved_module_is_left_as_written(tmp_path: Path) -> None:
    """The trailing comma of an import the move does not touch stays; ``--check`` stays clean."""
    moves = {"docs/corpus/data.json": "docs/results/corpus/data.json"}
    holder = "scripts/tool.py"
    text = (
        "from pkg import (\n    first,\n    second,\n)\n\n"
        "DATA = ROOT / 'docs' / 'results' / 'corpus' / 'data.json'\n"
    )
    tree = Tree(tmp_path)
    tree.write(dict.fromkeys(moves, "") | {holder: text})
    tree.ledger(moves)

    tree.run("--rows", ITEM)
    code, checked = tree.run("--check")

    assert tree.read(holder) == text
    assert (code, checked) == (0, "no leftover reference to 1 applied rows\n")


def test_a_deleted_root_file_whose_name_lives_on_elsewhere_is_not_a_leftover(
    tmp_path: Path,
) -> None:
    """``package.json`` left the root; the word still names ``frontend/package.json``."""
    tree = Tree(tmp_path)
    tree.write({"frontend/package.json": "{}\n", "README.md": "Pins live in package.json.\n"})
    tree.ledger({"package.json": "DELETE", "gone.txt": "DELETE"})
    tree.write({"NOTES.md": "See gone.txt.\n"})

    code, checked = tree.run("--check")

    assert code == 1
    assert "gone.txt" in checked
    assert "package.json" not in checked
