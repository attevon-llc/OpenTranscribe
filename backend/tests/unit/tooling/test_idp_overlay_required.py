"""The e2e IdP fixtures require a running overlay and never start one themselves (RR13 FIX6-APP).

``test_ldap_oidc.py`` used to run a bare ``docker compose -p <project> -f <overlay>.yml up -d``,
which exited 1 on a ``--fresh`` stack and bypassed ``./opentr.sh`` (root ``CLAUDE.md``). The
overlay's lifecycle belongs to whoever started the stack; the test only checks it is there.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_E2E = Path(__file__).resolve().parents[2] / "e2e"
_spec = importlib.util.spec_from_file_location("idp_overlay_under_test", _E2E / "idp_overlay.py")
assert _spec is not None and _spec.loader is not None
_overlay = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _overlay
_spec.loader.exec_module(_overlay)


def test_a_listening_overlay_passes_and_is_probed_on_localhost():
    probed: list[tuple[str, int]] = []

    def is_open(host: str, port: int) -> bool:
        probed.append((host, port))
        return True

    _overlay.require_overlay("ldap-test", port=3890, is_open=is_open, project="x")

    assert probed == [("localhost", 3890)]


def test_a_missing_overlay_fails_naming_the_fresh_stack_start_command():
    with pytest.raises(_overlay.OverlayNotRunningError) as err:
        _overlay.require_overlay(
            "keycloak-test", port=8180, is_open=lambda _h, _p: False, project="otfresh-rr13"
        )
    assert "./opentr.sh start dev --fresh rr13 --with-keycloak-test" in str(err.value)


def test_the_live_stack_start_command_has_no_fresh_flag():
    assert _overlay.start_command("ldap-test", "opentranscribe") == (
        "./opentr.sh start dev --with-ldap-test"
    )


def test_the_ldap_oidc_e2e_starts_no_process():
    source = (_E2E / "test_ldap_oidc.py").read_text(encoding="utf-8") + (
        _E2E / "idp_overlay.py"
    ).read_text(encoding="utf-8")
    assert "subprocess" not in source
