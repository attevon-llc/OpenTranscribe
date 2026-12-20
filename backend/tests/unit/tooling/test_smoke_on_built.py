"""scripts/test/smoke-on-built.sh: start a fresh stack, run the smoke, always destroy with --keep-images."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from tests.unit.tooling._pipeline_pkg import ROOT

SCRIPT = ROOT / "scripts/test/smoke-on-built.sh"
OFFSETS = {
    "2b": ("smoke-b", 800),
    "2c": ("smoke-c", 900),
    "2d": ("smoke-d", 1000),
    "2e": ("smoke-e", 11500),
    "llm": ("llm", 2200),
}


def _clean_env() -> dict[str, str]:
    """The caller's environment without the pipeline's own switches, with two granted cards.

    A pipeline run exports OT_* and RELEASE_* (cards, bookings); the script must see only what a test sets.
    """
    base = {k: v for k, v in os.environ.items() if not k.startswith(("OT_", "RELEASE_"))}
    return {**base, "OT_PIPELINE_GPU_CARDS": "1 2"}


def _run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SCRIPT), *args],
        cwd=ROOT,
        env={**_clean_env(), **(env or {})},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_dry_run_prints_start_smoke_and_destroy_with_the_registry_offset() -> None:
    for mode, (block, offset) in OFFSETS.items():
        out = _run(mode, "v9.9.9", "--dry-run").stdout.splitlines()
        assert len(out) == 3, out
        start, smoke, destroy = out
        mode = "prod" if block == "smoke-d" else "dev"
        assert f"start {mode} --fresh {block} --port-offset {offset} --local-images v9.9.9" in start
        assert f"--fresh {block}" in smoke
        assert destroy.endswith(f"fresh-destroy {block} --yes --keep-images")


def test_each_mode_runs_its_own_smoke_and_profile() -> None:
    assert "gpu-scale-smoke.sh" in _run("2b", "v1", "--dry-run").stdout
    assert "--gpu-scale" in _run("2b", "v1", "--dry-run").stdout
    assert "engine-smoke.sh" in _run("2c", "v1", "--dry-run").stdout
    lite = _run("2d", "v1", "--dry-run").stdout
    assert "lite-smoke.sh" in lite and "--lite" in lite
    # D-021: `start dev --lite --local-images` is refused by opentr.sh; lite runs the prod chain.
    assert " start prod " in lite and " start dev " not in lite, lite


def test_model_matrix_mode_starts_one_stack_on_the_first_granted_card() -> None:
    out = _run("2e", "v1", "--dry-run", env={"OT_PIPELINE_GPU_CARDS": "2 1"}).stdout
    start, smoke, destroy = out.splitlines()
    assert "ENGINE_GPU_DEVICE_ID=2" in start and "--gpu-scale" not in start
    assert " start dev --fresh smoke-e --port-offset 11500 --local-images v1" in start
    assert smoke.endswith("scripts/test/model-matrix-smoke.sh --fresh smoke-e")
    assert "fresh-destroy smoke-e" in destroy
    # a grant of "1 2" gives the engine card 1 only: one stack, one card (GPU 1, the 12 GB profile)
    first = _run("2e", "v1", "--dry-run", env={"OT_PIPELINE_GPU_CARDS": "1 2"}).stdout.splitlines()[
        0
    ]
    assert "ENGINE_GPU_DEVICE_ID=1" in first and "ENGINE_GPU_DEVICE_IDS" not in first
    assert _run("2e", "v1", "--dry-run", env={"OT_PIPELINE_GPU_CARDS": ""}).returncode == 4


def _fill_cache(cache: Path) -> None:
    """A cache holding every model of the matrix, at the paths the engine's defaults name."""
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location(
        "model_matrix", ROOT / "scripts/lib/model_matrix.py"
    )
    assert spec is not None and spec.loader is not None
    mm = importlib.util.module_from_spec(spec)
    sys.modules["model_matrix"] = mm
    spec.loader.exec_module(mm)
    for model in mm.MODELS:
        directory = mm.export_dir(model, cache)
        directory.mkdir(parents=True, exist_ok=True)
        for name in mm.required_files(model):
            (directory / name).write_bytes(b"x")


def _recording_opentr(tmp_path: Path) -> tuple[Path, Path]:
    log = tmp_path / "calls.log"
    fake = tmp_path / "opentr.sh"
    fake.write_text(f'#!/bin/bash\necho "$@" >> {log}\n', encoding="utf-8")
    fake.chmod(0o755)
    return fake, log


def test_model_matrix_with_nothing_provisioned_is_not_measured_and_starts_no_stack(
    tmp_path: Path,
) -> None:
    fake, log = _recording_opentr(tmp_path)
    result = _run(
        "2e",
        "v1",
        env={"OT_SMOKE_OPENTR": str(fake), "OT_MODEL_MATRIX_CACHE": str(tmp_path / "empty")},
    )
    assert result.returncode == 4, result.stdout + result.stderr
    assert "OT_ENGINE_OPTIONAL_SETS=whisper-tiny-native," in result.stdout
    assert not log.exists(), "a card was spent on a cache that holds no model of the matrix"


