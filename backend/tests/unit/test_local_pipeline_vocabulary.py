"""Custom vocabulary reaches the local Whisper decode on every local path (issue #1117).

The vocabulary used to be loaded for cloud ASR providers only; the local pipelines built
their config without it, so a user's (or their organization's) terms never reached
faster-whisper. Each builder must resolve the file's vocabulary per task and carry it to the
decode, through the cross-stage snapshot where the GPU stage rebuilds its config.
"""

from __future__ import annotations

import contextlib
from unittest.mock import MagicMock

import pytest

from app.tasks.transcription import cpu_task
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


class _StopError(Exception):
    """Raised by the fakes once the config under test has been captured."""


def _build(**overrides) -> TranscriptionConfig:
    tc = TranscriptionConfig(device="cpu")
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

    for mod in (pipelines, cpu_task):
        monkeypatch.setattr(mod, "session_scope", _scope)
        monkeypatch.setattr(mod, "_resolve_language_settings", lambda c, s, t: ("es", True))
    monkeypatch.setattr(
        pipelines, "_get_user_transcription_settings", lambda db, uid: USER_SETTINGS
    )
    monkeypatch.setattr(cpu_task, "_get_user_transcription_settings", lambda db, uid: USER_SETTINGS)
    monkeypatch.setattr(cpu_task, "update_task_status", lambda *a, **k: None)
    monkeypatch.setattr(cpu_task, "send_progress_notification", lambda *a, **k: None)
    monkeypatch.setattr(pipelines, "load_vocabulary_terms", _load)
    monkeypatch.setattr(tconfig.TranscriptionConfig, "from_environment", classmethod(_from_env))
    monkeypatch.setattr(tconfig.TranscriptionConfig, "for_cpu_lightweight", classmethod(_from_env))
    return calls


def _from_env(cls, **overrides):
    return _build(**overrides)


def _capture_cpu_engine(monkeypatch) -> list[EngineConfig]:
    seen: list[EngineConfig] = []

    class _Engine:
        def __init__(self, config):
            seen.append(config)
            raise _StopError

    monkeypatch.setattr("app.transcription.Engine", _Engine)
    return seen


def _job_snapshot(ctx, plan: dict) -> dict:
    """What ``engine_task`` freezes for the engine job."""
    overrides = pipelines._build_stage_overrides(ctx, {"pipeline_plan": plan})
    return pipelines._build_engine_config(overrides).to_snapshot()


def _assert_task_settings(tc: TranscriptionConfig) -> None:
    assert tc.vocabulary == ("term-for-file-7", "Kubernetes")
    assert tc.source_language == "es"
    assert tc.translate_to_english is True


def test_cpu_pipeline_carries_the_files_vocabulary(ctx, vocab_calls, monkeypatch):
    seen = _capture_cpu_engine(monkeypatch)
    with pytest.raises(_StopError):
        cpu_task._run_cpu_transcription(ctx, "/scratch/a.wav")
    _assert_task_settings(seen[0].transcription_config)
    assert vocab_calls == [(3, 7)]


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
