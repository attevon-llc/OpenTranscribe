"""Fail closed on legal holds: never retire the only copy of a held file's voiceprint.

Until the owner rules on open question O-2 (plan §16), a voiceprint of a held file is treated
as content to preserve, the way erasure keeps it (``gdpr_voiceprint_erasure`` ``keep_ids``) and
re-diarizing refuses it (``hold_guard.DESTROY_DERIVED_REFUSAL``). A held speaker or profile whose
document is still in the legacy index but has no copy in ``speakers_v5`` (low quality, too little
speech, missing media, a failed or declined item, a profile whose members did not migrate) is a
voice the finish step would destroy. Verify and finish both ask :func:`unmigrated_held_voices`;
any gap pauses the run with ``held_voiceprints_unmigrated`` and leaves every legacy index alone.
Releasing the hold (or the owner's O-2 ruling) is what lets the run finish.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field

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
    speaker_uuids: list[str] = field(default_factory=list)
    profile_uuids: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.speakers or self.profiles)

    def to_json(self) -> dict[str, object]:
        return {
            "held_speakers_unmigrated": self.speakers,
            "held_profiles_unmigrated": self.profiles,
            "speaker_uuids": self.speaker_uuids,
            "profile_uuids": self.profile_uuids,
        }


def _only_in_legacy(source: str, doc_ids: list[str]) -> list[str]:
    legacy = source_index.existing_ids(source, doc_ids)
    if not legacy:
        return []
    migrated = source_index.existing_ids(get_speaker_index_v5(), sorted(legacy))
    return sorted(legacy - migrated)


def unmigrated_held_voices(run: RunRow) -> HeldGap:
    """Every held voice of the run with a legacy document and no v5 copy (paged, no session
    open during the OpenSearch reads)."""
    gap = HeldGap()
    after = 0
    while True:
        with _db.session_scope() as db:
            page = holds.held_items_page(db, run.id, after, PAGE)
        if not page:
            break
        lost = _only_in_legacy(run.source_index, [u for _, u in page])
        gap.speakers += len(lost)
        gap.speaker_uuids.extend(lost[: SAMPLE - len(gap.speaker_uuids)])
        after = page[-1][0]
    after = 0
    while True:
        with _db.session_scope() as db:
            profiles = holds.held_profiles_page(db, after, PAGE)
        if not profiles:
            break
        lost = _only_in_legacy(run.source_index, [f"profile_{u}" for _, u in profiles])
        gap.profiles += len(lost)
        gap.profile_uuids.extend(
            d.removeprefix("profile_") for d in lost[: SAMPLE - len(gap.profile_uuids)]
        )
        after = profiles[-1][0]
    return gap
