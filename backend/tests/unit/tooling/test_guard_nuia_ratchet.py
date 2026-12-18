"""Tests for the noUncheckedIndexedAccess ratchet in ``scripts/guards/check_nuia_ratchet.py``."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._svelte_check_guard_harness import diagnostic
from tests.unit.tooling._svelte_check_guard_harness import load_guard
from tests.unit.tooling._svelte_check_guard_harness import output
from tests.unit.tooling._svelte_check_guard_harness import run_guard

REASON = "test files are converted to checked index access in a later pass"
guard = load_guard("check_nuia_ratchet")


def diag(filename: str, kind: str = "ERROR", ts: int = 1) -> str:
    return diagnostic(filename, 2532, kind, ts)


def run(tmp_path: Path, text: str, baseline: str, *extra: str) -> int:
    return run_guard(guard, tmp_path, text, baseline, *extra)


def test_parse_counts_errors_per_file_and_ignores_warnings() -> None:
    text = output(
        diag("src/a.ts"),
        diag("src/a.ts"),
        diag("src/B.svelte"),
        diag("src/c.ts", kind="WARNING"),
    )
    assert guard.parse(text) == {"frontend/src/a.ts": 2, "frontend/src/B.svelte": 1}


def test_parse_fails_closed_without_completed_line() -> None:
    with pytest.raises(guard.sc.bl.ScanError):
        guard.parse(diag("src/a.ts"))


def test_new_unchecked_access_fails_and_baselined_passes(tmp_path: Path) -> None:
    text = output(diag("src/a.test.ts"))
    assert run(tmp_path, text, "") == 1
    assert run(tmp_path, text, f"frontend/src/a.test.ts\t1\t{REASON}\n") == 0


def test_clean_output_passes_with_empty_baseline(tmp_path: Path) -> None:
    assert run(tmp_path, output(), "") == 0


def test_count_rise_in_one_file_fails(tmp_path: Path) -> None:
    text = output(diag("src/a.test.ts"), diag("src/a.test.ts"))
    assert run(tmp_path, text, f"frontend/src/a.test.ts\t1\t{REASON}\n") == 1


def test_stale_baseline_entry_fails_and_tighten_drops_it(tmp_path: Path) -> None:
    baseline = f"frontend/src/a.test.ts\t1\t{REASON}\n"
    assert run(tmp_path, output(), baseline) == 1
    assert run(tmp_path, output(), baseline, "--tighten") == 0
    assert (tmp_path / "baseline.txt").read_text(encoding="utf-8") == ""


def test_unused_symbol_errors_are_not_counted_as_nuia() -> None:
    # The shared tsconfig adds noUnused*, whose errors the unused-symbol ratchet owns.
    text = output(
        *(diagnostic("src/a.ts", code, "ERROR", 1) for code in sorted(guard.sc.UNUSED_CODES))
    )
    assert guard.parse(text) == {}


def test_shared_tsconfig_adds_the_unused_flags_to_a_main_config_that_checks_index_access() -> None:
    root = Path(__file__).resolve().parents[4] / "frontend"
    config = json.loads((root / guard.sc.TSCONFIG).read_text(encoding="utf-8"))
    assert config["extends"] == "./tsconfig.json"
    assert config["compilerOptions"] == {"noUnusedLocals": True, "noUnusedParameters": True}
    main = json.loads((root / "tsconfig.json").read_text(encoding="utf-8"))
    assert main["compilerOptions"]["noUncheckedIndexedAccess"] is True
    assert not (root / "tsconfig.unused.json").exists()
    assert not (root / "tsconfig.nuia.json").exists()


def _frontend_repo(tmp_path: Path) -> Path:
    """A git repo holding a one-file ``frontend/``, the shape ``_tree_key`` lists."""
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    (frontend / "a.ts").write_text("export const a = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return frontend


def test_second_ratchet_replays_the_first_run_until_the_tree_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sc = guard.sc
    frontend = _frontend_repo(tmp_path)
    runs: list[int] = []

    def fake(_frontend: Path, _tsconfig: str, _timeout: int) -> str:
        runs.append(1)
        return output()

    monkeypatch.setattr(sc, "_run_uncached", fake)
    sc._run(tmp_path, sc.TSCONFIG, 5)
    sc._run(tmp_path, sc.TSCONFIG, 5)
    assert len(runs) == 1  # the second ratchet reused the first one's output
    (frontend / "a.ts").write_text("export const a = 2\n", encoding="utf-8")
    sc._run(tmp_path, sc.TSCONFIG, 5)
    assert len(runs) == 2  # a content change is a cache miss, never a stale replay
    assert len(list((frontend / ".cache" / "svelte-check").glob("*.txt"))) == 1


_TYPES_MISSING_LINE = (
    '1 {"type":"ERROR","filename":"src/routes/search/+page.ts","message":'
    '"Cannot find module \'./$types\' or its corresponding type declarations.","code":2307}'
)


def test_a_run_that_cannot_see_the_route_types_fails_closed(tmp_path: Path) -> None:
    """Missing ``./$types`` read as eight new unchecked-index errors in two worktrees."""
    assert run(tmp_path, output(_TYPES_MISSING_LINE), "") == 2


def test_a_run_that_cannot_see_the_route_types_is_never_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sc = guard.sc
    frontend = _frontend_repo(tmp_path)
    runs: list[int] = []

    def fake(_frontend: Path, _tsconfig: str, _timeout: int) -> str:
        runs.append(1)
        return output(_TYPES_MISSING_LINE)

    monkeypatch.setattr(sc, "_run_uncached", fake)
    sc._run(tmp_path, sc.TSCONFIG, 5)
    sc._run(tmp_path, sc.TSCONFIG, 5)
    assert len(runs) == 2  # nothing replayed: the broken run was not kept
    assert not list((frontend / ".cache" / "svelte-check").glob("*.txt"))


def test_the_cache_key_covers_the_installed_packages(tmp_path: Path) -> None:
    sc = guard.sc
    (tmp_path / ".gitignore").write_text("node_modules\n", encoding="utf-8")  # as in the repo
    frontend = _frontend_repo(tmp_path)
    (frontend / "node_modules").mkdir()
    installed = frontend / "node_modules" / ".package-lock.json"
    installed.write_text('{"packages": {"node_modules/svelte-check": "4.0.0"}}', encoding="utf-8")
    before = sc._tree_key(frontend)
    installed.write_text('{"packages": {"node_modules/svelte-check": "4.1.0"}}', encoding="utf-8")
    assert before is not None
    assert sc._tree_key(frontend) != before


def test_empty_reports_the_baselined_file_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = output(diag("src/a.test.ts"))
    baseline = f"frontend/src/a.test.ts\t1\t{REASON}\n"
    assert run(tmp_path, text, baseline) == 0
    capsys.readouterr()
    assert run(tmp_path, text, baseline, "--empty") == 1
    captured = capsys.readouterr()
    assert "frontend/src/a.test.ts: 1 " in captured.out + captured.err
    assert (tmp_path / "baseline.txt").read_text(encoding="utf-8") == baseline
