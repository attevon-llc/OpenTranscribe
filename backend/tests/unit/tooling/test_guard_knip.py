"""Tests for the knip and madge ratchet in ``scripts/guards/check_knip.py``."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "guards" / "check_knip.py"
_KNIP_BASELINE = _REPO / "scripts" / "guards" / "baselines" / "knip.txt"
_MADGE_BASELINE = _REPO / "scripts" / "guards" / "baselines" / "madge_cycles.txt"


def _load():
    spec = importlib.util.spec_from_file_location("_guard_knip_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load()
REASON = "pre-existing unused export kept until its module is next touched"
CYCLE = "lib/axios.ts > stores/auth.ts"
CLEAN_MADGE = "- Finding files\nProcessed 3 files\n\n✔ No circular dependency found!\n"


def knip_json(*records: dict) -> str:
    base: dict[str, list[object]] = {
        "binaries": [],
        "dependencies": [],
        "exports": [],
        "files": [],
        "types": [],
    }
    return json.dumps({"issues": [{**base, **r} for r in records]})


def madge_text(*chains: str) -> str:
    body = "".join(f"{i}) {c}\n" for i, c in enumerate(chains, 1))
    return f"- Finding files\nProcessed 9 files\n\n✖ Found {len(chains)} circular dependency!\n\n{body}"


@pytest.fixture
def env(tmp_path):
    """Baselines for one export and the known cycle, plus helpers to run the guard offline."""
    knip_base = tmp_path / "knip.txt"
    madge_base = tmp_path / "madge.txt"
    knip_base.write_text(f"exports::src/a.ts::used\t1\t{REASON}\n")
    madge_base.write_text(f"cycle::{CYCLE}\t1\t{REASON}\n")

    def run(knip: str, madge: str, *extra: str) -> int:
        (tmp_path / "knip.json").write_text(knip)
        (tmp_path / "madge.out").write_text(madge)
        code: int = guard.main(
            [
                "--knip-json",
                str(tmp_path / "knip.json"),
                "--madge-output",
                str(tmp_path / "madge.out"),
                "--baseline",
                str(knip_base),
                "--madge-baseline",
                str(madge_base),
                *extra,
            ]
        )
        return code

    return run, knip_base, madge_base


BASE_KNIP = knip_json({"file": "src/a.ts", "exports": [{"name": "used"}]})
BASE_MADGE = madge_text(CYCLE)


def test_baselined_findings_pass(env):
    run, *_ = env
    assert run(BASE_KNIP, BASE_MADGE) == 0


def test_new_unused_export_fails(env, capsys):
    run, *_ = env
    knip = knip_json({"file": "src/a.ts", "exports": [{"name": "used"}, {"name": "plantedUnused"}]})
    assert run(knip, BASE_MADGE) == 1
    assert "exports::src/a.ts::plantedUnused" in capsys.readouterr().out


def test_unused_file_and_dependency_are_keyed_by_type(env, capsys):
    run, *_ = env
    knip = knip_json(
        {"file": "src/a.ts", "exports": [{"name": "used"}]},
        {"file": "src/dead.ts", "files": [{"name": "src/dead.ts"}]},
        {"file": "package.json", "dependencies": [{"name": "left-pad"}]},
    )
    assert run(knip, BASE_MADGE) == 1
    out = capsys.readouterr().out
    assert "files::src/dead.ts::src/dead.ts" in out
    assert "dependencies::package.json::left-pad" in out


def test_new_cycle_fails(env, capsys):
    run, *_ = env
    assert run(BASE_KNIP, madge_text(CYCLE, "lib/a.ts > lib/b.ts > lib/c.ts")) == 1
    assert "cycle::lib/a.ts > lib/b.ts > lib/c.ts" in capsys.readouterr().out


def test_cycle_key_is_rotation_independent(env):
    run, *_ = env
    assert run(BASE_KNIP, madge_text("stores/auth.ts > lib/axios.ts")) == 0


def test_stale_entries_fail_and_tighten_repairs(env):
    run, knip_base, madge_base = env
    assert run(knip_json(), CLEAN_MADGE) == 1
    assert run(knip_json(), CLEAN_MADGE, "--tighten") == 0
    assert knip_base.read_text() == ""
    assert madge_base.read_text() == ""


def test_loosened_count_fails_and_tighten_lowers_it(env):
    run, knip_base, _ = env
    knip_base.write_text(f"exports::src/a.ts::used\t3\t{REASON}\n")
    assert run(BASE_KNIP, BASE_MADGE) == 1
    assert run(BASE_KNIP, BASE_MADGE, "--tighten") == 0
    assert knip_base.read_text().split("\t")[1] == "1"


def test_tighten_never_adds_a_finding(env):
    run, knip_base, _ = env
    knip = knip_json({"file": "src/a.ts", "exports": [{"name": "used"}, {"name": "new"}]})
    assert run(knip, BASE_MADGE, "--tighten") == 1
    assert "new" not in knip_base.read_text()


@pytest.mark.parametrize("knip", ["", "not json", "[]", '{"nope": 1}', '{"issues": [3]}'])
def test_malformed_knip_output_fails_closed(env, knip):
    run, *_ = env
    assert run(knip, BASE_MADGE) == 2


@pytest.mark.parametrize("madge", ["", "sh: madge: not found\n", "Error: boom\n"])
def test_madge_crash_fails_closed(env, madge):
    run, *_ = env
    assert run(BASE_KNIP, madge) == 2


def test_write_baseline_records_both_tools_with_reasons(tmp_path):
    (tmp_path / "k.json").write_text(BASE_KNIP)
    (tmp_path / "m.out").write_text(BASE_MADGE)
    argv = [
        "--knip-json",
        str(tmp_path / "k.json"),
        "--madge-output",
        str(tmp_path / "m.out"),
        "--baseline",
        str(tmp_path / "kb.txt"),
        "--madge-baseline",
        str(tmp_path / "mb.txt"),
    ]
    assert (
        guard.main([*argv, "--write-baseline", "--reason", REASON, "--cycle-reason", "kept: cycle"])
        == 0
    )
    assert guard.main(argv) == 0
    assert (tmp_path / "mb.txt").read_text() == f"cycle::{CYCLE}\t1\tkept: cycle\n"
    assert guard.main([*argv, "--write-baseline", "--reason", ""]) == 2


def test_committed_baselines_are_well_formed_and_reasoned():
    knip = guard.bl.load(_KNIP_BASELINE)
    madge = guard.bl.load(_MADGE_BASELINE)
    # An empty baseline is the goal state (no tolerated debt), so emptiness is fine; the
    # file must still exist so a deleted baseline is not mistaken for a burned-down one.
    assert _KNIP_BASELINE.is_file(), f"{_KNIP_BASELINE} is missing"
    for key, entry in [*knip.items(), *madge.items()]:
        assert "::" in key
        assert entry.value >= 1
        assert len(entry.reason.split()) >= 3


@pytest.fixture
def same_fs_tmp():
    """A scratch dir on the repo's filesystem, so ``node_modules`` can be hardlink-copied (pytest's tmp_path is on /)."""
    base = _REPO / ".claude" / "tmp"
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="knip-test-", dir=base) as name:
        yield Path(name)


def _hardlink_node_modules(frontend: Path) -> None:
    """knip follows a symlinked node_modules out of the tree; a ``cp -al`` copy is what it measures correctly."""
    subprocess.run(
        ["cp", "-al", str(_REPO / "frontend" / "node_modules"), str(frontend / "node_modules")],
        check=True,
    )


@pytest.mark.host_venv_only
def test_real_repo_passes_with_committed_baselines(capsys):
    """Runs knip and madge for real (about 15 s)."""
    assert guard.main(["--root", str(_REPO)]) == 0, capsys.readouterr().out
    assert "all baselined" in capsys.readouterr().out


@pytest.mark.host_venv_only
def test_real_repo_with_planted_export_fails(same_fs_tmp, capsys):
    tmp_path = same_fs_tmp
    """A copy of the frontend tree with a new unused export is caught by the real tools."""
    frontend = tmp_path / "frontend"
    shutil.copytree(
        _REPO / "frontend",
        frontend,
        symlinks=True,
        ignore=shutil.ignore_patterns("node_modules", ".svelte-kit", "dist", "coverage"),
    )
    _hardlink_node_modules(frontend)
    (frontend / "src" / "lib" / "_probe.ts").write_text("export const plantedUnused = 1;\n")
    assert guard.main(["--root", str(tmp_path)]) == 1
    assert "exports::src/lib/_probe.ts::plantedUnused" in capsys.readouterr().out


def _madge_fixture(tmp_path: Path, files: dict[str, str]) -> Path:
    """A throwaway frontend with the real madge config and the given ``src`` files."""
    frontend = tmp_path / "frontend"
    for name in (".madgerc", "madge.webpack.cjs"):
        shutil.copy(_REPO / "frontend" / name, frontend_file(frontend, name))
    scripts = json.loads((_REPO / "frontend" / "package.json").read_text())["scripts"]
    (frontend / "package.json").write_text(json.dumps({"scripts": {"cycles": scripts["cycles"]}}))
    (frontend / "node_modules").symlink_to(_REPO / "frontend" / "node_modules")
    for rel, text in files.items():
        frontend_file(frontend, f"src/{rel}").write_text(text)
    return frontend


def frontend_file(frontend: Path, rel: str) -> Path:
    path = frontend / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@pytest.mark.host_venv_only
def test_madge_sees_a_cycle_that_only_exists_through_sveltekit_aliases(tmp_path):
    """Every edge below is a ``$lib`` / ``$stores`` alias; madge must resolve them to see the loop."""
    frontend = _madge_fixture(
        tmp_path,
        {
            "lib/a.ts": "import { b } from '$lib/b';\nexport const a = () => b;\n",
            "lib/b.ts": "import { c } from '$stores/c';\nexport const b = () => c;\n",
            "stores/c.ts": "import { a } from '$lib/a';\nexport const c = () => a;\n",
        },
    )
    cycles = guard.parse_madge(guard.run_madge(frontend))
    assert cycles == {"cycle::lib/a.ts > lib/b.ts > stores/c.ts": 1}


@pytest.mark.host_venv_only
def test_madge_ignores_lazy_and_type_only_alias_edges(tmp_path):
    """A dynamic ``import()`` or ``import type`` is not a load-time cycle."""
    frontend = _madge_fixture(
        tmp_path,
        {
            "lib/a.ts": "import { b } from '$lib/b';\nexport const a = () => b;\n",
            "lib/b.ts": (
                "import type { T } from '$stores/c';\n"
                "export const b = async (x?: T) => (await import('$stores/c')).c(x);\n"
            ),
            "stores/c.ts": "import { a } from '$lib/a';\nexport type T = number;\nexport const c = (_x?: T) => a;\n",
            "stores/d.svelte": "<script>\n  import { a } from '$lib/a';\n</script>\n",
        },
    )
    assert guard.parse_madge(guard.run_madge(frontend)) == {}


def test_empty_reports_both_baselined_findings_and_writes_nothing(env, capsys):
    run, knip_base, madge_base = env
    before = (knip_base.read_text(), madge_base.read_text())
    assert run(BASE_KNIP, BASE_MADGE, "--empty") == 1
    out = capsys.readouterr().out
    assert "exports::src/a.ts::used: 1 finding(s) (new violation" in out
    assert f"cycle::{CYCLE}" in out
    assert (knip_base.read_text(), madge_base.read_text()) == before


# --- production mode (exports and files that only tests use) ------------------------------------

_PROD_BASELINE = _REPO / "scripts" / "guards" / "baselines" / "knip_production.txt"
TEST_ONLY = "exports::src/lib/x.ts::onlyTested"


@pytest.fixture
def prod(tmp_path):
    """A frontend tree, a production baseline with one finding, and a runner for the guard."""
    (tmp_path / "frontend" / "src").mkdir(parents=True)
    base = tmp_path / "knip_production.txt"
    base.write_text(f"{TEST_ONLY}\t1\t{REASON}\n")

    def run(knip: str, *extra: str) -> int:
        (tmp_path / "knip.json").write_text(knip)
        code: int = guard.main(
            [
                "--production",
                "--root",
                str(tmp_path),
                "--knip-json",
                str(tmp_path / "knip.json"),
                "--baseline",
                str(base),
                *extra,
            ]
        )
        return code

    return run, base, tmp_path / "frontend" / "src"


PROD_KNIP = knip_json({"file": "src/lib/x.ts", "exports": [{"name": "onlyTested"}]})


def test_production_baselined_finding_passes_and_new_one_fails(prod, capsys):
    run, *_ = prod
    assert run(PROD_KNIP) == 0
    knip = knip_json(
        {"file": "src/lib/x.ts", "exports": [{"name": "onlyTested"}, {"name": "another"}]},
        {"file": "src/lib/y.ts", "files": [{"name": "src/lib/y.ts"}]},
    )
    assert run(knip) == 1
    out = capsys.readouterr().out
    assert "exports::src/lib/x.ts::another" in out
    assert "files::src/lib/y.ts::src/lib/y.ts" in out


def test_production_tighten_and_empty(prod):
    run, base, _ = prod
    assert run(knip_json()) == 1
    assert run(PROD_KNIP, "--empty") == 1
    assert run(knip_json(), "--tighten") == 0
    assert base.read_text() == ""


def test_the_internal_tag_is_not_an_escape(prod, capsys):
    run, _, src = prod
    (src / "lib").mkdir()
    (src / "lib" / "x.ts").write_text("/** @internal */\nexport const onlyTested = 1;\n")
    assert run(PROD_KNIP) == 1
    assert "@internal" in capsys.readouterr().out


@pytest.mark.parametrize("knip", ["", "not json", '{"nope": 1}'])
def test_production_malformed_output_fails_closed(prod, knip):
    run, *_ = prod
    assert run(knip) == 2


def test_production_does_not_run_madge(prod):
    run, *_ = prod
    assert run(PROD_KNIP, "--madge-output", "/no/such/file") == 0


@pytest.mark.parametrize("production", [False, True])
def test_knip_runs_without_a_result_cache(monkeypatch, tmp_path, production):
    """A persisted knip cache once reported 86 test-only exports on a tree that has none.

    The stale ``.cache/knip-production`` of the main checkout outlived the sources it was built
    from; deleting it gave 0 findings. A whole run takes 4 to 5 s, so a wrong answer kept for
    speed is a bad trade: no run may read or write a cache.
    """
    calls: list[list[str]] = []

    def fake_run(argv, cwd):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout='{"issues": []}', stderr="")

    monkeypatch.setattr(guard, "_run", fake_run)
    guard.run_knip(tmp_path, production=production, sync=False)

    (argv,) = calls
    assert "knip" in argv
    assert not [a for a in argv if "cache" in a], argv


def test_committed_production_baseline_is_well_formed_and_reasoned():
    assert _PROD_BASELINE.is_file()
    for key, entry in guard.bl.load(_PROD_BASELINE).items():
        assert key.split("::")[0] in {"exports", "types", "files"}
        assert len(entry.reason.split()) >= 3


@pytest.mark.host_venv_only
def test_real_knip_flags_an_export_that_only_a_test_imports(same_fs_tmp):
    tmp_path = same_fs_tmp
    """The shipped knip.production.json, run for real on a tiny tree with one planted export."""
    frontend = tmp_path / "frontend"
    for name in ("src/routes", "src/lib"):
        (frontend / name).mkdir(parents=True)
    _hardlink_node_modules(frontend)
    shutil.copy(_REPO / "frontend" / "knip.production.json", frontend)
    (frontend / "package.json").write_text('{"name": "t", "type": "module", "version": "0.0.0"}')
    (frontend / "src/lib/x.ts").write_text("export const used = 1;\nexport const onlyTested = 2;\n")
    (frontend / "src/routes/+page.ts").write_text(
        "import { used } from '../lib/x';\nexport const load = used;\n"
    )
    (frontend / "src/lib/x.test.ts").write_text(
        "import { onlyTested } from './x';\nvoid onlyTested;\n"
    )
    found = guard.parse_knip(guard.run_knip(frontend, production=True, sync=False))
    assert found == {TEST_ONLY: 1}
