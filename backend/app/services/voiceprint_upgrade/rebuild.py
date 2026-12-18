"""Rebuild profiles and clusters from the migrated voices, ≤ 50 per step, with the existing rules.

No averaging code lives here: each page goes through ``speaker_cleanup.reconcile_speaker_impact``,
the one implementation of "make the aggregates agree with Postgres". That applies the declined-
file exclusion (privacy invariant P4, ``policy.declined_file_ids``), erases an aggregate that
cannot be rebuilt, and keeps the singleton / empty / promoted cluster rules. A profile left with
no member vector is marked ``needs_sample`` by ``update_profile_embedding`` itself.

* ``rebuild_profiles_1``: profiles linked to a phase-1 speaker, so matching against every
  human-linked profile is live again before phases 2 and 3 run.
* ``rebuild_profiles_2``: EVERY profile, so verify finds each one ``ok`` with a v5 document or
  ``needs_sample`` without one (a profile whose voices were all out of scope included).
* ``rebuild_clusters``: clusters holding a speaker this run wrote.

``reconcile_speaker_impact`` takes the session it reads with and commits before its OpenSearch
work; it is a background path here, so its residuals are counted in ``totals.residuals`` and
logged, never raised (``raise_if_incomplete`` is the request-path form).
"""

from __future__ import annotations

import logging
from collections import defaultdict

from app.services.speakers.profile_embedding_service import ProfileEmbeddingService
from app.services.speakers.speaker_cleanup import SpeakerImpact
from app.services.speakers.speaker_cleanup import reconcile_speaker_impact
from app.services.voiceprint_upgrade import _db
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.repository import holds
from app.services.voiceprint_upgrade.repository import worker_reads as reads
from app.services.voiceprint_upgrade.repository.runs import RunRow
from app.services.voiceprint_upgrade.step_types import StepResult
from app.services.voiceprint_upgrade.vocab import Phase

logger = logging.getLogger(__name__)

BATCH = 50

NEXT_PHASE = {
    Phase.REBUILD_PROFILES_1: Phase.EMBED_2,
    Phase.REBUILD_PROFILES_2: Phase.EMBED_3,
    Phase.REBUILD_CLUSTERS: Phase.REMATCH,
}


def _after(run: RunRow) -> int:
    return int((run.cursor or {}).get("after", 0))


def _profile_page(run: RunRow, phase: Phase) -> tuple[list[tuple[int, int]], set[int]]:
    """``(profile_id, owner_id)`` of the next page, and which of them hold a held voice."""
    with _db.session_scope() as db:
        if phase == Phase.REBUILD_PROFILES_1:
            refs = repo.profiles_to_rebuild(db, run.id, 1, _after(run), BATCH)
            page = [(p.id, p.user_id) for p in refs]
        else:
            page = [(p.id, p.user_id) for p in reads.profiles_page(db, _after(run), BATCH)]
        return page, holds.held_profile_ids(db, [p for p, _ in page])


def _rebuild_held(profile_ids: set[int]) -> None:
    """Refresh a held profile's centroid from whatever members migrated, never erase it.

    ``strict=False``: with no member vector the stored centroid is left as it is (the strict
    reconcile would erase it, and a held file's voice cannot be recomputed). ``held.py`` then
    keeps the legacy index while such a profile has no v5 copy.
    """
    for profile_id in sorted(profile_ids):
        with _db.session_scope() as db:
            ProfileEmbeddingService.update_profile_embedding(db, profile_id, strict=False)


def _cluster_page(run: RunRow) -> list[tuple[int, str, int]]:
    """``(cluster_id, uuid, owner_id)`` of the next page."""
    with _db.session_scope() as db:
        refs = repo.clusters_to_rebuild(db, run.id, _after(run), BATCH)
    return [(c.id, c.uuid, c.user_id) for c in refs]


def _reconcile(impacts: list[SpeakerImpact]) -> int:
    """Run each owner's impact; return how many residual stores were left."""
    residuals = 0
    for impact in impacts:
        with _db.session_scope() as db:
            residuals += len(reconcile_speaker_impact(db, impact))
    return residuals


def _finish_page(run: RunRow, phase: Phase, last_id: int | None, residuals: int) -> StepResult:
    with _db.session_scope() as db:
        if residuals:
            repo.bump_totals(db, run.id, {"residuals": residuals})
        if last_id is None:
            repo.set_run_progress(db, run.id, NEXT_PHASE[phase], {})
        else:
            repo.set_run_progress(db, run.id, phase, {"after": last_id})
    if residuals:
        logger.error("Voiceprint upgrade %s: %d aggregate residual(s)", run.uuid, residuals)
    return StepResult.pace()


def run_rebuild_profiles(run: RunRow) -> StepResult:
    """Rebuild the next ≤ 50 profiles of the phase's set, grouped by owner."""
    phase = Phase(run.phase)
    page, held = _profile_page(run, phase)
    if not page:
        return _finish_page(run, phase, None, 0)
    _rebuild_held(held)
    by_owner: dict[int, set[int]] = defaultdict(set)
    for profile_id, owner in page:
        if profile_id not in held:
            by_owner[owner].add(profile_id)
    impacts = [SpeakerImpact(owner_ids={o}, profile_ids=ids) for o, ids in by_owner.items()]
    return _finish_page(run, phase, max(p for p, _ in page), _reconcile(impacts))


def run_rebuild_clusters(run: RunRow) -> StepResult:
    """Rebuild the next ≤ 50 clusters holding a migrated speaker, grouped by owner."""
    page = _cluster_page(run)
    if not page:
        return _finish_page(run, Phase.REBUILD_CLUSTERS, None, 0)
    by_owner: dict[int, set[str]] = defaultdict(set)
    for _, cluster_uuid, owner in page:
        by_owner[owner].add(cluster_uuid)
    impacts = [SpeakerImpact(owner_ids={o}, cluster_uuids=ids) for o, ids in by_owner.items()]
    return _finish_page(
        run, Phase.REBUILD_CLUSTERS, max(c for c, _, _ in page), _reconcile(impacts)
    )
