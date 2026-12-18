"""``inventory/move-map.tests.tsv`` covers ``backend/tests`` and plans a move that loses nothing.

TST-8 writes the ledger in one session and applies it in a later one, after BE-6 has moved the
application. These tests hold the ledger to L4 and L5 of the layout standard in between: every
tracked path has exactly one row, every planned target is a folder the rule allows, no two files
land on one path, the sorted test names are the same before and after, the layout guard finds
nothing loose in the planned tree, and each file that finds others from its own location is
marked. The last test compares the file with what the rule writes today; its message names the
command that rewrites it. Once the moves start, a row the tool has applied (status ``applied``)
stands for its new path, and only the rows not applied yet are read for their own-location marks.
"""

from __future__ import annotations

import functools
import importlib.util
from collections import Counter
from pathlib import Path
from types import ModuleType

import pytest

from tests.unit.tooling import _tests_move_rule as rule

pytestmark = pytest.mark.unit

REWRITE = "backend/venv/bin/python backend/tests/unit/tooling/_tests_move_rule.py --write"
#: Folders a loose file at the top of ``backend/tests`` may move into (L4 rule 2).
TOP_TARGETS = frozenset({"api", "fixtures", "notes", "parity"})
UNIT_EXTRA = frozenset({"tooling", "support"})
SELF_MARKS = frozenset({"parents", "parent-chain", "dirname", "indirect"})


def _covers(row: list[str]) -> str:
    """The tracked path a row stands for: its new path once applied, else its old path."""
    return row[1] if row[6] == "applied" else row[0]


def coverage_problems(rows: list[list[str]], tracked: list[str]) -> list[str]:
    """L5 item 2: every tracked path has exactly one row, and no row names a missing path."""
    seen = Counter(_covers(row) for row in rows)
    problems = [f"no row: {path}" for path in tracked if path not in seen]
    problems += [f"{count} rows: {path}" for path, count in sorted(seen.items()) if count > 1]
    known = set(tracked)
    problems += [
        f"row for a path that is not tracked: {path}" for path in sorted(set(seen) - known)
    ]
    return problems


def shape_problems(rows: list[list[str]]) -> list[str]:
    """Each row is a ``keep`` or a ``move`` in the ledger's eight columns."""
    problems = []
    for row in rows:
        if len(row) != len(rule.HEADER):
            problems.append(f"{len(row)} columns: {row[0]}")
            continue
        old, new, action, item, _contract, marks, status, reason = row
        if action == "keep":
            ok = (new, item, marks, status) == ("keep", "-", "-", "keep")
        else:
            kinds = set(marks.removeprefix("yes:").split("+")) if marks != "no" else set()
            ok = (
                action == "move"
                and item == "TST-8"
                and status in ("proposed", "applied")
                and reason.startswith(("rule: ", "by hand: "))
                and (marks == "no" or marks.startswith("yes:"))
                and kinds <= SELF_MARKS
            )
        if not ok:
            problems.append(f"malformed {action} row: {old}")
    return problems


def planned_tree(rows: list[list[str]]) -> list[str]:
    """The tracked paths as they are once every ``move`` row is applied."""
    return sorted(row[1] if row[2] == "move" else row[0] for row in rows)


def target_problems(rows: list[list[str]], unit_folders: frozenset[str]) -> list[str]:
    """A move keeps the file name and lands in an allowed folder, on a path no one else has."""
    problems = []
    staying = {row[0] for row in rows if row[2] != "move"}
    moves = [(row[0], row[1]) for row in rows if row[2] == "move"]
    for target, count in Counter(new for _, new in moves).items():
        if count > 1:
            problems.append(f"{count} sources move to {target}")
    for old, new in moves:
        if old.rsplit("/", 1)[-1] != new.rsplit("/", 1)[-1]:
            problems.append(f"a move renames: {old} -> {new}")
        if new in staying:
            problems.append(f"target is taken by a file that stays: {new}")
        parts = new.removeprefix(rule.TESTS + "/").split("/")
        from_unit = old.startswith(rule.UNIT + "/")
        if parts[0] == "unit":
            allowed = len(parts) == 3 and parts[1] in unit_folders
        else:
            allowed = len(parts) == 2 and parts[0] in TOP_TARGETS and not from_unit
        if not allowed or not new.startswith(rule.TESTS + "/"):
            problems.append(f"target folder is not one the rule allows: {old} -> {new}")
    return problems