def test_model_matrix_with_a_card_that_has_no_profile_is_not_measured(tmp_path: Path) -> None:
    fake, log = _recording_opentr(tmp_path)
    cache = tmp_path / "cache"
    _fill_cache(cache)
    result = _run(
        "2e",
        "v1",
        env={
            "OT_SMOKE_OPENTR": str(fake),
            "OT_MODEL_MATRIX_CACHE": str(cache),
            "OT_MODEL_MATRIX_CARD_NAME": "NVIDIA GeForce RTX 3090",
        },
    )
    assert result.returncode == 4
    assert not log.exists()


def test_model_matrix_with_a_full_cache_starts_runs_and_always_destroys(tmp_path: Path) -> None:
    fake, log = _recording_opentr(tmp_path)
    cache = tmp_path / "cache"
    _fill_cache(cache)
    result = _run(
        "2e",
        "v1",
        env={
            "OT_SMOKE_OPENTR": str(fake),
            "OT_MODEL_MATRIX_CACHE": str(cache),
            "OT_MODEL_MATRIX_CARD_NAME": "NVIDIA GeForce RTX 3080 Ti",
            "COMPOSE_PROJECT_NAME": "does-not-exist",
        },
    )
    calls = log.read_text(encoding="utf-8").splitlines()
    assert calls[0].startswith("start dev --fresh smoke-e --port-offset 11500")
    assert calls[-1] == "fresh-destroy smoke-e --yes --keep-images"
    # the smoke found no stack to measure: not a pass
    assert result.returncode == 4, result.stdout + result.stderr


def test_the_granted_cards_reach_the_gpu_scale_stack() -> None:
    out = _run("2b", "v1", "--dry-run", env={"OT_PIPELINE_GPU_CARDS": "1 2"}).stdout
    assert "ENGINE_GPU_DEVICE_IDS=1,2" in out


def test_gpu_scale_on_fewer_than_two_cards_is_not_measured() -> None:
    """D-013: ``--gpu-scale`` on one card passes the smoke without testing more than one card."""
    for cards in ("1", "2 2", ""):
        got = _run("2b", "v1", "--dry-run", env={"OT_PIPELINE_GPU_CARDS": cards})
        assert got.returncode == 4, (cards, got.stdout)
        assert "not measured" in got.stderr
    assert _run("2b", "v1", "--dry-run", env={"OT_PIPELINE_GPU_CARDS": "1 2"}).returncode == 0


def test_misuse_exits_2() -> None:
    assert _run("2z", "v1").returncode == 2
    assert _run("2b").returncode == 2


