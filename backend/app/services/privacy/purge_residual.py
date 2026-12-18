"""Residual verification of a voiceprint / inferred-gender purge (issue #1280).

A purge that reports success without looking is a claim. After each pass, in a FRESH session and
after an OpenSearch refresh, this measures what the pass was supposed to remove, in the purged
scope. Every value must be 0. A value that could not be measured is reported as unverified, never
as 0: an unreachable store must not read as an empty one.

Only counts leave this module (no names, no ids).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING
from typing import Any

from app.services.privacy import purge_queries
from app.services.privacy import purge_residual_queries as q
from app.services.privacy.measure import Residual
from app.services.privacy.purge_voiceprints import org_stamp_clause

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.services.privacy.purge_scope import PurgeScope
    from app.services.privacy.purge_voiceprints import VoiceprintTargets

#: The measures of a voiceprint purge, in the order they are shown.
VOICEPRINT_RESIDUAL_KEYS = (
    "speaker_identities_machine",
    "speaker_identity_provenance",
    "voiceprint_suggestions",
    "voiceprint_suggestion_details",
    "voiceprint_identity_history",
    "speaker_matches",
    "unpromoted_cluster_members",
    "profiles_with_embeddings",
    "speaker_docs",
    "profile_docs",
    "cluster_docs",
)

GENDER_RESIDUAL_KEYS = ("speakers_with_inferred_gender",)


def measure_voiceprint_residual(
    scope: PurgeScope,
    targets: VoiceprintTargets,
    *,
    session_factory: Callable[[], Session],
    errors: list[dict[str, Any]],
) -> Residual:
    """Measure the voiceprint stores of ``scope`` after a pass."""
    from app.services.privacy.gdpr_voiceprint_erasure import count_speaker_docs_by_ids

    result = Residual()
    db = session_factory()
    try:
        result.counts.update(q.voiceprint_residual_counts(db, scope))
    finally:
        db.close()

    ids = targets.doc_ids()
    for key, kind in (
        ("speaker_docs", "speaker"),
        ("profile_docs", "profile"),
        ("cluster_docs", "cluster"),
    ):
        found = count_speaker_docs_by_ids(
            ids[kind],
            also=org_stamp_clause(scope, kind, keeps_protected=targets.keeps_protected),
            errors=errors,
        )
        if found is None:
            result.unverified.append(key)
        else:
            result.counts[key] = found
    return result


def measure_gender_residual(
    scope: PurgeScope, *, session_factory: Callable[[], Session]
) -> Residual:
    """Speakers in scope still carrying an inferred (unconfirmed) gender."""
    db = session_factory()
    try:
        remaining = purge_queries.count_inferred_gender(db, scope)
    finally:
        db.close()
    return Residual(counts={"speakers_with_inferred_gender": remaining})