def _test_names(paths: list[str]) -> list[str]:
    names = (path.rsplit("/", 1)[-1] for path in paths)
    return sorted(name for name in names if name.startswith("test_") and name.endswith(".py"))


@functools.cache
def _layout_guard() -> ModuleType:
    script = rule.REPO_ROOT / "scripts/guards/check_layout.py"
    spec = importlib.util.spec_from_file_location("check_layout_for_tests_ledger", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@functools.cache
def _ledger() -> tuple[list[str], list[list[str]]]:
    text = rule.LEDGER.read_text(encoding="utf-8").splitlines()
    return text[0].split("\t"), [line.split("\t") for line in text[1:]]


@functools.cache
def _tracked() -> list[str]:
    return rule.tracked()


@functools.cache
def _unit_folders() -> frozenset[str]:
    return rule.load_domains() | frozenset(rule.LAYER_FOLDER.values()) | UNIT_EXTRA


@functools.cache
def _other_ledger_paths() -> frozenset[str]:
    paths: set[str] = set()
    for ledger in sorted(rule.INVENTORY.glob("move-map*.tsv")):
        if ledger != rule.LEDGER:
            for row in rule.read_rows(ledger):
                paths.update(cell for cell in row[:2] if "/" in cell)
    return frozenset(paths)


# --- the ledger file -----------------------------------------------------------------------


def test_the_header_is_the_ledger_columns() -> None:
    header, rows = _ledger()
    assert tuple(header) == rule.HEADER
    assert shape_problems(rows) == []


def test_every_tracked_path_under_backend_tests_has_exactly_one_row() -> None:
    _, rows = _ledger()
    assert len(rows) > 3000, "the ledger is all but empty"
    problems = coverage_problems(rows, _tracked())
    assert problems == [], f"{len(problems)} coverage problems; rewrite with: {REWRITE}"


def test_every_move_lands_in_an_allowed_folder_and_no_two_on_one_path() -> None:
    _, rows = _ledger()
    assert sum(row[2] == "move" for row in rows) > 2000, "the ledger plans no move"
    assert target_problems(rows, _unit_folders()) == []


def test_no_target_is_a_path_another_ledger_names() -> None:
    _, rows = _ledger()
    targets = {row[1] for row in rows if row[2] == "move"}
    assert sorted(targets & _other_ledger_paths()) == []


def test_sorted_test_names_are_equal_before_and_after_the_planned_move() -> None:
    _, rows = _ledger()
    before = _test_names([row[0] for row in rows])
    assert len(before) > 2500
    assert _test_names(planned_tree(rows)) == before


def test_the_layout_guard_finds_nothing_loose_in_the_planned_tree() -> None:
    _, rows = _ledger()
    guard = _layout_guard()
    assert len(guard.rule_tests([row[0] for row in rows])) > 2000, "the guard sees today's tree"
    assert guard.rule_tests(planned_tree(rows)) == {}, "nothing is loose after the planned move"
    kept = {path.rsplit("/", 1)[1] for path in rule.KEPT_PLUGINS}
    assert kept <= guard.TESTS_LOOSE_ALLOWED, (
        "every plugin kept loose is allowed by the layout guard"
    )


def test_each_moving_file_that_finds_others_from_its_own_location_is_marked() -> None:
    _, rows = _ledger()
    marked = sum(row[2] == "move" and row[5] != "no" for row in rows)
    assert marked > 700, "the path-depth marks were not computed"
    wrong = []
    for row in rows:
        # An applied row's file has moved and been shifted; its mark records the file as it was.
        if row[2] != "move" or row[6] == "applied" or not row[0].endswith(".py"):
            continue
        mark, _ = rule.self_paths((rule.REPO_ROOT / row[0]).read_text(encoding="utf-8"))
        if mark != row[5]:
            wrong.append(f"{row[0]}: ledger {row[5]}, file {mark}")
    assert wrong == [], f"rewrite with: {REWRITE}"


def test_the_ledger_is_what_the_rule_writes() -> None:
    expected = rule.render(rule.build_rows(_tracked()))
    actual = rule.LEDGER.read_text(encoding="utf-8")
    changed = set(expected.splitlines()) ^ set(actual.splitlines())
    assert not changed, f"{len(changed)} rows differ from the rule; rewrite with: {REWRITE}"


# --- the checks fail on a planted fault -------------------------------------------------------

_KEEP = ["backend/tests/api/test_a.py", "keep", "keep", "-", "-", "-", "keep", "-"]
_MOVE = [
    "backend/tests/unit/test_b.py",
    "backend/tests/unit/search/test_b.py",
    "move",
    "TST-8",
    "-",
    "no",
    "proposed",
    "rule: imports search x1",
]
_FOLDERS = frozenset({"search", "tooling", "support"})


def test_a_missing_a_doubled_and_an_untracked_row_are_each_reported() -> None:
    tracked = [_KEEP[0], _MOVE[0]]
    assert coverage_problems([_KEEP, _MOVE], tracked) == []
    assert coverage_problems([_KEEP], tracked) == [f"no row: {_MOVE[0]}"]
    assert coverage_problems([_KEEP, _MOVE, _MOVE], tracked) == [f"2 rows: {_MOVE[0]}"]
    assert coverage_problems([_KEEP, _MOVE], [_KEEP[0]]) == [
        f"row for a path that is not tracked: {_MOVE[0]}"
    ]


def test_an_applied_row_covers_its_new_path_and_not_its_old_one() -> None:
    applied = [*_MOVE[:6], "applied", _MOVE[7]]
    assert shape_problems([applied]) == []
    assert coverage_problems([_KEEP, applied], [_KEEP[0], _MOVE[1]]) == []
    assert coverage_problems([_KEEP, applied], [_KEEP[0], _MOVE[0]]) == [
        f"no row: {_MOVE[0]}",
        f"row for a path that is not tracked: {_MOVE[1]}",
    ]


def test_the_rule_returns_an_applied_row_as_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = tmp_path / "move-map.tests.tsv"
    ledger.write_text(rule.render([_KEEP, _MOVE]), encoding="utf-8")
    monkeypatch.setattr(rule, "LEDGER", ledger)
    assert rule.applied_rows([_KEEP[0], _MOVE[0]]) == {}
    assert rule.applied_rows([_KEEP[0], _MOVE[1]]) == {_MOVE[1]: [*_MOVE[:6], "applied", _MOVE[7]]}


@pytest.mark.parametrize(
    ("target", "problem"),
    [
        ("backend/tests/unit/search/test_c.py", "a move renames"),
        ("backend/tests/unit/test_b.py", "target folder is not one the rule allows"),
        ("backend/tests/unit/billing/test_b.py", "target folder is not one the rule allows"),
        ("backend/tests/unit/search/deep/test_b.py", "target folder is not one the rule allows"),
        ("backend/tests/api/test_b.py", "target folder is not one the rule allows"),
        ("scripts/test_b.py", "target folder is not one the rule allows"),
    ],
)
def test_a_bad_target_is_reported(target: str, problem: str) -> None:
    assert target_problems([_KEEP, _MOVE], _FOLDERS) == []
    bad = [_MOVE[0], target, *_MOVE[2:]]
    assert any(problem in found for found in target_problems([_KEEP, bad], _FOLDERS))


def test_two_sources_to_one_target_and_a_taken_target_are_reported() -> None:
    twin = ["backend/tests/test_b.py", _MOVE[1], *_MOVE[2:]]
    assert f"2 sources move to {_MOVE[1]}" in target_problems([_MOVE, twin], _FOLDERS)
    held = [_MOVE[1], *_KEEP[1:]]
    assert f"target is taken by a file that stays: {_MOVE[1]}" in target_problems(
        [_MOVE, held], _FOLDERS
    )


@pytest.mark.parametrize(
    "row",
    [
        _KEEP[:-1],
        [_KEEP[0], "backend/tests/api/x.py", *_KEEP[2:]],
        [*_MOVE[:2], "rename", *_MOVE[3:]],
        [*_MOVE[:5], "yes:maybe", *_MOVE[6:]],
        [*_MOVE[:7], "because"],
    ],
)
def test_a_malformed_row_is_reported(row: list[str]) -> None:
    assert shape_problems([_KEEP, _MOVE]) == []
    assert len(shape_problems([row])) == 1


# --- the rule ---------------------------------------------------------------------------------

_HOMES = rule.Homes(
    frozenset({"search", "speakers", "auth"}),
    {
        "app.services.search_filters": "search",
        "app.services.speaker_merge": "speakers",
        "app.tasks.reindex": "search",
    },
)


@pytest.mark.parametrize(
    ("source", "stem", "folder", "why"),
    [
        (
            "from app.services.search_filters import build\nfrom app.models.user import User\n"
            "from app.models.media import MediaFile\n",
            "test_x.py",
            "search",
            "rule: imports search x1",
        ),
        (
            "def test_x():\n    from app.tasks import reindex\n",
            "test_x.py",
            "search",
            "rule: imports search x1",
        ),
        (
            "from app.services.speakers.merge import run\n",
            "test_x.py",
            "speakers",
            "rule: imports speakers x1",
        ),
        (
            "import app.services.search_filters\nimport app.services.speaker_merge\n",
            "test_speaker_rows.py",
            "speakers",
            "rule: imports tie search=speakers x1, named in the file name",
        ),
        (
            "import app.services.search_filters\nimport app.services.speaker_merge\n"
            "TARGET = 'app.services.search_filters.build'\n",
            "test_speaker_rows.py",
            "search",
            "rule: imports tie search=speakers x1, most patch targets",
        ),
        (
            "import app.services.search_filters\nimport app.services.speaker_merge\n",
            "test_x.py",
            "search",
            "rule: imports tie search=speakers x1, first by name",
        ),
        (
            "from app.core.config import settings\nfrom app.core import x\n"
            "from app.db.session import get\n",
            "test_x.py",
            "db",
            "rule: imports db x1",
        ),
        (
            "from app.core.config import settings\nfrom app.models.user import User\n",
            "test_x.py",
            "core",
            "rule: imports core x1",
        ),
        ("from app.models.user import User\n", "test_x.py", "models", "rule: imports models x1"),
        (
            "import importlib\nMOD = importlib.import_module('app.services.speaker_merge')\n",
            "test_x.py",
            "speakers",
            "rule: names only in strings speakers x1",
        ),
        (
            "import subprocess\nTEXT = 'from app.services.search_filters import build'\n",
            "test_x.py",
            "tooling",
            "rule: imports nothing from app",
        ),
        ("from application import x\n", "test_x.py", "tooling", "rule: imports nothing from app"),
    ],
)
def test_the_code_a_test_imports_most_decides_its_folder(
    source: str, stem: str, folder: str, why: str
) -> None:
    assert rule.place(source, stem, _HOMES) == (folder, why)


@pytest.mark.parametrize(
    ("source", "mark", "detail"),
    [
        ("ROOT = Path(__file__).resolve().parents[3]\n", "yes:parents", "parents x1"),
        (
            "A = Path(__file__).parents[2]\nB = Path(\n    __file__\n).resolve().parents[3]\n",
            "yes:parents",
            "parents x2",
        ),
        ("HERE = Path(__file__).resolve().parent\n", "yes:parent-chain", "parent-chain x1"),
        (
            "A = Path(__file__).parent.parent\nB = Path(__file__).parents[1]\n",
            "yes:parent-chain+parents",
            "parent-chain x1, parents x1",
        ),
        ("D = os.path.dirname(os.path.abspath(__file__))\n", "yes:dirname", "dirname x1"),
        ("ME = Path(__file__)\nROOT = ME.parents[3]\n", "yes:indirect", "indirect x1"),
        ("pytest.main([__file__, '-v'])\n", "no", ""),
        ("SRC = Path(module.__file__).parent\n", "no", ""),
        ("TEXT = 'Path(__file__).parents[2]'\n", "no", ""),
    ],
)
def test_the_lines_that_find_files_from_the_files_own_location_are_classified(
    source: str, mark: str, detail: str
) -> None:
    assert rule.self_paths(source) == (mark, detail)


def test_a_module_home_is_read_from_the_app_ledgers() -> None:
    domains = rule.load_domains()
    homes = rule.Homes(domains, rule.load_module_homes(domains))
    assert len(homes.modules) > 1000
    assert homes.of("app.tasks.accounts.account_lifecycle") == "accounts"
    assert homes.of("app.tasks.accounts.account_lifecycle") == "accounts"
    assert homes.of("app.core.config.settings") == "core"
    assert homes.of("application.thing") is None
