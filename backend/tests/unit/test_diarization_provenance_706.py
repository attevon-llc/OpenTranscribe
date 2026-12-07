"""Persistence of the engine that ACTUALLY served diarization (issue #706).

Before this file, ``media_file.diarization_provider`` was never written for a locally
diarized file — the only producer was the cloud-ASR merge path's in-memory
``ASRResult.metadata`` dict (``diarization_merge.py``, since replaced by ``assign_speakers``
and the ``DiarizeResult``'s own fields in ``cloud_asr.py``, #1226). Verified live: native diarization ran
(``native diarization done in 3.1s: ...`` in the worker log) and the column recorded NULL.

The resolved ``(provider, model)`` pair comes from the engine's own result, never from a
configured name, and travels through ``engine/job.py``'s dataclasses into ``finalize.py`` and
``storage.py``. This file pins two layers of that chain:

1. ``engine/job.py``'s ``JobResult``/``RawInferenceResult`` carry those two fields through
   ``serialize``/``deserialize``/``to_pipeline_dict`` unchanged.
2. ``finalize.py`` -> ``storage.py`` persists the resolved value onto the real
   ``MediaFile`` row (queryable per-file via the same ORM the file-detail API reads), and
   never on a disabled run.

Vocabulary: a locally diarized file records ``"ot-engine"`` with the engine's model name;
``None`` means diarization was disabled or never resolved.
"""

from __future__ import annotations

import uuid as uuid_pkg
from contextlib import contextmanager

import pytest

from app.core.enums import FileStatus
from app.engine_client.health import DIARIZATION_MODEL_NAME
from app.engine_client.health import ENGINE_ID
from app.models.media import MediaFile
from app.tasks.transcription import finalize as finalize_mod
from app.tasks.transcription.context import TranscriptionContext
from app.transcription.engine.job import JobResult
from app.transcription.engine.job import RawInferenceResult
from tests.unit._plan_contexts import plan_context

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# 1. engine/job.py dataclasses carry the two fields through unchanged
# ---------------------------------------------------------------------------


class TestJobResultAndRawInferenceResultRoundTrip:
    def test_job_result_to_pipeline_dict_includes_resolved_provider_and_model(self):
        jr = JobResult(
            segments=[{"start": 0.0, "end": 1.0, "text": "hi"}],
            language="en",
            diarization_provider=ENGINE_ID,
            diarization_model=DIARIZATION_MODEL_NAME,
        )
        out = jr.to_pipeline_dict()
        assert out["diarization_provider"] == ENGINE_ID
        assert out["diarization_model"] == DIARIZATION_MODEL_NAME

    def test_job_result_omits_the_keys_when_diarization_did_not_run(self):
        jr = JobResult(segments=[], language="en")
        out = jr.to_pipeline_dict()
        assert "diarization_provider" not in out
        assert "diarization_model" not in out

    def test_raw_inference_result_serialize_deserialize_round_trip(self):
        raw = RawInferenceResult(
            task_id="t1",
            audio_path="",
            audio_duration_s=10.0,
            language="en",
            raw_segments=[],
            diarize_records=[],
            overlap_info={},
            native_speaker_embeddings=None,
            config_snapshot={},
            diarization_provider=ENGINE_ID,
            diarization_model=DIARIZATION_MODEL_NAME,
        )
        payload = raw.serialize()
        assert payload["diarization_provider"] == ENGINE_ID
        assert payload["diarization_model"] == DIARIZATION_MODEL_NAME

        restored = RawInferenceResult.deserialize(payload)
        assert restored.diarization_provider == ENGINE_ID
        assert restored.diarization_model == DIARIZATION_MODEL_NAME

    def test_raw_inference_result_deserialize_defaults_to_none_for_old_payloads(self):
        """A payload from before this field existed (a redelivered Celery message,
        or a payload serialized by an older worker during a rolling deploy) must not
        KeyError."""
        restored = RawInferenceResult.deserialize(
            {
                "task_id": "t1",
                "audio_path": "",
                "audio_duration_s": 1.0,
                "language": "en",
                "raw_segments": [],
            }
        )
        assert restored.diarization_provider is None
        assert restored.diarization_model is None


