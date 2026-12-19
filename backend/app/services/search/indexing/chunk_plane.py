"""Chunk plane of ``TranscriptIndexingService``: per-file delete, erasure count, stale-tail prune."""

import functools
import inspect
import logging
from collections.abc import Callable

from opensearchpy.exceptions import OpenSearchException

from app.core.config import settings
from app.core.exceptions import SearchIndexError
from app.services.opensearch_service import client as _client
from app.services.opensearch_service.client import CLUSTER_UNAVAILABLE_ERRORS
from app.services.opensearch_service.client import OpenSearchUnavailableError
from app.utils.task_lock import task_lock_manager

from ..plane_queries import chunk_plane_query
from ..plane_queries import file_plane_query
from .orphans import OrphanProbeMixin

logger = logging.getLogger(__name__)

#: Longest a second writer of one file waits for the first, in seconds. Bounded so a wedged
#: holder cannot pin an embedding worker; the task then retries instead of skipping.
CHUNK_PLANE_LOCK_WAIT_SECONDS = 30

#: Backstop for the renewed lease on a holder that is alive but wedged (see ``acquire_lock``).
CHUNK_PLANE_LOCK_MAX_HOLD_SECONDS = 1800


class ChunkPlaneBusyError(SearchIndexError):
    """Another writer holds this file's chunk plane; the caller must retry, never skip."""


def chunk_plane_lock_key(file_uuid: str) -> str:
    """Redis key of the per-file chunk-plane write lease.

    Args:
        file_uuid: UUID of the media file.

    Returns:
        The lock key.
    """
    return f"chunk_plane_write:{file_uuid}"


def serialised_per_file[**P, R](func: Callable[P, R]) -> Callable[P, R]:
    """Run the decorated writer under the file's chunk-plane lease.

    Document ids are ``{file_uuid}_{chunk_index}``, so two overlapping writers of one file
    cannot be reconciled afterwards: the shorter one prunes a tail the longer has not yet
    written. The lease is ``task_lock_manager.acquire_lock`` (renewed by a heartbeat, so a
    crashed holder frees the file within one TTL). Contention is normal (the recovery sweep
    re-dispatches in-flight files by design): the second writer waits up to
    ``CHUNK_PLANE_LOCK_WAIT_SECONDS`` and then raises :class:`ChunkPlaneBusyError`, which the
    task turns into ``Task.retry``.

    The decorated function must take the file's UUID as ``file_uuid``.

    Args:
        func: The writer to serialise.

    Returns:
        The wrapped writer, with the same signature.
    """
    signature = inspect.signature(func)

    @functools.wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        file_uuid = str(signature.bind(*args, **kwargs).arguments["file_uuid"])
        with task_lock_manager.acquire_lock(
            chunk_plane_lock_key(file_uuid),
            timeout=CHUNK_PLANE_LOCK_MAX_HOLD_SECONDS,
            blocking_timeout=CHUNK_PLANE_LOCK_WAIT_SECONDS,
        ) as held:
            if not held:
                raise ChunkPlaneBusyError(
                    f"Another writer holds the chunk plane of file {file_uuid}; retry"
                )
            return func(*args, **kwargs)

    return wrapper


