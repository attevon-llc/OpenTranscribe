"""GDPR erasure of voiceprint (biometric) documents in the OpenSearch speaker indices.

The speaker and profile embeddings are not reachable by a Postgres ``ON DELETE CASCADE``,
so ``gdpr_erasure_service`` deletes them here, and the privacy purge
(``services/privacy/purge_voiceprints.py`` and ``purge_residual.py``) reuses the same
index enumeration to delete and then measure by document id. Nothing here raises: every
failure is appended to the caller's ``errors`` list so the erasure audits PARTIAL.
"""

import logging
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from opensearchpy.exceptions import OpenSearchException

from app.services.live import voiceprint_events

logger = logging.getLogger(__name__)


def _erase_speaker_voiceprints(
    *,
    user_id: int | None = None,
    organization_id: int | None = None,
    personal_only: bool = False,
    created_before: datetime | None = None,
    keep: list[dict[str, Any]] | None = None,
    keep_ids: Iterable[str] = (),
    errors: list[dict[str, Any]] | None = None,
) -> int:
    """Delete speaker/profile embedding docs (biometric data) from OpenSearch.

    Scopes by ``user_id`` and/or ``organization_id`` (both given = the
    intersection, i.e. one member's docs within one org) and runs a
    ``delete_by_query`` across the v5 + v3 + v4 + alias speaker indices **and the
    legacy ``speakers_v3_backup``**. The legacy indexes are not optional housekeeping: until
    v0.8.0 the bootstrap reindexed the backup into ``speakers_v3`` whenever v3 was found empty
    (``_restore_v3_from_backup``, since deleted), which resurrected erased voiceprints, and the
    voiceprint upgrade reads whatever legacy index an install still has, so an erased voiceprint
    left in one would be re-created in ``speakers_v5``. Legacy installs only: the legacy indexes
    do not exist on a fresh one, and ``indices.exists`` skips them.
    Best-effort: a down/absent OpenSearch never blocks the relational +
    storage erasure (those are the legally-binding deletions; this catches
    orphaned biometric docs).

    Args:
        user_id: Scope the deletion to one user.
        organization_id: Scope the deletion to one organization.
        created_before: Only documents whose ``created_at`` is at or before this instant (the
            automatic org-member re-run after a restore). A document with no ``created_at`` does
            not match and is left in place.
        keep: ``must_not`` clauses naming documents to leave in place whatever the scope says
            (the org-member re-run keeps what the member was handed after the erasure:
            ``erasure_org_member_rerun.AcquiredAfter.must_not``).
        keep_ids: Document ids the stamp also matches but a legal hold keeps
            (``capture_queries.held_voices``): the speakers of a held file and the profiles and cluster
            centroids holding one of their voices. Excluded with ``must_not``; re-diarizing a
            held file to rebuild them is refused, so a deletion could not be undone.
        personal_only: Also require that the doc carries no organization, i.e. only
            personal-workspace docs (the privacy purge's "personal" scope). Without a
            ``user_id`` this is every user's personal docs. Contradicts
            ``organization_id``: giving both deletes nothing.
        errors: The caller's ``summary["errors"]`` list. Failures are appended
            here so the erasure is audited as PARTIAL rather than SUCCESS —
            biometric data surviving an Art. 17 request must not be recorded as
            a completed erasure.

    Returns the number of voiceprint documents deleted (0 if OpenSearch is
    unavailable).
    """
    if user_id is None and organization_id is None and not personal_only:
        return 0
    if personal_only and organization_id is not None:
        return 0

    terms: list[dict[str, Any]] = []
    if user_id is not None:
        terms.append({"term": {"user_id": user_id}})
    if organization_id is not None:
        terms.append({"term": {"organization_id": organization_id}})
    if created_before is not None:
        terms.append({"range": {"created_at": {"lte": created_before.isoformat()}}})
    must_not: list[dict[str, Any]] = list(keep or [])
    if personal_only:
        must_not.append({"exists": {"field": "organization_id"}})
    kept = list(dict.fromkeys(str(i) for i in keep_ids))
    if kept:
        must_not.append({"ids": {"values": kept}})
    body: dict[str, Any] = {"query": {"bool": {"filter": terms}}}
    if must_not:
        body["query"]["bool"]["must_not"] = must_not

    label = (
        "org " + str(organization_id)
        if organization_id
        else ("user " + str(user_id) if user_id else "personal scope")
    )
    return delete_speaker_docs_by_query(
        body, errors=errors, user_id=user_id, organization_id=organization_id, label=label
    )


