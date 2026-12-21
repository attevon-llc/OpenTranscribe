"""The orphan detector: what it must report, what it must not, and that it scales with references.

``find_orphans`` once compared every fixture with every module and scanned every helper stem
over every file's text: 156 s of a 168 s commit hook on the real tree. Each planted tree below
names exactly the findings expected of one visibility or naming rule, so a rule that stops
firing and a false positive both fail. The last test pins the work count (a deterministic count,
never a wall-clock limit).
"""

from __future__ import annotations

import sys
from pathlib import Path
from pathlib import PurePosixPath

import pytest

_GUARDS = Path(__file__).resolve().parents[4] / "scripts" / "guards"
sys.path.insert(0, str(_GUARDS))

from audit_tests import orphans

_FIXTURE = "import pytest\n\n@pytest.fixture\ndef db():\n    return 1\n"
_USE = "def test_x(db):\n    assert db\n"
_IDLE = "def test_x():\n    assert 1\n"
_ORPHAN = "orphan-fixture"
_HELPER = "orphan-helper"


def _found(tree: dict[str, str]) -> set[tuple[str, str, str]]:
    return {(f.category, f.path, f.test) for f in orphans.find_orphans(tree)}


def _fixture(decorator: str, signature: str) -> str:
    return f"import pytest\n\n@pytest.fixture{decorator}\ndef {signature}:\n    return 1\n"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("tree", "expected"),
    [
        pytest.param({"test_a.py": _FIXTURE + _USE}, set(), id="own-module"),
        pytest.param(
            {"test_a.py": _FIXTURE + _IDLE},
            {(_ORPHAN, "test_a.py", "db")},
            id="unrequested",
        ),
        pytest.param(
            {"test_a.py": _FIXTURE, "test_b.py": _USE},
            {(_ORPHAN, "test_a.py", "db")},
            id="another-module-does-not-see-it",
        ),
        pytest.param(
            {"x/conftest.py": _FIXTURE, "x/y/test_b.py": _USE},
            set(),
            id="conftest-below-its-folder",
        ),
        pytest.param(
            {"x/conftest.py": _FIXTURE, "z/test_b.py": _USE},
            {(_ORPHAN, "x/conftest.py", "db")},
            id="conftest-not-beside-its-folder",
        ),
        pytest.param(
            {"conftest.py": _FIXTURE, "deep/er/test_b.py": _USE}, set(), id="root-conftest"
        ),
        pytest.param(
            {"helper_fx.py": _FIXTURE, "test_b.py": "from helper_fx import db\n" + _USE},
            set(),
            id="imported-fixture",
        ),
        pytest.param(
            {
                "helper_fx.py": _FIXTURE,
                "x/conftest.py": "from helper_fx import db\n",
                "x/test_b.py": _USE,
            },
            set(),
            id="imported-into-a-conftest",
        ),
        pytest.param(
            {
                "helper_fx.py": _FIXTURE,
                "x/conftest.py": "from helper_fx import db\n",
                "z/test_b.py": _USE,
            },
            {(_ORPHAN, "helper_fx.py", "db")},
            id="imported-into-another-folders-conftest",
        ),
        pytest.param(
            {
                "plugins/fx.py": _FIXTURE,
                "conftest.py": "pytest_plugins = ['plugins.fx']\n",
                "test_b.py": _USE,
            },
            set(),
            id="pytest-plugins",
        ),
        pytest.param(
            {"test_a.py": _fixture("(autouse=True)", "db()") + _IDLE}, set(), id="autouse"
        ),
        pytest.param(
            {
                "test_a.py": _fixture("(name='database')", "_db()")
                + "def test_x(database):\n    pass\n"
            },
            set(),
            id="renamed-and-requested-by-new-name",
        ),
        pytest.param(
            {"test_a.py": _fixture("(name='database')", "_db()") + "def test_x(_db):\n    pass\n"},
            {(_ORPHAN, "test_a.py", "_db")},
            id="renamed-old-name-and-name-keyword-are-not-requests",
        ),
        pytest.param({"test_a.py": _fixture("", "db(db)") + _IDLE}, set(), id="override"),
        pytest.param(
            {"test_a.py": _FIXTURE + "@pytest.mark.usefixtures('db')\n" + _IDLE},
            set(),
            id="requested-by-string",
        ),
        pytest.param(
            {
                "conftest.py": _fixture("(autouse=True)", "outer(db)"),
                "test_a.py": _FIXTURE + _IDLE,
            },
            set(),
            id="requested-by-an-enclosing-conftest-fixture",
        ),
        pytest.param(
            {
                "x/conftest.py": _fixture("(autouse=True)", "outer(db)"),
                "z/test_a.py": _FIXTURE + _IDLE,
            },
            {(_ORPHAN, "z/test_a.py", "db")},
            id="not-requested-by-a-conftest-elsewhere",
        ),
        pytest.param(
            {"thing.py": "X = 1\n", "test_a.py": _IDLE},
            {(_HELPER, "thing.py", "thing")},
            id="unnamed-helper",
        ),
        pytest.param(
            {"thing.py": "thing = 1\n", "test_a.py": _IDLE},
            {(_HELPER, "thing.py", "thing")},
            id="a-helper-naming-itself-does-not-count",
        ),
        pytest.param({"thing.py": "X = 1\n", "test_a.py": "import thing\n"}, set(), id="imported"),
        pytest.param({"thing.py": "X = 1\n", "test_a.py": "P = 'a/thing.py'\n"}, set(), id="path"),
        pytest.param(
            {"thing.py": "X = 1\n", "test_a.py": "import something_else\nthings = 1\n"},
            {(_HELPER, "thing.py", "thing")},
            id="part-of-a-longer-word-is-not-a-name",
        ),
        pytest.param(
            {"my-helper.py": "X = 1\n", "test_a.py": "P = 'run/my-helper.py'\n"},
            set(),
            id="hyphenated-stem-named",
        ),
        pytest.param(
            {"my-helper.py": "X = 1\n", "test_a.py": "P = 'my helper my_helper'\n"},
            {(_HELPER, "my-helper.py", "my-helper")},
            id="hyphenated-stem-not-named",
        ),
        pytest.param(
            {"thing.py": "X = 1\n", "broken.py": "import thing\ndef (:\n"},
            set(),
            id="a-file-that-does-not-parse-still-names",
        ),
        pytest.param(
            {"tool.py": "if __name__ == '__main__':\n    pass\n"}, set(), id="script-with-main"
        ),
        pytest.param(
            {"conftest.py": "", "__init__.py": "", "test_q.py": "", "q_test.py": ""},
            set(),
            id="exempt-stems",
        ),
    ],
)
def test_each_rule_reports_exactly_its_findings(
    tree: dict[str, str], expected: set[tuple[str, str, str]]
) -> None:
    assert _found(tree) == expected


class _CountingPath(PurePosixPath):
    """A path type that counts how many paths the detector builds."""

    built = 0

    def __init__(self, *segments: str) -> None:
        super().__init__(*segments)
        type(self).built += 1


@pytest.mark.unit
def test_path_work_grows_with_files_not_with_the_fixture_module_cross_product(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 300 orphan fixtures x 300 modules: the old detector built a path object per pair (about
    # 270,000 here). The bound is a small multiple of fixtures + modules.
    size = 300
    tree = {
        f"pkg/test_m{i}.py": f"import pytest\n\n@pytest.fixture\ndef unused_{i}():\n    return 1\n\n"
        f"def test_t{i}(other_{i}):\n    assert other_{i}\n"
        for i in range(size)
    }
    _CountingPath.built = 0
    monkeypatch.setattr(orphans, "PurePosixPath", _CountingPath)
    found = orphans.find_orphans(tree)
    assert len(found) == size
    assert _CountingPath.built <= 20 * size
