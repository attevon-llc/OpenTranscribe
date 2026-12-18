"""
Speaker Update and Profile Management Module.

This module provides automatic speaker profile creation and management functionality.
It handles the core business logic for:
- Automatic profile creation when speakers are labeled
- Cross-video speaker matching and assignment
- Profile embedding updates and consolidation

The module implements intelligent speaker recognition that learns from user labeling
patterns and automatically groups speakers across multiple videos.
"""

import logging
from typing import Any

import numpy as np
from sqlalchemy.orm import Session

from app.api.endpoints.speaker_matching.speaker_match_notify import (
    send_bulk_update_notification as _send_bulk_update_notification,
)
from app.api.endpoints.speakers.speakers_profile_workflow import _update_profile_embedding
from app.api.endpoints.speakers.speakers_profile_workflow import _voiceprints_enabled
from app.core.db_overload import reraise_db_overload
from app.models.speaker import Speaker
from app.models.speaker import SpeakerMatch
from app.services.access import permission_queries
from app.services.embeddings.embedding_mode_service import voiceprint_model_id
from app.services.opensearch_service import get_speaker_embedding
from app.services.privacy import policy as privacy_policy
from app.services.speaker_matching.speaker_match_errors import SuggestionSyncIncompleteError
from app.services.speakers import speaker_label_queries
from app.services.speakers import speaker_lookup_queries
from app.services.speakers.speaker_profile_activity import touch_profile_interaction
from app.services.speakers.speaker_rename_tracker import SpeakerRenameTracker
from app.utils.speaker_identity_detail import ORIGIN_VOICE_MATCH
from app.utils.speaker_identity_detail import voiceprint_detail
from app.utils.speaker_identity_source import record_machine_identity
from app.utils.speaker_identity_source import record_suggestion
from app.utils.speaker_labels import canonical_speaker_label_for_row

logger = logging.getLogger(__name__)

#: ``detail.origin_task`` of what retroactive matching writes (it runs in a Celery task).
RETROACTIVE_ORIGIN_TASK = "retroactive_matching"

#: Confidence at which retroactive matching applies a label instead of only suggesting it.
AUTO_APPLY_CONFIDENCE = 0.75


def calculate_cosine_similarity(embedding1: np.ndarray, embedding2: np.ndarray) -> float:
    """
    Calculate cosine similarity between two voice embeddings.

    This function now delegates to the centralized SimilarityService for
    optimal performance and consistency across the application.

    Args:
        embedding1 (np.ndarray): First voice embedding vector.
        embedding2 (np.ndarray): Second voice embedding vector.

    Returns:
        float: Raw cosine similarity in ``[-1, 1]``, where 1 is identical
            voices. Negatives are real and are not clamped away (issue #690);
            every gate downstream sits well above 0, so a dissimilar pair is
            rejected on its value rather than on a floor.
    """
    from app.services.speakers.similarity_service import SimilarityService

    return SimilarityService.cosine_similarity(embedding1, embedding2)


def _get_profile_uuid(db: Session, profile_id: int | None) -> str | None:
    """Get the UUID string for a profile by its ID."""
    if not profile_id:
        return None
    return speaker_lookup_queries.profile_uuid(db, profile_id)


def _speaker_sync_document(db: Session, speaker: Speaker) -> dict[str, Any]:
    """Snapshot the fields a speaker's search document carries, as **plain data**.

    Reading the profile UUID may cost a second SELECT, so it is resolved here, while
    a session is legitimately open, rather than during the push. Nothing in the
    returned dict is an ORM instance, so the caller can close its transaction before
    any of it reaches the network.
    """
    profile_id = int(speaker.profile_id) if speaker.profile_id else None
    return {
        "speaker_id": int(speaker.id),
        "speaker_uuid": str(speaker.uuid),
        "display_name": str(speaker.display_name) if speaker.display_name else None,
        "profile_id": profile_id,
        "profile_uuid": _get_profile_uuid(db, profile_id),
        "verified": bool(speaker.verified),
    }


