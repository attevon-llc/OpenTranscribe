"""Cases the review of ``scripts/dev/apply-move-map.py`` found missing (one per defect).

Each test ran red against the tool as reviewed. The forms are in ``test_apply_move_map_forms.py``
and the modes in ``test_apply_move_map.py``; this file holds what goes wrong when one file has
two things to rewrite, when a module moves into a package of its own name, and when a run stops
half way.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._move_map_tree import ITEM
from tests.unit.tooling._move_map_tree import Tree
from tests.unit.tooling._move_map_tree import after_move
from tests.unit.tooling._move_map_tree import tool

MODULE = {"backend/app/services/foo.py": "backend/app/services/llm/foo.py"}
DOWN_ONE = {"backend/tests/unit/test_x.py": "backend/tests/unit/tooling/test_x.py"}

# --- more than one rewrite in a file -------------------------------------------------------

TWO_SELF_PATHS = [
    pytest.param(
        "ROOT = Path(__file__).resolve().parents[3]\nBACKEND = Path(__file__).resolve().parents[2]\n",
        "ROOT = Path(__file__).resolve().parents[4]\nBACKEND = Path(__file__).resolve().parents[3]\n",
        id="parents[N] twice",
    ),
    pytest.param(
        "ROOT = Path(__file__).resolve().parents[3]\nBACKEND = Path(__file__).resolve().parent.parent.parent\n",
        "ROOT = Path(__file__).resolve().parents[4]\nBACKEND = Path(__file__).resolve().parent.parent.parent.parent\n",
        id="parents[N] and a .parent chain",
    ),
]


@pytest.mark.parametrize(("before", "after"), TWO_SELF_PATHS)
def test_every_own_location_form_of_a_moving_file_is_shifted(
    tmp_path: Path, before: str, after: str
) -> None:
    holder = "backend/tests/unit/test_x.py"
    assert after_move(tmp_path, DOWN_ONE, {holder: before}, holder) == after


def test_imports_in_several_blocks_of_one_file_are_all_rewritten(tmp_path: Path) -> None:
    holder = "backend/tests/unit/test_holder.py"
    before = (
        "from app.services import foo\n\n\n"
        "def one():\n    from app.services import foo\n    return foo\n\n\n"
        "def two():\n    if True:\n        from app.services import bar, foo\n    return bar, foo\n"
    )
    after = (
        "from app.services.llm import foo\n\n\n"
        "def one():\n    from app.services.llm import foo\n    return foo\n\n\n"
        "def two():\n    if True:\n        from app.services import bar\n"
        "        from app.services.llm import foo\n    return bar, foo\n"
    )
    assert after_move(tmp_path, MODULE, {holder: before}, holder) == after


def test_relative_imports_in_a_second_function_of_a_moving_file_change_depth(
    tmp_path: Path,
) -> None:
    holder = "backend/app/services/foo.py"
    before = (
        "def one():\n    from .bar import Y\n    return Y\n\n\n"
        "def two():\n    from ..core import Z\n    return Z\n"
    )
    after = (
        "def one():\n    from ..bar import Y\n    return Y\n\n\n"
        "def two():\n    from ...core import Z\n    return Z\n"
    )
    assert after_move(tmp_path, MODULE, {holder: before}, holder) == after


# --- a module that moves into a package of its own name ------------------------------------

#: What BE-6 does eleven times: ``system.py`` becomes ``system/system.py`` and a sibling moves in.
OWN_NAME = {
    "backend/app/api/endpoints/system.py": "backend/app/api/endpoints/system/system.py",
    "backend/app/api/endpoints/admin.py": "backend/app/api/endpoints/system/admin.py",
    "backend/app/api/endpoints/live.py": "backend/app/api/endpoints/live/live.py",
}
OWN_NAME_HOLDER = "backend/app/api/router.py"
OWN_NAME_BEFORE = (
    "from app.api.endpoints import admin, live\n"
    "from .endpoints import system\n"
    "from .endpoints.system import router\n"
    "import app.api.endpoints.admin\n"
    'HANDLER = "app.api.endpoints.system.handler"\n'
)
OWN_NAME_AFTER = (
    "from app.api.endpoints.system import admin\n"
    "from app.api.endpoints.live import live\n"
    "from .endpoints.system import system\n"
    "from .endpoints.system.system import router\n"
    "import app.api.endpoints.system.admin\n"
    'HANDLER = "app.api.endpoints.system.system.handler"\n'
)


def test_a_module_moved_into_a_package_of_its_own_name_is_rewritten_once(tmp_path: Path) -> None:
    """The new name ``...system.admin`` starts with the old module ``...system``: not old + attribute."""
    tree = Tree(tmp_path)
    tree.write(dict.fromkeys(OWN_NAME, "") | {OWN_NAME_HOLDER: OWN_NAME_BEFORE})
    tree.ledger(OWN_NAME)

    tree.run("--rows", ITEM)
    assert tree.read(OWN_NAME_HOLDER) == OWN_NAME_AFTER, "the text pass left the imports alone"

    assert tree.run("--check") == (0, "no leftover reference to 3 applied rows\n")
    _, printed = tree.run("--rows", ITEM)
    assert f"{ITEM}: 0 moved, 3 already applied, 0 files rewritten" in printed
    assert tree.read(OWN_NAME_HOLDER) == OWN_NAME_AFTER, "a second run rewrites nothing"


# --- a run that cannot finish leaves the tree as it found it -------------------------------

TWO_FILES = {"a/one.py": "a/b/one.py", "a/two.py": "a/b/two.py"}
ROOT_LINE = "ROOT = Path(__file__).resolve().parents[1]\n"


def two_file_tree(root: Path) -> Tree:
    tree = Tree(root)
    tree.write(dict.fromkeys(TWO_FILES, ROOT_LINE) | {"run.sh": "python a/one.py\n"})
    tree.ledger(TWO_FILES)
    tree.git("commit", "--quiet", "--message", "start")
    return tree


def test_a_destination_that_is_already_on_disk_stops_the_run_before_any_change(
    tmp_path: Path,
) -> None:
    tree = two_file_tree(tmp_path)
    (tree.root / "a/b").mkdir()
    (tree.root / "a/b/two.py").write_text("someone else's file\n", encoding="utf-8")

    code, printed = tree.run("--rows", ITEM)

    assert code == 2
    assert "a/two.py: its new path a/b/two.py is on disk and is not the same file" in printed
    assert tree.git("status", "--porcelain") == "?? a/b/\n", "nothing moved, nothing rewritten"
    assert tree.read("run.sh") == "python a/one.py\n"


def test_a_failed_git_mv_undoes_the_run_and_a_second_run_shifts_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = two_file_tree(tmp_path)
    cli = tool("cli")
    real_git = cli.Tree.git

    def failing_git(self: object, *arguments: str) -> None:
        if arguments[0] == "mv" and "a/b/two.py" in arguments:
            raise subprocess.CalledProcessError(128, ["git", *arguments])
        real_git(self, *arguments)

    monkeypatch.setattr(cli.Tree, "git", failing_git)
    code, printed = tree.run("--rows", ITEM)

    assert code == 2
    assert "every move of this run was undone" in printed
    assert tree.git("status", "--porcelain") == "", "no half state: not moved, not rewritten"

    monkeypatch.undo()
    code, _ = tree.run("--rows", ITEM)

    assert code == 0
    assert sorted(tree.renames()) == ["a/one.py -> a/b/one.py", "a/two.py -> a/b/two.py"]
    shifted = "ROOT = Path(__file__).resolve().parents[2]\n"
    assert (tree.read("a/b/one.py"), tree.read("a/b/two.py")) == (shifted, shifted)
    assert tree.read("run.sh") == "python a/b/one.py\n"


# --- rewrites that would change what a line means ------------------------------------------

SCRIPT = {"scripts/foo.py": "scripts/dev/foo.py"}


def test_a_joined_path_is_matched_from_the_folder_its_base_names(tmp_path: Path) -> None:
    """``BACKEND / "scripts" / "foo.py"`` is ``backend/scripts/foo.py``: not the root script."""
    holder = "backend/tests/unit/test_holder.py"
    before = (
        "BACKEND = Path(__file__).resolve().parents[2]\n"
        "ROOT = BACKEND.parent\n"
        "SCRIPTS = ROOT / 'scripts'\n"
        'UNDER_BACKEND = BACKEND / "scripts" / "foo.py"\n'
        'UNDER_ROOT = ROOT / "scripts" / "foo.py"\n'
        'LONGER = ROOT / "backend" / "scripts" / "foo.py"\n'
        "ONE_PART = SCRIPTS / 'foo.py'\n"
        'UNKNOWN_BASE = somewhere / "scripts" / "foo.py"\n'
        "def use(ROOT):\n"
        '    return os.path.join(ROOT, "scripts", "foo.py")\n'
    )
    after = (
        before.replace(
            'UNDER_ROOT = ROOT / "scripts" / "foo.py"',
            'UNDER_ROOT = ROOT / "scripts" / "dev" / "foo.py"',
        )
        .replace("ONE_PART = SCRIPTS / 'foo.py'", "ONE_PART = SCRIPTS / 'dev' / 'foo.py'")
        .replace(
            'UNKNOWN_BASE = somewhere / "scripts" / "foo.py"',
            'UNKNOWN_BASE = somewhere / "scripts" / "dev" / "foo.py"',
        )
        .replace('join(ROOT, "scripts", "foo.py")', 'join(ROOT, "scripts", "dev", "foo.py")')
    )
    others = {"backend/scripts/foo.py": ""}
    assert after_move(tmp_path, SCRIPT, others | {holder: before}, holder) == after


def test_a_moving_page_re_anchors_its_links_and_never_its_commands(tmp_path: Path) -> None:
    """``./opentr.sh`` in a code block is typed in the repository root wherever the page is."""
    moves = {"SETUP.md": "docs/guide/SETUP.md", "scripts/foo.sh": "scripts/dev/foo.sh"}
    before = (
        "Run `./opentr.sh start dev`, then read CONTRIBUTING.md.\n\n"
        "```bash\n./opentr.sh status\n./scripts/foo.sh\n[not a link](./opentr.sh)\n```\n\n"
        "See [the launcher](./opentr.sh), [the script](scripts/foo.sh) and [rules](CONTRIBUTING.md).\n\n"
        "[ref]: ./CONTRIBUTING.md\n"
    )
    after = (
        "Run `./opentr.sh start dev`, then read CONTRIBUTING.md.\n\n"
        "```bash\n./opentr.sh status\n./scripts/dev/foo.sh\n[not a link](./opentr.sh)\n```\n\n"
        "See [the launcher](../../opentr.sh), [the script](../../scripts/dev/foo.sh) and "
        "[rules](../../CONTRIBUTING.md).\n\n"
        "[ref]: ../../CONTRIBUTING.md\n"
    )
    others = {"opentr.sh": "", "CONTRIBUTING.md": "", "SETUP.md": before}
    assert after_move(tmp_path, moves, others, "SETUP.md") == after


KEPT = [
    pytest.param(
        "opentr.sh",
        "bash scripts/foo.py  # move-map: keep (the old name, on purpose)\nbash scripts/foo.py\n",
        "bash scripts/foo.py  # move-map: keep (the old name, on purpose)\nbash scripts/dev/foo.py\n",
        id="a text reference",
    ),
    pytest.param(
        "docs/page.md",
        "Was `scripts/foo.py`. <!-- move-map: keep -->\n",
        "Was `scripts/foo.py`. <!-- move-map: keep -->\n",
        id="markdown",
    ),
    pytest.param(
        "backend/tests/unit/test_holder.py",
        'OLD = ROOT / "scripts" / "foo.py"  # move-map: keep\n'
        "import scripts.foo  # move-map: keep\n"
        "from scripts import foo  # move-map: keep\n"
        "from scripts import foo\n",
        'OLD = ROOT / "scripts" / "foo.py"  # move-map: keep\n'
        "import scripts.foo  # move-map: keep\n"
        "from scripts import foo  # move-map: keep\n"
        "from scripts.dev import foo\n",
        id="python: a joined path and imports",
    ),
]


@pytest.mark.parametrize(("holder", "before", "after"), KEPT)
def test_a_line_marked_move_map_keep_is_never_rewritten_and_never_reported(
    tmp_path: Path, holder: str, before: str, after: str
) -> None:
    tree = Tree(tmp_path)
    tree.write(dict.fromkeys(SCRIPT, "") | {holder: before})
    tree.ledger(SCRIPT)

    tree.run("--rows", ITEM)

    assert tree.read(holder) == after
    assert tree.run("--check") == (0, "no leftover reference to 1 applied rows\n")


# --- --rehearse ----------------------------------------------------------------------------


def test_rehearse_applies_a_copy_of_head_and_leaves_this_checkout_alone(tmp_path: Path) -> None:
    tree = two_file_tree(tmp_path)

    code, printed = tree.run("--rehearse", "--rows", ITEM)

    assert code == 0
    assert f"{ITEM}: 2 moved, 0 already applied, 3 files rewritten" in printed
    assert f"{ITEM}: settles (check clean, a second run rewrites nothing)" in printed
    assert tree.git("status", "--porcelain") == "", "the checkout itself is not touched"
    assert not (tree.root / ".claude").exists() or not any(
        (tree.root / ".claude").rglob("ot-redcheck.*")
    ), "the copy is deleted"


def test_rehearse_fails_when_a_second_run_would_rewrite_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rewriter that never settles (here: one that appends a character each run) is caught."""
    tree = two_file_tree(tmp_path)
    cli = tool("cli")
    real = cli.rewrite_text

    def never_settles(text: str, holder: str, *rest: object) -> str:
        new: str = real(text, holder, *rest)
        return new + "#" if holder == "run.sh" else new

    monkeypatch.setattr(cli, "rewrite_text", never_settles)

    code, printed = tree.run("--rehearse", "--rows", ITEM)

    assert code == 1
    assert "second run: rewrite run.sh" in printed
