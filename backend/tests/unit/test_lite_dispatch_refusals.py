"""Lite dispatch refuses every local transcription and local speaker detection (issue #1228).

A lite deployment runs no local transcription and, by the owner's decision, no local speaker
detection. Dispatch must refuse such a run with the plan's fixed sentence, categorised as a
permanent configuration failure, BEFORE any task record exists or anything is published:
never a job for an engine the deployment does not run (plan A7: a per-file ``tiny``/``base``
model is a local transcription), and never a rediarize-on-CPU run.

Each refusal has a control on the same fixture where only the deployment or the choice
differs, so a dispatcher that refused everything (or nothing) fails by name. The real
``dispatch_transcription_pipeline`` runs against real rows; only the out-of-process seams
are replaced: the session bridge (the dispatcher opens its own session), the Redis liveness
marker, and the Celery publish, which is recorded instead.
"""

from __future__ import annotations

import uuid as uuid_pkg
from contextlib import contextmanager

import pytest

from app.core.config import settings
from app.core.exceptions import PipelinePlanRefusedError
from app.core.queues import CeleryQueues
from app.models.media import FileStatus
from app.models.media import MediaFile
from app.models.media import Task
from app.models.prompt import UserSetting
from app.models.user_asr_settings import UserASRSettings
from app.services.transcription.pipeline_plan import ISSUE_MESSAGES
from app.utils.error_classification import ErrorCategory

_DISPATCH = "app.tasks.transcription.dispatch"


@contextmanager
def _bridged(db_session):
    yield db_session
    db_session.commit()


@pytest.fixture
def published(db_session, monkeypatch):
    """Record every chain dispatch would publish, with each link's task and queue."""
    from app.tasks.transcription import dispatch

    sent: list[list[tuple[str, str]]] = []

    class _Chain:
        def __init__(self, *links):
            self.links = [(link.task, link.options.get("queue")) for link in links]

        def apply_async(self, **kwargs):
            sent.append(self.links)

    monkeypatch.setattr(dispatch, "session_scope", lambda: _bridged(db_session))
    monkeypatch.setattr(dispatch, "chain", _Chain)
    monkeypatch.setattr(dispatch, "mark_queued", lambda task_id: None)
    monkeypatch.setattr(settings, "ASR_PROVIDER", "local")
    return sent


@pytest.fixture
def user_file(db_session, normal_user):
    media = MediaFile(
        uuid=uuid_pkg.uuid4(),
        user_id=normal_user.id,
        filename="lite.wav",
        storage_path=f"user_{normal_user.id}/lite.wav",
        file_size=1,
        content_type="audio/wav",
        status=FileStatus.PENDING,
    )
    db_session.add(media)
    db_session.commit()
    return media


def _activate(db_session, user, provider: str, model: str) -> None:
    cfg = UserASRSettings(
        user_id=user.id,
        name=f"{provider}-{uuid_pkg.uuid4().hex[:6]}",
        provider=provider,
        model_name=model,
        is_active=True,
    )
    db_session.add(cfg)
    db_session.commit()
    db_session.add(
        UserSetting(user_id=user.id, setting_key="active_asr_config_id", setting_value=str(cfg.id))
    )
    db_session.commit()


def _choose(db_session, user, source: str) -> None:
    db_session.add(
        UserSetting(
            user_id=user.id, setting_key="transcription_diarization_source", setting_value=source
        )
    )
    db_session.commit()


def _dispatch(media: MediaFile, **kwargs) -> str:
    from app.tasks.transcription.dispatch import dispatch_transcription_pipeline

    return dispatch_transcription_pipeline(str(media.uuid), **kwargs)


