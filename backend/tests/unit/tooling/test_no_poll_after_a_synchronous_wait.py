"""No fixed sleep or poll loop right after a call that already waited for the same thing.

``docker compose up --wait`` returns only once every service is healthy (Compose ``up``
reference), and ``compose stop|down`` returns once the containers are stopped, which releases
their published ports. A poll after either adds minutes and proves nothing new; a check right
after it states the result instead. Sites named by the pipeline review:

* ``opentr.sh reset``: ``wait_for_backend_health`` (a 60 s ``ps | grep (healthy)`` loop) after
  ``up --wait``; now the same ``verify_stack_health`` the ``start`` path runs (#962 race).
* ``test-matrix.sh``: 30x2 s port polls after a synchronous ``opentr.sh stop`` / ``--cleanup``.
* ``isolated-prod-env.sh run pki``: a 10-minute curl/sleep loop on the mTLS port after ``start``.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.unit.tooling._opentr_source import opentr_text

REPO = Path(__file__).resolve().parents[4]


def _text(path: str) -> str:
    """A script's text; ``opentr.sh`` comes with the ``scripts/cli`` modules it sources."""
    return opentr_text() if path == "opentr.sh" else (REPO / path).read_text(encoding="utf-8")


def _live(path: str) -> str:
    text = _text(path)
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))


def _function(path: str, name: str) -> str:
    text = _text(path)
    match = re.search(rf"^{name}\(\) \{{.*?^\}}\n", text, re.M | re.S)
    assert match, f"{name} not found in {path}"
    return match.group(0)


def test_reset_checks_the_stack_once_after_up_wait() -> None:
    body = _function("opentr.sh", "reset_and_init")
    assert "up -d --wait" in body
    assert 'verify_stack_health "$COMPOSE_FILES"' in body
    assert "wait_for_backend_health" not in _live("opentr.sh") + _live("scripts/lib/common.sh")


def test_matrix_does_not_poll_ports_after_a_synchronous_stop() -> None:
    live = _live("scripts/test/test-matrix.sh")
    assert not re.search(r"service_reachable localhost 5174 \|\| break", live)


def test_isolated_prod_env_probes_the_mtls_port_once() -> None:
    live = _live("scripts/release-tests/isolated-prod-env.sh")
    assert "until curl" not in live
    assert re.search(r'curl -sk --max-time 10 "https://localhost:\$\{PORT\}/"', live)
