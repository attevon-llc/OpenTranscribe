"""``seed_ldap_fixture_users`` must wait for lldap's API instead of racing its start.

On a stack started seconds earlier the first ``lldap_set_password`` ran before lldap's HTTP API
(17170) listened and the gate printed "could not seed LDAP fixture passwords"; the same call a few
minutes later worked. The stub ``docker`` below is not ready for the first N healthchecks and makes
``lldap_set_password`` fail until it has become ready, like the real container.
"""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

LIB = Path(__file__).resolve().parents[4] / "scripts" / "lib" / "dev-test-overlays.sh"
SECRET = "marker-value-to-redact"


def _run(tmp_path: Path, not_ready_calls: int, timeout_s: int = 30) -> subprocess.CompletedProcess:
    records = tmp_path / "records.sh"
    records.write_text(f"#!/bin/sh\nprintf 'ADMIN\\tadm\\t{SECRET}\\nUSER\\tbob\\t{SECRET}\\n'\n")
    records.chmod(0o755)
    accounts = tmp_path / "accounts.sh"
    accounts.write_text(f'#!/bin/sh\necho "accounts $*" >> {tmp_path}/calls; echo "all present"\n')
    accounts.chmod(0o755)
    script = textwrap.dedent(
        f"""
        set -uo pipefail
        eval "$(sed -n '/^wait_for_lldap_ready()/,/^}}/p' '{LIB}')"
        eval "$(sed -n '/^seed_ldap_fixture_users()/,/^}}/p' '{LIB}')"
        YELLOW=''; RED=''; NC=''
        VENV_PY=sh; LDAP_FIXTURE_USERS_PY='{records}'; LLDAP_ACCOUNTS_PY='{accounts}'
        LDAP_SEED_READY_TIMEOUT={timeout_s}; LDAP_SEED_READY_POLL=0.05
        overlay_container_name() {{ echo lldap-stub; }}
        HC={tmp_path}/hc; echo 0 > "$HC"
        docker() {{
            if [ "$1" = port ]; then echo "0.0.0.0:27170"; return; fi
            shift 2   # exec <container>
            [ "$1" = /app/lldap_set_password ] && echo "set_password" >> {tmp_path}/calls
            if [ "$1" = /app/lldap ]; then
                n=$(($(cat "$HC") + 1)); echo "$n" > "$HC"
                [ "$n" -gt {not_ready_calls} ]; return
            fi
            if [ "$(cat "$HC")" -le {not_ready_calls} ]; then
                echo "connection refused (admin password {SECRET})" >&2; return 1
            fi
            return 0
        }}
        seed_ldap_fixture_users
        """
    )
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60, check=False
    )


def test_seeding_waits_until_lldap_answers(tmp_path: Path) -> None:
    out = _run(tmp_path, not_ready_calls=5)
    assert "seeded LDAP fixture passwords (bob)" in out.stdout + out.stderr, out.stderr
    assert "could not seed" not in out.stderr


def test_a_lldap_that_never_comes_up_reports_the_real_error_without_the_password(
    tmp_path: Path,
) -> None:
    out = _run(tmp_path, not_ready_calls=10**6, timeout_s=1)
    assert "could not seed LDAP fixture passwords" in out.stderr
    assert "connection refused" in out.stderr
    assert SECRET not in out.stdout + out.stderr


def test_the_accounts_are_created_on_the_published_port_before_any_password_is_set(
    tmp_path: Path,
) -> None:
    """LLDAP v0.6.3 answers a password registration for a missing user with 400 (wave Dec-13)."""
    out = _run(tmp_path, not_ready_calls=0)
    calls = (tmp_path / "calls").read_text().splitlines()
    assert calls[0] == "accounts http://127.0.0.1:27170", out.stderr
    assert calls[1:] == ["set_password"], "one fixture account (bob) in the stub records"
    assert "seeded LDAP fixture passwords (bob)" in out.stdout + out.stderr
