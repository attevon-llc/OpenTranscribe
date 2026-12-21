"""Per-hook pipeline legs partition exactly what test-matrix legs 1.1 and 1.1b run (lane P3).

Leg 1.1 is ``SKIP=$SUPERSEDED_COMMIT_HOOKS safe-precommit.sh run --all-files`` and leg 1.1b is
``SKIP=$ENGINE_GATE_HOOKS safe-precommit.sh run --all-files --hook-stage pre-push``; both skip
lists are read from ``.github/workflows/pre-commit.yml`` by ``test-matrix.sh``. The pipeline
shards those two runs into one leg per hook id (``pre-commit run <hook-id>``, documented at
https://pre-commit.com/#pre-commit-run and the stage rules at
https://pre-commit.com/#confining-hooks-to-run-at-certain-stages). The proof here is a
partition: the legs plus the skipped ids are exactly the hooks pre-commit itself would select
for the stage, with nothing twice and nothing missing.

The oracle is pre-commit's own loader (``all_hooks``), not the YAML reader under test.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from tests.unit.tooling._pipeline_pkg import load
from tests.unit.tooling._pipeline_pkg import write_table

REPO_ROOT = Path(__file__).resolve().parents[4]
HOOKS_PY = REPO_ROOT / "scripts" / "pipeline" / "hooks.py"
CONFIG = REPO_ROOT / ".pre-commit-config.yaml"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "pre-commit.yml"
TEST_MATRIX = REPO_ROOT / "scripts" / "test" / "test-matrix.sh"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("pipeline_hooks", HOOKS_PY)
    assert spec and spec.loader, HOOKS_PY
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def hooks() -> ModuleType:
    return _load()


def _workflow_list(name: str) -> set[str]:
    """Read ``  NAME: a,b`` the way test-matrix.sh's sed does."""
    match = re.search(rf"^  {name}: (.*)$", WORKFLOW.read_text(), re.MULTILINE)
    assert match, name
    return {item for item in match.group(1).split(",") if item}


def _oracle_ids(stage: str) -> set[str]:
    """Hook ids pre-commit itself selects for ``stage`` (its loader; clones into its store if needed).

    The tests that call this carry ``host_venv_only``: the gate image deliberately has no
    ``pre-commit`` package, and the loader clones every hook repository into the user's store,
    which a container run of the gate has neither the network nor the cache for. The host venv
    and CI keep running them.
    """
    from pre_commit.clientlib import load_config
    from pre_commit.repository import all_hooks
    from pre_commit.store import Store

    config = load_config(str(CONFIG))
    store = Store()
    return {h.id for h in all_hooks(config, store) if stage in h.stages}


@pytest.mark.host_venv_only
def test_commit_legs_partition_leg_1_1(hooks: ModuleType) -> None:
    legs = {leg.hook_id for leg in hooks.hook_legs(stage="pre-commit")}
    skipped = _workflow_list("SUPERSEDED_COMMIT_HOOKS")
    oracle = _oracle_ids("pre-commit")
    assert legs == oracle - skipped
    assert not legs & skipped
    assert skipped <= oracle, "a SKIP id that no commit-stage hook has would hide a rename"


@pytest.mark.host_venv_only
def test_push_legs_partition_leg_1_1b_and_exclude_engine_hooks(hooks: ModuleType) -> None:
    legs = {leg.hook_id for leg in hooks.hook_legs(stage="pre-push")}
    engine = _workflow_list("ENGINE_GATE_HOOKS")
    chart = _workflow_list("CHART_GATE_HOOKS")
    oracle = _oracle_ids("pre-push")
    assert legs == oracle - engine - chart
    assert not legs & engine
    assert not {i for i in legs if i.startswith("engine-")}


@pytest.mark.host_venv_only
def test_the_chart_gate_runs_once_in_leg_1_11_not_again_as_a_push_shard(hooks: ModuleType) -> None:
    """D-016: hook helm-static runs deploy/helm/tests/static.sh, which leg 1.11 already runs."""
    legs = {leg.hook_id for leg in hooks.hook_legs(stage="pre-push")}
    assert "helm-static" in _oracle_ids("pre-push"), "the control: helm-static is a push hook"
    assert "helm-static" in _workflow_list("CHART_GATE_HOOKS")
    assert "helm-static" not in legs
    text = TEST_MATRIX.read_text()
    assert (
        "SKIP=\\$OT_ENGINE_GATE_HOOKS,\\$OT_CHART_GATE_HOOKS scripts/dev/safe-precommit.sh" in text
    )
    assert '"1.11|1|helm chart static checks|deploy/helm/tests/static.sh|standard"' in text


