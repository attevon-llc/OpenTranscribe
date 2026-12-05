"""The legacy-to-versioned migration against a REAL OpenSearch (#1232 Lane A). Pending wave run.

A throwaway prefix stands in for ``transcript_chunks`` (the setting is repointed, the read
alias constant too). A writer and a reader run in threads throughout
``chunk_index_migration.migrate_legacy_index``; afterwards:

- no concrete index carries the write-alias name (a writer in a gap would auto-create one);
- the reader never got a 404 or a zero count for the seeded documents;
- every document written before, during or after the migration is behind the read alias once.
"""

from __future__ import annotations

import os
import threading
import time
import uuid

import pytest

from tests.fixtures.opensearch_test_index import create_test_index
from tests.fixtures.opensearch_test_index import delete_test_index

_OPENSEARCH_ABSENT = os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        _OPENSEARCH_ABSENT,
        reason="No OpenSearch reachable (SKIP_OPENSEARCH): a clone and an alias swap need one.",
    ),
]

SEEDED = 20


@pytest.fixture
def legacy_plane(monkeypatch: pytest.MonkeyPatch):
    from app.core.config import settings
    from app.services.opensearch_service import get_opensearch_client
    from app.services.search import chunk_index_topology as topology
    from app.services.search import index_admin

    client = get_opensearch_client()
    assert client is not None, "the integration marker promised a reachable cluster"
    prefix = f"e2e-chunks-mig-{uuid.uuid4().hex[:8]}"
    read = f"{prefix}-read"
    try:
        create_test_index(client, prefix, index_admin._get_index_body_with_dimension(384))
        client.indices.put_alias(index=prefix, name=read)
        for n in range(SEEDED):
            client.index(index=prefix, id=f"seed_{n}", body={"file_uuid": "seed", "chunk_index": n})
        client.indices.refresh(index=prefix)
        monkeypatch.setattr(settings, "OPENSEARCH_CHUNKS_INDEX", prefix)
        monkeypatch.setattr(topology, "CHUNKS_ALIAS_NAME", read)
        monkeypatch.setattr(topology, "bump_generation", lambda: 0)
        yield client, prefix, read
    finally:
        for name in list(client.indices.get_alias(index=f"{prefix}*") or {}):
            delete_test_index(client, name)


def _wait_until(progress: threading.Condition, predicate) -> None:
    """Block until the threads' progress satisfies ``predicate`` (signalled, not slept)."""
    with progress:
        assert progress.wait_for(predicate, timeout=30), "the threads stopped making progress"


def test_the_migration_leaves_no_gap_for_readers_or_writers(legacy_plane):
    from app.services.search.chunk_index_migration import migrate_legacy_index

    client, prefix, read = legacy_plane
    stop = threading.Event()
    reads: list[int | str] = []
    written: list[str] = []
    progress = threading.Condition()

    def _record(log: list, item: object) -> None:
        with progress:
            log.append(item)
            progress.notify_all()

    def reader() -> None:
        query = {"query": {"term": {"file_uuid": "seed"}}}
        while not stop.is_set():
            try:
                _record(reads, int(client.count(index=read, body=query)["count"]))
            except Exception as exc:  # recorded, asserted below
                _record(reads, type(exc).__name__)
            stop.wait(0.02)

    def writer() -> None:
        n = 0
        while not stop.is_set():
            doc_id = f"live_{n}"
            for _ in range(50):  # the write block during the clone answers 403; retry it
                if stop.is_set():
                    return
                try:
                    client.index(
                        index=prefix, id=doc_id, body={"file_uuid": "live", "chunk_index": n}
                    )
                    _record(written, doc_id)
                    break
                except Exception:
                    time.sleep(0.05)
            n += 1
            time.sleep(0.02)

    # Daemon, and stopped in a finally: when migrate_legacy_index raised, the writer used to
    # index forever and the non-daemon thread kept pytest alive for hours (T1 run 2).
    threads = [
        threading.Thread(target=reader, daemon=True),
        threading.Thread(target=writer, daemon=True),
    ]
    try:
        for t in threads:
            t.start()
        _wait_until(progress, lambda: len(reads) >= 5 and len(written) >= 5)
        live = migrate_legacy_index()
        before = (len(reads), len(written))
        _wait_until(progress, lambda: len(reads) >= before[0] + 5 and len(written) >= before[1] + 5)
    finally:
        stop.set()
        for t in threads:
            t.join(timeout=10)
    assert not any(t.is_alive() for t in threads), "a reader or writer outlived the test"

    assert live is not None and live.startswith(f"{prefix}_v")
    assert client.indices.exists_alias(name=prefix), "the write name is not an alias"
    assert list(client.indices.get_alias(name=prefix)) == [live]
    assert reads, "the reader never ran"
    assert all(r == SEEDED for r in reads), f"a read saw a gap: {sorted(set(map(str, reads)))}"
    client.indices.refresh(index=read)
    live_docs = int(
        client.count(index=read, body={"query": {"term": {"file_uuid": "live"}}})["count"]
    )
    assert written, "the writer never landed a document"
    assert live_docs == len(written)