class ChunkPlaneMixin(OrphanProbeMixin):
    """Delete, count and prune operations over a file's chunk documents."""

    def delete_transcript_chunks(self, file_uuid: str) -> int:
        """Delete **every** indexed document for a file — both planes.

        Its two callers are file deletion and the full rebuild in
        :meth:`reindex_transcript`, and both mean "leave nothing behind":
        a digest that outlives its file is a readable summary of a deleted
        recording, and a digest that survives a rebuild whose transcript
        re-sectioned to fewer parts is a stale orphan (#400's failure, one
        plane over). Hence :func:`file_plane_query`, not
        :func:`chunk_plane_query`.

        A failure **raises**: both callers would otherwise go on as if the file's
        documents were gone (an erasure audited complete, a rebuild layered over a
        stale digest plane). Only the cluster answering "no such index" is 0.

        Args:
            file_uuid: UUID of the file to delete documents for.

        Returns:
            Number of documents deleted.

        Raises:
            OpenSearchUnavailableError: The cluster could not be reached or answer.
            SearchIndexError: The delete ran but reported per-document failures.
        """
        from opensearchpy.exceptions import NotFoundError

        if not _client.opensearch_client:
            if not settings.OPENSEARCH_ENABLED:
                return 0
            raise OpenSearchUnavailableError("OpenSearch client unavailable")

        index_name = self._rewrite_index_name()
        try:
            if not _client.opensearch_client.indices.exists(index=index_name):
                return 0

            response = _client.opensearch_client.delete_by_query(
                index=index_name,
                body={"query": file_plane_query(file_uuid)},
                refresh=True,
            )
        except NotFoundError:
            return 0
        except CLUSTER_UNAVAILABLE_ERRORS as e:
            logger.error(f"Error deleting chunks for file {file_uuid}: {e}")
            raise OpenSearchUnavailableError(f"Could not delete chunks for {file_uuid}") from e

        deleted: int = response.get("deleted", 0)
        logger.info(f"Deleted {deleted} chunks for file {file_uuid}")
        if deleted:
            # Function-local: chat.retrieval_cache imports search.chunk_retrieval at top level.
            from app.services.chat.retrieval_cache import bump_corpus_version

            bump_corpus_version()
        failures = response.get("failures") or []
        if failures:
            raise SearchIndexError(
                f"Chunk delete for file {file_uuid} reported {len(failures)} failure(s)"
            )
        return deleted

    def count_file_documents(self, file_uuid: str) -> int:
        """Count this file's still-indexed documents — **every plane**.

        The verification half of :meth:`delete_transcript_chunks`, and it lives
        here rather than at the caller so the two share one predicate: a survivor
        count built from a *different* predicate than the delete it checks is not
        a check. ``delete_transcript_chunks`` raises when it fails, but a delete that
        returned is still not proof (it reads a searcher, and documents written
        inside the refresh window escape it), so this count — never that return
        value — is what proves an erasure complete.

        **Both planes, deliberately** (index v6, #403 Stage 3). A
        :func:`chunk_plane_query` count would report a clean sweep while the
        file's ``doc_type: digest`` sections were still indexed, and those
        sections are verbatim transcript text: the erasure would audit as
        complete with the recording's own words still searchable and still
        retrievable by chat. That is the failure the unqualified delete exists to
        prevent, arriving one step later through its verifier.

        Unlike everything else in this class it **raises** rather than returning
        0 when it cannot ask. Its caller is a GDPR Art. 17 erasure that records
        "could not verify" as a residual, and a 0 meaning "the cluster was
        unreachable" is precisely the wrong answer there. An **absent index** is
        still 0 — that is the cluster answering.

        The explicit refresh is the #435 lesson applied to the delete path: a
        ``count`` is a search and sees only what the last refresh made visible,
        so without it a delete that raised part-way could leave documents that
        the count cannot see and reports as gone. One refresh per erased file is
        not on any hot path.

        Args:
            file_uuid: UUID of the media file.

        Returns:
            Number of documents of any plane still matching the file.

        Raises:
            Exception: The cluster could not be reached or could not answer.
        """
        from opensearchpy.exceptions import NotFoundError

        if not _client.opensearch_client:
            raise RuntimeError("OpenSearch client unavailable")

        index_name = self._rewrite_index_name()
        try:
            if not _client.opensearch_client.indices.exists(index=index_name):
                return 0
            _client.opensearch_client.indices.refresh(index=index_name)
            response = _client.opensearch_client.count(
                index=index_name, body={"query": file_plane_query(file_uuid)}
            )
            return int(response["count"])
        except NotFoundError:
            return 0

    def _prune_stale_chunks(
        self, file_uuid: str, *, keep_count: int, organization_id: int | None
    ) -> int:
        """Delete chunks left behind by a longer previous chunking of this file.

        Called after every bulk load. Chunks ``0..keep_count-1`` were just
        overwritten in place (the doc id is derived from ``chunk_index``); anything
        at or above ``keep_count`` belongs to a chunking that no longer exists.

        **The gate is an id probe, not a count, and that is issue #435.** A ``count``
        is a search, and a search sees only what the last ``refresh`` made visible,
        while the bulk load above uses ``refresh=False``. So a second index of the
        same file inside the refresh window used to find an empty tail, skip the
        delete, and leave the orphans **permanently** — nothing later re-examined
        them and a subsequent refresh triggered no prune.

        The previous version of this docstring called that unreachable ("no pipeline
        path re-indexes the same file twice inside one second"). Both halves of that
        were false, and both were measured rather than argued:

        * **Reachable, and not narrowly.** A back-to-back pair of
          ``index_transcript_chunks`` calls completes in 125–224 ms at this cluster's
          production ``refresh_interval``, and the stale tail survived **11 of 12
          pairs**.
        * **Several callers reach it at once.** Five dispatch sites reach the
          single-file indexing task — ``tasks/transcription/enrich.py``,
          ``tasks/transcription/background.py``, ``services/task_recovery_service.py``,
          ``api/endpoints/files/reprocess.py`` (user-triggered, at any moment, with no
          in-flight or lock check) and ``scripts/corpus_injection/injector.py`` — plus
          the batch loop in ``tasks/reindex_task.py``. The recovery sweep is the
          sharpest: it branches on the index record being *missing*, not on the
          original task having *stopped*, so a file whose indexing is in flight gets a
          second dispatch by design. Those calls are serialised per file by
          :func:`serialised_per_file`, which wraps ``index_transcript_chunks``.

        **What the mechanism now guarantees**, and only this: any orphan that exists
        when :meth:`_orphaned_document_ids` runs is found, whether or not a refresh
        has made it searchable. The probe is realtime; the ``refresh`` below is then
        required because ``delete_by_query`` executes as a **scroll search** and
        therefore cannot see what the probe just found — measured directly, a
        ``delete_by_query`` over 4 unrefreshed documents deletes 0. That is also why
        a ``_seq_no`` or ``_version`` predicate cannot replace the gate: a predicate
        changes which *visible* documents match, it cannot make invisible ones
        visible.

        **What it does NOT guarantee.** It does not order overlapping writers: that is
        the per-file lease's job (:func:`serialised_per_file`), held across the bulk load
        and this prune, so the probe never runs while another writer's tail is still
        unwritten. Outside that lease (a Redis outage fails this key open, see
        ``FAIL_OPEN_LOCKS``) two overlapping calls are again uncoordinated.

        **Cost, measured rather than assumed** (real mapping, 384-d HNSW, 50
        chunks/file, 25 samples, at 5k/15k/30k documents): the probe is
        **4.0–4.8 ms** against the **3.7–4.1 ms** count it replaces. The alternative
        — refreshing unconditionally before the gate — is **95 ms median /
        116–184 ms mean per file**, near-flat in index size because it is dominated
        by building the HNSW graph for the vectors just written, which is **+41 s to
        +79 s on a 432-file reindex that takes 182 s**. Hence the refresh sits behind
        the gate, on the path where a re-chunk actually shrank, and a full reindex
        pays none of it.

        A failure here is logged, not raised: the new chunks are already indexed and
        correct, and the caller must not report a successful index as a failure.

        Args:
            file_uuid: UUID of the media file just indexed.
            keep_count: Number of chunks the new chunking produced.
            organization_id: Organization whose index family holds the file's chunks,
                or ``None`` for the default family.

        Returns:
            Number of stale chunks deleted.
        """
        if not _client.opensearch_client:
            return 0

        index_name = self._rewrite_index_name()
        try:
            stale_ids = self._orphaned_document_ids(
                index_name=self._probe_index_name(organization_id),
                document_id=lambda n: f"{file_uuid}_{n}",
                first_orphan=keep_count,
                plane_query=chunk_plane_query(file_uuid),
                counter_field="chunk_index",
            )
            if not stale_ids:
                return 0

            # The probe read the translog; delete_by_query reads a searcher. Without
            # this the delete matches nothing it was just told about.
            _client.opensearch_client.indices.refresh(index=index_name)
            response = _client.opensearch_client.delete_by_query(
                index=index_name,
                body={"query": chunk_plane_query(file_uuid, from_chunk_index=keep_count)},
                refresh=True,
                conflicts="proceed",
            )
            deleted = int(response.get("deleted", 0))
            conflicts = int(response.get("version_conflicts", 0) or 0)
            logger.info(
                f"Pruned {deleted} stale chunk(s) for file {file_uuid} "
                f"(re-chunk shrank to {keep_count} chunks)"
            )
            # `deleted != len(stale_ids)` has THREE causes and this used to
            # attribute all of them to the first, so a real conflict read as a
            # predicate bug:
            #   fewer  — the predicate declined documents the probe found. The known
            #            cause is a lost pre-v6 compat arm (chunks written before
            #            index v6 carry no `doc_type`), or documents skipped by
            #            `conflicts="proceed"` — which `conflicts` distinguishes.
            #   more   — the range delete removed documents the probe did not
            #            enumerate. Normal and healthy: the probe is a boolean gate
            #            over a windowed id walk, the delete is a range.
            if conflicts:
                logger.warning(
                    f"Stale-chunk prune for file {file_uuid} skipped {conflicts} document(s) "
                    "on version conflict; they keep their stale content until the next prune"
                )
            elif deleted < len(stale_ids):
                logger.warning(
                    f"Stale-chunk prune for file {file_uuid} found {len(stale_ids)} "
                    f"orphan id(s) but the chunk-plane predicate deleted only {deleted} — "
                    "the predicate is narrower than the id probe"
                )
            return deleted
        except OpenSearchException as e:
            logger.exception(
                f"Could not prune stale chunks for file {file_uuid} "
                f"(chunks >= {keep_count} may still be searchable): {e}"
            )
            return 0
