"""``handle_session_ended``: a revoked session's audio is discarded after its end is recorded
(issue #69). The engine may only ``PutObject``, so the API deletes what a revoked session wrote.
No database: the finalise step, the file lookup and the discard are recorders."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING
from typing import cast

import pytest

from app.engine_client._gen import engine_pb2 as pb
from app.internal_rpc import live_control

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.models.live_session import LiveSession

pytestmark = pytest.mark.unit

FILE = "0b2c9f64-8a5d-4f0e-9a41-6f1b2f3c4d5e"


@pytest.fixture
def events(monkeypatch) -> list[str]:
    log: list[str] = []

    def finalise(db, session, ended, ports):
        log.append("finalise")
        return True

    monkeypatch.setattr(live_control.finalise, "finalise_session", finalise)
    monkeypatch.setattr(live_control.q, "file_uuid_of", lambda db, file_id: FILE)
    monkeypatch.setattr(
        live_control.archive_recovery,
        "discard_engine_archive",
        lambda u: log.append(f"discard:{u}"),
    )
    return log


def _handle(reason: str) -> bool:
    row = cast("LiveSession", SimpleNamespace(media_file_id=1))
    return live_control.handle_session_ended(
        cast("Session", object()), row, pb.SessionEndedRequest(reason=reason)
    )


def test_a_revoked_session_is_ended_and_then_its_archive_is_discarded(events) -> None:
    assert _handle("revoked") is True
    assert events == ["finalise", f"discard:{FILE}"]


def test_a_session_that_ended_normally_keeps_its_archive(events) -> None:
    _handle("client_stop")
    assert events == ["finalise"]
