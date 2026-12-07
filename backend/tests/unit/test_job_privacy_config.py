"""Tier 1 of the privacy policy at the engine job: what a job may ask of the diarizer (issue #1280).

Gender is requested and per-speaker centroids come back, unless this job's privacy answers say
no. The answers are read fresh for each file, never kept on a shared object.

The pieces: ``job_privacy_overrides`` (the policy read), the stage-override builder and the
engine-config builder that apply it to the job's frozen snapshot, and the cross-stage snapshot
round trip.
"""

from __future__ import annotations

import contextlib
from unittest.mock import MagicMock

import pytest

from app.services.privacy.gates import job_privacy_overrides
from app.tasks.transcription import pipelines
from app.transcription import config as tconfig
from app.transcription.config import TranscriptionConfig
from app.transcription.engine.config import EngineConfig
from tests.unit._plan_contexts import plan_context

# ------------------------------------------------------------------ the policy read


def test_an_allowed_job_overrides_nothing(privacy_world, normal_user):
    media_file = privacy_world.new_file(normal_user)

    assert job_privacy_overrides(media_file.id) == {}


@pytest.mark.parametrize(
    ("feature", "expected"),
    [
        ("voiceprints", {"enable_native_embeddings": False}),
        ("gender", {"request_gender": False}),
    ],
)
@pytest.mark.parametrize("layer", ["user", "organization", "instance"])
def test_each_forbidden_feature_restricts_only_itself(
    privacy_world, normal_user, feature, expected, layer
):
    org_id = privacy_world.new_org().id if layer == "organization" else None
    media_file = privacy_world.new_file(normal_user, org_id)
    if layer == "user":
        privacy_world.set_user(normal_user, feature, "false")
    elif layer == "organization":
        privacy_world.set_org(org_id, **{feature: False})
    else:
        privacy_world.set_instance(feature, "false")

    assert job_privacy_overrides(media_file.id) == expected


def test_a_file_that_cannot_be_read_is_restricted_on_both(privacy_world):
    assert job_privacy_overrides(2_000_000_000) == {
        "enable_native_embeddings": False,
        "request_gender": False,
    }


# ------------------------------------------------------------------ the pipeline builders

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
def builders(monkeypatch):
    @contextlib.contextmanager
    def _scope():
        yield MagicMock()

    monkeypatch.setattr(pipelines, "session_scope", _scope)
    monkeypatch.setattr(
        pipelines, "_get_user_transcription_settings", lambda db, uid: USER_SETTINGS
    )
    monkeypatch.setattr(pipelines, "_resolve_language_settings", lambda c, s, t: ("en", False))
    monkeypatch.setattr(pipelines, "load_vocabulary_terms", lambda db, uid, fid: [])
    monkeypatch.setattr(
        tconfig.TranscriptionConfig,
        "from_environment",
        classmethod(lambda cls, **overrides: _build(**overrides)),
    )
    monkeypatch.setattr(
        EngineConfig, "from_db_with_env_fallback", classmethod(lambda cls, db: EngineConfig())
    )


def _ctx(media_file, user):
    return MagicMock(task_id="t", file_id=media_file.id, user_id=user.id)


def _job_snapshot(ctx) -> dict:
    """What ``engine_task`` freezes for the engine job: the stage overrides, as a snapshot."""
    overrides = pipelines._build_stage_overrides(ctx, {"pipeline_plan": plan_context()})
    return pipelines._build_engine_config(overrides).to_snapshot()


def test_an_allowed_job_keeps_the_deployments_defaults(privacy_world, builders, normal_user):
    media_file = privacy_world.new_file(normal_user)

    snapshot = _job_snapshot(_ctx(media_file, normal_user))

    assert (snapshot["enable_native_embeddings"], snapshot["request_gender"]) == (True, True)


@pytest.mark.parametrize(
    ("feature", "expected"), [("voiceprints", (False, True)), ("gender", (True, False))]
)
def test_a_forbidden_feature_reaches_the_jobs_config(
    privacy_world, builders, normal_user, feature, expected
):
    media_file = privacy_world.new_file(normal_user)
    privacy_world.set_user(normal_user, feature, "false")

    snapshot = _job_snapshot(_ctx(media_file, normal_user))

    assert (snapshot["enable_native_embeddings"], snapshot["request_gender"]) == expected


# ------------------------------------------------------------------ the cross-stage snapshot


def test_the_snapshot_carries_gender_and_centroids_across_the_stage_boundary():
    engine = EngineConfig()
    engine._transcription_config = _build(request_gender=False, enable_native_embeddings=False)

    rebuilt = EngineConfig.from_snapshot(engine.to_snapshot()).transcription_config

    assert (rebuilt.request_gender, rebuilt.enable_native_embeddings) == (False, False)


def test_a_snapshot_without_the_keys_keeps_todays_defaults():
    rebuilt = EngineConfig.from_snapshot({}).transcription_config

    assert (rebuilt.request_gender, rebuilt.enable_native_embeddings) == (True, True)
