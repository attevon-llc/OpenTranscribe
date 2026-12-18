"""The embed phases: one file per step, re-checked before and after the write (P2, P3).

(a) A short read session: claim the next file, read the file row, the claimed speakers, their
    segments, and the database half of P2 (speaker still exists, file consent, privacy policy).
(b) No session: the index half of P2 (the speaker's SOURCE document still exists, a real-time
    ``mget``), the object check, the window plan, the engine call, the fingerprint check, the bulk
    write and P3 (the same checks again; a speaker that now fails has its new document deleted).
(c) A short write session: item outcomes, totals, reviews and the cursor, in one transaction.

Nothing here writes a speaker's name, profile link, suggestion or identity source.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Iterable
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field

from sqlalchemy.orm import Session

import app.services.storage.errors as errors_minio_service
import app.services.storage.objects as objects_minio_service
from app.engine_client.embed import EmbedFingerprint
from app.engine_client.embed import EmbedResult
from app.engine_client.embed import Priority
from app.engine_client.errors import EngineError
from app.services.privacy.policy import declined_file_ids
from app.services.privacy.policy import voiceprints_allowed_for_file
from app.services.voiceprint_upgrade import _db
from app.services.voiceprint_upgrade import fingerprint as fp_check
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade import source_index
from app.services.voiceprint_upgrade.embed_file import EmbedPlan
from app.services.voiceprint_upgrade.embed_file import FileInput
from app.services.voiceprint_upgrade.embed_file import plan_file
from app.services.voiceprint_upgrade.embed_file import run_embed
from app.services.voiceprint_upgrade.embed_file import write_vectors
from app.services.voiceprint_upgrade.repository import worker_reads as reads
from app.services.voiceprint_upgrade.repository.items import FileClaim
from app.services.voiceprint_upgrade.repository.items import ItemUpdate
from app.services.voiceprint_upgrade.repository.reviews import NewReview
from app.services.voiceprint_upgrade.repository.runs import RunRow
from app.services.voiceprint_upgrade.repository.worker_reads import FileSnapshot
from app.services.voiceprint_upgrade.repository.worker_reads import SpeakerRow
from app.services.voiceprint_upgrade.step_types import Next
from app.services.voiceprint_upgrade.step_types import StepResult
from app.services.voiceprint_upgrade.step_types import Thresholds
from app.services.voiceprint_upgrade.step_types import read_thresholds
from app.services.voiceprint_upgrade.vocab import ItemReason
from app.services.voiceprint_upgrade.vocab import ItemStatus
from app.services.voiceprint_upgrade.vocab import PauseReason
from app.services.voiceprint_upgrade.vocab import Phase
from app.services.voiceprint_upgrade.vocab import ReviewReason
from app.services.voiceprint_upgrade.vocab import RunState

logger = logging.getLogger(__name__)

PHASE_NUMBER = {Phase.EMBED_1: 1, Phase.EMBED_2: 2, Phase.EMBED_3: 3}
NEXT_PHASE = {
    Phase.EMBED_1: Phase.REBUILD_PROFILES_1,
    Phase.EMBED_2: Phase.REBUILD_PROFILES_2,
    Phase.EMBED_3: Phase.REBUILD_CLUSTERS,
}
EMBED_DEADLINE_S = 600.0
#: After this many transient failures an item is ``failed`` (§1.3 table).
MAX_ATTEMPTS = 5
BACKOFF_BASE_S = 15.0
BACKOFF_CAP_S = 600.0
_TRANSIENT = frozenset({"UNAVAILABLE", "DEADLINE_EXCEEDED", "INTERNAL", "UNKNOWN", "CANCELLED"})


@dataclass(frozen=True)
class FileRead:
    """Plain data from the read session of one step."""

    claim: FileClaim
    file: FileSnapshot
    speakers: dict[int, SpeakerRow]
    segments: tuple[tuple[int, float, float], ...]
    denied: ItemReason | None
    thresholds: Thresholds


def file_denial(db: Session, media_file_id: int) -> ItemReason | None:
    """The database half of P2 for a file: declined consent, then the privacy policy."""
    if media_file_id in declined_file_ids(db, [media_file_id]):
        return ItemReason.CONSENT_DECLINED
    if not voiceprints_allowed_for_file(db, media_file_id):
        return ItemReason.POLICY_OFF
    return None


@dataclass
class Outcome:
    """What the step decided, applied in the write session."""

    run: RunRow
    claim: FileClaim
    file: FileSnapshot
    updates: list[ItemUpdate] = field(default_factory=list)
    reviews: list[NewReview] = field(default_factory=list)
    #: The step changed nothing (the engine refused at admission): commit nothing.
    discard: bool = False

    def mark(
        self,
        speaker: SpeakerRow | int,
        status: ItemStatus,
        reason: ItemReason | None = None,
        quality: float | None = None,
    ) -> None:
        """Queue a status update for ``speaker`` (a row or its id)."""
        sid = speaker if isinstance(speaker, int) else speaker.id
        self.updates.append(ItemUpdate(sid, status, reason, quality))

    def retry(self, speaker_ids: Iterable[int]) -> float:
        """Count a transient failure on these items; ``failed`` once the budget is spent."""
        attempts = {i.speaker_id: i.attempts for i in self.claim.items}
        worst = 0
        for sid in speaker_ids:
            spent = attempts.get(sid, 0) + 1
            worst = max(worst, spent)
            if spent >= MAX_ATTEMPTS:
                self.updates.append(
                    ItemUpdate(sid, ItemStatus.FAILED, ItemReason.ENGINE_FAILED, None, 1)
                )
            else:
                self.updates.append(ItemUpdate(sid, ItemStatus.PENDING, None, None, 1))
        return float(min(BACKOFF_CAP_S, BACKOFF_BASE_S * 2.0 ** max(0, worst - 1)))

    def review(
        self, speaker: SpeakerRow, reason: ReviewReason, confidence: float | None = None
    ) -> None:
        """Queue a review question for ``speaker``."""
        self.reviews.append(
            NewReview(
                speaker_id=speaker.id,
                media_file_id=self.file.id,
                owner_user_id=self.file.user_id,
                organization_id=self.file.organization_id,
                reason=reason,
                current_profile_id=speaker.profile_id,
                confidence=confidence,
                run_id=self.run.id,
            )
        )


def _read(run: RunRow, phase: Phase) -> FileRead | None:
    with _db.session_scope() as db:
        claim = repo.claim_next_file(
            db, run.id, PHASE_NUMBER[phase], repo.Cursor.from_json(run.cursor)
        )
        if claim is None:
            repo.set_run_progress(db, run.id, NEXT_PHASE[phase], {})
            return None
        snapshot = reads.file_snapshot(db, claim.media_file_id)
        if snapshot is None:  # the items cascade with the file; a race at most
            raise LookupError(f"media file {claim.media_file_id} vanished during its claim")
        ids = [i.speaker_id for i in claim.items]
        return FileRead(
            claim=claim,
            file=snapshot,
            speakers=reads.speaker_rows(db, ids),
            segments=tuple(reads.speaker_segments(db, claim.media_file_id, ids)),
            denied=file_denial(db, claim.media_file_id),
            thresholds=read_thresholds(db),
        )


def recheck(run: RunRow, file_id: int, speakers: Iterable[SpeakerRow]) -> dict[int, ItemReason]:
    """P2 (and P3 after the write): which of these speakers may NOT have a vector now.

    A short read session for the database half, then the index half with none open.
    """
    wanted = list(speakers)
    with _db.session_scope() as db:
        live = reads.speaker_rows(db, [s.id for s in wanted])
        denied = file_denial(db, file_id)
    out: dict[int, ItemReason] = {}
    for speaker in wanted:
        if speaker.id not in live:
            out[speaker.id] = ItemReason.ERASED_SINCE_SCOPE
        elif denied is not None:
            out[speaker.id] = denied
    present = source_index.existing_ids(run.source_index, [s.uuid for s in wanted])
    for speaker in wanted:
        if speaker.id not in out and speaker.uuid not in present:
            out[speaker.id] = ItemReason.ERASED_SINCE_SCOPE
    return out


def _media_missing(out: Outcome, speakers: Iterable[SpeakerRow], reason: ItemReason) -> None:
    for speaker in speakers:
        out.mark(speaker, ItemStatus.SKIPPED_MEDIA_MISSING, reason)
        if speaker.has_identity:
            out.review(speaker, ReviewReason.MEDIA_MISSING)


def _engine_failure(out: Outcome, exc: EngineError, planned: list[SpeakerRow]) -> StepResult:
    status = exc.status
    if status == "RESOURCE_EXHAUSTED":
        delay = exc.retry_after_s if exc.retry_after_s is not None else 5.0
        out.discard = True  # refused at admission: not an attempt, nothing recorded
        return StepResult.wait(delay + secrets.SystemRandom().uniform(0, 1.0))
    if status == "FAILED_PRECONDITION":
        # The engine's text can quote the object key: log the status only.
        logger.error("Voiceprint upgrade %s: engine precondition failed (%s)", out.run.uuid, status)
        return fp_check.pause(out.run, PauseReason.ENGINE_MODEL_CHANGED)
    if status == "INVALID_ARGUMENT":
        for speaker in planned:
            out.mark(speaker, ItemStatus.FAILED, ItemReason.DECODE_ERROR)
        return StepResult.pace()
    if status == "NOT_FOUND":
        _media_missing(out, planned, ItemReason.MEDIA_MISSING)
        return StepResult.pace()
    return StepResult.wait(out.retry(s.id for s in planned))


def _apply_results(
    out: Outcome, read: FileRead, results: Sequence[EmbedResult], planned: dict[str, SpeakerRow]
) -> list[EmbedResult]:
    """Classify the engine's answers; return the plan entries to write."""
    floor = read.thresholds.quality_floor
    to_write: list[EmbedResult] = []
    for result in results:
        speaker = planned[result.ref]
        if result.status == "insufficient_speech":
            out.mark(speaker, ItemStatus.SKIPPED_MEDIA_MISSING, ItemReason.INSUFFICIENT_SPEECH)
        elif result.status != "ok":
            out.mark(speaker, ItemStatus.FAILED, ItemReason.DECODE_ERROR)
        elif result.quality is None or result.quality < floor:
            # No quality figure (the engine reports none for a single window) is below the
            # floor: fail closed, a person reviews it rather than an unmeasured voice landing.
            out.mark(speaker, ItemStatus.REVIEW, ItemReason.LOW_QUALITY, result.quality)
            out.review(speaker, ReviewReason.LOW_QUALITY, result.quality)
        else:
            to_write.append(result)
    return to_write