def test_skip_sources_are_the_ones_test_matrix_reads(hooks: ModuleType) -> None:
    text = TEST_MATRIX.read_text()
    assert "s/^  SUPERSEDED_COMMIT_HOOKS: //p" in text
    assert "s/^  ENGINE_GATE_HOOKS: //p" in text
    assert "s/^  CHART_GATE_HOOKS: //p" in text
    assert hooks.skip_hooks("pre-commit") == _workflow_list("SUPERSEDED_COMMIT_HOOKS")
    assert hooks.skip_hooks("pre-push") == _workflow_list("ENGINE_GATE_HOOKS") | _workflow_list(
        "CHART_GATE_HOOKS"
    )


def test_leg_ids_and_commands_are_unique_and_stage_correct(hooks: ModuleType) -> None:
    legs = hooks.hook_legs()
    assert len({leg.leg_id for leg in legs}) == len(legs)
    assert len({tuple(leg.argv) for leg in legs}) == len(legs)
    for leg in legs:
        assert (
            leg.leg_id == f"hooks-{'commit' if leg.stage == 'pre-commit' else 'push'}:{leg.hook_id}"
        )
        assert leg.argv.count("--all-files") == 1
        assert leg.hook_id in leg.argv
        assert ("--hook-stage" in leg.argv) == (leg.stage == "pre-push")
        assert leg.cpu >= 1


def test_each_leg_runs_one_hook_through_the_guarded_entry(hooks: ModuleType) -> None:
    leg = next(x for x in hooks.hook_legs(stage="pre-push") if x.hook_id == "frontend-build")
    assert leg.argv[-4:] == ["frontend-build", "--all-files", "--hook-stage", "pre-push"]
    assert "scripts/dev/safe-precommit.sh" in leg.argv
    assert leg.cpu > 2 and leg.expected_s > 100


def test_planted_config_changes_the_partition(hooks: ModuleType, tmp_path: Path) -> None:
    config = tmp_path / "cfg.yaml"
    config.write_text(
        "default_stages: [pre-commit]\n"
        "repos:\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      - {id: a, name: a, entry: 'true', language: system}\n"
        "      - {id: b, name: b, entry: 'true', language: system, stages: [pre-push]}\n"
        "      - {id: both, name: both, entry: 'true', language: system, stages: [pre-commit, pre-push]}\n"
        "      - {id: both, name: both2, entry: 'true', language: system, stages: [pre-push]}\n"
        "      - {id: engine-x, name: e, entry: 'true', language: system, stages: [pre-push]}\n"
        "      - {id: sup, name: s, entry: 'true', language: system}\n"
    )
    workflow = tmp_path / "wf.yml"
    workflow.write_text(
        "env:\n  SUPERSEDED_COMMIT_HOOKS: sup\n  ENGINE_GATE_HOOKS: engine-x\n"
        "  CHART_GATE_HOOKS: chart-x\n"
    )
    legs = hooks.hook_legs(config_path=config, workflow_path=workflow)
    assert sorted(x.leg_id for x in legs) == [
        "hooks-commit:a",
        "hooks-commit:both",
        "hooks-push:b",
        "hooks-push:both",
    ]


def test_missing_skip_list_is_an_error(hooks: ModuleType, tmp_path: Path) -> None:
    workflow = tmp_path / "wf.yml"
    workflow.write_text("env:\n  SUPERSEDED_COMMIT_HOOKS: x\n")
    with pytest.raises(ValueError, match="ENGINE_GATE_HOOKS"):
        hooks.skip_hooks("pre-push", workflow_path=workflow)