def delete_speaker_docs_by_query(
    body: dict[str, Any],
    *,
    errors: list[dict[str, Any]] | None = None,
    user_id: int | None = None,
    organization_id: int | None = None,
    label: str = "",
) -> int:
    """Run ``delete_by_query(body)`` over every speaker index (v3, v4, alias, legacy backup).

    The one place the index set is enumerated. ``_erase_speaker_voiceprints`` builds the scope
    from a user and/or organization; the privacy purge (``services/privacy/purge.py``) also
    needs "everything", which is why the query is a parameter. Failures go to ``errors`` (see
    ``_erase_speaker_voiceprints``); this never raises.

    Returns:
        The number of documents deleted (0 if OpenSearch is unavailable).
    """

    def _record(reason: str) -> None:
        if errors is not None:
            errors.append(
                {
                    "stage": "voiceprints",
                    "user_id": user_id,
                    "org_id": organization_id,
                    "error": reason,
                }
            )

    deleted = 0
    try:
        from app.services.opensearch_service import opensearch_client
        from app.services.opensearch_service.speaker_maintenance import speaker_embedding_indices

        if opensearch_client is None:
            logger.warning("OpenSearch unavailable — skipping voiceprint erasure (orphan docs)")
            _record("OpenSearch client unavailable")
            return 0

        for idx in speaker_embedding_indices():
            try:
                if not opensearch_client.indices.exists(index=idx):
                    continue
                resp = opensearch_client.delete_by_query(
                    index=idx,
                    body=body,
                    refresh=True,
                    conflicts="proceed",
                )
                deleted += int(resp.get("deleted", 0))
                # delete_by_query reports per-document failures in the BODY
                # rather than raising, so a partial sweep of biometric docs
                # would otherwise look identical to a complete one.
                failures = (resp or {}).get("failures") or []
                if failures:
                    _record(f"index {idx}: {len(failures)} document(s) failed to delete")
            except Exception as idx_err:  # best-effort per index
                logger.exception(f"Voiceprint erasure failed on index {idx}: {idx_err}")
                _record(f"index {idx}: {idx_err}")
    except Exception as e:  # OpenSearch optional
        logger.exception(f"Voiceprint erasure skipped (OpenSearch error): {e}")
        _record(str(e))

    if deleted:
        logger.info(f"Erased {deleted} voiceprint doc(s) for {label or 'a scope'}")
        # A query cannot name the profiles it removed: every engine re-validates its indexes.
        voiceprint_events.publish_scope_changed()
    return deleted


_DOC_ID_BATCH = 1000


def _speaker_index_names(client: Any) -> list[str]:
    """The speaker indices that exist (v3, v4, alias, legacy backup), without duplicates."""
    from app.services.opensearch_service.speaker_maintenance import speaker_embedding_indices

    return [idx for idx in speaker_embedding_indices() if client.indices.exists(index=idx)]


def delete_speaker_docs_by_ids(
    doc_ids: Iterable[str],
    *,
    also: dict[str, Any] | None = None,
    errors: list[dict[str, Any]] | None = None,
    label: str = "",
) -> int:
    """Delete speaker-index documents by ``_id`` across every speaker index.

    The privacy purge selects voiceprint documents by the ids Postgres says belong to its scope
    (speaker uuids, ``profile_<uuid>``, ``cluster_<uuid>``), never by the documents' own tenant
    stamp: a document written before the tenant backfill carries no stamp, and a stamp-based
    delete misses it in an organization purge and can reach it from a member's personal one.
    Failures go to ``errors`` and this never raises.

    Args:
        doc_ids: The ``_id`` values to delete.
        also: A query clause for documents to delete IN ADDITION to the ids (an organization
            purge passes the organization's positive stamp, which reaches documents Postgres
            has no row for). Run after the ids, so a document matching both counts once.
        errors: The caller's error list.
        label: For the log line.

    Returns:
        What OpenSearch reports as deleted (0 if it is unavailable), never the number of ids
        asked for.
    """
    ids = list(dict.fromkeys(str(i) for i in doc_ids))
    deleted = 0
    for start in range(0, len(ids), _DOC_ID_BATCH):
        batch = ids[start : start + _DOC_ID_BATCH]
        deleted += delete_speaker_docs_by_query(
            {"query": {"ids": {"values": batch}}}, errors=errors, label=label
        )
    if also is not None:
        deleted += delete_speaker_docs_by_query({"query": also}, errors=errors, label=label)
    voiceprint_events.publish_profile_deletes_by_doc_id(ids)
    return deleted