def _push_speaker_documents(documents: list[dict[str, Any]]) -> None:
    """Write speaker documents to the search index.

    **Takes no ``Session``.** Two OpenSearch round trips per document, and
    retroactive matching produces one document per matched speaker across the whole
    library — the exact per-item loop that used to run inside a single transaction.
    Each document is pushed independently so one index failure cannot drop the rest,
    matching the previous per-speaker try/except.
    """
    from app.services.opensearch_service import update_speaker_display_name
    from app.services.opensearch_service import update_speaker_profile

    for document in documents:
        try:
            update_speaker_display_name(document["speaker_uuid"], document["display_name"])
            update_speaker_profile(
                speaker_uuid=document["speaker_uuid"],
                profile_id=document["profile_id"],
                profile_uuid=document["profile_uuid"],
                verified=document["verified"],
            )
            logger.info(
                f"Synced speaker {document['speaker_id']} to OpenSearch: "
                f"display_name='{document['display_name']}', "
                f"profile_id={document['profile_id']}, verified={document['verified']}"
            )
        except Exception as e:
            logger.exception(f"Failed to sync speaker {document['speaker_id']} to OpenSearch: {e}")


def _apply_high_confidence_match(
    db: Session,
    speaker: Speaker,
    trigger: dict[str, Any],
    tracker: SpeakerRenameTracker,
    before: str,
) -> dict[str, Any]:
    """Apply automatic labeling for high confidence matches (75%+).

    **Postgres only.** The OpenSearch write this used to do inline is now returned
    as a plain document and pushed by ``_push_speaker_documents`` after the
    transaction commits — one index round trip per auto-applied speaker was
    happening inside the matching transaction, once per match, for the whole library.

    ``before`` is the canonical label (``canonical_speaker_label_for_row`` — the
    SAME resolver the chunk-index writers use, issue #605) captured by the
    caller **before any field on this speaker was written this pass** —
    ``confidence``/``suggested_name`` are set by the caller ahead of the
    75%-confidence branch that reaches this function, and computing "before"
    here instead would already see those, silently comparing the suggestion
    against itself and recording a no-op. The rename this label makes stale is
    recorded on ``tracker`` before the ``display_name`` assignment below,
    because after it Postgres can no longer say what the chunks were indexed
    with (issue #405). ``tracker`` flushes after the caller's commit.

    Returns:
        The speaker's search document.
    """
    detail = _retroactive_detail(trigger, speaker.confidence)
    if _carries_this_match(speaker, trigger, detail):
        # This exact match already labeled the row: a replay of a pass lost with its worker
        # (issue #1159). Writing it again would only restamp the identity and append a
        # second "confirmed" history row; the search document is still pushed.
        return _speaker_sync_document(db, speaker)

    # Read before the first write below: the row lock those writes take is held only until
    # ``_update_profile_embedding`` commits (see its docstring).
    voiceprints_on = bool(trigger["profile_id"]) and _voiceprints_enabled(db, int(speaker.id))
    previous_display_name = speaker.display_name
    speaker.display_name = trigger["display_name"]
    speaker.verified = True
    # A voiceprint wrote this identity, not a person (issue #1280). Set before the tracker
    # computes the "after" label below, which depends on it while voiceprints are off.
    record_machine_identity(speaker, previous_display_name=previous_display_name, detail=detail)

    if trigger["profile_id"]:
        old_profile_id = int(speaker.profile_id) if speaker.profile_id else None
        speaker.profile_id = trigger["profile_id"]
        touch_profile_interaction(db, [int(trigger["profile_id"]), old_profile_id], "auto_link")
        _update_profile_embedding(
            db,
            speaker.id,
            old_profile_id,
            int(trigger["profile_id"]),
            voiceprints_on=voiceprints_on,
        )

    tracker.record(int(speaker.media_file_id), before, canonical_speaker_label_for_row(speaker))

    logger.info(
        f"Auto-applied {trigger['display_name']} to {speaker.name} "
        f"({speaker.confidence:.1%} confidence)"
    )
    return _speaker_sync_document(db, speaker)


