"""/metrics must not re-render the whole page for every scrape inside the TTL."""

from typing import Any

import pytest

from app.api.endpoints.system import metrics as m

_SESSION: Any = object()  # the stubs never touch it


@pytest.fixture
def page(monkeypatch):
    """Stub every collector refresh; ``renders`` records each full-page render."""
    monkeypatch.setattr(m, "_page", None)
    monkeypatch.setattr(m, "update_queue_depths", lambda: None)
    for name in (
        "update_transcription_lease_metrics",
        "refresh_job_metrics",
        "refresh_stuck_gauge",
    ):
        monkeypatch.setattr(m, name, lambda db: None)
    renders: list[bytes] = []

    def render() -> bytes:
        renders.append(b"x")
        return b"render-%d\n" % len(renders)

    monkeypatch.setattr(m.metrics_multiprocess, "render_all", render)
    return renders


def test_scrapes_inside_ttl_render_once(page):
    bodies = [m.metrics(_SESSION).body for _ in range(5)]

    assert bodies == [b"render-1\n"] * 5
    assert len(page) == 1


def test_scrape_after_ttl_renders_again(page, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(m.time, "monotonic", lambda: now[0])

    first = m.metrics(_SESSION).body
    now[0] += m.METRICS_PAGE_TTL_SECONDS + 1
    second = m.metrics(_SESSION).body

    assert (first, second) == (b"render-1\n", b"render-2\n")


def test_every_db_projection_shares_the_scrape_request_session(monkeypatch):
    monkeypatch.setattr(m, "_page", None)
    monkeypatch.setattr(m, "update_queue_depths", lambda: None)
    monkeypatch.setattr(m.metrics_multiprocess, "render_all", lambda: b"x")
    seen: list[tuple[str, object]] = []
    for name in (
        "update_transcription_lease_metrics",
        "refresh_job_metrics",
        "refresh_stuck_gauge",
    ):
        monkeypatch.setattr(m, name, lambda db, name=name: seen.append((name, db)))

    m.metrics(_SESSION)

    assert [name for name, _ in seen] == [
        "update_transcription_lease_metrics",
        "refresh_job_metrics",
        "refresh_stuck_gauge",
    ]
    assert all(db is _SESSION for _, db in seen)


def test_the_projections_never_open_a_session_of_their_own(monkeypatch):
    from unittest.mock import MagicMock

    from app.db import base
    from app.services.system import backup_metrics

    def refuse():
        raise AssertionError("a scrape projection opened its own session")

    monkeypatch.setattr(base, "SessionLocal", refuse)
    monkeypatch.setattr(backup_metrics, "_last_refresh_at", None)
    db = MagicMock()

    backup_metrics.refresh_job_metrics(db)

    assert len(db.method_calls) > 0, "the projections never used the session they were given"
