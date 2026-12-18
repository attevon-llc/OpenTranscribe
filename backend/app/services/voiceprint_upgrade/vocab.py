"""Closed vocabularies of the voiceprint upgrade: one source for the DB CHECKs, the API and i18n keys.

Every ``StrEnum`` whose values appear in a CHECK constraint of revision
``v479_add_voiceprint_upgrade`` must stay equal to that CHECK's literal list;
``tests/unit/voiceprint_upgrade/test_voiceprint_upgrade_vocab_matches_checks.py`` compares them against the
revision source. ``ItemReason`` and ``PauseReason`` are deliberately NOT in a CHECK: the phase
logic may add a reason without a migration, and the repository rejects a value outside the enum.

No imports from the rest of the app: ``app.models.voiceprint_upgrade`` imports this module.
"""

from __future__ import annotations

from enum import StrEnum


class RunState(StrEnum):
    """``voiceprint_upgrade_run.state``."""

    RUNNING = "running"
    PAUSED = "paused"
    STOPPED = "stopped"
    VERIFYING = "verifying"
    COMPLETE = "complete"
    FAILED = "failed"


#: States of a run that has not ended: at most one run is in one of them (partial unique index).
OPEN_STATES: tuple[RunState, ...] = (
    RunState.RUNNING,
    RunState.PAUSED,
    RunState.STOPPED,
    RunState.VERIFYING,
)


class Phase(StrEnum):
    """``voiceprint_upgrade_run.phase``, in execution order."""

    PREPARE = "prepare"
    EMBED_1 = "embed_1"
    REBUILD_PROFILES_1 = "rebuild_profiles_1"
    EMBED_2 = "embed_2"
    REBUILD_PROFILES_2 = "rebuild_profiles_2"
    EMBED_3 = "embed_3"
    REBUILD_CLUSTERS = "rebuild_clusters"
    REMATCH = "rematch"
    CATCHUP = "catchup"
    VERIFY = "verify"
    FINISH = "finish"


class LegacyKind(StrEnum):
    """Which legacy embedding space the run migrates from (``voiceprint_upgrade_run.legacy_kind``)."""

    V3 = "v3"
    V4 = "v4"


class ItemStatus(StrEnum):
    """``voiceprint_upgrade_item.status``."""

    PENDING = "pending"
    DONE = "done"
    SKIPPED_MEDIA_MISSING = "skipped_media_missing"
    SKIPPED_PRIVACY = "skipped_privacy"
    FAILED = "failed"
    REVIEW = "review"


#: Statuses a CSV export of "skipped" items lists.
SKIPPED_STATUSES: tuple[ItemStatus, ...] = (
    ItemStatus.SKIPPED_MEDIA_MISSING,
    ItemStatus.SKIPPED_PRIVACY,
    ItemStatus.FAILED,
)


class ItemReason(StrEnum):
    """``voiceprint_upgrade_item.reason``: why an item is not ``done``. Closed, not a CHECK."""

    ERASED_SINCE_SCOPE = "erased_since_scope"
    POLICY_OFF = "policy_off"
    CONSENT_DECLINED = "consent_declined"
    MEDIA_MISSING = "media_missing"
    INSUFFICIENT_SPEECH = "insufficient_speech"
    DECODE_ERROR = "decode_error"
    ENGINE_FAILED = "engine_failed"
    LOW_QUALITY = "low_quality"


class PauseReason(StrEnum):
    """``voiceprint_upgrade_run.pause_reason``: a pause that needs a person. NULL = an admin paused."""

    ENGINE_MODEL_CHANGED = "engine_model_changed"
    #: Neither ``speakers_v5`` ``_meta`` nor the code's pin names a model revision, so no vector
    #: can be checked against it: fail closed rather than write unattributable vectors.
    MODEL_UNPINNED = "model_unpinned"
    VERIFY_MISMATCH = "verify_mismatch"
    #: A voiceprint of a legally held file has no ``speakers_v5`` copy yet, so deleting the
    #: legacy index would destroy it (open question O-2 pending: fail closed).
    HELD_VOICEPRINTS_UNMIGRATED = "held_voiceprints_unmigrated"


class ReviewReason(StrEnum):
    """``speaker_identity_review.reason``."""

    REMATCH_DISAGREES = "rematch_disagrees"
    LOW_CONFIDENCE = "low_confidence"
    OUTLIER = "outlier"
    LOW_QUALITY = "low_quality"
    MEDIA_MISSING = "media_missing"


class ReviewResolution(StrEnum):
    """``speaker_identity_review.resolution``."""

    KEPT = "kept"
    ACCEPTED = "accepted"
    UNLINKED = "unlinked"
    GONE = "gone"


class ReviewAction(StrEnum):
    """What a person may answer to a review (API ``action``; i18n ``speakers.review.action.*``).

    Not stored: a resolution records the outcome (:class:`ReviewResolution`).
    ``reembed`` re-measures a ``low_quality`` voice and leaves the review open until a vector
    lands; it is offered only when the run measured a quality figure, because a single-window
    voice (no figure) comes back the same on every try.
    """

    KEEP = "keep"
    ACCEPT = "accept"
    UNLINK = "unlink"
    REEMBED = "reembed"


class ReviewNote(StrEnum):
    """Why a review shows the actions it shows (API ``note``; i18n ``speakers.review.note.*``)."""

    #: A catch-up proposal: the speaker has no identity, a profile's voice matches it.
    PROPOSAL = "proposal"
    #: ``low_quality`` with no quality figure: too little clear speech to measure again.
    SINGLE_WINDOW = "single_window"
    #: The file's voiceprints are off: the candidate and the score are withheld.
    VOICEPRINTS_OFF = "voiceprints_off"


class VoiceState(StrEnum):
    """``speaker_profile.voice_state``."""

    OK = "ok"
    NEEDS_SAMPLE = "needs_sample"


class CsvKind(StrEnum):
    """``kind`` of the admin CSV export."""

    SKIPPED = "skipped"
    REVIEW = "review"


PHASE_NUMBERS: tuple[int, ...] = (1, 2, 3)
THROTTLE_MIN = 5
THROTTLE_MAX = 100
THROTTLE_DEFAULT = 25

#: A speaker's identity was made by these machine paths; anything else linked to a profile reads
#: as human (``identity_source`` NULL included).
MACHINE_IDENTITY_SOURCES: tuple[str, ...] = ("voiceprint", "voiceprint_link")

_COUNTED = (
    ItemStatus.DONE,
    ItemStatus.SKIPPED_MEDIA_MISSING,
    ItemStatus.SKIPPED_PRIVACY,
    ItemStatus.FAILED,
    ItemStatus.REVIEW,
)


def _zero_counters() -> dict[str, int]:
    return {"total": 0, **{status.value: 0 for status in _COUNTED}}


def zero_totals() -> dict[str, object]:
    """A fresh ``totals`` object: every counter the run can bump exists, so a nested path can be set."""
    return {
        **_zero_counters(),
        "residuals": 0,
        "by_phase": {str(n): _zero_counters() for n in PHASE_NUMBERS},
    }


def totals_paths() -> frozenset[str]:
    """Every dotted path ``repository.bump_totals`` accepts (the leaves of :func:`zero_totals`)."""
    flat = [*_zero_counters(), "residuals"]
    nested = [f"by_phase.{n}.{key}" for n in PHASE_NUMBERS for key in _zero_counters()]
    return frozenset([*flat, *nested])
