"""``scripts/dev/split-module-imports.py`` re-points every form in which a file uses a split module.

One case per form: the text before and the text after, read top to bottom as the list of forms
the tool promises. The split is the same in every case: ``app.core.consts`` became the package
``app.core.consts`` with ``alpha.py`` (``A``, ``A2``) and ``beta.py`` (``B``), and nothing is
re-exported. The last tests run the real command on a throwaway git tree and then import the
rewritten code, so a rewrite that only looks right fails too.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.unit

_TOOL_PATH = Path(__file__).resolve().parents[4] / "scripts" / "dev" / "split-module-imports.py"


def _load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("split_module_imports_under_test", _TOOL_PATH)
    assert spec is not None and spec.loader is not None, f"cannot load {_TOOL_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


tool = _load_tool()

OLD = "app.core.consts"
SPLIT = tool.Split(
    OLD,
    {"A": f"{OLD}.alpha", "A2": f"{OLD}.alpha", "B": f"{OLD}.beta"},
)

FORMS = [
    pytest.param(
        "from app.core.consts import A\n",
        "from app.core.consts.alpha import A\n",
        id="from-import of one name",
    ),
    pytest.param(
        "from app.core.consts import A, B as bee, A2\n",
        "from app.core.consts.alpha import A, A2\nfrom app.core.consts.beta import B as bee\n",
        id="from-import of names that went to two modules: one import per module",
    ),
    pytest.param(
        "def lazy():\n    # why here\n    from app.core.consts import B, A\n    return A + B\n",
        "def lazy():\n    # why here\n    from app.core.consts.beta import B\n"
        "    from app.core.consts.alpha import A\n    return A + B\n",
        id="from-import inside a function stays inside it, comment kept",
    ),
    pytest.param(
        "from app.core import consts\n\n\ndef f():\n    return consts.A + consts.B + consts.A2\n",
        "from app.core.consts import alpha as alpha_consts\n"
        "from app.core.consts import beta as beta_consts\n\n\n"
        "def f():\n    return alpha_consts.A + beta_consts.B + alpha_consts.A2\n",
        id="parent form: the module object is kept, one alias per part used",
    ),
    pytest.param(
        "from app.core import config, consts as c\n\nX = c.B\n",
        "from app.core import config\nfrom app.core.consts import beta as beta_consts\n\nX = beta_consts.B\n",
        id="parent form beside another name, under an alias",
    ),
    pytest.param(
        "def one():\n    from app.core import consts\n    return consts.A\n\n\n"
        "def two():\n    from app.core import consts\n    return consts.B\n",
        "def one():\n    from app.core.consts import alpha as alpha_consts\n    return alpha_consts.A\n\n\n"
        "def two():\n    from app.core.consts import beta as beta_consts\n    return beta_consts.B\n",
        id="parent form in two functions: each gets only the part it reads",
    ),
    pytest.param(
        "from app.core import consts\n\n\ndef test(monkeypatch):\n"
        '    monkeypatch.setattr(consts, "B", 0)\n    return getattr(consts, "A")\n',
        "from app.core.consts import beta as beta_consts\n"
        "from app.core.consts import alpha as alpha_consts\n\n\ndef test(monkeypatch):\n"
        '    monkeypatch.setattr(beta_consts, "B", 0)\n    return getattr(alpha_consts, "A")\n',
        id="the module object as the first argument of setattr and getattr",
    ),
    pytest.param(
        "import app.core.consts as k\n\nX = k.A\n",
        "from app.core.consts import alpha as alpha_consts\n\nX = alpha_consts.A\n",
        id="import of the module under an alias",
    ),
    pytest.param(
        "import app.core.consts\n\nX = app.core.consts.A + app.core.consts.B\n",
        "import app.core.consts.alpha\nimport app.core.consts.beta\n\n"
        "X = app.core.consts.alpha.A + app.core.consts.beta.B\n",
        id="plain import of the module, names read through the dotted path",
    ),
    pytest.param(
        'with patch("app.core.consts.B", 1):  # app.core.consts.A is left alone\n    pass\n',
        'with patch("app.core.consts.beta.B", 1):  # app.core.consts.alpha.A is left alone\n    pass\n',
        id="the dotted name in a patch string and in a comment",
    ),
    pytest.param(
        '"""See :data:`~app.core.consts.A2` and the module ``app.core.consts``."""\n',
        '"""See :data:`~app.core.consts.alpha.A2` and the module ``app.core.consts``."""\n',
        id="a docstring cross-reference; the bare module name stays",
    ),
    pytest.param(
        "from app.core.consts.alpha import A\nfrom app.core.consts import beta as beta_consts\n",
        "from app.core.consts.alpha import A\nfrom app.core.consts import beta as beta_consts\n",
        id="already rewritten: a second run changes nothing",
    ),
    pytest.param(
        "from app.core.constsx import A\nfrom app.core import constsx\nY = constsx.A\n",
        "from app.core.constsx import A\nfrom app.core import constsx\nY = constsx.A\n",
        id="control: another module with a similar name is not touched",
    ),
]


@pytest.mark.parametrize(("before", "after"), FORMS)
def test_form_is_rewritten(before: str, after: str) -> None:
    new, reviews = tool.rewrite_source(before, SPLIT)
    assert new == after
    assert reviews == []


def test_relative_import_is_resolved_from_the_package_of_the_file() -> None:
    new, reviews = tool.rewrite_source(
        "from .consts import A\nfrom . import consts\nX = consts.B\n", SPLIT, ["app", "core"]
    )
    assert new == (
        "from app.core.consts.alpha import A\n"
        "from app.core.consts import beta as beta_consts\nX = beta_consts.B\n"
    )
    assert reviews == []
    untouched = "from .consts import A\n"
    assert tool.rewrite_source(untouched, SPLIT, ["app", "other"]) == (untouched, [])


REVIEWS = [
    pytest.param("from app.core.consts import *\n", "star import", id="star import"),
    pytest.param(
        "from app.core.consts import GONE\n", "GONE is in no new module", id="unknown name"
    ),
    pytest.param(
        "from app.core import consts\n\n\ndef f(name):\n    return getattr(consts, name)\n",
        "used as an object",
        id="computed attribute name",
    ),
    pytest.param(
        "from app.core import consts\nalpha_consts = 1\nX = consts.A\n",
        "alpha_consts is already used",
        id="the alias is taken",
    ),
    pytest.param("from app.core import consts\n", "imported and not used", id="unused import"),
]


@pytest.mark.parametrize(("before", "fragment"), REVIEWS)
def test_use_the_tool_cannot_settle_is_reported_and_left(before: str, fragment: str) -> None:
    new, reviews = tool.rewrite_source(before, SPLIT)
    assert new == before
    assert len(reviews) == 1
    assert fragment in reviews[0][1]


def _git_tree(root: Path, files: dict[str, str]) -> Path:
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    subprocess.run(["git", "init", "--quiet"], cwd=root, check=True)
    subprocess.run(["git", "add", "--all"], cwd=root, check=True)
    return root


PACKAGE = {
    "src/app/__init__.py": "",
    "src/app/core/__init__.py": "",
    "src/app/core/consts/__init__.py": "",
    "src/app/core/consts/alpha.py": "A = 1\nA2: int = 2\n",
    "src/app/core/consts/beta.py": "from app.core.consts.alpha import A\n\nB = A + 10\n",
    "src/user.py": (
        "from app.core import consts\nfrom app.core.consts import A2\n\n\n"
        "def total():\n    return consts.A + consts.B + A2\n"
    ),
}


def _run(root: Path, *extra: str) -> int:
    code: int = tool.main(
        ["--old", OLD, "--from-package", "src/app/core/consts", "--root", str(root), *extra]
    )
    return code


def _total(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", "import user; print(user.total())"],
        cwd=root / "src",
        capture_output=True,
        text=True,
        check=False,
    )


def test_command_rewrites_a_tree_and_the_code_then_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _git_tree(tmp_path, PACKAGE)
    # Before: the package is empty, so the old import no longer finds the name.
    assert "ImportError" in _total(root).stderr

    assert _run(root, "--check") == 1
    assert "src/user.py:1: from app.core import consts" in capsys.readouterr().out
    assert _run(root) == 0
    assert _total(root).stdout.strip() == "14"
    # A name imported by a part (``A`` in beta.py) is not a name that part owns.
    assert "from app.core.consts.alpha import A2" in (root / "src/user.py").read_text()
    capsys.readouterr()
    assert _run(root, "--check") == 0
    assert capsys.readouterr().out == ""


def test_check_reports_a_review_line_and_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _git_tree(tmp_path, {**PACKAGE, "src/user.py": "from app.core.consts import GONE\n"})
    assert _run(root, "--check") == 1
    assert "REVIEW src/user.py:1: GONE is in no new module" in capsys.readouterr().out


def test_a_name_with_two_homes_is_a_bad_map(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _git_tree(tmp_path, {**PACKAGE, "src/app/core/consts/gamma.py": "B = 3\n"})
    assert _run(root) == 2
    assert "B is defined in" in capsys.readouterr().err


def test_map_file_names_modules_outside_the_old_package(tmp_path: Path) -> None:
    root = _git_tree(
        tmp_path,
        {
            "names.tsv": "# name\tmodule\nA\tapp.limits\n",
            "user.py": "from app.core.consts import A\nfrom app.core import consts\nX = consts.A\n",
        },
    )
    assert tool.main(["--old", OLD, "--map", "names.tsv", "--root", str(root)]) == 0
    assert (root / "user.py").read_text() == (
        "from app.limits import A\nfrom app import limits as limits_consts\nX = limits_consts.A\n"
    )
