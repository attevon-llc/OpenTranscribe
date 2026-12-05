"""Which engine served a file is read from the target's ``/healthz``, so the engine is recorded as itself."""

from __future__ import annotations

import numpy as np
import pytest

from app.transcription import diar_sidecar_status
from app.transcription.config import TranscriptionConfig
from app.transcription.diarizer_native import NATIVE_MODEL_NAME
from app.transcription.diarizer_native import NativeSpeakerDiarizer

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("diar_native_state")]

ENGINE_BODY = {
    "status": "ok",
    "engine": "ot-engine",
    "engine_version": "0.8.0",
    "profile": "rtx3080ti-12g",
    "config_sha256": "c" * 64,
    "contract_version": "1.0",
    "models_pipeline_revision": "67f963b6a1d94fcd4678948237b3cc8bd69bf1d8",
}
SIDECAR_BODY = {"status": "ok", "models_state": "verified", "devices": ["cuda"]}


@pytest.fixture(autouse=True)
def _fresh_caches():
    diar_sidecar_status._ready_cache.clear()
    diar_sidecar_status._status_cache.clear()
    yield
    diar_sidecar_status._status_cache.clear()


def _serve(monkeypatch, body):
    monkeypatch.setattr(diar_sidecar_status, "sidecar_status", lambda _url=None: body)


def test_an_engine_healthz_yields_the_engine_provider_and_its_model_revision(monkeypatch):
    _serve(monkeypatch, ENGINE_BODY)
    assert diar_sidecar_status.native_provenance() == (
        "ot-engine/speakrs",
        "67f963b6a1d94fcd4678948237b3cc8bd69bf1d8",
    )


@pytest.mark.parametrize("body", [SIDECAR_BODY, {}, {"engine": "something-else"}])
def test_the_old_body_and_an_unreadable_one_stay_native(monkeypatch, body):
    _serve(monkeypatch, body)
    assert diar_sidecar_status.native_provenance() == ("native", NATIVE_MODEL_NAME)


def test_a_diarize_served_by_the_engine_records_the_engine(monkeypatch):
    _serve(monkeypatch, ENGINE_BODY)
    native = NativeSpeakerDiarizer(TranscriptionConfig(diarizer_backend="native"), "http://x:1")
    native.is_loaded = True
    native.last_provider, native.last_model = "pyannote", "stale"
    monkeypatch.setattr(
        native,
        "_post_own_copy",
        lambda *_a, **_k: (
            {
                "exclusive_segments": [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}],
                "segments": [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}],
                "centroids": [],
                "num_speakers": 1,
            },
            None,
        ),
    )
    native.diarize(np.zeros(16000, dtype=np.float32))
    assert native.last_provider == "ot-engine/speakrs"
    assert native.last_model == "67f963b6a1d94fcd4678948237b3cc8bd69bf1d8"


def test_engine_status_is_none_for_the_sidecar_and_names_profile_and_hash_for_the_engine(
    monkeypatch,
):
    import app.engine_client.admin_status as admin_status

    monkeypatch.setattr(admin_status, "engine_capacity", lambda _u: {"contract_ok": True})
    _serve(monkeypatch, SIDECAR_BODY)
    assert diar_sidecar_status.engine_status() is None
    _serve(monkeypatch, ENGINE_BODY)
    status = diar_sidecar_status.engine_status()
    assert status is not None
    assert status["profile"] == "rtx3080ti-12g"
    assert status["config_sha256"] == "c" * 64
    assert status["contract_version"] == "1.0"
    assert status["capacity"] == {"contract_ok": True}
