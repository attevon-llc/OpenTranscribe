"""The live-stack indexing wait stops at once on a stuck task and names it.

``tests/fixtures/index_wait.py`` is what the search fixtures wait with. Before it, a file whose
indexing task was parked on an unloaded embedder made the fixture sleep out its whole budget
and then report only "never got chunks indexed".
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from unittest.mock import patch

import pytest

from app.models.media import MediaFile
from app.models.media import Task
from tests.fixtures import index_wait

pytestmark = pytest.mark.unit


class _Client:
    """OpenSearch with a fixed chunk count per file."""

    class _Indices:
        def refresh(self, **_kwargs: object) -> None:
            return None

    def __init__(self, counts: dict[str, int]) -> None:
        self.indices = self._Indices()
        self.counts = counts
        self.calls = 0

    def count(self, *, index: str, body: dict) -> dict[str, int]:
        self.calls += 1
        file_uuid = str(body)
        return {"count": next((n for f, n in self.counts.items() if f in file_uuid), 0)}


def _wait(client: _Client, states: dict[str, str], *, timeout: float) -> dict[str, int]:
    with (
        patch("app.services.opensearch_service.get_opensearch_client", return_value=client),
        patch.object(index_wait, "indexing_states", return_value=states),
        patch.object(index_wait.time, "sleep"),
    ):
        return index_wait.wait_for_chunks_indexed(list(client.counts), timeout=timeout)


def test_a_waiting_task_stops_the_wait_at_once_and_is_named():
    client = _Client({"f-1": 0})
    states = {"f-1": "waiting: Waiting for search embeddings: ... [text.embed/not_ready]"}

    with pytest.raises(AssertionError, match=r"text\.embed/not_ready"):
        _wait(client, states, timeout=3600)
    assert client.calls == 1  # one pass, not an hour of polling


def test_a_timeout_reports_each_missing_files_task_state():
    client = _Client({"f-1": 3, "f-2": 0})
    states = {"f-2": "pending: None"}

    with (
        patch.object(index_wait.time, "monotonic", side_effect=[0.0, 0.0, 10.0]),
        pytest.raises(AssertionError, match=r"1 of 2 .*f-2.*pending"),
    ):
        _wait(client, states, timeout=5)


def test_indexed_files_return_their_counts():
    assert _wait(_Client({"f-1": 4}), {}, timeout=5) == {"f-1": 4}


def test_states_come_from_the_latest_indexing_row(db_session, normal_user):
    file_uuid = uuid_pkg.uuid4()
    media = MediaFile(
        uuid=file_uuid,
        filename="w.wav",
        storage_path=f"media/test/{file_uuid}.wav",
        content_type="audio/wav",
        file_size=1,
        user_id=normal_user.id,
        status="completed",
    )
    db_session.add(media)
    db_session.commit()
    db_session.add(
        Task(
            id=f"iw-{uuid_pkg.uuid4()}",
            user_id=normal_user.id,
            media_file_id=media.id,
            task_type="search_indexing",
            status="waiting",
            error_message="Waiting for search embeddings: x [text.embed/not_ready]",
            updated_at=datetime.now(UTC),
        )
    )
    db_session.commit()

    class _Shared:
        """The test's session, which the helper must not close."""

        def __getattr__(self, name: str) -> object:
            return getattr(db_session, name)

        def close(self) -> None:
            return None

    with patch("app.db.base.SessionLocal", _Shared):
        states = index_wait.indexing_states([str(file_uuid), str(uuid_pkg.uuid4())])

    assert states[str(file_uuid)].startswith("waiting: Waiting for search embeddings")
    assert "no indexing task yet" in states.values()
