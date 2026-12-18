"""The accuracy scorers' dependencies (meeteval, scipy.optimize) are dev tooling, not app code.

``wser`` / ``cpwer`` and the other boundary metrics live in ``tests/fixtures/diarization_scoring.py`` and are
used by benchmarks and tests only. If a module under ``backend/app`` imported ``meeteval`` or
``scipy.optimize`` again, the production image would need the packages again; they are pinned in
``requirements-dev.txt`` for that reason alone.
"""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[3] / "app"
SCORING_ONLY = ("meeteval", "scipy.optimize")


def _imported_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def _offences(source: str) -> list[str]:
    return sorted(
        name
        for name in _imported_names(ast.parse(source))
        for banned in SCORING_ONLY
        if name == banned or name.startswith(f"{banned}.")
    )


def test_the_detector_sees_a_top_level_and_a_lazy_import():
    assert _offences("from scipy.optimize import linear_sum_assignment") == [
        "scipy.optimize",
        "scipy.optimize.linear_sum_assignment",
    ]
    assert _offences("def f():\n    from meeteval.wer import cp_word_error_rate\n") == [
        "meeteval.wer",
        "meeteval.wer.cp_word_error_rate",
    ]
    assert _offences("import scipy.signal\nfrom scipy.io import wavfile") == []


def test_no_app_module_imports_a_scoring_only_package():
    found = {
        str(path.relative_to(APP)): offences
        for path in sorted(APP.rglob("*.py"))
        if (offences := _offences(path.read_text(encoding="utf-8")))
    }
    assert found == {}