def _carries_this_match(speaker: Speaker, trigger: dict[str, Any], detail: dict[str, Any]) -> bool:
    """Did this same match (trigger, similarity, model) already label and link the row?"""
    return (
        speaker.verified is True
        and speaker.display_name == trigger["display_name"]
        and speaker.identity_source_detail == detail
        and (not trigger["profile_id"] or speaker.profile_id == trigger["profile_id"])
    )


def _retroactive_detail(trigger: dict[str, Any], similarity: float | None) -> dict[str, Any]:
    """Origin of a label or suggestion retroactive matching wrote: the speaker a person labeled."""
    return voiceprint_detail(
        ORIGIN_VOICE_MATCH,
        confidence=similarity,
        threshold=AUTO_APPLY_CONFIDENCE,
        matched_speaker_uuid=trigger.get("uuid"),
        matched_profile_uuid=trigger.get("profile_uuid"),
        embedding_model=trigger.get("embedding_model"),
        origin_task=RETROACTIVE_ORIGIN_TASK,
    )


def _score_candidates(
    embedding_array: np.ndarray,
    candidates: list[dict[str, Any]],
    trigger_display_name: str | None,
) -> list[dict[str, Any]]:
    """Fetch each candidate's voiceprint and score it against the labeled speaker.

    **Takes no ``Session``.** This is one OpenSearch read per candidate — every
    speaker the user owns — and it used to run inside the caller's transaction, with
    the write for each match interleaved. Reads and writes are now separated so the
    N round trips happen with nothing held.

    Returns the candidates at or above the 0.5 suggestion floor, each with its
    ``similarity``; ordering follows the input.
    """
    scored: list[dict[str, Any]] = []

    for candidate in candidates:
        # Skip already verified speakers with different names
        if (
            candidate["verified"]
            and candidate["display_name"]
            and candidate["display_name"] != trigger_display_name
        ):
            logger.info(
                f"Skipping speaker {candidate['id']} ({candidate['name']}): "
                f"already verified as '{candidate['display_name']}'"
            )
            continue

        other_embedding = get_speaker_embedding(candidate["uuid"])
        if not other_embedding:
            logger.warning(
                f"No embedding found for speaker {candidate['uuid']} ({candidate['name']})"
            )
            continue

        similarity = calculate_cosine_similarity(embedding_array, np.array(other_embedding))
        logger.info(
            f"Similarity between {trigger_display_name} and {candidate['name']}: {similarity:.3f}"
        )

        if similarity < 0.5:
            continue

        scored.append({**candidate, "similarity": similarity})

    return scored


def _persist_match_results(
    db: Session,
    trigger: dict[str, Any],
    scored: list[dict[str, Any]],
    tracker: SpeakerRenameTracker,
) -> tuple[int, int, list[dict[str, Any]]]:
    """Write every scored match to Postgres.

    Every scored match — **both** confidence tiers, not just the auto-applied
    one — records a before/after pair on ``tracker`` (issue #605). The medium
    tier (50-75%) usually leaves the canonical label unchanged (it writes
    ``suggested_name``/``confidence`` but the resolver only trusts a suggestion
    at ``>= DEFAULT_SUGGESTION_CONFIDENCE_THRESHOLD``), so most calls here are a
    no-op for ``tracker.record`` — EXCEPT when a speaker already carried a
    confident suggestion and this match downgrades its confidence below
    threshold, which genuinely moves the label back to the raw name. Comparing
    the resolved labels directly, rather than trusting the tier split, is also
    what keeps this correct if the two independent 0.75 constants (this
    function's auto-apply cutoff and the resolver's suggestion threshold) ever
    diverge — nothing here assumes they coincide.

    Returns ``(auto_applied_count, suggested_count, documents)`` — ``documents``
    are the search documents for the auto-applied speakers, dispatched by the
    caller once the transaction has committed.
    """
    documents: list[dict[str, Any]] = []
    auto_applied_count = 0
    suggested_count = 0

    if not scored:
        return auto_applied_count, suggested_count, documents

    rows = speaker_lookup_queries.speakers_by_id(db, [m["id"] for m in scored])

    for match in scored:
        speaker = rows.get(match["id"])
        if speaker is None:
            continue

        # Captured before ANY write below — `confidence`/`suggested_name` are
        # about to change and canonical_speaker_label_for_row would otherwise
        # compare the suggestion against itself.
        before = canonical_speaker_label_for_row(speaker)

        similarity = match["similarity"]
        record_suggestion(
            speaker,
            source="voice_match",
            name=trigger["display_name"],
            confidence=similarity,
            detail=_retroactive_detail(trigger, similarity),
            # An auto-apply below makes the voiceprint's the identity of the row.
            identity_follows=similarity >= AUTO_APPLY_CONFIDENCE,
        )
        store_speaker_match(trigger["id"], speaker.id, similarity, db)

        if similarity >= AUTO_APPLY_CONFIDENCE:
            documents.append(_apply_high_confidence_match(db, speaker, trigger, tracker, before))
            auto_applied_count += 1
            continue

        # Medium confidence (50-75%): just suggest, no `display_name` write.
        # See the docstring above for why this still records — usually a no-op,
        # occasionally a real downgrade.
        tracker.record(int(speaker.media_file_id), before, canonical_speaker_label_for_row(speaker))
        logger.info(
            f"Suggested {trigger['display_name']} for {speaker.name} ({similarity:.1%} confidence)"
        )
        suggested_count += 1

    return auto_applied_count, suggested_count, documents


