"""Fail closed on legal holds: never retire the only copy of a held file's voiceprint.

Until the owner rules on open question O-2 (plan §16), a voiceprint of a held file is treated
as content to preserve, the way erasure keeps it (``gdpr_voiceprint_erasure`` ``keep_ids``) and
re-diarizing refuses it (``hold_guard.DESTROY_DERIVED_REFUSAL``). A held speaker, profile or
cluster centroid (erasure keeps ``cluster_<uuid>`` for a hold too) whose
document is still in the legacy index but has no copy in ``speakers_v5`` (low quality, too little
speech, missing media, a failed or declined item, a profile whose members did not migrate) is a
voice the finish step would destroy. Verify and finish both ask :func:`unmigrated_held_voices`;
any gap pauses the run with ``held_voiceprints_unmigrated`` and leaves every legacy index alone.
Releasing the hold (or the owner's O-2 ruling) is what lets the run finish.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field

from sqlalchemy.orm import Session

from app.core.embedding_models import get_speaker_index_v5
from app.services.voiceprint_upgrade import _db
from app.services.voiceprint_upgrade import source_index
from app.services.voiceprint_upgrade.repository import holds
from app.services.voiceprint_upgrade.repository.runs import RunRow

PAGE = 500
#: How many uuids the admin notification lists (the counts are exact).
SAMPLE = 50


@dataclass
class HeldGap:
    """Held voices whose only copy is in the legacy index. Counts exact, uuids sampled."""

    speakers: int = 0
    profiles: int = 0
    clusters: int = 0
    speaker_uuids: list[str] = field(default_factory=list)
    profile_uuids: list[str] = field(default_factory=list)
    cluster_uuids: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        """True when any speaker, profile or cluster is held."""
        return bool(self.speakers or self.profiles or self.clusters)

    def to_json(self) -> dict[str, object]:
        """The held counts and uuids as JSON-safe data."""
        return {
            "held_speakers_unmigrated": self.speakers,
            "held_profiles_unmigrated": self.profiles,
            "held_clusters_unmigrated": self.clusters,
            "speaker_uuids": self.speaker_uuids,
            "profile_uuids": self.profile_uuids,
            "cluster_uuids": self.cluster_uuids,
        }


def _only_in_legacy(source: str, doc_ids: list[str]) -> list[str]:
    legacy = source_index.existing_ids(source, doc_ids)
    if not legacy:
        return []
    migrated = source_index.existing_ids(get_speaker_index_v5(), sorted(legacy))
    return sorted(legacy - migrated)


def _legacy_only(
    run: RunRow, read_page: Callable[[Session, int, int], list[tuple[int, str]]], prefix: str
) -> tuple[int, list[str]]:
    """Count and sample the documents of one keyset walk that exist only in the legacy index.

    The documents are ``prefix + uuid``. A short read session per page; none is open during the
    OpenSearch reads.
    """
    count, after = 0, 0
    sample: list[str] = []
    while True:
        with _db.session_scope() as db:
            page = read_page(db, after, PAGE)
        if not page:
            return count, sample
        lost = _only_in_legacy(run.source_index, [f"{prefix}{u}" for _, u in page])
        count += len(lost)
        sample.extend(d.removeprefix(prefix) for d in lost[: SAMPLE - len(sample)])
        after = page[-1][0]


def unmigrated_held_voices(run: RunRow) -> HeldGap:
    """Return every held voice of the run.

    A held voice is a speaker, profile centroid or cluster centroid with a legacy document and
    no v5 copy.
    """
    speakers, speaker_uuids = _legacy_only(
        run, lambda db, after, limit: holds.held_items_page(db, run.id, after, limit), ""
    )
    profiles, profile_uuids = _legacy_only(run, holds.held_profiles_page, "profile_")
    clusters, cluster_uuids = _legacy_only(run, holds.held_clusters_page, "cluster_")
    return HeldGap(speakers, profiles, clusters, speaker_uuids, profile_uuids, cluster_uuids)
