"""The ``finalize`` stage timer wraps the transcript save, not the centroid hand-off (#1134).

``pipeline_stage_duration_seconds{stage="finalize"}`` is documented as "resegment/merge and
writing segments and speakers to the database" (``app/core/stage_timing.py``). The decorator
used to sit on ``_centroids_for_chain``, a dict comprehension, so the metric measured
microseconds and the save was never timed. Pinned: one observation per save, none from the
centroid helper, and a failed save is recorded once as a failure.
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.core import stage_timing
from app.tasks.transcription import finalize as finalize_mod
from app.tasks.transcription.context import TranscriptionContext


def _count(outcome: str) -> float:
    return (
        stage_timing._get_collectors().registry.get_sample_value(
            "pipeline_stage_total", {"stage": "finalize", "outcome": outcome}
        )
        or 0.0
    )


@contextlib.contextmanager
def _fake_session():
    yield MagicMock()


@pytest.fixture
def stubbed_save(monkeypatch):
    """Every collaborator of ``_process_and_save_critical`` replaced; nothing touches a DB."""
    m = monkeypatch
    m.setattr(finalize_mod, "session_scope", _fake_session)
    for name in (
        "send_progress_notification",
        "send_transcript_ready_notification",
        "update_task_status",
        "save_transcript_segments",
        "update_media_file_transcription_status",
    ):
        m.setattr(finalize_mod, name, lambda *a, **k: None)
    m.setattr(finalize_mod, "create_speaker_mapping", lambda *a, **k: {})
    m.setattr(finalize_mod, "extract_unique_speakers", lambda *a, **k: [])
    m.setattr(finalize_mod, "apply_sidecar_gender_for_user", lambda *a, **k: 0)
    m.setattr(finalize_mod, "process_segments_with_speakers", lambda segs, _m: list(segs))
    m.setattr(finalize_mod, "apply_garbage_cleanup", lambda _db, _u, segs: (segs, 0))
    m.setattr(finalize_mod, "_centroids_for_chain", lambda *a, **k: (None, False))
    m.setattr(
        finalize_mod,
        "plan_of",
        lambda _ctx: SimpleNamespace(
            diarization=SimpleNamespace(engine=None, execution=None, merge=None)
        ),
    )
    from app.services.embedding_mode_service import EmbeddingModeService
    from app.transcription.boundary_resolver import BoundarySmoothingConfig
    from app.utils import hardware_detection
    from app.utils import segment_postprocess

    m.setattr(BoundarySmoothingConfig, "from_db_env", classmethod(lambda cls, _db: None))
    m.setattr(segment_postprocess, "finalize_segments", lambda segs, _cfg: segs)
    m.setattr(EmbeddingModeService, "get_current_mode", staticmethod(lambda: None))
    m.setattr(hardware_detection, "detect_hardware", lambda: MagicMock())


def _call_save():
    ctx = TranscriptionContext(
        task_id="t-2",
        file_id=2,
        file_uuid="u",
        user_id=1,
        file_path="x/a.mp3",
        file_name="a.mp3",
        content_type="audio/mpeg",
    )
    return finalize_mod._process_and_save_critical(
        ctx,
        {"segments": [{"start": 0.0, "end": 1.0, "text": "hi"}], "language": "en"},
        {"pipeline_plan": {}},
    )


def test_the_save_records_exactly_one_finalize_observation(stubbed_save):
    before = _count("success")

    _call_save()

    assert _count("success") == before + 1


def test_a_failed_save_records_one_finalize_failure(stubbed_save, monkeypatch):
    def _boom(*_a, **_k):
        raise RuntimeError("db down")

    monkeypatch.setattr(finalize_mod, "save_transcript_segments", _boom)
    before = (_count("failure"), _count("success"))

    with pytest.raises(RuntimeError, match="db down"):
        _call_save()

    assert (_count("failure"), _count("success")) == (before[0] + 1, before[1])


def test_the_centroid_helper_records_no_finalize_observation(monkeypatch):
    monkeypatch.setattr(finalize_mod, "voiceprints_allowed", lambda _file_id: True)
    before = (_count("success"), _count("failure"))

    assert finalize_mod._centroids_for_chain({}, 2) == (None, False)

    assert (_count("success"), _count("failure")) == before
