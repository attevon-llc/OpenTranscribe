"""The dev and e2e stack's engine has a playback slot for every parallel e2e worker.

DEFECT THIS CATCHES: the engine runs at most ``playback.max_sessions`` transcode jobs across every
viewer (default 2, sized for a small server). ``scripts/test/e2e/run-e2e.sh`` runs ``E2E_WORKERS`` (3)
pytest-xdist workers at once, each able to hold a playback session of its own, so with the default
a third concurrent viewer got ``playback_busy`` and the playback tests failed for want of a slot,
not for a defect. The dev override (loaded for every dev and ``--fresh`` stack, never for
production) therefore sets the engine's slots to the worker count; production keeps the engine's
own default.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
OVERRIDE = ROOT / "deploy/compose/dev/docker-compose.dev.yml"
RUN_E2E = ROOT / "scripts" / "test" / "e2e" / "run-e2e.sh"
ENGINE_DEFAULTS = ROOT / "engine" / "config" / "defaults.toml"
VARIABLE = "OT_ENGINE__PLAYBACK__MAX_SESSIONS"


def _dev_engine_slots() -> int:
    services = yaml.safe_load(OVERRIDE.read_text(encoding="utf-8"))["services"]
    environment = services["ot-engine"]["environment"]
    entries = (
        environment
        if isinstance(environment, list)
        else [f"{k}={v}" for k, v in environment.items()]
    )
    wanted = [e for e in entries if e.startswith(f"{VARIABLE}=")]
    assert len(wanted) == 1, f"the dev override must set {VARIABLE} exactly once"
    match = re.fullmatch(rf"{VARIABLE}=\$\{{[A-Z_]+:-(\d+)\}}", wanted[0])
    assert match, f"{wanted[0]!r}: an operator-overridable default of the form ${{NAME:-N}}"
    return int(match.group(1))


def _e2e_workers() -> int:
    match = re.search(r'^WORKERS="\$\{E2E_WORKERS:-(\d+)\}"', RUN_E2E.read_text(), re.MULTILINE)
    assert match, "run-e2e.sh no longer defaults E2E_WORKERS this way: update this test with it"
    return int(match.group(1))


def test_the_dev_engine_has_one_playback_slot_per_e2e_worker() -> None:
    assert _dev_engine_slots() == _e2e_workers()


def test_production_keeps_the_engines_own_slot_count() -> None:
    defaults = tomllib.loads(ENGINE_DEFAULTS.read_text(encoding="utf-8"))
    assert defaults["playback"]["max_sessions"] == 2
    for name in ("docker-compose.yml", "deploy/compose/docker-compose.prod.yml"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert VARIABLE not in text, f"{name} must not change the engine's slots"
