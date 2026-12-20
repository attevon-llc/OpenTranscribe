"""``app.scripts.engine_model_probe``: one clip, one NAMED model, no rerouting.

Leg 2e asks for Parakeet through this probe because the OpenAI facade serves Whisper ids only. The
probe must send the family and model the caller named with rerouting off (so the engine serves that
model or fails the job), print the transcript, and print the engine's own error text when it fails.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.engine_client import errors
from app.engine_client._gen import engine_pb2 as pb
from app.scripts import engine_model_probe as probe
from tests.fixtures.fake_text_engine import install_fake_text_engine

pytestmark = pytest.mark.unit

AUDIO = Path(__file__).resolve().parents[2] / "fixtures" / "media" / "fox_speech.wav"


@pytest.fixture
def engine(monkeypatch, tmp_path):
    fake = install_fake_text_engine(monkeypatch)
    monkeypatch.setattr(probe, "get_client", lambda: fake)
    monkeypatch.setenv("ENGINE_SHARED_VOLUME_PATH", str(tmp_path))
    return fake


def test_the_named_model_is_requested_with_rerouting_off(engine, capsys):
    code = probe.main(
        ["--audio", str(AUDIO), "--family", "parakeet", "--model", "parakeet-tdt-0_6b-v2"]
    )

    assert code == 0
    (request, _timeout) = engine.job_requests[0]
    assert request.asr.family == pb.ASR_FAMILY_PARAKEET
    assert request.asr.model == "parakeet-tdt-0_6b-v2"
    assert request.asr.on_unsupported != pb.ON_UNSUPPORTED_REROUTE
    assert request.diarization.enabled is False
    answer = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert answer["text"] == "the quick brown fox"
    assert answer["segments"] == 1


def test_the_staged_clip_is_removed_after_the_job(engine, tmp_path):
    probe.main(["--audio", str(AUDIO), "--family", "whisper", "--model", "whisper-tiny"])

    assert list(tmp_path.glob("engine-model-probe-*.wav")) == []


def test_a_failed_job_prints_the_engines_own_error_and_fails(engine, capsys):
    engine.failures["submit"] = errors.EngineInternalError(
        "parakeet-tdt-0_6b-v3 is not served", status="FAILED_PRECONDITION", reason="NO_MODEL"
    )

    code = probe.main(
        ["--audio", str(AUDIO), "--family", "parakeet", "--model", "parakeet-tdt-0_6b-v3"]
    )

    assert code == 1
    answer = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert answer["error"] == "parakeet-tdt-0_6b-v3 is not served"
    assert answer["status"] == "FAILED_PRECONDITION"


def test_an_unknown_family_is_refused_before_any_call(engine):
    with pytest.raises(SystemExit):
        probe.main(["--audio", str(AUDIO), "--family", "external", "--model", "x"])
    assert engine.job_requests == []
