"""The three live sweep Celery shells (``app/tasks/live/live_sweeper.py``).

What each sweep does is covered where it lives (``test_live_sweeper.py`` and the service
modules). These tests cover what the shell adds: the setting it reads, what it passes on, and the
report it returns for Celery's result backend. The services are recorders, so no database is used.
"""

from __future__ import annotations

import contextlib
import logging
from datetime import UTC
from typing import Any

import pytest

import app.core.constants.live as live_constants
from app.services.live import archive_orphans
from app.services.live import assembly_redispatch
from app.services.live import sweeper
from app.tasks.live import live_sweeper


@pytest.fixture
def no_db(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextlib.contextmanager
    def scope():
        yield object()

    monkeypatch.setattr(live_sweeper, "session_scope", scope)


@pytest.mark.unit
def test_session_sweep_passes_the_abandon_setting_and_returns_the_report(
    monkeypatch: pytest.MonkeyPatch, no_db: None
) -> None:
    seen: dict[str, Any] = {}

    def fake_setting(_db: object, key: str, default: int) -> int:
        seen["setting"] = (key, default)
        return 4321

    def fake_sweep(*args: Any, **kwargs: Any) -> sweeper.SweepReport:
        seen["kwargs"] = kwargs
        return sweeper.SweepReport(discarded=2, abandoned=3, failed=0)

    monkeypatch.setattr(live_sweeper, "get_setting_int", fake_setting)
    monkeypatch.setattr(live_sweeper.sweeper, "sweep", fake_sweep)

    result = live_sweeper.sweep_live_sessions.run()

    assert result == {"discarded": 2, "abandoned": 3, "failed": 0}
    assert seen["setting"] == (
        live_constants.LIVE_ABANDON_AFTER_S_KEY,
        live_constants.DEFAULT_LIVE_ABANDON_AFTER_S,
    )
    assert seen["kwargs"]["abandon_after_s"] == 4321
    assert seen["kwargs"]["now"].tzinfo is UTC


@pytest.mark.unit
def test_session_sweep_warns_when_a_session_failed(
    monkeypatch: pytest.MonkeyPatch, no_db: None, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(live_sweeper, "get_setting_int", lambda *_a, **_k: 1)
    monkeypatch.setattr(
        live_sweeper.sweeper, "sweep", lambda *_a, **_k: sweeper.SweepReport(failed=2)
    )

    with caplog.at_level(logging.WARNING, logger=live_sweeper.logger.name):
        result = live_sweeper.sweep_live_sessions.run()

    assert result["failed"] == 2
    assert "2 session(s) failed" in caplog.text


@pytest.mark.unit
def test_orphan_archive_sweep_returns_the_report(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        live_sweeper.archive_orphans,
        "sweep",
        lambda _scope: archive_orphans.OrphanReport(examined=7, removed=3, refused=True),
    )

    assert live_sweeper.sweep_orphan_live_archives.run() == {
        "examined": 7,
        "removed": 3,
        "refused": True,
    }


@pytest.mark.unit
def test_assembly_redispatch_queues_through_the_assemble_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_sweep(_scope: object, assemble: object, *, now: object) -> Any:
        seen["assemble"] = assemble
        seen["now"] = now
        return assembly_redispatch.RedispatchReport(examined=5, queued=4, failed=1)

    monkeypatch.setattr(live_sweeper.assembly_redispatch, "sweep", fake_sweep)

    result = live_sweeper.redispatch_live_assembly.run()

    assert result == {"examined": 5, "queued": 4, "failed": 1}
    assert seen["assemble"] is live_sweeper.PORTS.assemble
    assert seen["now"].tzinfo is UTC