def _load_suggestion_speaker_documents(
    db: Session, trigger: dict[str, Any]
) -> list[dict[str, Any]]:
    """Snapshot every medium-confidence suggestion this label produced.

    Postgres only — the documents it returns are pushed later, with no session
    open. The caller must have committed first: ``autoflush`` is off on this
    project's sessionmaker, so pending confidences would otherwise be invisible to
    the filter below.
    A Postgres error propagates: ``[]`` means "nothing to sync".
    """
    suggestion_speakers = speaker_label_queries.medium_confidence_suggestions(
        db, trigger["user_id"], trigger["organization_id"], trigger["display_name"]
    )
    return [_speaker_sync_document(db, speaker) for speaker in suggestion_speakers]


def _blocked_candidate_ids(
    db: Session, trigger: dict[str, Any], candidate_ids: list[int]
) -> set[int]:
    """Candidates a user's correction forbids from taking the trigger's identity (#1233).

    A speaker unassigned from the trigger's profile, cannot-link with the trigger, or
    blocked from a profile carrying the trigger's name (``blocked_profile_names``, which
    also covers a profile its cannot-link partners hold) is skipped entirely — neither
    auto-applied nor suggested — so a matching pass never silently re-labels a section
    the user said is someone else.
    """
    from app.services.speakers.speaker_identity_rules import blacklisted_profile_ids
    from app.services.speakers.speaker_identity_rules import blocked_profile_names
    from app.services.speakers.speaker_identity_rules import cannot_link_partners

    if not candidate_ids:
        return set()
    partners = cannot_link_partners(db, [trigger["id"]])[trigger["id"]]
    by_profile = blacklisted_profile_ids(db, candidate_ids)
    by_name = blocked_profile_names(db, candidate_ids)
    name = (trigger["display_name"] or "").casefold()
    return {
        cid
        for cid in candidate_ids
        if cid in partners
        or (trigger["profile_id"] is not None and trigger["profile_id"] in by_profile[cid])
        or (name and name in by_name[cid])
    }


def _snapshot_trigger(db: Session, updated_speaker: Speaker) -> dict[str, Any]:
    """Phase 0 snapshot of the labeled speaker as plain data (no ORM instance escapes)."""
    return {
        "id": int(updated_speaker.id),
        "uuid": str(updated_speaker.uuid),
        "user_id": int(updated_speaker.user_id),
        "display_name": str(updated_speaker.display_name) if updated_speaker.display_name else None,
        "profile_id": int(updated_speaker.profile_id) if updated_speaker.profile_id else None,
        # Candidates are confined to the tenant of the labeled speaker's file.
        "organization_id": permission_queries.file_organization_id(
            db, updated_speaker.media_file_id
        ),
        "profile_uuid": _get_profile_uuid(
            db, int(updated_speaker.profile_id) if updated_speaker.profile_id else None
        ),
        "embedding_model": voiceprint_model_id(),
    }