def _write_and_verify(
    out: Outcome,
    read: FileRead,
    plan: EmbedPlan,
    to_write: Sequence[EmbedResult],
    model_revision: str,
) -> None:
    written = write_vectors(plan, to_write, model_revision=model_revision)
    by_uuid = plan.speakers
    for uuid in written.refused:
        out.mark(by_uuid[uuid], ItemStatus.SKIPPED_PRIVACY, ItemReason.POLICY_OFF)
    out.retry(by_uuid[uuid].id for uuid in written.failed)
    landed = [by_uuid[uuid] for uuid in written.written]
    # P3: an erasure or a policy change that raced the engine call wins.
    lost = recheck(out.run, read.file.id, landed)
    if lost:
        survivors = source_index.delete_v5_speakers(s.uuid for s in landed if s.id in lost)
        if survivors:
            logger.error(
                "Voiceprint upgrade %s: %d vector(s) erased during the step could not be "
                "deleted from speakers_v5; the purge residual check will retry them",
                out.run.uuid,
                len(survivors),
            )
    quality = {r.ref: r.quality for r in to_write}
    for speaker in landed:
        if speaker.id in lost:
            out.mark(speaker, ItemStatus.SKIPPED_PRIVACY, lost[speaker.id])
        else:
            out.mark(speaker, ItemStatus.DONE, None, quality.get(speaker.uuid))


