"""The auth overlays must never turn OIDC on without a client (v0.8.0 T1).

``run-dev-tests.sh`` used to force ``auth_config.oidc_enabled=true`` whenever the Keycloak
overlay was in play. With no OIDC client configured that is a broken login page: the SSO
button renders and ``/api/auth/oidc/login`` answers ``client_id=&redirect_uri=``, which failed
the OIDC login tests deterministically on a fresh stack. The client is provisioned by
``test_ldap_oidc.py`` itself, so the overlay layer only snapshots ``oidc_enabled`` and puts it
back at teardown. LDAP keeps its forced flag.

``reconcile_auth_config`` and its two maps are pulled out of the library by ``sed`` and run with
a stub auth-config CLI, the same way ``test_dev_test_overlay_start_stays_fresh.py`` runs
``start_stack_or_die``: nothing is sourced, so no docker lookup or EXIT trap is armed.
"""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

import pytest

LIB = Path(__file__).resolve().parents[3] / "scripts" / "lib" / "dev-test-overlays.sh"


def _reconcile(tmp_path: Path, needed: str, stored: str) -> tuple[list[str], str]:
    """Run reconcile_auth_config for ``needed`` overlays; every key reads ``stored``."""
    cli_log = tmp_path / "cli.log"
    cli = tmp_path / "auth-config-cli"
    cli.write_text(
        f'#!/usr/bin/env bash\necho "$@" >> "{cli_log}"\n'
        f'[ "$1" = get ] && echo "{stored}"\nexit 0\n',
        encoding="utf-8",
    )
    cli.chmod(0o755)
    script = textwrap.dedent(
        f"""
        set -uo pipefail
        eval "$(sed -n '/^declare -A OVERLAY_AUTH_KEY=(/,/^)/p' '{LIB}')"
        eval "$(sed -n '/^declare -A OVERLAY_RESTORE_KEY=(/,/^)/p' '{LIB}')"
        eval "$(sed -n '/^reconcile_auth_config()/,/^}}/p' '{LIB}')"
        RED=; YELLOW=; NC=; EXIT_PRECONDITION=3
        VENV_PY=env
        AUTH_CONFIG_CLI='{cli}'
        declare -A AUTH_PRIOR_VALUE=() AUTH_KEYS_TOUCHED=()
        OVERLAYS_NEEDED=({needed})
        reconcile_auth_config
        for k in "${{!AUTH_KEYS_TOUCHED[@]}}"; do echo "restore $k=${{AUTH_PRIOR_VALUE[$k]}}"; done
        """
    )
    result = subprocess.run(  # fixed argv, stub CLI  # nosec B603 B607
        ["bash", "-c", script],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    calls = cli_log.read_text(encoding="utf-8").splitlines() if cli_log.exists() else []
    return calls, result.stdout


@pytest.mark.unit
def test_the_keycloak_overlay_never_forces_oidc_on(tmp_path: Path) -> None:
    calls, restores = _reconcile(tmp_path, "keycloak-test", stored="false")

    assert "get oidc_enabled" in calls
    assert not [c for c in calls if c.startswith("set ")], calls
    # Whatever test_ldap_oidc.py's own configuration step turns on is put back at teardown.
    assert "restore oidc_enabled=false" in restores


@pytest.mark.unit
def test_the_ldap_overlay_still_forces_ldap_on(tmp_path: Path) -> None:
    calls, restores = _reconcile(tmp_path, "keycloak-test ldap-test", stored="false")

    assert "set ldap_enabled true" in calls
    assert "set oidc_enabled true" not in calls
    assert "restore ldap_enabled=false" in restores