def test_cli_lists_the_same_legs_as_json(hooks: ModuleType) -> None:
    out = subprocess.run(
        [sys.executable, "-I", str(HOOKS_PY), "list", "--json"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    rows = json.loads(out)
    assert [r["id"] for r in rows] == [leg.leg_id for leg in hooks.hook_legs()]
    assert all(r["command"][0] for r in rows)


# ── speed-up plan item 4: the cost table matches what the hooks measured ──────────────────────


def test_every_heavy_entry_names_a_hook_that_runs_at_that_stage(hooks: ModuleType) -> None:
    """A renamed or removed hook must not leave a stale row that gives it nothing."""
    assert len(hooks.HEAVY) >= 5, "the control: the table is not empty"
    gone = [k for k in hooks.HEAVY if k[1] not in hooks.stage_hook_ids(k[0])]
    assert gone == []
    assert set(hooks.CORE_ENV) <= set(hooks.HEAVY)


@pytest.mark.parametrize(
    ("stage", "hook_id"),
    [
        ("pre-push", "frontend-build"),
        ("pre-push", "eslint-typed"),
        ("pre-commit", "shellcheck"),
        ("pre-push", "gitleaks"),
    ],
)
def test_the_measured_slow_hooks_are_not_left_on_the_cheap_default(
    hooks: ModuleType, stage: str, hook_id: str
) -> None:
    """Prep runs of 2026-12-20: each took 195-480 s and got the 2-core, 20 s default."""
    leg = next(x for x in hooks.hook_legs(stage=stage) if x.hook_id == hook_id)
    assert leg.expected_s >= 150, leg
    assert (leg.cpu, leg.expected_s) != hooks.DEFAULT_COST


def test_eslint_typed_runs_as_many_workers_as_it_holds_cores(
    hooks: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    leg = next(x for x in hooks.hook_legs(stage="pre-push") if x.hook_id == "eslint-typed")
    assert f"ESLINT_TYPED_CONCURRENCY={leg.cpu}" in leg.argv
    monkeypatch.setitem(hooks.HEAVY, ("pre-push", "eslint-typed"), (6, 400))
    wider = next(x for x in hooks.hook_legs(stage="pre-push") if x.hook_id == "eslint-typed")
    assert "ESLINT_TYPED_CONCURRENCY=6" in wider.argv, "the variable follows the leg's cores"
    other = next(x for x in hooks.hook_legs(stage="pre-push") if x.hook_id == "frontend-build")
    assert not any(a.startswith("ESLINT_TYPED_CONCURRENCY") for a in other.argv)


def test_a_second_caller_of_a_hook_takes_its_own_lock(hooks: ModuleType) -> None:
    leg = hooks.hook_legs(stage="pre-push")[0]
    assert leg.argv != leg.argv_on("pre")
    assert f"locks/pre-{leg.hook_id}.lock" in " ".join(leg.argv_on("pre"))


def test_audit_tests_is_no_longer_ranked_as_a_minutes_long_leg(hooks: ModuleType) -> None:
    """The pooled scan took it from minutes to seconds; a stale estimate starts it far too early."""
    leg = next(x for x in hooks.hook_legs(stage="pre-commit") if x.hook_id == "audit-tests")
    assert (leg.cpu, leg.expected_s <= 30) == (4, True), leg


def test_every_leg_caps_the_pooled_guards_at_the_cores_it_holds(
    hooks: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pooled guard defaults to min(8, cpus) processes (scripts/guards/_ast_scan.py)."""
    for leg in hooks.hook_legs():
        assert f"OT_AUDIT_WORKERS={leg.cpu}" in leg.argv, leg
    monkeypatch.setitem(hooks.HEAVY, ("pre-commit", "audit-tests"), (6, 9))
    wider = next(x for x in hooks.hook_legs(stage="pre-commit") if x.hook_id == "audit-tests")
    assert "OT_AUDIT_WORKERS=6" in wider.argv, "the variable follows the leg's cores"


def test_the_git_index_is_refreshed_once_before_any_leg_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A racily clean index makes every hook's `git diff` re-hash the tree, and legs that run at
    once on their own locks do not refresh it themselves (scripts/dev/safe-precommit.sh)."""
    cli, durations = load("cli"), load("durations")
    marker = tmp_path / "leg-ran"
    rows = "".join(
        f'[[leg]]\nid = "{name}"\ncommand = "{command}"\nmodes = ["check"]\n'
        "expected_s = 1\ntimeout_s = 60\n"
        for name, command in (("a", f"touch {marker}"), ("b", "true"))
    )
    table = write_table(tmp_path / "legs.toml", rows)
    seen: list[tuple[tuple[str, ...], bool]] = []
    real_git = cli._git

    def git(*args: str) -> str:
        if args[0] == "update-index":
            seen.append((args, marker.exists()))
            return ""
        return str(real_git(*args))

    monkeypatch.setattr(cli, "_git", git)
    monkeypatch.setattr(durations, "default_path", lambda repo: tmp_path / "durations.json")
    monkeypatch.setenv("OT_PIPELINE_GPU_SLOTS", "1:1")
    code = cli.main(
        ["check", "--only", "a,b", "--legs", str(table), "--out", str(tmp_path / "out")]
    )
    assert code == 0 and marker.exists(), "the control: the legs ran"
    assert seen == [(("update-index", "-q", "--refresh"), False)]
