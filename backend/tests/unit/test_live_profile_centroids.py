"""The voiceprint rows a live session is sent (issue #69), no database or OpenSearch.

``get_profile_embeddings_batch`` is replaced by a dictionary of stored vectors; everything the
rows go through after that (the scope narrowing, normalisation, chunking, ``not_visible``) is the
real code.
"""

from __future__ import annotations

import struct
import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime

import numpy as np
import pytest

from app.core.embedding_models import SPEAKER_EMBEDDING_DIMENSION as DIM
from app.services.live import profile_scope as ps
from app.services.live.profile_scope_queries import ProfileRef
from app.services.opensearch_service import profile_reads

pytestmark = pytest.mark.unit

STAMP = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


def _ref(n: int) -> ProfileRef:
    return ProfileRef(n, uuid_pkg.UUID(int=n), STAMP)


def _scope(count: int) -> ps.ProfileScope:
    return ps.ProfileScope("owner:-", tuple(_ref(n) for n in range(1, count + 1)))


def _vector(seed: int, scale: float = 3.0) -> list[float]:
    rng = np.random.default_rng(seed)
    return list((rng.standard_normal(DIM) * scale).astype(float))


@pytest.fixture
def store(monkeypatch):
    """Stored vectors by profile uuid; a call records how many ids it asked for."""
    vectors: dict[str, list[float]] = {}
    calls: list[int] = []

    def fake(profile_uuids):
        ids = list(profile_uuids)
        calls.append(len(ids))
        return {u: vectors[u] for u in ids if u in vectors}

    monkeypatch.setattr(ps, "get_profile_embeddings_batch", fake)
    vectors_calls = type("Store", (), {"vectors": vectors, "calls": calls})
    return vectors_calls


def _rows(chunks):
    return [row for chunk in chunks for row in chunk.rows]


def _unpack(row: ps.CentroidRow) -> np.ndarray:
    return np.array(struct.unpack(f"<{DIM}f", row.vector))


def test_every_row_is_a_unit_vector_in_little_endian_float32(store):
    store.vectors[str(_ref(1).uuid)] = _vector(1)

    rows = _rows(ps.iter_centroids(_scope(1)))

    assert len(rows) == 1 and len(rows[0].vector) == DIM * 4
    assert np.linalg.norm(_unpack(rows[0])) == pytest.approx(1.0, abs=1e-6)
    assert rows[0].profile_uuid == _ref(1).uuid.bytes


def test_the_direction_is_the_stored_one(store):
    stored = _vector(7)
    store.vectors[str(_ref(1).uuid)] = stored

    got = _unpack(_rows(ps.iter_centroids(_scope(1)))[0])

    cosine = float(got @ np.array(stored) / np.linalg.norm(stored))
    assert cosine == pytest.approx(1.0, abs=1e-6)


def test_the_row_version_is_the_microsecond_stamp_of_the_last_rebuild(store):
    store.vectors[str(_ref(1).uuid)] = _vector(1)

    row = _rows(ps.iter_centroids(_scope(1)))[0]

    assert row.version == int(STAMP.timestamp()) * 1_000_000


@pytest.mark.parametrize(
    "bad",
    [[0.0] * DIM, [float("nan")] * DIM, _vector(3)[:-1], [1e-9] * DIM],
    ids=["zero", "nan", "short", "no-direction"],
)
def test_a_vector_that_cannot_be_normalised_is_dropped_not_sent(store, bad):
    store.vectors[str(_ref(1).uuid)] = bad
    store.vectors[str(_ref(2).uuid)] = _vector(2)

    rows = _rows(ps.iter_centroids(_scope(2)))

    assert [r.profile_uuid for r in rows] == [_ref(2).uuid.bytes]


def test_a_large_scope_is_read_in_slices_and_sent_in_bounded_chunks(store):
    count = profile_reads.MGET_BATCH * 2 + 5
    for n in range(1, count + 1):
        store.vectors[str(_ref(n).uuid)] = _vector(n)

    chunks = list(ps.iter_centroids(_scope(count)))

    assert store.calls == [profile_reads.MGET_BATCH, profile_reads.MGET_BATCH, 5]
    assert all(len(c.rows) <= profile_reads.MGET_BATCH for c in chunks)
    assert len(_rows(chunks)) == count


def test_the_last_chunk_is_marked_and_comes_once_even_for_an_empty_scope(store):
    chunks = list(ps.iter_centroids(_scope(0)))

    assert len(chunks) == 1 and chunks[0].last and chunks[0].rows == ()
    full = list(ps.iter_centroids(_scope(3)))
    assert [c.last for c in full].count(True) == 1 and full[-1].last


def test_a_requested_profile_outside_the_scope_is_not_visible_and_never_read(store):
    inside, outside = _ref(1), _ref(99)
    store.vectors[str(inside.uuid)] = _vector(1)
    store.vectors[str(outside.uuid)] = _vector(99)  # stored, but not in this owner's scope

    chunks = list(ps.iter_centroids(_scope(1), only={inside.uuid, outside.uuid}))

    assert [r.profile_uuid for r in _rows(chunks)] == [inside.uuid.bytes]
    assert chunks[-1].not_visible == (outside.uuid.bytes,)
    assert store.calls == [1]


def test_a_requested_profile_whose_vector_is_gone_is_not_visible(store):
    store.vectors[str(_ref(1).uuid)] = _vector(1)

    chunks = list(ps.iter_centroids(_scope(2), only={_ref(1).uuid, _ref(2).uuid}))

    assert chunks[-1].not_visible == (_ref(2).uuid.bytes,)


def test_an_empty_request_set_means_the_whole_scope_and_none_hidden(store):
    store.vectors[str(_ref(1).uuid)] = _vector(1)

    chunks = list(ps.iter_centroids(_scope(1)))

    assert chunks[-1].not_visible == ()
    assert len(_rows(chunks)) == 1


def test_the_scope_version_reads_nothing_from_the_index(store):
    ps.scope_version(_scope(3), ps.ModelPin("m", "r", "fp32"))

    assert store.calls == []
