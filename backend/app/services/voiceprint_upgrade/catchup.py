"""The catch-up phase: proposals, never identities, for files uploaded during the run.

Such a file was matched at upload against whatever profiles had been migrated by then. Catch-up
gives its UNTOUCHED speakers (``repository.catchup.catchup_speakers``: no name, link, identity
source, verification, identity history, blacklist or cannot-link; available, consenting files)
one more look against the rebuilt profiles. A match at the matcher's auto-link threshold becomes
a ``rematch_disagrees`` review with the candidate and its raw cosine, exactly like the re-match
phase; nothing is linked, named, suggested or blended into a centroid (the migration never
relabels, plan R7). The privacy policy and the per-file consent are re-read for the page.
≤ 200 speakers per step, keyset on the speaker id.
"""

from __future__ import annotations

import logging
from collections import defaultdict

from app.services.access.permission_service import PermissionService
from app.services.opensearch_service.profiles import msearch_profile_knn_batch
from app.services.opensearch_service.speaker_read import get_speaker_embeddings_batch
from app.services.privacy.policy import declined_file_ids
from app.services.privacy.policy import voiceprint_decisions
from app.services.speaker_matching.thresholds import ConfidenceLevel
from app.services.voiceprint_upgrade import _db
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.repository.catchup import CatchupSpeaker
from app.services.voiceprint_upgrade.repository.catchup import catchup_speakers
from app.services.voiceprint_upgrade.repository.reviews import NewReview
from app.services.voiceprint_upgrade.repository.runs import RunRow
from app.services.voiceprint_upgrade.step_types import StepResult
from app.services.voiceprint_upgrade.vocab import Phase
from app.services.voiceprint_upgrade.vocab import ReviewReason

logger = logging.getLogger(__name__)

BATCH = 200
KNN_K = 5


def _read(run: RunRow) -> tuple[list[CatchupSpeaker], dict[int, set[int]], int] | None:
    """The page, filtered by the policy and consent, and each file's accessible profiles.

    ``None`` when no speaker is left: the phase is over (and the run moves to verify).
    """
    after = int((run.cursor or {}).get("after", 0))
    with _db.session_scope() as db:
        page = catchup_speakers(db, run.started_at, after, BATCH)
        if not page:
            repo.set_run_progress(db, run.id, Phase.VERIFY, {})
            return None
        decisions = voiceprint_decisions(db, {(s.user_id, s.file_organization_id) for s in page})
        declined = declined_file_ids(db, {s.media_file_id for s in page})
        allowed = [
            s
            for s in page
            if s.media_file_id not in declined
            and decisions.get((s.user_id, s.file_organization_id)) is not None
            and decisions[(s.user_id, s.file_organization_id)].enabled
        ]
        accessible = {
            file_id: PermissionService.get_accessible_profile_ids_for_file(db, user_id, file_id)
            for file_id, user_id in {(s.media_file_id, s.user_id) for s in allowed}
        }
    return allowed, accessible, page[-1].speaker_id


def proposals(
    run: RunRow, speakers: list[CatchupSpeaker], accessible: dict[int, set[int]]
) -> list[NewReview]:
    """A review per speaker whose migrated voice matches a profile at the auto-link threshold."""
    vectors = get_speaker_embeddings_batch([s.speaker_uuid for s in speakers], strict=True)
    by_file: dict[int, list[CatchupSpeaker]] = defaultdict(list)
    for speaker in speakers:
        if speaker.speaker_uuid in vectors:
            by_file[speaker.media_file_id].append(speaker)
    reviews: list[NewReview] = []
    for file_id, members in by_file.items():
        first = members[0]
        matches = msearch_profile_knn_batch(
            {s.speaker_uuid: vectors[s.speaker_uuid] for s in members},
            first.user_id,
            threshold=ConfidenceLevel.HIGH,
            k=KNN_K,
            accessible_profile_ids=accessible.get(file_id),
            organization_id=first.file_organization_id,
            strict=True,
        )
        for speaker in members:
            ranked = sorted(
                matches.get(speaker.speaker_uuid, []), key=lambda m: m["similarity"], reverse=True
            )
            if not ranked or ranked[0].get("profile_id") is None:
                continue
            reviews.append(
                NewReview(
                    speaker_id=speaker.speaker_id,
                    media_file_id=speaker.media_file_id,
                    owner_user_id=speaker.user_id,
                    organization_id=speaker.file_organization_id,
                    reason=ReviewReason.REMATCH_DISAGREES,
                    candidate_profile_id=int(ranked[0]["profile_id"]),
                    confidence=float(ranked[0]["similarity"]),
                    run_id=run.id,
                )
            )
    return reviews


def run_catchup(run: RunRow) -> StepResult:
    """Propose candidates for the next page of untouched speakers; move to verify at the end."""
    read = _read(run)
    if read is None:
        return StepResult.pace()
    speakers, accessible, last_id = read
    reviews = proposals(run, speakers, accessible) if speakers else []
    with _db.session_scope() as db:
        created = repo.insert_reviews(db, reviews)
        # Past the whole page, the speakers the policy filtered out included.
        repo.set_run_progress(db, run.id, Phase.CATCHUP, {"after": last_id})
    if created:
        logger.info("Voiceprint upgrade %s: %d catch-up proposal(s)", run.uuid, created)
    return StepResult.pace()
