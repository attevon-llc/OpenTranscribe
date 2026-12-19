"""Shared lockout isolation: pin the tunables and reset the module singletons.

Not autouse: only the lockout suites ask for these, through
``pytestmark = pytest.mark.usefixtures("lockout_settings", "reset_module_state")``.
"""

from __future__ import annotations

import pytest

from app.auth import lockout
from app.auth import lockout_store
from app.core.config import settings


@pytest.fixture
def lockout_settings(monkeypatch):
    """Pin lockout tunables so dev/CI env overrides cannot change the expectations."""
    monkeypatch.setattr(settings, "ACCOUNT_LOCKOUT_ENABLED", True)
    monkeypatch.setattr(settings, "ACCOUNT_LOCKOUT_THRESHOLD", 3)
    monkeypatch.setattr(settings, "ACCOUNT_LOCKOUT_DURATION_MINUTES", 15)
    monkeypatch.setattr(settings, "ACCOUNT_LOCKOUT_MAX_DURATION_MINUTES", 1440)
    monkeypatch.setattr(settings, "ACCOUNT_LOCKOUT_PROGRESSIVE", True)


@pytest.fixture
def reset_module_state(monkeypatch):
    """Clear the module singletons so each test starts on a known store."""
    monkeypatch.setattr(lockout_store, "_redis_client", None)
    monkeypatch.setattr(lockout_store, "_in_memory_store", None)
    monkeypatch.setattr(lockout_store, "_store_initialized", False)
    monkeypatch.setattr(lockout, "_cas_script", None)
    monkeypatch.setattr(lockout, "_cas_script_client", None)
    # issue #810: a fixture that set only five cached globals missed `_last_redis_probe`, so
    # monkeypatch (which only restores what it itself set) left a live `time.monotonic()`
    # reading behind for whichever test reached `_get_store()` next.
    monkeypatch.setattr(lockout_store, "_last_redis_probe", 0.0)
