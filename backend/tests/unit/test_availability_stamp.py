"""The trash's index stamp: what ``availability_stamp`` sends to OpenSearch (#1101).

Against a recording client, so the request bodies themselves are the evidence: which indices,
which documents (only those not already carrying the value), the script, the options
(``refresh=True`` so a read right after a trash sees it; ``conflicts="proceed"`` so a
concurrent write is counted, not fatal), and the chunking that keeps a 10,001-file trash under
``index.max_terms_count``. The reconcile half reads real rows (Postgres via ``db_session``).
The live twin, against real OpenSearch, is
``tests/integration/test_trash_index_lifecycle_opensearch.py``.
"""

from __future__ import annotations

import contextlib
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

import pytest
from fixtures.media_rows import add_media_file

from app.core.config import settings
from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.services.search import availability_stamp
from app.services.search.availability_field import AVAILABLE
from app.services.search.availability_field import TRASHED
from tests.fixtures.chunks_plane import point_chunks_plane


class _RecordingClient:
    """An OpenSearch stand-in that records ``update_by_query`` calls."""

    def __init__(
        self,
        *,
        existing: set[str] | None = None,
        response: dict[str, Any] | None = None,
        trashed_buckets: dict[str, list[int]] | None = None,
        unmapped: set[str] | None = None,
        put_mapping_error: Exception | None = None,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        #: Every mapping read/write and every stamp, in the order they reached the cluster.
        self.events: list[tuple[str, str]] = []
        #: Indices that do not map ``availability`` yet (an index from before the field).
        self.unmapped = unmapped or set()
        self.put_mapping_error = put_mapping_error
        self.searches: list[tuple[str, dict[str, Any]]] = []
        self._existing = existing
        self._response = response or {"updated": 1, "version_conflicts": 0, "failures": []}
        self._buckets = trashed_buckets or {}
        outer = self

        class _Indices:
            def exists(self, index: str) -> bool:
                return outer._existing is None or index in outer._existing

            def get_mapping(self, index: str) -> dict[str, Any]:
                properties = (
                    {} if index in outer.unmapped else {"availability": {"type": "keyword"}}
                )
                return {index: {"mappings": {"properties": properties}}}

            def put_mapping(self, index: str, body: dict[str, Any]) -> None:
                if outer.put_mapping_error is not None:
                    raise outer.put_mapping_error
                outer.events.append(("put_mapping", index))
                assert body == {"properties": {"availability": {"type": "keyword"}}}
                outer.unmapped.discard(index)

        self.indices = _Indices()

    def update_by_query(self, **kwargs: Any) -> dict[str, Any]:
        self.events.append(("update_by_query", kwargs["index"]))
        self.calls.append(kwargs)
        return dict(self._response)

    def search(self, index: str, body: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        self.searches.append((index, body))
        composite = body["aggs"]["files"]["composite"]
        if "after" in composite:
            return {"aggregations": {"files": {"buckets": []}}}
        ids = self._buckets.get(index, [])
        buckets = [{"key": {"file": i}, "doc_count": 1} for i in ids]
        after = {"file": ids[-1]} if ids else None
        return {"aggregations": {"files": {"buckets": buckets, "after_key": after}}}


@pytest.fixture(autouse=True)
def _fresh_mapping_memo(monkeypatch):
    """The once-per-process verification must not carry between tests."""
    from app.services.opensearch_service import indices

    monkeypatch.setattr(indices, "_availability_mapping_checked", set())


def _targets(monkeypatch) -> None:
    point_chunks_plane(monkeypatch, "chunks_t")
    monkeypatch.setattr(settings, "OPENSEARCH_TRANSCRIPT_INDEX", "transcripts_t")
    monkeypatch.setattr(
        "app.services.opensearch_service.speaker_maintenance.speaker_embedding_indices",
        lambda: ["speakers_t_v4"],
    )


def test_the_stamp_rewrites_only_the_files_documents_that_differ(monkeypatch):
    _targets(monkeypatch)
    client = _RecordingClient()

    outcome = availability_stamp.stamp_files([5, 3, 5], TRASHED, client=client)

    assert outcome.complete and outcome.updated == 3
    assert [c["index"] for c in client.calls] == ["chunks_t_all", "transcripts_t", "speakers_t_v4"]
    for call, id_field in zip(client.calls, ("file_id", "file_id", "media_file_id"), strict=True):
        assert call["refresh"] is True
        assert call["conflicts"] == "proceed"
        assert call["body"]["query"] == {
            "bool": {
                "filter": [{"terms": {id_field: [3, 5]}}],
                "must_not": [{"term": {"availability": "trashed"}}],
            }
        }
        assert call["body"]["script"] == {
            "source": "ctx._source.availability = params.value",
            "lang": "painless",
            "params": {"value": "trashed"},
        }


def test_the_unstamp_writes_available_through_the_same_call(monkeypatch):
    _targets(monkeypatch)
    client = _RecordingClient()

    availability_stamp.stamp_files([9], AVAILABLE, client=client)

    first = client.calls[0]["body"]
    assert first["script"]["params"] == {"value": "available"}
    assert first["query"]["bool"]["must_not"] == [{"term": {"availability": "available"}}]


def test_a_large_trash_is_chunked_under_the_terms_limit(monkeypatch):
    _targets(monkeypatch)
    client = _RecordingClient(existing={"chunks_t_all"})

    availability_stamp.stamp_files(range(1, 10_002), TRASHED, client=client)

    sizes = [len(c["body"]["query"]["bool"]["filter"][0]["terms"]["file_id"]) for c in client.calls]
    assert sizes == [5000, 5000, 1]


def test_an_absent_index_is_skipped_and_no_client_is_a_no_op(monkeypatch):
    _targets(monkeypatch)
    client = _RecordingClient(existing={"transcripts_t"})

    availability_stamp.stamp_files([1], TRASHED, client=client)
    assert [c["index"] for c in client.calls] == ["transcripts_t"]

    monkeypatch.setattr("app.services.opensearch_service.get_opensearch_client", lambda: None)
    assert availability_stamp.stamp_files([1], TRASHED).complete


def test_the_field_is_mapped_before_any_document_is_stamped(monkeypatch):
    """An index from before the field (v0.6.x chunks, additive_version 3) must get ``availability``
    as a keyword BEFORE the first write: a write to an unmapped field maps it dynamically as
    text, and a field's type can never change afterwards, so step 4 could not repair it."""
    _targets(monkeypatch)
    client = _RecordingClient(unmapped={"chunks_t_all", "speakers_t_v4"})

    availability_stamp.stamp_files([1], TRASHED, client=client)

    assert client.events == [
        ("put_mapping", "chunks_t_all"),
        ("update_by_query", "chunks_t_all"),
        ("update_by_query", "transcripts_t"),
        ("put_mapping", "speakers_t_v4"),
        ("update_by_query", "speakers_t_v4"),
    ]


def test_an_index_whose_mapping_cannot_be_ensured_is_never_written(monkeypatch):
    from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError

    _targets(monkeypatch)
    client = _RecordingClient(
        unmapped={"chunks_t_all"},
        put_mapping_error=OpenSearchConnectionError("N/A", "down", Exception()),
    )

    with pytest.raises(OpenSearchConnectionError):
        availability_stamp.stamp_files([1], TRASHED, client=client)

    assert client.calls == [], "writing first would map the field as text for good"


def test_the_beat_reconcile_maps_the_field_before_it_stamps(monkeypatch):
    """The periodic task runs in a worker that never ran the API's startup mapping check."""
    _targets(monkeypatch)

    @contextlib.contextmanager
    def _no_db():
        yield None

    monkeypatch.setattr("app.db.session_utils.session_scope", _no_db)
    monkeypatch.setattr(
        "app.services.files.file_availability.unavailable_file_states", lambda _db: {7: TRASHED}
    )
    monkeypatch.setattr(
        "app.services.files.file_availability.index_availability_by_id", lambda _db, _ids: {}
    )
    client = _RecordingClient(unmapped={"chunks_t_all"})

    availability_stamp.reconcile(client=client)

    assert client.events.index(("put_mapping", "chunks_t_all")) < client.events.index(
        ("update_by_query", "chunks_t_all")
    )


@pytest.mark.parametrize(
    "response",
    [
        {"updated": 0, "version_conflicts": 2, "failures": []},
        {"updated": 0, "version_conflicts": 0, "failures": [{"cause": "x"}]},
    ],
)
def test_a_conflict_or_failure_marks_the_stamp_incomplete(monkeypatch, response):
    _targets(monkeypatch)
    client = _RecordingClient(existing={"chunks_t_all"}, response=response)

    outcome = availability_stamp.stamp_files([1], TRASHED, client=client)

    assert not outcome.complete
    assert outcome.incomplete == ["chunks_t_all"]


def test_the_script_refuses_an_unknown_value():
    with pytest.raises(ValueError):
        availability_stamp.stamp_script("deleted")


# --- reconcile (real rows) -------------------------------------------------------------------


@pytest.fixture
def bridged(monkeypatch, db_session):
    @contextlib.contextmanager
    def _scope():
        yield db_session

    monkeypatch.setattr("app.db.session_utils.session_scope", _scope)
    return db_session


def _file(db, owner, *, trashed: bool) -> MediaFile:
    trash_columns: dict[str, object] = {}
    if trashed:
        trash_columns = {
            "deleted_at": datetime.now(UTC),
            "purge_after": datetime.now(UTC) + timedelta(days=30),
            "trash_origin": "user",
        }
    row: MediaFile = add_media_file(
        db,
        owner.id,
        prefix="stamp",
        file_size=1,
        status=FileStatus.PENDING,
        commit=False,
        **trash_columns,
    )
    return row


def _stamped(client: _RecordingClient) -> dict[str, set[int]]:
    out: dict[str, set[int]] = {}
    for call in client.calls:
        value = call["body"]["script"]["params"]["value"]
        ids = next(iter(call["body"]["query"]["bool"]["filter"][0]["terms"].values()))
        out.setdefault(value, set()).update(ids)
    return out


def test_a_scoped_reconcile_stamps_each_file_from_its_current_row(
    monkeypatch, bridged, normal_user
):
    _targets(monkeypatch)
    trashed = _file(bridged, normal_user, trashed=True)
    live = _file(bridged, normal_user, trashed=False)
    client = _RecordingClient(existing={"chunks_t_all"})

    availability_stamp.reconcile([trashed.id, live.id, 987_654_321], client=client)

    assert _stamped(client) == {"trashed": {trashed.id}, "available": {live.id}}


def test_the_beat_reconcile_stamps_the_trash_and_unstamps_restored_files(
    monkeypatch, bridged, normal_user
):
    """Every trashed row is stamped trashed; a file the index still reads as trashed but whose
    row is live (a restore whose stamp failed) is stamped available; a purged id is left."""
    _targets(monkeypatch)
    trashed = _file(bridged, normal_user, trashed=True)
    restored = _file(bridged, normal_user, trashed=False)
    client = _RecordingClient(
        existing={"chunks_t_all", "speakers_t_v4"},
        trashed_buckets={"chunks_t_all": [restored.id, 987_654_321], "speakers_t_v4": [trashed.id]},
    )

    outcome = availability_stamp.reconcile(client=client)

    stamped = _stamped(client)
    assert trashed.id in stamped["trashed"]
    assert stamped["available"] == {restored.id}
    assert outcome.as_dict()["incomplete"] == []
    (_index, body) = client.searches[0]
    assert body["query"] == {"terms": {"availability": ["trashed", "quarantined"]}}
    assert body["aggs"]["files"]["composite"]["sources"] == [
        {"file": {"terms": {"field": "file_id"}}}
    ]
