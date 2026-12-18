"""Re-check identities against the migrated voices. Questions for a person; never a relabel.

Nothing in this module writes ``display_name``, ``profile_id``, ``suggested_name`` or
``identity_source``: its only writes are review rows (``repository.insert_reviews``, idempotent
per open ``(speaker, reason)``) and the run's cursor.

* **Machine identities** (``voiceprint`` / ``voiceprint_link`` as read NOW): the speaker's v5
  vector is matched against its owner's profiles in its file's tenant with the matcher's own
  query (``msearch_profile_knn_batch``, which converts each ``_score`` to RAW cosine through
  ``raw_cosine_from_opensearch_score``) at the matcher's auto-link threshold
  (``ConfidenceLevel.HIGH``). Top-1 is the current profile: nothing. Top-1 is another profile:
  ``rematch_disagrees`` with the candidate, unless a correction blocks it (blacklist or a
  cannot-link partner on that profile), in which case ``low_confidence`` with no candidate.
  No match at all: ``low_confidence``.
* **Human-linked speakers** (``human``, or NULL with a profile): the cosine of two unit vectors
  is ``numpy.dot``, already raw, never converted. Below ``outlier_threshold``: ``outlier``.
"""

from __future__ import annotations

import logging
from collections import defaultdict

import numpy as np
from sqlalchemy.orm import Session

from app.services.access.permission_service import PermissionService
from app.services.opensearch_service.profiles import msearch_profile_knn_batch
from app.services.opensearch_service.speaker_read import get_speaker_embeddings_batch
from app.services.speaker_matching.thresholds import ConfidenceLevel
from app.services.speakers.speaker_identity_rules import blacklisted_profile_ids
from app.services.speakers.speaker_identity_rules import cannot_link_partners
from app.services.voiceprint_upgrade import _db
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.repository import worker_reads as reads
from app.services.voiceprint_upgrade.repository.reviews import NewReview
from app.services.voiceprint_upgrade.repository.runs import RunRow
from app.services.voiceprint_upgrade.repository.scans import RematchSpeaker
from app.services.voiceprint_upgrade.step_types import StepResult
from app.services.voiceprint_upgrade.step_types import read_thresholds
from app.services.voiceprint_upgrade.vocab import Phase
from app.services.voiceprint_upgrade.vocab import ReviewReason

logger = logging.getLogger(__name__)

BATCH = 200
KNN_K = 5
MACHINE = "machine"
HUMAN = "human"


def _review(
    run: RunRow,
    sp: RematchSpeaker,
    reason: ReviewReason,
    *,
    candidate_profile_id: int | None = None,
    confidence: float | None = None,
) -> NewReview:
    return NewReview(
        speaker_id=sp.speaker_id,
        media_file_id=sp.media_file_id,
        owner_user_id=sp.user_id,
        organization_id=sp.organization_id,
        reason=reason,
        current_profile_id=sp.profile_id,
        run_id=run.id,
        candidate_profile_id=candidate_profile_id,
        confidence=confidence,
    )


def _blocked(db: Session, speaker_ids: list[int]) -> dict[int, set[int]]:
    """Profiles each speaker may never be proposed for (blacklist, cannot-link partners)."""
    blocked = blacklisted_profile_ids(db, speaker_ids)
    partners = cannot_link_partners(db, speaker_ids)
    linked = reads.linked_profiles(db, sorted({p for ps in partners.values() for p in ps}))
    for sid, ps in partners.items():
        blocked.setdefault(sid, set()).update(linked[p] for p in ps if p in linked)
    return blocked


def accessible_profiles(db: Session, page: list[RematchSpeaker]) -> dict[int, set[int]]:
    """Return each file's matchable profiles.

    Computed as the upload matcher does (shared collections included): one lookup per distinct
    file of the page, never per speaker.
    """
    return {
        file_id: PermissionService.get_accessible_profile_ids_for_file(db, user_id, file_id)
        for file_id, user_id in {(sp.media_file_id, sp.user_id) for sp in page}
    }