def _fake_prepare(tmp_path: Path, *, code: int = 0) -> Path:
    """Stands in for isolated-prod-env.sh: prints the --dir it was given, as the real one prints its tree."""
    fake = tmp_path / "prepare.sh"
    fake.write_text(
        '#!/bin/bash\nargs="$*"\nwhile [[ $# -gt 0 ]]; do [[ "$1" == --dir ]] && dir="$2"; shift; done\n'
        f'echo "prepare $args" >> {tmp_path / "calls.log"}\n'
        f'echo SECRET > "$dir/.env"\n[[ {code} -eq 0 ]] && echo "$dir"\nexit {code}\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return fake


def _fake_opentr(tmp_path: Path) -> Path:
    fake = tmp_path / "opentr.sh"
    fake.write_text(
        f'#!/bin/bash\necho "$PWD :: $@" >> {tmp_path / "calls.log"}\n', encoding="utf-8"
    )
    fake.chmod(0o755)
    return fake


def test_a_failing_smoke_still_destroys_and_its_code_is_returned(tmp_path: Path) -> None:
    fake = _fake_opentr(tmp_path)
    # a smoke that fails with 4 is stood in for by a lite-smoke that cannot find any stack
    result = _run(
        "2d",
        "v1",
        env={
            "OT_SMOKE_OPENTR": str(fake),
            "OT_SMOKE_PREPARE": str(_fake_prepare(tmp_path)),
            "COMPOSE_PROJECT_NAME": "does-not-exist",
        },
    )
    calls = (tmp_path / "calls.log").read_text(encoding="utf-8").splitlines()
    starts = [c for c in calls if " :: start prod --fresh smoke-d" in c]
    assert len(starts) == 1, calls
    assert calls[-1].endswith(" :: fresh-destroy smoke-d --yes --keep-images")
    assert result.returncode != 0


def test_2d_starts_from_an_isolated_tree_with_its_own_env_and_removes_it(tmp_path: Path) -> None:
    """The hardened backend reads secrets only from the tree's .env; the tree must not outlive the run."""
    _run(
        "2d",
        "v1",
        env={
            "OT_SMOKE_OPENTR": str(_fake_opentr(tmp_path)),
            "OT_SMOKE_PREPARE": str(_fake_prepare(tmp_path)),
            "COMPOSE_PROJECT_NAME": "does-not-exist",
        },
    )
    calls = (tmp_path / "calls.log").read_text(encoding="utf-8").splitlines()
    prepare = next(c for c in calls if c.startswith("prepare "))
    assert "prepare lite --name smoke-d --dir " in prepare
    tree = Path(prepare.split("--dir ", 1)[1])
    assert tree.is_relative_to(ROOT / ".claude/tmp"), tree
    start = next(c for c in calls if " :: start prod" in c)
    destroy = next(c for c in calls if " :: fresh-destroy" in c)
    # every opentr call runs in the tree, not the checkout carrying the operator's .env
    assert start.startswith(f"{tree} :: ") and destroy.startswith(f"{tree} :: ")
    assert not tree.exists(), "the tree with the generated secrets is left behind"


def test_a_tree_that_cannot_be_prepared_stops_before_any_start(tmp_path: Path) -> None:
    """Must fail: with no prepared tree the start would fall back to the operator's .env."""
    result = _run(
        "2d",
        "v1",
        env={
            "OT_SMOKE_OPENTR": str(_fake_opentr(tmp_path)),
            "OT_SMOKE_PREPARE": str(_fake_prepare(tmp_path, code=3)),
        },
    )
    assert result.returncode == 3, result.stderr
    calls = (tmp_path / "calls.log").read_text(encoding="utf-8")
    assert "start" not in calls and "fresh-destroy" not in calls


def test_only_the_prod_chain_prepares_a_tree_and_the_dry_run_prints_no_secret() -> None:
    lite = _run("2d", "v1", "--dry-run")
    assert "isolated-prod-env.sh prepare lite --name smoke-d" in lite.stderr
    for line in lite.stdout.splitlines():
        assert not any(k in line for k in ("PASSWORD", "SECRET", "KEY=")), line
    for mode in ("2b", "2c"):
        assert "isolated tree" not in _run(mode, "v1", "--dry-run").stderr


def test_llm_mode_starts_the_llm_overlay_on_two_cards() -> None:
    out = _run("llm", "v1", "--dry-run", env={"OT_PIPELINE_GPU_CARDS": "1 2"}).stdout
    start = out.splitlines()[0]
    assert "--with-llm-test" in start
    assert "ENGINE_GPU_DEVICE_ID=1" in start and "LLM_TEST_GPU_DEVICE_ID=2" in start
    assert "test_full_pipeline_smoke.py" in out
    assert _run("llm", "v1", env={"OT_PIPELINE_GPU_CARDS": "1"}).returncode == 4


def test_each_engine_takes_the_budget_of_its_own_card(tmp_path: Path) -> None:
    """2026-12-20: an inherited budget was over GPU 1's total or under GPU 2's need (2b failed).

    The stack starts without OT_ENGINE__GPU__VRAM_BUDGET_MB, so each engine (two cards in 2b)
    takes its card's profile budget.
    """
    log = tmp_path / "budget.log"
    opentr = tmp_path / "opentr.sh"
    opentr.write_text(
        f'#!/bin/bash\necho "$1 ${{OT_ENGINE__GPU__VRAM_BUDGET_MB-unset}}" >> {log}\n',
        encoding="utf-8",
    )
    opentr.chmod(0o755)
    e2e = tmp_path / "e2e.sh"
    e2e.write_text("#!/bin/bash\necho '== 1 passed in 1s =='\n", encoding="utf-8")
    e2e.chmod(0o755)
    env = {
        "OT_SMOKE_OPENTR": str(opentr),
        "OT_SMOKE_E2E": str(e2e),
        "OT_ENGINE__GPU__VRAM_BUDGET_MB": "11264",
    }
    assert _run("llm", "v1", env=env).returncode == 0
    assert log.read_text(encoding="utf-8").splitlines()[0] == "start unset"


def _llm_run(tmp_path: Path, pytest_output: str, code: int) -> subprocess.CompletedProcess[str]:
    opentr = tmp_path / "opentr.sh"
    opentr.write_text("#!/bin/bash\n", encoding="utf-8")
    opentr.chmod(0o755)
    e2e = tmp_path / "e2e.sh"
    e2e.write_text(f"#!/bin/bash\necho '{pytest_output}'\nexit {code}\n", encoding="utf-8")
    e2e.chmod(0o755)
    return _run("llm", "v1", env={"OT_SMOKE_OPENTR": str(opentr), "OT_SMOKE_E2E": str(e2e)})


def test_llm_mode_a_skipped_smoke_is_not_measured(tmp_path: Path) -> None:
    assert _llm_run(tmp_path, "== 1 skipped in 0.5s ==", 0).returncode == 4
    assert _llm_run(tmp_path, "== no tests ran in 0.1s ==", 0).returncode == 4


def test_llm_mode_a_passing_smoke_passes_and_a_failure_keeps_its_code(tmp_path: Path) -> None:
    assert _llm_run(tmp_path, "== 1 passed in 90s ==", 0).returncode == 0
    assert _llm_run(tmp_path, "== 1 failed in 90s ==", 1).returncode == 1
