"""Live-stack pytest fixtures that seed the self-contained search-quality corpus.

Owns a throwaway ``searchqual-<uuid8hex>@example.invalid`` user, injects the six
:mod:`tests.fixtures.search_corpus` meetings via the production corpus-injection
tool (real chunking/embedding/indexing, no ASR), and tears everything down —
OpenSearch refreshed BEFORE the delete, per
``tests/integration/test_corpus_injection_synthetic_e2e.py``'s ordering, so
freshly indexed chunks are never orphaned.
"""

from __future__ import annotations

import os
import time
import uuid
from typing import Any

import pytest
import requests

# The backend this run targets: run-e2e.sh exports E2E_BACKEND_URL from the resolved compose
# project. BACKEND_PORT used to default to the LIVE stack's port, so a fixture run with only
# E2E_BACKEND_URL set talked to the wrong stack; refuse instead of guessing.
_BACKEND_URL = os.environ.get("E2E_BACKEND_URL", "")
if not _BACKEND_URL and os.environ.get("BACKEND_PORT"):
    _BACKEND_URL = f"http://localhost:{os.environ['BACKEND_PORT']}"
BASE = f"{_BACKEND_URL}/api"
SEARCH_CORPUS_PASSWORD = "search-quality-fixture-pw-1"  # throwaway test user only