def _commit(out: Outcome, fingerprint: EmbedFingerprint | None) -> None:
    phase = str(out.claim.phase)
    delta: dict[str, int] = {}
    for update in out.updates:
        if update.status == ItemStatus.PENDING:
            continue
        for key in (update.status.value, f"by_phase.{phase}.{update.status.value}"):
            delta[key] = delta.get(key, 0) + 1
    with _db.session_scope() as db:
        repo.mark_items(db, out.run.id, out.updates)
        if delta:
            repo.bump_totals(db, out.run.id, delta)
        repo.insert_reviews(db, out.reviews)
        if fingerprint is not None and not out.run.engine_fingerprint:
            repo.set_engine_fingerprint(db, out.run.id, fingerprint.to_json())
        repo.set_run_progress(db, out.run.id, Phase(out.run.phase), out.claim.cursor.to_json())


def _stopped(run: RunRow) -> bool:
    with _db.session_scope() as db:
        current = repo.get_run(db, run.uuid)
    return current is None or current.state == RunState.STOPPED


def run_embed_phase(run: RunRow) -> StepResult:
    """Re-embed the next file of the run's embed phase; move on when the phase is empty."""
    phase = Phase(run.phase)
    read = _read(run, phase)
    if read is None:
        return StepResult.pace()
    out = Outcome(run=run, claim=read.claim, file=read.file)
    claimed = [
        read.speakers[i.speaker_id] for i in read.claim.items if i.speaker_id in read.speakers
    ]
    for item in read.claim.items:
        if item.speaker_id not in read.speakers:
            out.mark(item.speaker_id, ItemStatus.SKIPPED_PRIVACY, ItemReason.ERASED_SINCE_SCOPE)
    denied = recheck(run, read.file.id, claimed) if claimed else {}
    for speaker in claimed:
        if speaker.id in denied:
            out.mark(speaker, ItemStatus.SKIPPED_PRIVACY, denied[speaker.id])
    allowed = [s for s in claimed if s.id not in denied]
    result, fingerprint = StepResult.pace(), None
    if allowed:
        result, fingerprint = _embed_allowed(out, read, allowed)
    if result.next == Next.STOP or out.discard:
        return result
    _commit(out, fingerprint)
    return result


