"""`run-auth-e2e.sh` starts its identity providers with the caller's image flags.

The release `test` stage starts its fresh stack with `--local-images <version>` and exports
`OT_GATE_START_FLAGS`; every `opentr.sh start dev` the gate causes must pass the same flags, or it
falls back to `--build` and swaps the built legs for dev builds while the auth e2e runs. The
overlay library honours it (`start_stack_or_die`); this pins the same for run-auth-e2e.sh's own
start, extracted from its `# BEGIN idp-start-call` block and run against a stub `opentr.sh`.
"""

from __future__ import annotations

import re
import stat
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / "scripts" / "test" / "run-auth-e2e.sh"


def _start(tmp_path: Path, gate_flags: str | None) -> str:
    block = re.search(
        r"# BEGIN idp-start-call\n(.*?)\n\s*# END idp-start-call", SCRIPT.read_text(), re.S
    )
    assert block, "the idp-start-call block is missing from run-auth-e2e.sh"
    calls = tmp_path / "calls.log"
    opentr = tmp_path / "opentr.sh"
    opentr.write_text(f'#!/bin/bash\necho "$*" >> "{calls}"\n', encoding="utf-8")
    opentr.chmod(opentr.stat().st_mode | stat.S_IEXEC)
    env_line = "" if gate_flags is None else f'export OT_GATE_START_FLAGS="{gate_flags}"'
    snippet = f"""
set -euo pipefail
unset OT_GATE_START_FLAGS
{env_line}
log_err() {{ echo "ERR: $*" >&2; }}
PROJECT_ROOT="{tmp_path}"
FRESH_ARGS=(--fresh rel-x)
idp_flags=(--with-ldap-test --with-keycloak-test)
start() {{
{block.group(1)}
}}
start
"""
    proc = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return calls.read_text(encoding="utf-8").strip()


def test_the_idp_start_passes_the_gates_image_flags(tmp_path: Path) -> None:
    assert _start(tmp_path, "--local-images v9.9.9") == (
        "start dev --fresh rel-x --local-images v9.9.9 --with-ldap-test --with-keycloak-test"
    )


def test_without_gate_flags_the_start_is_unchanged(tmp_path: Path) -> None:
    """CONTROL: a dev run (no OT_GATE_START_FLAGS) starts the overlays as before."""
    assert _start(tmp_path, None) == "start dev --fresh rel-x --with-ldap-test --with-keycloak-test"
