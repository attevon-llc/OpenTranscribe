"""The eval harness against a REAL OpenSearch holding a REAL injected corpus.

The metric and qrels tests are pure logic and need nothing running. These cover
the parts that only exist against a cluster: force-merge, reading chunk documents
back, and driving the production chat retriever over them.

There is no stand-in. The module OWNS its data: it writes a miniature QMSum tree
(``fixtures/qmsum_corpus.py``, original text, ``Committee`` domain so no AMI/ICSI
recordings are needed), injects it through the production injector and indexing task
under a per-run ``pytest-<hex>`` seed, and purges it with ``purge_injected`` afterwards.
A fake index would prove the fake behaves, and the failures this guards (an id shape that
no longer matches the qrels, a gold span that maps to no chunk) can only happen against
documents the production indexer wrote. This used to read a manifest an operator injected
from the NAS download and skipped without one, so on a fresh stack the whole module
vanished.

    OPENSEARCH_PORT=5280 POSTGRES_PORT=5276 MINIO_PORT=5278 \\
        pytest tests/integration/test_rag_eval_harness.py -m integration

``RAG_EVAL_MANIFEST_DIR`` points the module at a manifest an operator injected instead
(a real QMSum corpus). That mode keeps the old skips and is not part of the gate.

Only the scoring step needs the metric engine, an eval-only package (``requirements-eval.txt``,
a licence boundary) the gate image never carries. So injection, the chunk join and retrieval run
in the container gate, and the one scoring test is ``host_venv_only``. The engine is never
imported at module level: a module-level skip fires during collection, before ``-m`` can
deselect anything, and it took the three tests that need no engine down with it.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from fixtures.qmsum_corpus import write_qmsum_fixture

pytestmark = pytest.mark.integration

_OPERATOR_MANIFEST = os.environ.get("RAG_EVAL_MANIFEST_DIR", "")
CORPUS = "qmsum"


@pytest.fixture(scope="module")
def injected(tmp_path_factory):
    """Seed a QMSum-format corpus, yield (corpus, turns, chunks), purge it afterwards."""
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from app.core.config import settings
    from app.db.base import engine
    from app.models.user import User
    from app.scripts.corpus_injection import manifest as manifest_mod
    from app.scripts.corpus_injection.adapters.qmsum import QMSumAdapter
    from app.scripts.corpus_injection.env import describe_target
    from app.scripts.corpus_injection.injector import dispatch_indexing
    from app.scripts.corpus_injection.injector import inject_meeting
    from app.scripts.corpus_injection.purge import purge_injected
    from app.services.opensearch_service import get_opensearch_client
    from tests.eval.harness import corpora
    from tests.eval.harness import index_reader

    client = get_opensearch_client()
    assert client is not None, "SKIP_OPENSEARCH said a cluster was reachable but no client built"

    if _OPERATOR_MANIFEST:
        manifest_dir = Path(_OPERATOR_MANIFEST)
        if not (manifest_dir / "manifest.json").is_file():
            pytest.skip(f"no injection manifest at {manifest_dir} — inject a corpus first")
        corpus = corpora.load_manifest(manifest_dir)
        turns = corpora.load_turns(manifest_dir)
        index_reader.prepare_index(client, settings.OPENSEARCH_CHUNKS_INDEX)
        chunks = index_reader.fetch_chunks(
            client, settings.OPENSEARCH_CHUNKS_INDEX, corpus.file_uuids
        )
        if not chunks:
            pytest.skip("the manifest's files are not in this cluster's chunk index")
        yield corpus, turns, chunks
        return

    seed = f"pytest-{uuid.uuid4().hex[:12]}"
    adapter = QMSumAdapter(write_qmsum_fixture(tmp_path_factory.mktemp("qmsum")))
    manifest_dir = tmp_path_factory.mktemp("qmsum-manifest")
    with Session(engine) as db:
        owner = db.scalar(select(User.id).order_by(User.id).limit(1))
        assert owner is not None, "no user on the target stack; nothing can own an injected file"
        records = []
        turns_by_file = {}
        try:
            for meeting_id in adapter.meeting_ids():
                record, turn_rows = inject_meeting(
                    db, adapter.load(meeting_id), owner, seed=seed, tool_version="pytest"
                )
                db.commit()
                records.append(record)
                turns_by_file[record.file_uuid] = turn_rows
                dispatch_indexing(record, owner, mode="eager")
            manifest_mod.write(
                manifest_dir,
                adapter.describe(),
                records,
                turns_by_file,
                seed=seed,
                tool_version="pytest",
                target=describe_target(),
                dispatch_mode="eager",
            )
            corpus = corpora.load_manifest(manifest_dir)
            turns = corpora.load_turns(manifest_dir)
            index_reader.prepare_index(client, settings.OPENSEARCH_CHUNKS_INDEX)
            chunks = index_reader.fetch_chunks(
                client, settings.OPENSEARCH_CHUNKS_INDEX, corpus.file_uuids
            )
            assert chunks, "the injected fixture files have no chunks in the index"
            yield corpus, turns, chunks
        finally:
            db.rollback()
            # Refresh BEFORE deleting: the indexer bulk-loads with refresh=false and
            # delete_by_query refreshes after it runs, so fresh chunks would survive it.
            # The purge must run even when the refresh raises (cluster unreachable): the
            # injected rows are committed, completed, and look unindexed, so a leak shows
            # up in every whole-table reader of the shared test DB (the #1182 sweep tests
            # re-dispatched exactly these two files). The refresh error still propagates.
            try:
                client.indices.refresh(index=settings.OPENSEARCH_CHUNKS_INDEX)
            finally:
                report = purge_injected(db, owner, CORPUS, seed)
            assert report.clean, f"injected corpus not cleanly purged: {report.failed}"


def test_indexed_chunks_carry_what_the_qrels_join_on(injected):
    """Chunk ids, speakers and times are the join keys; a shape change breaks scoring."""
    _corpus, _turns, chunks = injected
    sample = next(iter(chunks.values()))

    assert sample, "a file is present in the index with zero chunks"
    for chunk in sample[:20]:
        assert chunk.doc_id == f"{chunk.file_uuid}_{chunk.chunk_index}"
        assert chunk.speaker, "chunk has no speaker — the qrels' speaker restriction is dead"
        assert chunk.end_time >= chunk.start_time


def test_gold_spans_map_onto_indexed_chunks(injected):
    """The end-to-end claim of the qrels builder, against real chunk boundaries."""
    from tests.eval.harness import corpora
    from tests.eval.harness.qrels import QrelsBuilder

    corpus, turns, chunks = injected
    queries = [
        query
        for query in corpora.load_qmsum_queries(corpus)
        if all(span.file_uuid in chunks for span in query.spans)
    ]
    if _OPERATOR_MANIFEST and not queries:
        pytest.skip("no QMSum queries whose gold files are all present in this index")
    assert queries, "the fixture's gold files are all indexed, so its queries must load"

    builder = QrelsBuilder(turns, chunks)
    judged = {query.query_id: builder.judgements(list(query.spans)) for query in queries[:25]}
    non_empty = {qid: docs for qid, docs in judged.items() if docs}

    assert non_empty, "every gold span mapped to zero chunks — the turn->chunk join is broken"
    for docs in non_empty.values():
        assert set(docs.values()) <= {1, 2}
        for doc_id in docs:
            file_uuid, _, index = doc_id.rpartition("_")
            assert file_uuid in chunks
            assert index.isdigit()


@pytest.fixture(scope="module")
def retrieved(injected):
    """One retrieval pass over the judgeable fixture queries: (queries, qrels, run)."""
    from tests.eval.harness import corpora
    from tests.eval.harness import runner as runner_mod
    from tests.eval.harness.qrels import QrelsBuilder

    corpus, turns, chunks = injected
    builder = QrelsBuilder(turns, chunks)
    queries = []
    qrels = {}
    for query in corpora.load_qmsum_queries(corpus):
        if not all(span.file_uuid in chunks for span in query.spans):
            continue
        judged = builder.judgements(list(query.spans))
        if judged:
            queries.append(query)
            qrels[query.query_id] = judged
        if len(queries) == 5:
            break
    if _OPERATOR_MANIFEST and not queries:
        pytest.skip("no judgeable QMSum queries against this index")
    assert queries, "the fixture's gold spans must be judgeable against its own chunks"

    run = runner_mod.execute(
        queries,
        user_id=_owner_id(corpus),
        config=runner_mod.RetrievalConfig(size=20, workers=2),
        progress_every=0,
    )
    return queries, qrels, run


def test_the_chat_retriever_answers_every_judged_query(retrieved):
    """The production chat retriever runs over real documents and returns a ranked run."""
    queries, _qrels, run = retrieved

    assert set(run) == {query.query_id for query in queries}
    assert any(run.values()), "the retriever returned nothing for every judged query"


@pytest.mark.host_venv_only
def test_the_chat_retriever_and_the_metric_engine_meet(retrieved):
    """One end-to-end pass: retrieve -> normalise -> score, on real documents."""
    pytest.importorskip(
        "pytrec_eval",
        reason="pytrec_eval_terrier is eval-only (licence); pip install -r requirements-eval.txt",
    )
    from tests.eval.harness import metrics as metrics_mod

    _queries, qrels, run = retrieved

    result = metrics_mod.evaluate(qrels, run)
    assert result.query_count == len(qrels)
    assert set(result.per_query) == set(qrels)
    for row in result.per_query.values():
        assert set(row) == set(metrics_mod.MEASURES)
        assert all(0.0 <= value <= 1.0 for value in row.values())


def _owner_id(corpus) -> int:
    """The user the corpus was injected as — retrieval is filtered by it.

    Asserts rather than returns None: a retrieval run under the wrong user id
    returns nothing and would score a clean, meaningless zero.
    """
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from app.db.base import engine
    from app.models.media import MediaFile

    with Session(engine) as db:
        rows = db.execute(
            select(MediaFile.user_id).where(MediaFile.uuid.in_(corpus.file_uuids[:5]))
        ).all()
    assert rows, "the corpus owner is not resolvable on this stack's database"
    return int(rows[0][0])
