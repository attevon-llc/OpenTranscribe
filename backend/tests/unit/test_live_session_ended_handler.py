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


def _handle(reason: str, state: str = "open", **fields) -> bool:
    row = cast("LiveSession", SimpleNamespace(media_file_id=1, state=state, uuid="u-1"))
    return live_control.handle_session_ended(
        cast("Session", object()), row, pb.SessionEndedRequest(reason=reason, **fields)
    )


def test_a_revoked_session_is_ended_and_then_its_archive_is_discarded(events) -> None:
    assert _handle("revoked") is True
    assert events == ["finalise", f"discard:{FILE}"]


def test_a_session_that_ended_normally_keeps_its_archive(events) -> None:
    _handle("client_stop")
    assert events == ["finalise"]


@pytest.fixture
def unopened(monkeypatch, events: list[str]) -> list[str]:
    def discard_unopened(factory, discard, uuid) -> bool:
        events.append(f"discard_unopened:{uuid}")
        return True

    monkeypatch.setattr(live_control.sweeper, "discard_unopened", discard_unopened)
    return events


def test_a_session_the_engine_refused_before_it_opened_is_discarded_at_once(unopened) -> None:
    """The engine reports a refusal (engine_language, busy) with no recording and no text; the
    row would otherwise hold the user's session cap until the ``minted`` sweep."""
    assert _handle("client_lost", state="minted") is True
    assert unopened == ["discard_unopened:u-1"]


def test_a_minted_session_with_a_recording_or_text_is_finalised_not_discarded(unopened) -> None:
    _handle("client_stop", state="minted", archive_layout=pb.ARCHIVE_LAYOUT_SEGMENTS)
    _handle("client_stop", state="minted", tail_live_segments=[pb.LiveSegment()])
    assert unopened == ["finalise", "finalise"]


def test_an_open_session_with_nothing_recorded_is_finalised_not_discarded(unopened) -> None:
    _handle("client_lost", state="open")
    assert unopened == ["finalise"]
