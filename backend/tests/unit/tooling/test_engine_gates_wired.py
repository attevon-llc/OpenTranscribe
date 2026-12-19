"""The engine workspace's gates are wired into hooks, CI and the image (plan L1-A, section 3.5).

A static scan in the style of ``test_precommit_stage_ci_parity.py``: it needs no cargo, so it
runs in the unit suite. It proves the *wiring* (a gate that exists but is called by nothing
checks nothing); the gates themselves are run by ``scripts/engine/engine-cargo-hook.sh``.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
ENGINE = REPO_ROOT / "engine"
CONFIG = REPO_ROOT / ".pre-commit-config.yaml"
HOOK_SCRIPT = REPO_ROOT / "scripts" / "engine" / "engine-cargo-hook.sh"
ENGINE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "engine.yml"
PRECOMMIT_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "pre-commit.yml"
DOCKERFILE = ENGINE / "Dockerfile.prod"
SPIKES_TOOLCHAIN = REPO_ROOT / "tools" / "engine-spikes" / "rust-toolchain.toml"

#: hook id -> (gate arm of the script, stage it runs at)
GATES: dict[str, tuple[str, str]] = {
    "engine-fmt": ("fmt", "pre-commit"),
    "engine-clippy": ("clippy", "pre-push"),
    "engine-test": ("test", "pre-push"),
    "engine-doc": ("doc", "pre-push"),
    "engine-deny": ("deny", "pre-push"),
    "engine-shear": ("shear", "pre-commit"),
    "engine-kernels": ("kernels", "pre-commit"),
    "engine-check": ("check", "pre-push"),
    "engine-patched": ("patched", "pre-push"),
}


def _hooks() -> dict[str, dict[str, Any]]:
    config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    default_stages = config.get("default_stages") or ["pre-commit"]
    hooks: dict[str, dict[str, Any]] = {}
    for repo in config["repos"]:
        for hook in repo.get("hooks") or []:
            hooks[hook["id"]] = {"stages": default_stages, **hook}
    return hooks


def _toolchain_channel(path: Path) -> str:
    return str(tomllib.loads(path.read_text(encoding="utf-8"))["toolchain"]["channel"])


def test_engine_hooks_exist_and_are_scoped() -> None:
    hooks = _hooks()
    missing = [hook_id for hook_id in GATES if hook_id not in hooks]
    assert not missing, f"engine gate hooks are missing from .pre-commit-config.yaml: {missing}"
    for hook_id, (arm, stage) in GATES.items():
        hook = hooks[hook_id]
        assert hook["files"] == "^engine/", f"{hook_id} must be scoped to ^engine/"
        assert hook["pass_filenames"] is False, f"{hook_id} must not pass file names"
        assert hook["entry"].split() == ["scripts/engine/engine-cargo-hook.sh", arm], hook_id
        assert hook["stages"] == [stage], f"{hook_id} must run at {stage}"


def test_clippy_denies_warnings() -> None:
    clippy_arm = re.search(r"run_clippy\(\)\s*\{(.*?)\n\}", HOOK_SCRIPT.read_text(), re.S)
    assert clippy_arm, "scripts/engine/engine-cargo-hook.sh has no run_clippy function"
    assert "-D warnings" in clippy_arm.group(1)
    assert "--all-targets" in clippy_arm.group(1)


def _arm(name: str) -> str:
    arm = re.search(rf"run_{name}\(\)\s*\{{(.*?)\n\}}", HOOK_SCRIPT.read_text(), re.S)
    assert arm, f"scripts/engine/engine-cargo-hook.sh has no run_{name} function"
    return arm.group(1)


def test_the_kernels_feature_is_tested_on_the_two_owning_crates() -> None:
    """`kernels` is off by default, so a default `cargo test` never compiles TopK or topk-bench.

    The test arm runs a second leg with the feature on, scoped to the two crates that own
    feature-gated code (so nothing else builds twice).
    """
    assert re.search(r"KERNEL_PKGS\[@\]\}\"\s+\"\$\{KERNEL_FEATURES\[@\]\}\"", _arm("test"))
    script = HOOK_SCRIPT.read_text()
    assert re.search(r"^KERNEL_PKGS=\(-p ot-engine-gpu -p ot-engine-server\)$", script, re.M)
    assert re.search(r"^KERNEL_FEATURES=\(--features ot-engine-server/kernels\)$", script, re.M)


@pytest.mark.parametrize("arm", ["clippy", "doc"])
def test_the_kernels_feature_is_linted_and_documented_through_the_feature_legs(arm: str) -> None:
    """The clippy and doc arms reach `kernels` through `each_leg`, not a dedicated crate list.

    Each arm runs the workspace once, then `each_leg <arm>_leg`; the leg function carries the
    strict flags, and a FEATURE_LEGS entry turns `ot-engine-server/kernels` on.
    """
    script = HOOK_SCRIPT.read_text()
    assert re.search(rf"^\s*each_leg {arm}_leg$", _arm(arm), re.M), arm
    legs = re.search(r"^FEATURE_LEGS=\((.*?)^\)", script, re.M | re.S)
    assert legs, "engine-cargo-hook.sh has no FEATURE_LEGS array"
    assert "ot-engine-server/kernels" in legs.group(1), "no feature leg enables kernels"
    leg_fn = re.search(rf"^{arm}_leg\(\) \{{(.*)\}}$", script, re.M)
    assert leg_fn, f"no {arm}_leg function"
    if arm == "clippy":
        assert "-D warnings" in leg_fn.group(1)
        assert "--all-targets" in leg_fn.group(1)
    else:
        assert "-D warnings" in leg_fn.group(1)


def test_toolchain_pins_agree() -> None:
    engine = _toolchain_channel(ENGINE / "rust-toolchain.toml")
    builder = re.search(r"^FROM rust:(\d+\.\d+\.\d+)", DOCKERFILE.read_text(), re.M)
    assert builder, "engine Dockerfile has no `FROM rust:<version>` builder stage"
    assert builder.group(1) == engine
    if SPIKES_TOOLCHAIN.is_file():
        assert _toolchain_channel(SPIKES_TOOLCHAIN) == engine


def test_engine_image_is_non_root_and_pinned() -> None:
    lines = DOCKERFILE.read_text(encoding="utf-8").splitlines()
    froms = [ln for ln in lines if ln.startswith("FROM ")]
    assert len(froms) > 1, "the engine image must be multi-stage"
    # `FROM scratch` and `FROM <an earlier stage>` carry no registry image to pin.
    stages: set[str] = {"scratch"}
    unpinned = []
    for ln in froms:
        words = ln.split()
        if "@sha256:" not in ln and words[1] not in stages:
            unpinned.append(ln)
        if "AS" in words:
            stages.add(words[words.index("AS") + 1])
    assert not unpinned, f"every FROM must be pinned by digest: {unpinned}"
    users = [ln.split()[1] for ln in lines if ln.startswith("USER ")]
    assert users, "the runtime stage has no USER"
    assert re.fullmatch(r"[1-9]\d*(:\d+)?", users[-1]), (
        f"last USER must be numeric non-root, got {users[-1]}"
    )
    last_user = max(i for i, ln in enumerate(lines) if ln.startswith("USER "))
    assert last_user > max(i for i, ln in enumerate(lines) if ln.startswith("FROM ")), (
        "the last USER must sit in the last stage"
    )
    for stage in ("runtime-cpu", "runtime"):
        start = next(i for i, ln in enumerate(lines) if ln.endswith(f" AS {stage}"))
        end = next(
            (i for i in range(start + 1, len(lines)) if lines[i].startswith("FROM ")), len(lines)
        )
        assert any(ln.startswith("USER ") for ln in lines[start:end]), f"{stage} has no USER"


def test_deny_has_an_explicit_licence_list_and_bans_a_second_cudarc() -> None:
    deny = tomllib.loads((ENGINE / "deny.toml").read_text(encoding="utf-8"))
    allow = deny["licenses"]["allow"]
    assert allow and all(isinstance(entry, str) for entry in allow)
    assert "*" not in allow
    bans = {entry["crate"]: entry for entry in deny["bans"]["deny"]}
    assert bans["cudarc"]["deny-multiple-versions"] is True
    assert deny["bans"]["wildcards"] == "deny"


def test_ci_runs_every_engine_gate() -> None:
    workflow = ENGINE_WORKFLOW.read_text(encoding="utf-8")
    for hook_id, (arm, _) in GATES.items():
        assert f"scripts/engine/engine-cargo-hook.sh {arm}" in workflow, (
            f"engine.yml never runs the {arm} gate ({hook_id})"
        )


def test_ci_checks_the_licence_inventory_is_current() -> None:
    workflow = ENGINE_WORKFLOW.read_text(encoding="utf-8")
    assert "cargo xtask licences --check" in workflow
    assert (ENGINE / "THIRD_PARTY_LICENSES.md").is_file()


def test_every_workflow_that_runs_cargo_deny_installs_it() -> None:
    """cargo-deny is not on the runner image; the spike hooks failed on that (pre-commit.yml)."""
    for workflow in (ENGINE_WORKFLOW, PRECOMMIT_WORKFLOW):
        assert "./.github/actions/setup-cargo-tools" in workflow.read_text(encoding="utf-8"), (
            workflow.name
        )


def test_precommit_workflow_leaves_the_engine_gates_to_engine_yml() -> None:
    """pre-commit.yml skips the engine hooks, and only because engine.yml runs every one."""
    workflow = yaml.safe_load(PRECOMMIT_WORKFLOW.read_text(encoding="utf-8"))
    skipped = set(workflow["env"]["ENGINE_GATE_HOOKS"].split(","))
    assert skipped == set(GATES), "ENGINE_GATE_HOOKS must list exactly the engine gate hooks"
    steps = {s["name"]: s for s in workflow["jobs"]["pre-commit-stage"]["steps"] if "name" in s}
    for name in ("Run pre-commit (pre-commit stage)", "Run pre-commit (pre-push stage)"):
        assert "ENGINE_GATE_HOOKS" in steps[name]["env"]["SKIP"], name


@pytest.mark.parametrize(
    "arm",
    ["fmt", "clippy", "check", "patched", "test", "doc", "deny", "shear", "kernels", "fixtures"],
)
def test_every_arm_is_dispatched_by_the_script(arm: str) -> None:
    assert re.search(rf"^\s*{arm}\)", HOOK_SCRIPT.read_text(), re.M), arm
