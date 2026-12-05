"""Which model the run's vectors must come from, and the pause when the engine disagrees.

Vectors from two model revisions never share ``speakers_v5`` (plan §1.3). The expected revision is
the one in v5's ``_meta``; an index created before the pin was known takes it from the code's pin
(``core/embedding_models.SPEAKER_EMBEDDING_MODEL``, held equal to the engine's provisioning
manifest by ``test_speaker_model_pin_matches_manifest.py``). When neither names one, the run pauses
with ``model_unpinned`` instead of writing vectors nobody can attribute.
"""

from __future__ import annotations

import logging
from typing import Any

from app.core import embedding_models
from app.engine_client.embed import EmbedFingerprint
from app.services.opensearch_service.indices import ensure_speaker_index_v5
from app.services.opensearch_service.indices import update_speaker_index_meta
from app.services.voiceprint_upgrade import _db
from app.services.voiceprint_upgrade import notify
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.repository.runs import RunRow
from app.services.voiceprint_upgrade.step_types import StepResult
from app.services.voiceprint_upgrade.vocab import PauseReason
from app.services.voiceprint_upgrade.vocab import RunState

logger = logging.getLogger(__name__)


def _v5_meta() -> dict:
    state = ensure_speaker_index_v5()
    return dict(state.meta) if state is not None else {}


def expected_revision(label: str) -> str | None:
    """The model revision every vector must carry, or ``None`` (fail closed).

    Args:
        label: Who asks (a run uuid, a review uuid), for the log line only.
    """
    meta = _v5_meta()
    if meta.get("model_revision"):
        return str(meta["model_revision"])
    pin = embedding_models.SPEAKER_EMBEDDING_MODEL.model_revision
    if pin:
        update_speaker_index_meta({"model_revision": pin})
        logger.info("Voiceprint upgrade %s: recorded the pinned model %s in v5", label, pin)
    return pin


def fill_index_meta(fingerprint: EmbedFingerprint) -> None:
    """Write the engine's math mode and version into v5 ``_meta`` the first time they are known."""
    meta = _v5_meta()
    missing = {
        key: value
        for key, value in (
            ("math", fingerprint.math),
            ("engine_version", fingerprint.engine_version),
        )
        if value and not meta.get(key)
    }
    if missing:
        update_speaker_index_meta(missing)


def pause(run: RunRow, reason: PauseReason, detail: dict[str, Any] | None = None) -> StepResult:
    """Pause a running run for a person, tell the admin who started it, stop the chain."""
    with _db.session_scope() as db:
        paused = repo.set_run_state(
            db,
            run.id,
            RunState.PAUSED,
            pause_reason=reason.value,
            expect=[RunState.RUNNING, RunState.VERIFYING],
        )
    if paused is not None:
        logger.error("Voiceprint upgrade %s paused: %s", run.uuid, reason.value)
        notify.run_paused(paused, detail)
    return StepResult.stop()