def _load_candidates(db: Session, trigger: dict[str, Any]) -> list[dict[str, Any]]:
    """The user's other in-tenant speakers on unheld files, minus those a correction forbids."""
    candidates = [
        {
            "id": int(row.id),
            "uuid": str(row.uuid),
            "name": str(row.name),
            "display_name": row.display_name,
            "verified": bool(row.verified),
        }
        for row in speaker_label_queries.candidate_speaker_rows(
            db, trigger["user_id"], trigger["id"], trigger["organization_id"]
        )
    ]
    blocked = _blocked_candidate_ids(db, trigger, [c["id"] for c in candidates])
    return [c for c in candidates if c["id"] not in blocked]


def _persist_and_commit(
    db: Session,
    trigger: dict[str, Any],
    scored: list[dict[str, Any]],
    tracker: SpeakerRenameTracker,
) -> tuple[int, int, list[dict[str, Any]]]:
    """Phase 2: write the matches, commit, then flush the rename tracker.

    Returns ``(auto_applied_count, suggested_count, documents)``.
    """
    auto_applied_count, suggested_count, documents = _persist_match_results(
        db, trigger, scored, tracker
    )
    db.commit()
    # Flushed here, with the session still open post-commit — matches the
    # commit-then-flush idiom `SpeakerMatchingService`/`SpeakerClusteringService`
    # use for the same tracker (issue #605): a rolled-back match must never
    # reach the index, so this must run after the commit, not before it.
    tracker.flush(db)
    return auto_applied_count, suggested_count, documents


