"""The integration phase's two lanes together run exactly the unsplit selection.

``scripts/test/run-integration-tests.sh`` runs the throwaway-container integration modules
(``INTEGRATION_SELF_CONTAINED``, read from ``tests/integration/self_contained.txt``) in a parallel xdist lane and the rest serially with one
``--ignore`` per listed module. A split is only a speed-up if it is lossless, so this collects all
three selections and checks, with the checker CI sharding uses, that serial + parallel is the
unsplit set, disjoint. It also pins the structural facts the partition depends on: every listed
path exists, the list has no duplicates, and the live lane's ignores are derived from the array.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
_REPO = _BACKEND.parent
_GATE_SCRIPT = _REPO / "scripts" / "test" / "run-integration-tests.sh"
_SHARD_CHECK = _REPO / "scripts" / "guards" / "check_shard_coverage.py"
#: The parallel lane's module list, read by the gate script and by these tests.
_LIST_FILE = _BACKEND / "tests" / "integration" / "self_contained.txt"
_LIVE_PATHS = ["tests/integration/", "tests/api/test_selective_reprocess.py", "tests/eval/"]

pytestmark = pytest.mark.unit


def self_contained_modules(source: str | None = None) -> list[str]:
    """Paths listed in ``tests/integration/self_contained.txt``, backend-relative."""
    text = _LIST_FILE.read_text(encoding="utf-8") if source is None else source
    return [
        ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")
    ]


def _collect(args: list[str]) -> list[str]:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
            "-m",
            "integration",
            "--strict-markers",
            *args,
        ],
        cwd=_BACKEND,
        capture_output=True,
        text=True,
        check=False,
    )
    ids = [ln for ln in proc.stdout.splitlines() if "::" in ln]
    assert proc.returncode == 0 and ids, (proc.returncode, proc.stdout[-800:], proc.stderr[-800:])
    return ids


def test_the_array_is_nonempty_unique_and_every_path_exists() -> None:
    modules = self_contained_modules()
    assert modules, "the self-contained list is empty: the parallel lane would select nothing"
    assert len(modules) == len(set(modules)), "a module is listed twice"
    missing = [m for m in modules if not (_BACKEND / m).is_file()]
    assert not missing, (
        f"listed but absent (a rename silently shrinks the parallel lane): {missing}"
    )
    assert all(m.startswith("tests/integration/") for m in modules)


def test_the_live_lane_ignores_are_derived_from_the_array() -> None:
    source = _GATE_SCRIPT.read_text(encoding="utf-8")
    assert "backend/tests/integration/self_contained.txt" in source, (
        "the gate no longer reads its parallel lane from tests/integration/self_contained.txt"
    )
    assert "INTEGRATION_SELF_CONTAINED=(" not in source, (
        "a second, inline copy of the list is back in the gate script"
    )
    assert re.search(
        r'for _sc in "\$\{INTEGRATION_SELF_CONTAINED\[@\]\}"; do\s*\n'
        r'\s*INTEGRATION_LIVE_IGNORES\+=\("--ignore=\$_sc"\)',
        source,
    ), "the live lane's --ignore list is no longer built from INTEGRATION_SELF_CONTAINED"
    assert '"${INTEGRATION_LIVE_IGNORES[@]}"' in source, "the live lane does not apply the ignores"


def test_the_gate_parses_the_list_file_like_these_tests() -> None:
    """The script's own parse of the file, run under bash, yields the same paths in order."""
    source = _GATE_SCRIPT.read_text(encoding="utf-8")
    line = next(ln for ln in source.splitlines() if "mapfile -t INTEGRATION_SELF_CONTAINED" in ln)
    out = subprocess.run(
        [
            "bash",
            "-c",
            f'set -euo pipefail; PROJECT_ROOT={_REPO}; {line.strip()}; printf "%s\\n" "${{INTEGRATION_SELF_CONTAINED[@]}}"',
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert out == self_contained_modules()


def test_serial_plus_parallel_is_exactly_the_unsplit_selection() -> None:
    spec = importlib.util.spec_from_file_location("check_shard_coverage", _SHARD_CHECK)
    assert spec and spec.loader
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)

    modules = self_contained_modules()
    ignores = [f"--ignore={m}" for m in modules]
    with ThreadPoolExecutor(max_workers=3) as pool:
        full_f = pool.submit(_collect, _LIVE_PATHS)
        live_f = pool.submit(_collect, [*_LIVE_PATHS, *ignores])
        self_f = pool.submit(_collect, modules)
        full, live, parallel = full_f.result(), live_f.result(), self_f.result()
    assert checker.check(full, {"live": live, "self-contained": parallel}) == []
    assert not set(live) & set(parallel)