@pytest.fixture(scope="session")
def search_corpus_user():
    """Create the throwaway corpus-owning user; delete it (and its files) on teardown."""
    from app.core.security import get_password_hash
    from app.db.base import SessionLocal
    from app.models.media import MediaFile
    from app.models.speaker import Speaker
    from app.models.transcript_segment import TranscriptSegment
    from app.models.user import User

    email = f"searchqual-{uuid.uuid4().hex[:8]}@example.invalid"
    db = SessionLocal()
    try:
        user = User(
            email=email,
            full_name="Search Quality Fixture",
            hashed_password=get_password_hash(SEARCH_CORPUS_PASSWORD),
            is_active=True,
            is_superuser=False,
            role="user",
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        user_id = user.id

        yield {"id": user_id, "email": email, "password": SEARCH_CORPUS_PASSWORD}

        # Backstop only — `search_corpus`'s own teardown (it depends on this
        # fixture, so its teardown runs first) already deletes segments/speakers/
        # media rows. This exists so a failure that skips that teardown (e.g. the
        # `search_corpus` fixture never ran, or its setup raised before yielding)
        # still leaves nothing behind, without hitting the FK from
        # transcript_segment/speaker onto media_file.
        file_ids = [
            row[0] for row in db.query(MediaFile.id).filter(MediaFile.user_id == user_id).all()
        ]
        if file_ids:
            db.query(TranscriptSegment).filter(
                TranscriptSegment.media_file_id.in_(file_ids)
            ).delete(synchronize_session=False)
            db.query(Speaker).filter(Speaker.media_file_id.in_(file_ids)).delete(
                synchronize_session=False
            )
            db.query(MediaFile).filter(MediaFile.id.in_(file_ids)).delete(synchronize_session=False)
            db.commit()
        reloaded = db.get(User, user_id)
        if reloaded is not None:
            db.delete(reloaded)
            db.commit()
    finally:
        db.close()


def _wait_for_indexed(file_uuids: list[str], timeout: float = 60.0) -> None:
    """Wait until every file has chunks (``tests/fixtures/index_wait.py``).

    A half-indexed corpus must not silently produce downstream test failures, and a file whose
    indexing task waits on the engine or failed stops the wait at once with its state.
    """
    from tests.fixtures.index_wait import wait_for_chunks

    wait_for_chunks(file_uuids, deadline_s=timeout)


@pytest.fixture(scope="session")
def search_corpus_token(search_corpus_user):
    """Log the throwaway user in via the real login endpoint; return the bearer token."""
    resp = requests.post(
        f"{BASE}/auth/login",
        data={
            "username": search_corpus_user["email"],
            "password": search_corpus_user["password"],
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def _ensure_neural_ready() -> None:
    """Run the neural-search bootstrap to a ready state before indexing (issue #612).

    ``app.startup.warmups._initialize_neural_search`` is a ONE-SHOT background task, 15s after backend
    startup, with the beat self-heal behind it every 10 minutes. On a cold ``--fresh`` deployment
    the one shot can lose the race against its own ceilings, and a chunk indexed before the
    embedder is ready is written text-only and is never retroactively embedded.

    ``ensure_neural_search_bootstrap`` is the exact function both callers use, and it is
    idempotent: with the default provider (the engine) it runs the parity check; with
    ``SEARCH_EMBEDDING_PROVIDER=opensearch`` it adopts the ML Commons model the cluster already
    has and wires the ingest pipeline. It never downloads or registers a model.

    Without this, ``search_corpus`` (below) indexes every synthetic meeting BEFORE any embedder
    is ready, so every chunk lands ``mode=text-only`` with no embedding. That is why
    ``TestMatchCounts::test_semantic_files_zero_keyword_count``'s purely-semantic query
    ("espionage", a word that appears nowhere in the corpus text) returned zero results on a
    ``--fresh`` deployment despite the same corpus indexing correctly for every keyword test.
    """
    from app.core.config import settings

    if not settings.OPENSEARCH_NEURAL_SEARCH_ENABLED:
        return

    from app.services.search.neural_bootstrap import ensure_neural_search_bootstrap

    ensure_neural_search_bootstrap()
    assert_app_embedder_usable()


def assert_app_embedder_usable() -> None:
    """Fail at once when this process cannot embed through the app-side provider (D-044).

    The corpus is indexed IN this process, so it embeds through whatever endpoint this process
    resolves (``OT_ENGINE_URL``, default ``http://ot-engine:8710``). When that is unreachable
    from here (a gate container on the host network without the stack's engine address) every
    file parks ``waiting`` and the failure surfaces later as "no chunks". Asking the provider
    first names the real cause. Nothing to ask under ``SEARCH_EMBEDDING_PROVIDER=opensearch``:
    OpenSearch embeds server-side.

    It asks ``configured_provider()``, the endpoint indexing writes through, not
    ``search_embedder.probe_app_embedder``: that one reads ``get_embedding_provider()``, which
    reports the server-side provider until this process sees the stack's parity verdict.
    """
    from app.core.config import settings
    from app.engine_client.location import engine_base_url
    from app.services.embeddings.factory import configured_provider
    from app.services.embeddings.types import PROVIDER_OPENSEARCH

    if settings.SEARCH_EMBEDDING_PROVIDER == PROVIDER_OPENSEARCH:
        return
    provider = configured_provider()
    health = provider.health()
    if not health.ok:
        pytest.fail(
            f"the search embedder ({provider.spec.model}) is not usable from this test process: "
            f"{health.detail}. Engine address here: {engine_base_url()} "
            "(run-integration-tests.sh hands the stack's engine to this phase via ENGINE_ENV; "
            "a bare pytest needs OT_ENGINE_URL and OT_ENGINE_INTERNAL_SECRET_FILE set).",
            pytrace=False,
        )


@pytest.fixture(scope="session")
def search_corpus(search_corpus_user, search_corpus_token):
    """Inject all six meetings, index them for real, wait for convergence, then tear down."""
    from app.core.config import settings
    from app.db.base import SessionLocal
    from app.scripts.corpus_injection.injector import dispatch_indexing
    from app.scripts.corpus_injection.injector import inject_meeting
    from app.scripts.corpus_injection.purge import purge_injected
    from app.services.opensearch_service import get_opensearch_client
    from tests.fixtures.search_corpus import build_meeting_docs

    _ensure_neural_ready()

    user_id = search_corpus_user["id"]
    seed = f"pytest-searchqual-{uuid.uuid4().hex[:10]}"

    # Teardown covers a FAILED setup too: once a meeting is injected and dispatched, its
    # rows and its transcript_chunks documents exist whether or not `_wait_for_indexed`
    # converges, so the finally below must run on that path as well.
    records = {}
    try:
        db = SessionLocal()
        try:
            for doc in build_meeting_docs():
                record, _ = inject_meeting(db, doc, user_id, seed=seed, tool_version="pytest")
                db.commit()
                records[doc.meeting_id] = record
                dispatch_indexing(record, user_id, mode="eager")
        finally:
            db.close()

        _wait_for_indexed([r.file_uuid for r in records.values()])

        meeting_id_to_file_uuid = {mid: r.file_uuid for mid, r in records.items()}
        file_uuid_to_meeting_id = {r.file_uuid: mid for mid, r in records.items()}

        yield {
            "records": records,
            "meeting_id_to_file_uuid": meeting_id_to_file_uuid,
            "file_uuid_to_meeting_id": file_uuid_to_meeting_id,
        }
    finally:
        client = get_opensearch_client()
        if client is not None:
            client.indices.refresh(index=settings.OPENSEARCH_CHUNKS_INDEX)
        db = SessionLocal()
        try:
            report = purge_injected(db, user_id, "search_quality_fixture", seed)
            assert report.clean, f"search corpus not cleanly purged: {report.failed}"
        finally:
            db.close()


#: How long the semantic half may take to come up on a fresh stack (the health test's window).
SEMANTIC_READY_S = 90


def semantic_search_problem(status: dict[str, Any]) -> str | None:
    """Why ``GET /search/models/neural`` says the semantic half is not serving, or None.

    Two shapes are healthy (D-044). The default app-side provider (``SEARCH_EMBEDDING_PROVIDER=
    remote``, the engine's ``/v1/embeddings``) never registers an ML Commons model, so
    ``active_model_id`` is None BY DESIGN and every registry row reads ``NOT_REGISTERED``; there
    ``semantic_available`` (the search path's own decision) is the signal. Under ``opensearch``
    the active ML Commons model must also be DEPLOYED. Matching rows on ``active_model_id`` when it
    is None picked an unregistered row (``None == None``) and skipped every semantic test on a
    healthy default stack (D-055).
    """
    active_id = status.get("active_model_id")
    if not status.get("semantic_available"):
        return (
            "GET /search answers BM25 only "
            f"(semantic_available=false, active_model_id={active_id!r})"
        )
    if active_id is None:
        return None
    active = [m for m in status.get("models", []) if m.get("model_id") == active_id]
    if not active:
        return f"the active model id {active_id!r} is not in the model list"
    state = active[0].get("model_state") or active[0].get("state")
    if state != "DEPLOYED":
        return f"the active ML Commons model is {state!r}, not DEPLOYED"
    return None


def _unembedded_chunks(file_uuids: list[str]) -> dict[str, int]:
    """Chunk-plane documents per file that carry no vector (the app's own degraded predicate)."""
    from app.core.config import settings
    from app.services.opensearch_service import get_opensearch_client
    from app.services.search.embedding_provenance import DEGRADED_PREDICATE_MUST_NOT
    from app.services.search.plane_queries import chunk_plane_query

    client = get_opensearch_client()
    if client is None:
        raise AssertionError("OpenSearch client unavailable: cannot verify the corpus vectors")
    client.indices.refresh(index=settings.OPENSEARCH_CHUNKS_INDEX)
    counts: dict[str, int] = {}
    for file_uuid in file_uuids:
        body = {
            "query": {
                "bool": {
                    "filter": [chunk_plane_query(file_uuid)],
                    "must_not": DEGRADED_PREDICATE_MUST_NOT,
                }
            }
        }
        unembedded = int(
            client.count(index=settings.OPENSEARCH_CHUNKS_INDEX, body=body).get("count", 0)
        )
        if unembedded:
            counts[file_uuid] = unembedded
    return counts


@pytest.fixture(scope="session")
def neural_available(search_corpus_token, search_corpus):
    """The semantic half of search serves this corpus; FAIL (never skip) when it does not.

    A run that asked for search quality measures the semantic tests or fails them: a skip here
    made the phase NOT MEASURED on every healthy stack (D-055). The signal is the one this
    architecture serves search with: ``semantic_available`` (plus a DEPLOYED model under the
    ``opensearch`` provider, :func:`semantic_search_problem`), the engine embedder answering this
    process (:func:`assert_app_embedder_usable`), and every corpus chunk carrying a vector. Only
    ``neural_enabled=false``, the operator's own choice, still skips.
    """
    headers = {"Authorization": f"Bearer {search_corpus_token}"}
    deadline = time.monotonic() + SEMANTIC_READY_S
    while True:
        resp = requests.get(f"{BASE}/search/models/neural", headers=headers, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        if not data.get("neural_enabled"):
            pytest.skip("Neural search disabled in this environment")
        problem = semantic_search_problem(data)
        if problem is None or time.monotonic() >= deadline:
            break
        time.sleep(3)
    if problem is not None:
        pytest.fail(
            f"semantic search is not serving after {SEMANTIC_READY_S}s: {problem}", pytrace=False
        )
    if data.get("active_model_id") is None:
        assert_app_embedder_usable()
    file_uuids = list(search_corpus["meeting_id_to_file_uuid"].values())
    unembedded = _unembedded_chunks(file_uuids)
    if unembedded:
        pytest.fail(
            f"corpus chunks indexed with no vector (file uuid: count): {unembedded}; a semantic "
            "query cannot find them, so the semantic tests would measure BM25",
            pytrace=False,
        )
    return True
