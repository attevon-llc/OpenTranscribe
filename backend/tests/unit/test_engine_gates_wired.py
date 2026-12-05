"""The engine workspace's gates are wired into hooks (plan L1-A, section 3.5).

A static scan in the style of ``test_precommit_stage_ci_parity.py``: it needs no cargo, so it
runs in the unit suite. It proves the *wiring* (a gate that exists but is called by nothing
checks nothing); the gates themselves are run by ``scripts/engine-cargo-hook.sh``.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
ENGINE = REPO_ROOT / "engine"
CONFIG = REPO_ROOT / ".pre-commit-config.yaml"
HOOK_SCRIPT = REPO_ROOT / "scripts" / "engine-cargo-hook.sh"

#: hook id -> (gate arm of the script, stage it runs at)
GATES: dict[str, tuple[str, str]] = {
    "engine-fmt": ("fmt", "pre-commit"),
    "engine-clippy": ("clippy", "pre-commit"),
    "engine-test": ("test", "pre-push"),
    "engine-doc": ("doc", "pre-push"),
    "engine-deny": ("deny", "pre-push"),
}


def _hooks() -> dict[str, dict[str, Any]]:
    config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    default_stages = config.get("default_stages") or ["pre-commit"]
    hooks: dict[str, dict[str, Any]] = {}
    for repo in config["repos"]:
        for hook in repo.get("hooks") or []:
            hooks[hook["id"]] = {"stages": default_stages, **hook}
    return hooks


def test_engine_hooks_exist_and_are_scoped() -> None:
    hooks = _hooks()
    missing = [hook_id for hook_id in GATES if hook_id not in hooks]
    assert not missing, f"engine gate hooks are missing from .pre-commit-config.yaml: {missing}"
    for hook_id, (arm, stage) in GATES.items():
        hook = hooks[hook_id]
        assert hook["files"] == "^engine/", f"{hook_id} must be scoped to ^engine/"
        assert hook["pass_filenames"] is False, f"{hook_id} must not pass file names"
        assert hook["entry"].split() == ["scripts/engine-cargo-hook.sh", arm], hook_id
        assert hook["stages"] == [stage], f"{hook_id} must run at {stage}"


def test_clippy_denies_warnings() -> None:
    clippy_arm = re.search(r"run_clippy\(\)\s*\{(.*?)\n\}", HOOK_SCRIPT.read_text(), re.S)
    assert clippy_arm, "scripts/engine-cargo-hook.sh has no run_clippy function"
    assert "-D warnings" in clippy_arm.group(1)
    assert "--all-targets" in clippy_arm.group(1)


def test_deny_has_an_explicit_licence_list_and_bans_a_second_cudarc() -> None:
    deny = tomllib.loads((ENGINE / "deny.toml").read_text(encoding="utf-8"))
    allow = deny["licenses"]["allow"]
    assert allow and all(isinstance(entry, str) for entry in allow)
    assert "*" not in allow
    bans = {entry["crate"]: entry for entry in deny["bans"]["deny"]}
    assert bans["cudarc"]["deny-multiple-versions"] is True
    assert deny["bans"]["wildcards"] == "deny"


@pytest.mark.parametrize("arm", ["fmt", "clippy", "test", "doc", "deny"])
def test_every_arm_is_dispatched_by_the_script(arm: str) -> None:
    assert re.search(rf"^\s*{arm}\)", HOOK_SCRIPT.read_text(), re.M), arm
