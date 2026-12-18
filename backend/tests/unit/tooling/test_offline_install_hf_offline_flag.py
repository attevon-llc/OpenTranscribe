"""The offline installs must run with ``HF_HUB_OFFLINE`` on.

``.env.example`` used to ship the key active (``HF_HUB_OFFLINE=0``) and both installers flipped it
with a sed that, for a while, matched nothing, so installs kept ``0`` while printing "Offline mode
enabled". The short template (plan 04 ENV-3) no longer carries the key at all, so the switch lives
in ``deploy/compose/docker-compose.offline.yml``, and the installers edit nothing.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
OVERLAY = REPO_ROOT / "deploy" / "compose" / "docker-compose.offline.yml"
SCRIPTS = [
    REPO_ROOT / "scripts" / "ops" / "install-offline-package.sh",
    REPO_ROOT / "scripts" / "build" / "build-windows-installer.sh",
]
SED_RE = re.compile(r'sed -i "(s\|[^"\n]*HF_HUB_OFFLINE[^"\n]*)"')


def test_the_offline_overlay_turns_hf_hub_offline_on() -> None:
    """Every offline install runs with ``HF_HUB_OFFLINE=1``: the offline compose overlay sets it
    on the model-using services, so it no longer depends on a template line the installers edit
    (plan 04 ENV-3 cut ``HF_HUB_OFFLINE`` from the short ``.env.example``)."""
    services = yaml.safe_load(OVERLAY.read_text())["services"]
    on = sorted(
        name
        for name, svc in services.items()
        if "HF_HUB_OFFLINE=1" in (svc.get("environment") or [])
        or (
            isinstance(svc.get("environment"), dict)
            and svc["environment"].get("HF_HUB_OFFLINE") == "1"
        )
    )
    assert "backend" in on, on
    assert len(on) >= 5, on


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_installers_no_longer_edit_hf_hub_offline(script: Path) -> None:
    """A sed on a line the short template does not carry would silently match nothing."""
    assert not SED_RE.search(script.read_text()), f"{script.name} still seds HF_HUB_OFFLINE"


def test_installer_banner_does_not_demand_a_token() -> None:
    text = (REPO_ROOT / "scripts" / "ops" / "install-offline-package.sh").read_text()
    assert "REQUIRED: Set your HUGGINGFACE_TOKEN" not in text


def test_offline_wrapper_does_not_warn_about_a_missing_token() -> None:
    text = (REPO_ROOT / "scripts" / "ops" / "opentr-offline.sh").read_text()
    assert 'print_warning "HUGGINGFACE_TOKEN is not set' not in text
