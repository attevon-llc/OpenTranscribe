"""The Rust licence gate (``cargo deny``, ``engine/deny.toml``) agrees with the shared policy.

The Python and npm gates classify with ``scripts/lib/license_policy.py``; cargo-deny reads its own
allow list. These tests tie the two together without running cargo, which this suite's images do
not carry.
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "scripts" / "lib"))

import license_gate as gate


def _engine_licences() -> dict[str, list[str]]:
    config = tomllib.loads((ROOT / "engine" / "deny.toml").read_text("utf-8"))["licenses"]
    allowed = {"allow": list(config["allow"])}
    for exception in config.get("exceptions", []):
        allowed[f"exception {exception['crate']}"] = list(exception["allow"])
    return allowed


def test_cargo_gate_allows_nothing_the_shared_policy_denies() -> None:
    """``engine/deny.toml`` is an allow list: a crate fails unless its licence is listed.

    So the Rust gate denies what the Python and npm gates deny as long as nothing on that list
    (or in a per-crate exception) is a BLOCKER or unknown to the shared policy. The planted-crate
    run of ``cargo deny`` itself needs cargo-deny, which this suite's images do not carry; it
    belongs to the ``engine-deny`` hook.
    """
    allowed = _engine_licences()
    assert len(allowed["allow"]) >= 5, "deny.toml allow list not read; the test would be vacuous"
    judged = {
        (where, licence): gate.classify(licence)[0]
        for where, licences in allowed.items()
        for licence in licences
    }
    assert {key: cat for key, cat in judged.items() if cat in gate.FAILING} == {}
    assert gate.classify("GPL-3.0-only")[0] == "blocker"
    assert "GPL-3.0-only" not in allowed["allow"]


def test_cargo_gate_checks_licences_in_the_hook() -> None:
    """The hook runs every ``cargo deny`` check, licences included, and fails without the tool."""
    hook = (ROOT / "scripts" / "engine" / "engine-cargo-hook.sh").read_text("utf-8")
    body = hook[hook.index("run_deny() {") :].split("\n}\n", 1)[0]
    assert 'cargo deny "${global[@]}" check "${checks[@]}"' in body
    assert "exit 1" in body
