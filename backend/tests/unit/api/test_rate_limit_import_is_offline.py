"""Importing ``app.api.rate_limit`` must not touch the network.

The Redis reachability probe exists only to log a startup line; running it at import cost
~3 s per process whenever Redis was down (every test worker, every CLI that imports the app).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]

_IMPORT_WITH_NETWORK_FORBIDDEN = """
import socket

def _forbidden(*args, **kwargs):
    raise AssertionError("network call at import time")

socket.socket.connect = _forbidden
socket.create_connection = _forbidden
socket.getaddrinfo = _forbidden
import app.api.rate_limit  # noqa: F401
print("imported")
"""


def test_importing_the_module_performs_no_network_call() -> None:
    out = subprocess.run(
        [sys.executable, "-c", _IMPORT_WITH_NETWORK_FORBIDDEN],
        cwd=_BACKEND,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert out.returncode == 0, out.stderr[-2000:]
    assert "imported" in out.stdout


def test_reachability_probe_runs_once_on_first_use(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api import rate_limit

    calls: list[str] = []

    class _Client:
        def ping(self) -> bool:
            calls.append("ping")
            return True

    monkeypatch.setattr(rate_limit.redis, "from_url", lambda *a, **k: _Client())
    rate_limit._redis_reachable.cache_clear()
    try:
        assert rate_limit._redis_reachable() is True
        assert rate_limit._redis_reachable() is True
        assert calls == ["ping"]
    finally:
        rate_limit._redis_reachable.cache_clear()