def existing_speaker_doc_ids(
    doc_ids: Iterable[str], *, errors: list[dict[str, Any]] | None = None
) -> set[str] | None:
    """Which of these ids exist as speaker-index documents: one request per ``_DOC_ID_BATCH``.

    The batched sibling of :func:`count_speaker_docs_by_ids` for callers that need the
    answer per id (a sweep asking about a page of files at once, not one count per file).
    ``None`` means it could not be measured, recorded in ``errors``: an unmeasurable store
    must never read as an empty one.
    """
    ids = list(dict.fromkeys(str(i) for i in doc_ids))
    if not ids:
        return set()
    try:
        from app.services.opensearch_service import opensearch_client

        if opensearch_client is None:
            raise RuntimeError("OpenSearch client unavailable")
        indices = _speaker_index_names(opensearch_client)
        if not indices:
            return set()
        target = ",".join(indices)
        opensearch_client.indices.refresh(index=target)
        found: set[str] = set()
        for start in range(0, len(ids), _DOC_ID_BATCH):
            batch = ids[start : start + _DOC_ID_BATCH]
            # One id can be a hit in every listed index (v3 and v4 both hold it mid-migration),
            # and ``size`` caps the hits, not the distinct ids: room for every copy, so no id in
            # the batch is crowded out. 1,000 ids x 4 indices stays under the default
            # ``index.max_result_window`` of 10,000 (OpenSearch "Paginate results" docs).
            resp = opensearch_client.search(
                index=target,
                body={
                    "size": len(batch) * len(indices),
                    "_source": False,
                    "query": {"ids": {"values": batch}},
                },
            )
            found.update(str(hit["_id"]) for hit in resp.get("hits", {}).get("hits", []))
        return found
    except (RuntimeError, OpenSearchException) as exc:
        logger.warning(f"Voiceprint presence check failed: {exc}")
        if errors is not None:
            errors.append({"stage": "presence_check", "error": str(exc)})
        return None


def count_speaker_docs_by_ids(
    doc_ids: Iterable[str],
    *,
    also: dict[str, Any] | None = None,
    errors: list[dict[str, Any]] | None = None,
) -> int | None:
    """How many of these ids still exist as speaker-index documents, after a refresh.

    The residual check of a purge. The indices are listed in ONE request so an alias and the
    index behind it count a document once. ``None`` means it could not be measured (recorded in
    ``errors``): an unmeasurable store must never read as an empty one.

    ``also`` is the clause :func:`delete_speaker_docs_by_ids` was given: documents matching it
    are counted too, once (an id that also matches it is not counted twice).
    """
    ids = list(dict.fromkeys(str(i) for i in doc_ids))
    if not ids and also is None:
        return 0
    try:
        from app.services.opensearch_service import opensearch_client

        if opensearch_client is None:
            raise RuntimeError("OpenSearch client unavailable")
        indices = _speaker_index_names(opensearch_client)
        if not indices:
            return 0
        target = ",".join(indices)
        opensearch_client.indices.refresh(index=target)
        found = 0
        if also is not None:
            found += int(
                opensearch_client.count(index=target, body={"query": also}).get("count", 0)
            )
        for start in range(0, len(ids), _DOC_ID_BATCH):
            batch = ids[start : start + _DOC_ID_BATCH]
            by_id: dict[str, Any] = {"ids": {"values": batch}}
            query = {"bool": {"filter": [by_id], "must_not": [also]}} if also else by_id
            found += int(
                opensearch_client.count(index=target, body={"query": query}).get("count", 0)
            )
        return found
    except Exception as exc:  # reported, and the caller treats it as unmeasured
        logger.exception(f"Voiceprint residual count failed: {exc}")
        if errors is not None:
            errors.append({"stage": "residual_count", "error": str(exc)})
        return None


def _erase_profile_embedding(profile_uuid: str, errors: list[dict[str, Any]]) -> None:
    """Remove one speaker profile's embedding doc, recording a failure. Never raises.

    A ``False`` from the delete (cluster unreachable, client absent) is a failure too: the
    document is still there, so the erasure is partial and the ledger entry stays deferred for
    the reconciliation sweep to retry. An already-absent document returns ``True``.

    This used to be ``contextlib.suppress(Exception)`` at all three call sites, which is
    the same defect already fixed for the transcript document: a biometric embedding
    that could not be deleted made the erasure report SUCCESS, and the DB row naming
    which document to retry was destroyed in the same pass. Best-effort is right;
    silent is not.
    """
    try:
        from app.services.opensearch_service import remove_profile_embedding

        removed = remove_profile_embedding(profile_uuid)
    except Exception as e:  # record, never abort the relational delete
        logger.exception(f"Profile embedding removal failed for {profile_uuid}: {e}")
        errors.append({"stage": "profile_embedding", "profile_uuid": profile_uuid, "error": str(e)})
        return
    if not removed:
        logger.error(f"Profile embedding {profile_uuid} could not be removed from OpenSearch")
        errors.append(
            {
                "stage": "profile_embedding",
                "profile_uuid": profile_uuid,
                "error": "the OpenSearch delete did not run",
            }
        )
