"""A file records, and shows, the model that ran, not the deployment default.

``finalize.py`` used to store ``settings.WHISPER_MODEL`` as every file's model, so a Parakeet
file, or one the user gave another model, read as a fallback that never happened. The engine's
own answer (``Provenance.asr_model``, ``<engine id>@<revision>``) is the record.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.core import local_asr_catalog
from app.services.files.file_provenance_view import local_model_that_ran
from app.services.files.file_provenance_view import model_fallback_occurred
from app.tasks.transcription import finalize as finalize_mod
from app.tasks.transcription.context import TranscriptionContext
from tests.unit.support._plan_contexts import plan_context

pytestmark = pytest.mark.unit


def _file(**columns) -> SimpleNamespace:
    base = {"asr_model": None, "whisper_model": None, "requested_whisper_model": None}
    return SimpleNamespace(**{**base, **columns})


@pytest.mark.parametrize(
    ("asr_model", "expected"),
    [
        ("whisper-large-v3-turbo@abc123", "large-v3-turbo"),
        ("whisper-tiny.en", "tiny.en"),
        ("parakeet-tdt-0_6b-v3@rev9", "parakeet-tdt-0.6b-v3"),
        ("nova-3", None),
        ("", None),
        (None, None),
    ],
)
def test_ran_model_id_reads_the_engines_answer(asr_model, expected):
    assert local_asr_catalog.ran_model_id(asr_model) == expected


def test_a_parakeet_file_is_not_a_fallback_of_the_default_whisper_model():
    # The row the real run produced: whisper_model held the default, asr_model the truth.
    row = _file(
        asr_model="parakeet-tdt-0_6b-v3@r1",
        whisper_model="large-v3-turbo",
        requested_whisper_model="parakeet-tdt-0.6b-v3",
    )
    assert local_model_that_ran(row) == "parakeet-tdt-0.6b-v3"
    assert model_fallback_occurred(row) is False


def test_a_picked_model_that_ran_is_not_a_fallback():
    row = _file(
        asr_model="whisper-tiny.en@r1",
        whisper_model="large-v3-turbo",
        requested_whisper_model="tiny.en",
    )
    assert model_fallback_occurred(row) is False


def test_a_different_model_than_requested_is_a_fallback():
    row = _file(asr_model="whisper-large-v3-turbo@r1", requested_whisper_model="tiny.en")
    assert local_model_that_ran(row) == "large-v3-turbo"
    assert model_fallback_occurred(row) is True


def test_a_requested_alias_matches_the_catalog_id_that_ran():
    alias = next(iter(local_asr_catalog.ALIASES))
    ran = local_asr_catalog.ALIASES[alias]
    entry = local_asr_catalog.get(ran)
    assert entry is not None
    row = _file(asr_model=f"{entry.engine_id}@r1", requested_whisper_model=alias)
    assert model_fallback_occurred(row) is False


def test_a_legacy_row_without_asr_model_reads_the_stored_column():
    row = _file(whisper_model="base", requested_whisper_model="tiny")
    assert local_model_that_ran(row) == "base"
    assert model_fallback_occurred(row) is True


def test_a_cloud_file_ran_no_local_model_and_never_shows_a_fallback():
    row = _file(
        asr_model="nova-3", whisper_model="large-v3-turbo", requested_whisper_model="tiny.en"
    )
    assert local_model_that_ran(row) is None
    assert model_fallback_occurred(row) is False


def test_nothing_requested_is_never_a_fallback():
    assert model_fallback_occurred(_file(asr_model="whisper-tiny.en@r1")) is False


@contextmanager
def _no_session():
    yield object()


def test_finalize_stores_the_model_the_engine_ran(monkeypatch):
    stored: dict = {}
    monkeypatch.setattr(finalize_mod, "session_scope", _no_session)
    monkeypatch.setattr(finalize_mod, "send_progress_notification", lambda *a, **k: None)
    monkeypatch.setattr(finalize_mod, "send_transcript_ready_notification", lambda *a, **k: None)
    monkeypatch.setattr(finalize_mod, "create_speaker_mapping", lambda *a, **k: {})
    monkeypatch.setattr(finalize_mod, "apply_sidecar_gender_for_user", lambda *a, **k: 0)
    monkeypatch.setattr(finalize_mod, "update_task_status", lambda *a, **k: None)
    monkeypatch.setattr(finalize_mod, "apply_garbage_cleanup", lambda db, u, segs: (segs, 0))
    monkeypatch.setattr(finalize_mod, "save_transcript_segments", lambda *a, **k: None)
    monkeypatch.setattr(finalize_mod, "_centroids_for_chain", lambda *a, **k: (None, False))
    monkeypatch.setattr(
        finalize_mod,
        "update_media_file_transcription_status",
        lambda *a, **k: stored.update(k),
    )
    ctx = TranscriptionContext(
        task_id="t",
        file_id=1,
        file_uuid="u",
        user_id=1,
        file_path="x.mp3",
        file_name="x.mp3",
        content_type="audio/mpeg",
    )
    result = {
        "segments": [{"start": 0.0, "end": 1.0, "text": "hi", "speaker": "SPEAKER_00"}],
        "segments_final": True,
        "language": "en",
        "asr_provider": "ot-engine/scriptrs",
        "asr_model": "parakeet-tdt-0_6b-v3@r1",
        "diarization_disabled": True,
    }

    finalize_mod._process_and_save_critical(
        ctx, result, preprocess_context={"pipeline_plan": plan_context()}
    )

    assert stored["whisper_model"] == "parakeet-tdt-0.6b-v3"