def trigger_retroactive_matching(updated_speaker: Speaker, db: Session) -> dict[str, int]:
    """
    Apply retroactive voice matching when a speaker is labeled.

    This function implements intelligent cross-video speaker recognition:
    1. Compares the newly labeled speaker's voice against all other speakers
    2. Auto-applies labels for high confidence matches (>=75%)
    3. Creates suggestions for medium confidence matches (50-74%)
    4. Automatically assigns matched speakers to the same profile

    The function uses voice embedding similarity to identify the same speaker
    across different videos and automatically consolidates them under a single
    profile, reducing manual labeling effort.

    Args:
        updated_speaker (Speaker): The speaker that was just labeled by the user.
        db (Session): SQLAlchemy database session.

    Returns:
        dict with 'auto_applied_count' and 'suggested_count' keys. Zeros mean
        nothing matched; a failure raises (after rollback), never returns zeros.

    Note:
        - Only processes unverified speakers or those with matching names
        - Updates profile embeddings for all automatically assigned speakers
        - Logs detailed information about matching decisions for debugging

    Session lifetime:
        This runs in ``process_speaker_update_background`` and used to hold the
        caller's transaction across *every* phase — one OpenSearch voiceprint read
        per speaker the user owns, plus two index writes per match. A plain SELECT
        holds ACCESS SHARE for the life of its transaction, so that queued every
        ``ALTER TABLE`` (an Alembic upgrade) and pinned the vacuum horizon for as
        long as the whole pass took. It is now read → commit → score (no
        transaction) → write → commit → push (no transaction). The ``db.commit()``
        calls are deliberate: they are what actually releases the locks, and this
        function has always owned the transaction boundary here (the pre-split code
        committed mid-body too).
    """
    # Accumulates chunk-plane label changes across every scored match — both
    # confidence tiers (issue #605) — and flushes once, after Phase 2 commits.
    tracker = SpeakerRenameTracker()
    speaker_id = updated_speaker.id

    try:
        # Phase 0 — snapshot the labeled speaker as plain data, then release the
        # transaction the caller handed us. Nothing below touches the instance.
        trigger = _snapshot_trigger(db, updated_speaker)
        # Privacy policy (#1280), asked fresh at run time: this task is queued, so the switch
        # may have flipped since the label was saved. Matching reads every voiceprint the
        # user owns and writes voice_match suggestions, none of which may happen while off.
        decision = privacy_policy.voiceprint_decision(
            db,
            user_id=trigger["user_id"],
            organization_id=trigger["organization_id"],
            media_file_id=int(updated_speaker.media_file_id),
        )
        if not decision.enabled:
            logger.info(
                f"Retroactive matching for speaker {trigger['id']} skipped by privacy policy "
                f"(locked_by={decision.locked_by})"
            )
            db.commit()
            return {"auto_applied_count": 0, "suggested_count": 0}

        logger.info(
            f"Starting retroactive matching for speaker {trigger['id']} "
            f"labeled as '{trigger['display_name']}'"
        )
        db.commit()

        # Phase 1 — voiceprints and similarity. NO transaction is open here.
        embedding = get_speaker_embedding(trigger["uuid"])
        if not embedding:
            logger.warning(f"No embedding found for speaker {trigger['uuid']}")
            return {"auto_applied_count": 0, "suggested_count": 0}

        embedding_array = np.array(embedding)

        candidates = _load_candidates(db, trigger)
        db.commit()

        logger.info(
            f"Checking {len(candidates)} speakers for matches with {trigger['display_name']}"
        )
        scored = _score_candidates(embedding_array, candidates, trigger["display_name"])

        # Phase 2 — the writes, then commit so the suggestion snapshot below sees
        # them (autoflush is off) and the locks are released before the push.
        auto_applied_count, suggested_count, documents = _persist_and_commit(
            db, trigger, scored, tracker
        )
        # A failed suggestion load must not drop the index push of matches Postgres
        # already committed above: push and notify first, then raise. A database overload
        # is raised as itself, so the caller sees the overload rather than a partial
        # result; anything else carries the real counts.
        try:
            documents.extend(_load_suggestion_speaker_documents(db, trigger))
            db.commit()
        except Exception as exc:
            logger.exception(f"Suggestion-speaker sync load failed for speaker {speaker_id}")
            db.rollback()
            _push_speaker_documents(documents)
            _send_bulk_update_notification(trigger, auto_applied_count, suggested_count)
            reraise_db_overload(exc)
            raise SuggestionSyncIncompleteError(auto_applied_count, suggested_count) from exc

        # Phase 3 — index writes. NO transaction is open here.
        _push_speaker_documents(documents)

        logger.info(
            f"Retroactive matching complete: {auto_applied_count} auto-applied, {suggested_count} suggested"
        )

        _send_bulk_update_notification(trigger, auto_applied_count, suggested_count)

        return {"auto_applied_count": auto_applied_count, "suggested_count": suggested_count}

    except Exception:
        logger.exception(f"Error in retroactive matching for speaker {speaker_id}")
        db.rollback()
        tracker.discard()
        raise


def store_speaker_match(speaker1_id: int, speaker2_id: int, confidence: float, db: Session) -> None:
    """
    Store or update a speaker voice similarity match in the database.

    Maintains a record of voice similarity scores between speakers for
    analytics and debugging purposes. Uses consistent ID ordering to
    avoid duplicate entries.

    Args:
        speaker1_id (int): ID of the first speaker.
        speaker2_id (int): ID of the second speaker.
        confidence (float): Voice similarity confidence score (0-1).
        db (Session): SQLAlchemy database session.

    Returns:
        None
    """
    # Ensure consistent ordering (smaller ID first)
    smaller_id = min(speaker1_id, speaker2_id)
    larger_id = max(speaker1_id, speaker2_id)

    # Check if match already exists
    existing_match = speaker_lookup_queries.speaker_match_for_pair(db, smaller_id, larger_id)

    if existing_match:
        # Update confidence if higher
        if confidence > existing_match.confidence:
            existing_match.confidence = confidence
    else:
        # Create new match
        speaker_match = SpeakerMatch(
            speaker1_id=smaller_id, speaker2_id=larger_id, confidence=confidence
        )
        db.add(speaker_match)
