"""Own-location lines ``apply-move-map.py`` must leave alone when a file moves.

A ``parents[N]`` or a ``.parent`` chain is shifted only when it is counted from the moving file.
Two forms looked like that and are not: a name that holds ANOTHER path built from ``__file__``
(``SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "x.py"``; ``SCRIPT.parents[1]`` is
counted from the script), and another module's file (``Path(other.__file__).parents[1]``).
"""

from __future__ import annotations

from pathlib import Path

from tests.unit.tooling._move_map_tree import ITEM
from tests.unit.tooling._move_map_tree import Tree

DOWN_ONE = {"backend/tests/unit/test_x.py": "backend/tests/unit/tooling/test_x.py"}
MOVED = "backend/tests/unit/tooling/test_x.py"


def _moved(tmp_path: Path, source: str) -> str:
    tree = Tree(tmp_path)
    tree.write({"backend/tests/unit/test_x.py": source})
    tree.ledger(DOWN_ONE)
    tree.run("--rows", ITEM)
    return tree.read(MOVED)


def test_a_name_that_holds_another_path_is_not_counted_from_the_file(tmp_path: Path) -> None:
    before = (
        "from pathlib import Path\n"
        '_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "guards" / "check.py"\n'
        "_REAL_ROOT = _SCRIPT.parents[2]\n"
        'cwd = _SCRIPT.parents[1] / "backend"\n'
        '_API_ROOT = Path(__file__).resolve().parent.parent.parent / "app" / "api"\n'
        "_BACKEND = _API_ROOT.parent.parent\n"
    )
    after = (
        "from pathlib import Path\n"
        '_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "guards" / "check.py"\n'
        "_REAL_ROOT = _SCRIPT.parents[2]\n"
        'cwd = _SCRIPT.parents[1] / "backend"\n'
        '_API_ROOT = Path(__file__).resolve().parent.parent.parent.parent / "app" / "api"\n'
        "_BACKEND = _API_ROOT.parent.parent\n"
    )

    assert _moved(tmp_path, before) == after


def test_another_modules_file_is_not_the_moving_file(tmp_path: Path) -> None:
    before = (
        "from pathlib import Path\n"
        "from app.tasks import task_lock\n"
        "ROOT = Path(__file__).resolve(strict=True).parents[3]\n"
        "APP = Path(task_lock.__file__).resolve().parents[1]\n"
        'CORE = Path(task_lock.__file__).parent.parent / "core"\n'
    )
    after = before.replace("strict=True).parents[3]", "strict=True).parents[4]")

    assert _moved(tmp_path, before) == after
