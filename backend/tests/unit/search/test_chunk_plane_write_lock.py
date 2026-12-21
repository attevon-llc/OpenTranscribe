"""Writers of one file's chunk plane are serialised, and contention retries rather than skips (FPX-1).

Doc ids are ``{file_uuid}_{chunk_index}``, so a bulk load overwrites ``0..n-1`` and the prune
removes everything above. Two overlapping ``index_transcript_chunks`` calls for one file (a
reprocess racing the recovery sweep) interleave: the shorter chunking prunes before the longer
one has written its tail, and the longer then writes it, leaving chunks no later pass finds.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any

import pytest

from app.utils.task_lock import task_lock_manager

FILE_UUID = "11111111-1111-1111-1111-111111111111"
LONG = 3
SHORT = 1


class _Seams(SimpleNamespace):
    store: set[int]
    a_in_bulk: threading.Event
    release_a: threading.Event
    lock_waits: list[int]


@pytest.fixture
def seams(monkeypatch: pytest.MonkeyPatch) -> _Seams:
    from app.services.search import indexing_service

    state = _Seams(
        store=set(),
        a_in_bulk=threading.Event(),
        release_a=threading.Event(),
        lock_waits=[],
    )
    for name, value in (
        ("ensure_chunks_index_exists", lambda: True),
        ("ensure_search_pipeline_exists", lambda: True),
        ("get_opensearch_client", lambda: object()),
        (
            "chunk_transcript_by_speaker_turns",
            lambda segments, **_: [
                {"content": "x", "chunk_index": i} for i in range(segments[0]["n"])
            ],
        ),
        ("_suspended_refresh_for_large_index", lambda *a, **k: nullcontext()),
    ):
        monkeypatch.setattr(indexing_service, name, value)
    monkeypatch.setattr(
        "app.services.chat.retrieval_cache.bump_corpus_version", lambda: None, raising=True
    )

    def bulk(self: Any, chunks: list[dict[str, Any]], use_neural_pipeline: bool) -> int:
        if len(chunks) == LONG:
            state.a_in_bulk.set()
            assert state.release_a.wait(10), "test never released the long writer"
        state.store.update(range(len(chunks)))
        return len(chunks)

    def prune(self: Any, file_uuid: str, keep_count: int, organization_id: int | None) -> int:
        stale = {i for i in state.store if i >= keep_count}
        state.store -= stale
        return len(stale)

    service = indexing_service.TranscriptIndexingService
    for method_name, replacement in (
        ("embedding_mode", lambda self, organization_id, *, wait_for_engine=True: (False, None)),
        ("_bulk_index_chunks", bulk),
        ("_prune_stale_chunks", prune),
        ("_index_digest_plane", lambda self, **kw: 0),
        ("_index_summary_plane", lambda self, **kw: 0),
    ):
        monkeypatch.setattr(service, method_name, replacement)

    # A process-local stand-in for the Redis lease with the same call shape as the real one.
    locks: dict[str, threading.Lock] = {}
    guard = threading.Lock()

    @contextmanager
    def fake_acquire(
        lock_key: str, timeout: int = 300, blocking_timeout: int = 0
    ) -> Iterator[bool]:
        with guard:
            lock = locks.setdefault(lock_key, threading.Lock())
        state.lock_waits.append(blocking_timeout)
        got = (
            lock.acquire(timeout=blocking_timeout) if blocking_timeout > 0 else lock.acquire(False)
        )
        try:
            yield got
        finally:
            if got:
                lock.release()

    monkeypatch.setattr(task_lock_manager, "acquire_lock", fake_acquire)
    return state


def _index(n: int) -> dict[str, Any]:
    from app.services.search.indexing_service import TranscriptIndexingService

    return TranscriptIndexingService().index_transcript_chunks(
        file_id=1,
        file_uuid=FILE_UUID,
        user_id=1,
        segments=[{"n": n}],
        title="t",
        speakers=[],
        tags=[],
    )


def test_overlapping_writers_leave_no_stale_chunk(seams: _Seams) -> None:
    """The long writer is mid-load when the short, newer one runs: only the short one's chunks remain."""
    errors: list[BaseException] = []

    def run(n: int) -> None:
        try:
            _index(n)
        except BaseException as exc:
            errors.append(exc)

    first = threading.Thread(target=run, args=(LONG,))
    first.start()
    assert seams.a_in_bulk.wait(10)
    second = threading.Thread(target=run, args=(SHORT,))
    second.start()
    second.join(timeout=0.5)  # unlocked, the short writer finishes (and prunes) here
    seams.release_a.set()
    first.join(10)
    second.join(10)

    assert not errors, errors
    assert seams.store == set(range(SHORT)), (
        f"chunks {sorted(seams.store - set(range(SHORT)))} survived the newer, shorter write"
    )


def test_contention_waits_a_bounded_time_then_raises_for_a_retry(
    seams: _Seams, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A held lock makes the second writer wait, bounded, then raise; it never skips or writes."""
    from app.services.search.indexing.chunk_plane import CHUNK_PLANE_LOCK_WAIT_SECONDS
    from app.services.search.indexing.chunk_plane import ChunkPlaneBusyError

    monkeypatch.setattr("app.services.search.indexing.chunk_plane.CHUNK_PLANE_LOCK_WAIT_SECONDS", 1)
    holder_has_it = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with task_lock_manager.acquire_lock(
            f"chunk_plane_write:{FILE_UUID}", blocking_timeout=1
        ) as got:
            assert got
            holder_has_it.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    assert holder_has_it.wait(10)
    try:
        with pytest.raises(ChunkPlaneBusyError):
            _index(SHORT)
    finally:
        release.set()
        holder.join(10)

    assert seams.store == set(), "the contended writer must not have written anything"
    assert seams.lock_waits[-1] == 1, "the wait must be the bounded one, not zero (a skip)"
    assert CHUNK_PLANE_LOCK_WAIT_SECONDS > 0
