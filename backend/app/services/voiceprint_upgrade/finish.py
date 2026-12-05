"""Verify the migrated index, then delete the legacy indexes and complete the run.

Verify runs in pages (state ``verifying``) and only counts; it changes nothing:

1. ``speakers``: every ``done`` item has its speaker document in ``speakers_v5``;
2. ``profiles``: every profile is ``ok`` with a v5 profile document or ``needs_sample`` without;
3. ``final``: exactly this run is open, and ``totals`` equals a fresh grouped recount of items.

Any mismatch pauses the run with ``verify_mismatch`` and the legacy indexes are NOT deleted.
Before both the final check and the delete, a held file's voice that exists only in the legacy
index pauses the run with ``held_voiceprints_unmigrated`` (``held.py``; O-2 pending, fail closed). Only a
clean verify reaches ``finish``, which deletes ``speakers_v3``, ``speakers_v4`` and
``speakers_v3_backup``, checks each is gone, completes the run and tells the admin.
"""

from __future__ import annotations

import logging
from datetime import UTC
from datetime import datetime

from app.core.embedding_models import get_speaker_index_v5
from app.services.voiceprint_upgrade import _db
from app.services.voiceprint_upgrade import fingerprint
from app.services.voiceprint_upgrade import held
from app.services.voiceprint_upgrade import notify
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade import source_index
from app.services.voiceprint_upgrade.repository import worker_reads as reads
from app.services.voiceprint_upgrade.repository.runs import RunRow
from app.services.voiceprint_upgrade.scope import totals_from_counts
from app.services.voiceprint_upgrade.step_types import StepResult
from app.services.voiceprint_upgrade.vocab import PauseReason
from app.services.voiceprint_upgrade.vocab import Phase
from app.services.voiceprint_upgrade.vocab import RunState
from app.services.voiceprint_upgrade.vocab import VoiceState

logger = logging.getLogger(__name__)

PAGE = 500
#: A failed legacy delete is retried after this long.
FINISH_RETRY_S = 60.0


def _progress(run: RunRow, cursor: dict) -> StepResult:
    with _db.session_scope() as db:
        repo.set_run_progress(db, run.id, Phase.VERIFY, cursor)
    return StepResult.pace()


def _verify_speakers(run: RunRow, cursor: dict) -> StepResult:
    with _db.session_scope() as db:
        page = reads.done_speakers(db, run.id, int(cursor.get("after", 0)), PAGE)
    if not page:
        return _progress(run, {**cursor, "stage": "profiles", "after": 0})
    present = source_index.existing_ids(get_speaker_index_v5(), [u for _, u in page])
    missing = sum(1 for _, u in page if u not in present)
    return _progress(
        run,
        {**cursor, "after": page[-1][0], "missing": int(cursor.get("missing", 0)) + missing},
    )


def _verify_profiles(run: RunRow, cursor: dict) -> StepResult:
    with _db.session_scope() as db:
        page = reads.profiles_page(db, int(cursor.get("after", 0)), PAGE)
    if not page:
        return _progress(run, {**cursor, "stage": "final"})
    present = source_index.existing_ids(get_speaker_index_v5(), [f"profile_{p.uuid}" for p in page])
    wrong = sum(
        1
        for p in page
        if (p.voice_state == VoiceState.OK.value) != (f"profile_{p.uuid}" in present)
    )
    return _progress(
        run,
        {
            **cursor,
            "after": page[-1].id,
            "wrong_profiles": int(cursor.get("wrong_profiles", 0)) + wrong,
        },
    )


def _held_gap_pause(run: RunRow) -> StepResult | None:
    """Pause (and keep every legacy index) while a held voice exists only in the legacy index."""
    gap = held.unmigrated_held_voices(run)
    if not gap:
        return None
    logger.error(
        "Voiceprint upgrade %s: %d held speaker(s), %d held profile(s) and %d held cluster(s) "
        "have no v5 copy",
        run.uuid,
        gap.speakers,
        gap.profiles,
        gap.clusters,
    )
    return fingerprint.pause(run, PauseReason.HELD_VOICEPRINTS_UNMIGRATED, gap.to_json())


def _verify_final(run: RunRow, cursor: dict) -> StepResult:
    blocked = _held_gap_pause(run)
    if blocked is not None:
        return blocked
    with _db.session_scope() as db:
        open_ = repo.open_run(db)
        current = repo.get_run(db, run.uuid)
        recount = totals_from_counts(repo.item_status_counts(db, run.id))
    totals = dict(current.totals) if current else {}
    totals_ok = all(totals.get(k) == v for k, v in recount.items() if k != "residuals")
    problems = {
        "missing_speaker_documents": int(cursor.get("missing", 0)),
        "wrong_profiles": int(cursor.get("wrong_profiles", 0)),
        "other_open_run": int(open_ is None or open_.id != run.id),
        "totals_mismatch": int(not totals_ok),
    }
    if any(problems.values()):
        logger.error("Voiceprint upgrade %s verify failed: %s", run.uuid, problems)
        with _db.session_scope() as db:
            repo.set_run_progress(
                db, run.id, Phase.VERIFY, {"stage": "speakers", "result": problems}
            )
        return fingerprint.pause(run, PauseReason.VERIFY_MISMATCH)
    with _db.session_scope() as db:
        repo.set_run_progress(db, run.id, Phase.FINISH, {})
    return StepResult.pace()


def run_verify(run: RunRow) -> StepResult:
    """One page of verification; the final stage pauses on a mismatch or moves on to finish."""
    if run.state == RunState.RUNNING:
        with _db.session_scope() as db:
            repo.set_run_state(db, run.id, RunState.VERIFYING, expect=[RunState.RUNNING])
    cursor = dict(run.cursor or {})
    stage = cursor.get("stage", "speakers")
    if "result" in cursor:  # a resumed run verifies again from the start
        cursor = {"stage": "speakers"}
        stage = "speakers"
    if stage == "speakers":
        return _verify_speakers(run, cursor)
    if stage == "profiles":
        return _verify_profiles(run, cursor)
    return _verify_final(run, cursor)


def run_finish(run: RunRow) -> StepResult:
    """Delete the legacy indexes (each checked gone), complete the run, notify. Ends the chain.

    The held-voice check runs again here: a hold placed after verify must still stop the delete.
    """
    blocked = _held_gap_pause(run)
    if blocked is not None:
        return blocked
    still_there = source_index.delete_legacy_indices()
    if still_there:
        logger.error("Voiceprint upgrade %s: legacy indexes not deleted: %s", run.uuid, still_there)
        return StepResult.wait(FINISH_RETRY_S)
    with _db.session_scope() as db:
        done = repo.set_run_state(
            db, run.id, RunState.COMPLETE, expect=[RunState.RUNNING, RunState.VERIFYING]
        )
    if done is not None:
        wall_s = (datetime.now(UTC) - done.started_at).total_seconds()
        logger.info("Voiceprint upgrade %s complete in %.0fs", run.uuid, wall_s)
        notify.run_complete(done, {"wall_time_s": round(wall_s)})
    return StepResult.stop()
