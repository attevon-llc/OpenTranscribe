"""Custom vocabulary reaches the local Whisper decode (issue #1117).

The vocabulary used to be loaded for cloud ASR providers only; the local pipeline built its
config without it, so a user's (or their organization's) terms never reached the decode. The
engine job's builder must resolve the file's vocabulary per task and carry it to the decode,
through the snapshot the job is sent with.
"""

from __future__ import annotations

import contextlib
from unittest.mock import MagicMock

import pytest

from app.tasks.transcription import pipelines
from app.transcription import config as tconfig
from app.transcription.config import TranscriptionConfig
from app.transcription.engine.config import EngineConfig
from tests.unit._plan_contexts import plan_context

USER_SETTINGS = {
    "min_speakers": 1,
    "max_speakers": 5,
    "vad_threshold": 0.4,
    "vad_min_silence_ms": 900,
    "vad_min_speech_ms": 200,
    "vad_speech_pad_ms": 300,
    "hallucination_silence_threshold": 2.5,
    "repetition_penalty": 1.1,
}


def _build(**overrides) -> TranscriptionConfig:
    tc = TranscriptionConfig()
    for key, value in overrides.items():
        if hasattr(tc, key):
            setattr(tc, key, value)
    return tc


@pytest.fixture
def ctx():
    return MagicMock(task_id="task-1117", file_id=7, user_id=3)


@pytest.fixture
def vocab_calls(monkeypatch):
    calls: list[tuple[int, int]] = []

    def _load(db, user_id, file_id):
        calls.append((user_id, file_id))
        return [f"term-for-file-{file_id}", "  ", "Kubernetes"]

    @contextlib.contextmanager
    def _scope():
        yield MagicMock()

    monkeypatch.setattr(pipelines, "session_scope", _scope)
    monkeypatch.setattr(pipelines, "_resolve_language_settings", lambda c, s, t: ("es", True))
    monkeypatch.setattr(
        pipelines, "_get_user_transcription_settings", lambda db, uid: USER_SETTINGS
    )
    monkeypatch.setattr(pipelines, "load_vocabulary_terms", _load)
    monkeypatch.setattr(tconfig.TranscriptionConfig, "from_environment", classmethod(_from_env))
    return calls


def _from_env(cls, **overrides):
    return _build(**overrides)


def _job_snapshot(ctx, plan: dict) -> dict:
    """What ``engine_task`` freezes for the engine job."""
    overrides = pipelines._build_stage_overrides(ctx, {"pipeline_plan": plan})
    return pipelines._build_engine_config(overrides).to_snapshot()


def _assert_task_settings(tc: TranscriptionConfig) -> None:
    assert tc.vocabulary == ("term-for-file-7", "Kubernetes")
    assert tc.source_language == "es"
    assert tc.translate_to_english is True


def test_the_engine_job_carries_the_files_settings_through_the_snapshot(
    ctx, vocab_calls, monkeypatch
):
    monkeypatch.setattr(
        EngineConfig, "from_db_with_env_fallback", classmethod(lambda cls, db: EngineConfig())
    )

    snapshot = _job_snapshot(ctx, plan_context())

    # The engine request is built from this snapshot, so this is what it decodes with.
    assert snapshot["vocabulary"] == ["term-for-file-7", "Kubernetes"]
    assert snapshot["source_language"] == "es"
    assert snapshot["translate_to_english"] is True
    assert snapshot["vad_threshold"] == 0.4
    assert snapshot["vad_min_silence_ms"] == 900
    assert snapshot["hallucination_silence_threshold"] == 2.5
    assert snapshot["repetition_penalty"] == 1.1
    assert vocab_calls == [(3, 7)]


@pytest.mark.parametrize(
    ("source", "inline"),
    [
        ("provider", True),  # this server's engine, inside the engine job
        ("local", True),
        ("pyannote", False),  # pyannote.ai runs as a post stage (issue #1225)
        ("off", False),
    ],
)
def test_the_engine_diarizes_inline_only_when_the_plan_says_so(
    ctx, vocab_calls, monkeypatch, source, inline
):
    """Local Whisper + pyannote.ai used to diarize locally regardless; the engine job now
    leaves speakers to the post stage whenever the plan's execution is not inline."""
    monkeypatch.setattr(
        EngineConfig, "from_db_with_env_fallback", classmethod(lambda cls, db: EngineConfig())
    )

    snapshot = _job_snapshot(ctx, plan_context("local_gpu", source))

    assert snapshot["enable_diarization"] is inline
