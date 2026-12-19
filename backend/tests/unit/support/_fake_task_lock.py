"""A stand-in for ``task_lock_manager.acquire_lock`` that never reaches Redis."""

from __future__ import annotations

from contextlib import contextmanager

import pytest

from app.utils.task_lock import task_lock_manager


def install_task_lock(monkeypatch: pytest.MonkeyPatch, *, acquired: bool = True) -> list[str]:
    """Make every ``acquire_lock`` yield ``acquired``; returns the lock keys asked for."""
    keys: list[str] = []

    @contextmanager
    def fake(key: str, *args: object, **kwargs: object):
        keys.append(key)
        yield acquired

    monkeypatch.setattr(task_lock_manager, "acquire_lock", fake)
    return keys