def machine_reviews(
    run: RunRow,
    page: list[RematchSpeaker],
    blocked: dict[int, set[int]],
    accessible: dict[int, set[int]],
) -> list[NewReview]:
    """The rule for machine identities over one page (no session open).

    The kNN runs per file with that file's accessible profiles, like the upload matcher, so a
    candidate is one the matcher itself could have proposed.
    """
    vectors = get_speaker_embeddings_batch([sp.speaker_uuid for sp in page], strict=True)
    groups: dict[int, dict[str, list[float]]] = defaultdict(dict)
    scope: dict[int, tuple[int, int | None]] = {}
    for sp in page:
        if sp.speaker_uuid in vectors:
            groups[sp.media_file_id][sp.speaker_uuid] = vectors[sp.speaker_uuid]
            scope[sp.media_file_id] = (sp.user_id, sp.organization_id)
    matches: dict[str, list[dict]] = {}
    for file_id, embeddings in groups.items():
        user_id, org_id = scope[file_id]
        matches.update(
            msearch_profile_knn_batch(
                embeddings,
                user_id,
                threshold=ConfidenceLevel.HIGH,
                k=KNN_K,
                accessible_profile_ids=accessible.get(file_id),
                organization_id=org_id,
                strict=True,
            )
        )
    reviews: list[NewReview] = []
    for sp in page:
        if sp.speaker_uuid not in vectors:
            continue
        ranked = sorted(
            matches.get(sp.speaker_uuid, []), key=lambda m: m["similarity"], reverse=True
        )
        top = ranked[0] if ranked else None
        if top is not None and top.get("profile_id") == sp.profile_id:
            continue
        if top is None or top.get("profile_id") is None:
            reviews.append(_review(run, sp, ReviewReason.LOW_CONFIDENCE))
            continue
        candidate = int(top["profile_id"])
        if candidate in blocked.get(sp.speaker_id, set()):
            reviews.append(_review(run, sp, ReviewReason.LOW_CONFIDENCE))
        else:
            reviews.append(
                _review(
                    run,
                    sp,
                    ReviewReason.REMATCH_DISAGREES,
                    candidate_profile_id=candidate,
                    confidence=float(top["similarity"]),
                )
            )
    return reviews


def outlier_reviews(
    run: RunRow, page: list[RematchSpeaker], profile_uuid: dict[int, str], threshold: float
) -> list[NewReview]:
    """Human-linked members whose voice is far from their profile's (no session open)."""
    ids = [sp.speaker_uuid for sp in page]
    ids += sorted({f"profile_{u}" for u in profile_uuid.values()})
    vectors = get_speaker_embeddings_batch(ids, strict=True)
    reviews: list[NewReview] = []
    for sp in page:
        speaker_vec = vectors.get(sp.speaker_uuid)
        profile_vec = vectors.get(f"profile_{profile_uuid.get(sp.profile_id)}")
        if speaker_vec is None or profile_vec is None:
            continue
        cosine = float(np.dot(np.asarray(speaker_vec), np.asarray(profile_vec)))
        if cosine < threshold:
            reviews.append(_review(run, sp, ReviewReason.OUTLIER, confidence=cosine))
    return reviews


def run_rematch(run: RunRow) -> StepResult:
    """One page of ≤ 200 speakers: machine identities first, then human-linked ones."""
    cursor = run.cursor or {}
    stage = cursor.get("stage", MACHINE)
    after = int(cursor.get("after", 0))
    with _db.session_scope() as db:
        if stage == MACHINE:
            page = repo.machine_identity_speakers(db, run.id, after, BATCH)
            blocked = _blocked(db, [sp.speaker_id for sp in page])
            accessible = accessible_profiles(db, page)
        else:
            page = repo.human_linked_speakers(db, run.id, after, BATCH)
            uuids = reads.profile_uuids(db, [sp.profile_id for sp in page])
            threshold = read_thresholds(db).outlier_threshold
    if page and stage == MACHINE:
        reviews = machine_reviews(run, page, blocked, accessible)
    elif page:
        reviews = outlier_reviews(run, page, uuids, threshold)
    else:
        reviews = []
    with _db.session_scope() as db:
        created = repo.insert_reviews(db, reviews)
        if page:
            nxt = {"stage": stage, "after": max(sp.speaker_id for sp in page)}
            repo.set_run_progress(db, run.id, Phase.REMATCH, nxt)
        elif stage == MACHINE:
            repo.set_run_progress(db, run.id, Phase.REMATCH, {"stage": HUMAN, "after": 0})
        else:
            repo.set_run_progress(db, run.id, Phase.CATCHUP, {})
    if created:
        logger.info("Voiceprint upgrade %s: %d %s review(s)", run.uuid, created, stage)
    return StepResult.pace()