def _assert_refused(db_session, media: MediaFile, published, refused, code: str) -> None:
    assert refused.value.code == code
    assert str(refused.value) == ISSUE_MESSAGES[code]
    db_session.refresh(media)
    assert media.status == FileStatus.ERROR
    assert media.last_error_message == ISSUE_MESSAGES[code]
    assert media.error_category == ErrorCategory.CONFIGURATION_REQUIRED.value
    assert db_session.query(Task).filter(Task.media_file_id == media.id).count() == 0
    assert published == []


# --- A7: a per-file lightweight model on lite -------------------------------------------


@pytest.mark.parametrize("model", ["tiny", "base", "tiny.en", "base.en"])
def test_lite_refuses_a_per_file_cpu_model_before_anything_is_queued(
    db_session, normal_user, user_file, published, monkeypatch, model
):
    monkeypatch.setattr(settings, "DEPLOYMENT_MODE", "lite")
    _activate(db_session, normal_user, "deepgram", "nova-3")

    with pytest.raises(PipelinePlanRefusedError) as refused:
        _dispatch(user_file, whisper_model=model)

    _assert_refused(db_session, user_file, published, refused, "local_asr_unavailable")


def test_the_full_image_sends_the_same_request_to_the_engine(
    db_session, normal_user, user_file, published, monkeypatch, engine_deployed
):
    """Control: a per-file lightweight model is an engine job on the full image; only lite
    refuses it."""
    monkeypatch.setattr(settings, "DEPLOYMENT_MODE", "full")
    _activate(db_session, normal_user, "deepgram", "nova-3")

    _dispatch(user_file, whisper_model="tiny")

    assert len(published) == 1
    assert published[0][1:3] == [
        ("transcription.engine_job", CeleryQueues.ENGINE),
        ("transcription.engine_save", CeleryQueues.CPU),
    ]


# --- lite has no local speaker detection --------------------------------------------------


@pytest.mark.parametrize(
    ("provider", "model", "source", "code"),
    [
        ("deepgram", "nova-3", "local", "local_diarization_unavailable"),
        ("openai", "whisper-1", "local", "local_diarization_unavailable"),
        ("openai", "whisper-1", "provider", "automatic_needs_speaker_provider"),
    ],
)
def test_lite_refuses_a_run_whose_speakers_would_be_detected_on_this_server(
    db_session, normal_user, user_file, published, monkeypatch, provider, model, source, code
):
    monkeypatch.setattr(settings, "DEPLOYMENT_MODE", "lite")
    _activate(db_session, normal_user, provider, model)
    _choose(db_session, normal_user, source)

    with pytest.raises(PipelinePlanRefusedError) as refused:
        _dispatch(user_file)

    _assert_refused(db_session, user_file, published, refused, code)


@pytest.mark.parametrize(
    ("provider", "model", "source"),
    [
        ("deepgram", "nova-3", "provider"),  # the vendor's own speakers
        ("deepgram", "nova-3", "off"),
        ("openai", "whisper-1", "off"),
    ],
)
def test_lite_dispatches_cloud_combinations_to_cloud_asr(
    db_session, normal_user, user_file, published, monkeypatch, provider, model, source
):
    """Control: lite runs every cloud combination; the transcription link is on cloud-asr."""
    monkeypatch.setattr(settings, "DEPLOYMENT_MODE", "lite")
    _activate(db_session, normal_user, provider, model)
    _choose(db_session, normal_user, source)

    _dispatch(user_file)

    assert len(published) == 1
    assert published[0][1] == ("transcription.gpu_transcribe", CeleryQueues.CLOUD_ASR)
    db_session.refresh(user_file)
    assert user_file.status == FileStatus.PROCESSING


def test_the_full_image_runs_the_same_local_choice(
    db_session, normal_user, user_file, published, monkeypatch
):
    """Control for the first refusal: the full image detects these speakers on this server."""
    monkeypatch.setattr(settings, "DEPLOYMENT_MODE", "full")
    _activate(db_session, normal_user, "deepgram", "nova-3")
    _choose(db_session, normal_user, "local")

    _dispatch(user_file)

    assert len(published) == 1