def _embed_allowed(
    out: Outcome, read: FileRead, allowed: list[SpeakerRow]
) -> tuple[StepResult, EmbedFingerprint | None]:
    try:
        present = objects_minio_service.object_exists_and_size(read.file.storage_path)
    except errors_minio_service.STORAGE_UNAVAILABLE_ERRORS as exc:
        # A storage error's text names the object key: log its class only.
        logger.warning(
            "Voiceprint upgrade %s: storage check failed (%s)", out.run.uuid, type(exc).__name__
        )
        return StepResult.wait(out.retry(s.id for s in allowed)), None
    if present is None or not read.file.storage_path:
        _media_missing(out, allowed, ItemReason.MEDIA_MISSING)
        return StepResult.pace(), None
    plan = plan_file(FileInput(read.file, tuple(allowed), read.segments))
    for speaker in plan.no_windows:
        out.mark(speaker, ItemStatus.SKIPPED_MEDIA_MISSING, ItemReason.INSUFFICIENT_SPEECH)
    if not plan.items:
        return StepResult.pace(), None
    expected = fp_check.expected_revision(out.run.uuid)
    if expected is None:
        return fp_check.pause(out.run, PauseReason.MODEL_UNPINNED), None
    refs = {item.ref for item in plan.items}
    planned = [s for s in plan.speakers.values() if s.uuid in refs]
    try:
        results, fingerprint = run_embed(
            plan,
            priority=Priority.BACKFILL,
            job_id=f"vpu:{out.run.uuid}:{read.file.uuid}:{expected}",
            deadline_s=EMBED_DEADLINE_S,
        )
    except EngineError as exc:
        return _engine_failure(out, exc, planned), None
    if fingerprint is None or fingerprint.model_revision != expected:
        logger.error(
            "Voiceprint upgrade %s: engine model %s is not %s; nothing written",
            out.run.uuid,
            fingerprint.model_revision if fingerprint else None,
            expected,
        )
        return fp_check.pause(out.run, PauseReason.ENGINE_MODEL_CHANGED), None
    if _stopped(out.run):
        return StepResult.stop(), None
    to_write = _apply_results(out, read, results, plan.speakers)
    if to_write:
        _write_and_verify(out, read, plan, to_write, fingerprint.model_revision)
    fp_check.fill_index_meta(fingerprint)
    return StepResult.pace(), fingerprint
