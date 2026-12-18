"""Cases the review of ``scripts/dev/apply-move-map.py`` found missing (one per defect).

Each test ran red against the tool as reviewed. The forms are in ``test_apply_move_map_forms.py``
and the modes in ``test_apply_move_map.py``; this file holds what goes wrong when one file has
two things to rewrite, when a module moves into a package of its own name, and when a run stops
half way.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.tooling._move_map_tree import after_move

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
