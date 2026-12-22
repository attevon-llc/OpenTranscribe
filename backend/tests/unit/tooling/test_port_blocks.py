"""scripts/lib/port_blocks.py: one registry of port offsets for parallel stacks.

Parallel gate legs each own a block (an offset applied through ``--port-offset``). Two blocks must
never publish the same host port, for any port variable any overlay can publish, and a block whose
ports are already bound on the host must be refused before a stack starts on it.
"""

from __future__ import annotations

import errno
import importlib.util
import re
import socket
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
_SCRIPT = REPO_ROOT / "scripts" / "lib" / "port_blocks.py"
_spec = importlib.util.spec_from_file_location("port_blocks", _SCRIPT)
assert _spec is not None and _spec.loader is not None
port_blocks = importlib.util.module_from_spec(_spec)
sys.modules["port_blocks"] = port_blocks
_spec.loader.exec_module(port_blocks)


def test_the_registry_has_the_planned_blocks_at_the_planned_offsets() -> None:
    blocks = port_blocks.BLOCKS
    assert blocks["stock"] == 0
    assert blocks["visual"] == 100
    assert blocks["check"] == 300
    assert [blocks[f"test-{n}"] for n in (1, 2, 3, 4)] == [400, 500, 600, 700]
    assert [blocks[b] for b in ("smoke-b", "smoke-c", "smoke-d")] == [800, 900, 1000]
    assert blocks["pki"] == 1600
    assert blocks["smoke-e"] == 11500
    assert blocks["speed"] == 11600


def test_every_port_variable_of_every_overlay_is_read_from_the_launchers() -> None:
    names = {name for name, _ in port_blocks.stock_port_vars(REPO_ROOT)}
    # Core stack, an aux overlay, the prod nginx overlay and the embeddings slots.
    assert {"FRONTEND_PORT", "POSTGRES_PORT", "KEYCLOAK_PORT", "NGINX_HTTPS_PORT"} <= names
    assert "EMBEDDINGS_A_PORT" in names


def test_no_two_blocks_publish_the_same_host_port_for_any_variable() -> None:
    assert port_blocks.overlaps(REPO_ROOT) == []


def test_a_planted_block_that_collides_is_reported() -> None:
    # 5174 (BACKEND_PORT) + 0 == 5173 (FRONTEND_PORT) + 1: offsets 0 and 1 overlap across variables.
    found = port_blocks.overlaps(REPO_ROOT, {"stock": 0, "next-door": 1})
    assert found
    assert any("5174" in line for line in found)


def test_an_equal_offset_is_reported_as_a_duplicate_block() -> None:
    found = port_blocks.overlaps(REPO_ROOT, {"a": 400, "b": 400})
    assert any("same offset" in line for line in found)


def test_ports_of_a_block_are_the_stock_ports_plus_its_offset() -> None:
    ports = dict(port_blocks.block_ports(REPO_ROOT, "test-1"))
    assert ports["POSTGRES_PORT"] == 5176 + 400


def test_probe_reports_a_busy_port_and_names_it() -> None:
    held = socket.socket()
    held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    held.bind(("127.0.0.1", 0))
    held.listen(1)
    try:
        port = held.getsockname()[1]
        busy = port_blocks.busy_ports([("X_PORT", port)])
        assert busy == [("X_PORT", port)]
    finally:
        held.close()
    assert port_blocks.busy_ports([("X_PORT", port)]) == []


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--repo", str(REPO_ROOT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_offset_prints_the_offset_and_refuses_an_unknown_block() -> None:
    assert _run("offset", "test-2").stdout.strip() == "500"
    unknown = _run("offset", "nope")
    assert unknown.returncode == 2
    assert "unknown block" in unknown.stderr


def test_cli_check_passes_on_the_repo_registry() -> None:
    result = _run("check")
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("block", sorted(["stock", "check", "pki"]))
def test_every_block_port_is_a_valid_tcp_port(block: str) -> None:
    ports = [port for _, port in port_blocks.block_ports(REPO_ROOT, block)]
    assert ports
    assert all(1 <= port <= 65535 for port in ports)


def test_a_profile_gated_variable_is_not_probed() -> None:
    assert "STEP_CA_PORT" in port_blocks.profile_gated(REPO_ROOT)
    assert "FRONTEND_PORT" not in port_blocks.profile_gated(REPO_ROOT)


def test_a_denied_bind_is_not_reported_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    """EACCES (a privileged port, unprivileged probe) says nothing about the port."""

    class Denied:
        def __enter__(self) -> Denied:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def bind(self, _addr: tuple[str, int]) -> None:
            raise PermissionError(errno.EACCES, "denied")

    monkeypatch.setattr(port_blocks.socket, "socket", lambda *_a, **_k: Denied())
    assert port_blocks.busy_ports([("NGINX_HTTP_PORT", 80)]) == []


_LATER_BLOCKS = (
    "zap",
    "wizard",
    "validate",
    "docs",
    "ux",
    "llm",
    "rh-o",
    *(f"mut-{n}" for n in range(1, 11)),
)


def test_the_blocks_later_work_needs_are_registered() -> None:
    assert [b for b in _LATER_BLOCKS if b not in port_blocks.BLOCKS] == []


def test_every_block_stays_inside_the_port_range() -> None:
    top = max(port for _, port in port_blocks.stock_port_vars(REPO_ROOT))
    assert top + max(port_blocks.BLOCKS.values()) < 65536


def test_validate_deployments_holds_no_literal_port_offset() -> None:
    text = (REPO_ROOT / "scripts" / "guards" / "validate-deployments.sh").read_text(
        encoding="utf-8"
    )
    assert not re.search(r"--port-offset \d", text)
    assert "port_block_offset validate" in text


@pytest.mark.parametrize(
    ("script", "block"),
    [
        ("scripts/security/zap-baseline.sh", "zap"),
        ("scripts/test/e2e/run-e2e-first-run.sh", "wizard"),
    ],
)
def test_usage_comments_name_the_registry_not_a_literal_offset(script: str, block: str) -> None:
    text = (REPO_ROOT / script).read_text(encoding="utf-8")
    assert f"port_blocks.py offset {block}" in text
    assert not re.search(r"--port-offset \d{2,}", text)