# ---------------------------------------------------------------------------
# 2. finalize.py -> storage.py persists the resolved value on the real row
# ---------------------------------------------------------------------------


@contextmanager
def _yield_session(db):
    yield db


@pytest.fixture
def finalize_seams(db_session, monkeypatch):
    """Patch finalize.py's out-of-process seams: DB session and notifications.

    Follows the ``test_dispatch.py`` fix-shape (backend/tests/CLAUDE.md): only genuinely
    out-of-process work is patched (websocket notifications) — the speaker/segment/status
    DB writes run for real against the test session.
    """
    monkeypatch.setattr(finalize_mod, "session_scope", lambda: _yield_session(db_session))
    monkeypatch.setattr(finalize_mod, "send_progress_notification", lambda *a, **k: None)
    monkeypatch.setattr(finalize_mod, "send_transcript_ready_notification", lambda *a, **k: None)


@pytest.fixture
def processing_media_file(db_session, normal_user) -> MediaFile:
    mf = MediaFile(
        uuid=uuid_pkg.uuid4(),
        user_id=normal_user.id,
        filename="finalize_706_test.mp3",
        storage_path=f"user_{normal_user.id}/finalize_706_test.mp3",
        file_size=2048,
        content_type="audio/mpeg",
        status=FileStatus.PROCESSING,
    )
    db_session.add(mf)
    db_session.commit()
    db_session.refresh(mf)
    return mf


def _ctx(media_file: MediaFile, normal_user) -> TranscriptionContext:
    return TranscriptionContext(
        task_id=f"task-706-{media_file.id}",
        file_id=media_file.id,
        file_uuid=str(media_file.uuid),
        user_id=normal_user.id,
        file_path="x/finalize_706_test.mp3",
        file_name="finalize_706_test.mp3",
        content_type="audio/mpeg",
    )


class TestProcessAndSaveCriticalPersistsResolvedDiarization:
    """``_process_and_save_critical`` — the Engine finalize path."""

    def test_engine_served_run_persists_the_engine_on_the_row(
        self, db_session, finalize_seams, normal_user, processing_media_file
    ):
        result = {
            "segments": [{"start": 0.0, "end": 1.0, "text": "hi", "speaker": "SPEAKER_00"}],
            "language": "en",
            "asr_provider": "local",
            "asr_model": "large-v3-turbo",
            "diarization_provider": ENGINE_ID,
            "diarization_model": DIARIZATION_MODEL_NAME,
            "diarization_disabled": False,
        }

        finalize_mod._process_and_save_critical(
            _ctx(processing_media_file, normal_user),
            result,
            preprocess_context={"pipeline_plan": plan_context()},
        )

        db_session.refresh(processing_media_file)
        assert processing_media_file.status == FileStatus.COMPLETED
        assert processing_media_file.diarization_provider == ENGINE_ID
        assert processing_media_file.diarization_model == DIARIZATION_MODEL_NAME

    def test_diarization_disabled_run_leaves_provider_unset(
        self, db_session, finalize_seams, normal_user, processing_media_file
    ):
        """A user who explicitly skipped diarization must not get a fabricated engine name."""
        result = {
            "segments": [{"start": 0.0, "end": 1.0, "text": "hi", "speaker": "SPEAKER_00"}],
            "language": "en",
            "asr_provider": "local",
            "asr_model": "large-v3-turbo",
            "diarization_disabled": True,
        }

        finalize_mod._process_and_save_critical(
            _ctx(processing_media_file, normal_user),
            result,
            preprocess_context={"pipeline_plan": plan_context()},
        )

        db_session.refresh(processing_media_file)
        assert processing_media_file.status == FileStatus.COMPLETED
        assert processing_media_file.diarization_provider is None
