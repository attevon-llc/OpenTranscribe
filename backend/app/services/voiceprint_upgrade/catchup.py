"""The catch-up phase: files uploaded during the run get the matcher once the profiles are back.

Such a file was matched at upload against whatever profiles had been migrated by then. This gives
its still-unidentified speakers the same chance as everyone else, by running the deployment's
normal per-file matcher (``SpeakerMatchingService.process_speaker_embeddings_native``, the same
call and the same accessible-profile set the upload pipeline uses) on the vectors already in v5.
It applies the normal suggestion policy and privacy gate unchanged and writes nothing a normal
upload would not. ≤ 10 files per step, keyset on the file id.
"""

from __future__ import annotations

import logging

import numpy as np

from app.services.opensearch_service.speaker_read import get_speaker_embeddings_batch
from app.services.permission_service import PermissionService
from app.services.speaker_matching_service import SpeakerMatchingService
from app.services.voiceprint_upgrade import _db
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.repository import worker_reads as reads
from app.services.voiceprint_upgrade.repository.runs import RunRow
from app.services.voiceprint_upgrade.step_types import StepResult
from app.services.voiceprint_upgrade.vocab import Phase

logger = logging.getLogger(__name__)

BATCH = 10


def run_catchup(run: RunRow) -> StepResult:
    """Match the next page of files uploaded since the run started."""
    after = int((run.cursor or {}).get("after", 0))
    with _db.session_scope() as db:
        files = reads.catchup_files(db, run.started_at, after, BATCH)
        speakers = reads.unidentified_speakers(db, [f.id for f in files])
    if not files:
        with _db.session_scope() as db:
            repo.set_run_progress(db, run.id, Phase.VERIFY, {})
        return StepResult.pace()
    uuids = [u for per_file in speakers.values() for u in per_file.values()]
    vectors = get_speaker_embeddings_batch(uuids, strict=True)
    for media_file in files:
        embeddings = {
            sid: np.asarray(vectors[u], dtype=np.float32)
            for sid, u in speakers.get(media_file.id, {}).items()
            if u in vectors
        }
        if not embeddings:
            continue
        # The matcher is a session-bound service (it reads, matches and records in one unit);
        # this is exactly how the upload pipeline runs it.
        with _db.session_scope() as db:
            accessible = PermissionService.get_accessible_profile_ids_for_file(
                db, media_file.user_id, media_file.id
            )
            SpeakerMatchingService(db, embedding_service=None).process_speaker_embeddings_native(
                media_file_id=media_file.id,
                user_id=media_file.user_id,
                native_embeddings=embeddings,
                accessible_profile_ids=accessible,
            )
    with _db.session_scope() as db:
        repo.set_run_progress(db, run.id, Phase.CATCHUP, {"after": files[-1].id})
    return StepResult.pace()
