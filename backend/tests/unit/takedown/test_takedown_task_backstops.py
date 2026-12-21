"""Work already queued when a takedown lands stands down at execution time (D-046).

An organization takedown never sets ``legal_hold`` and the platform form can leave it unticked,
so the legal-hold freeze does not stop the LLM and cloud tasks on a taken-down file. The ONE
task-side backstop is ``legal.processing_gate.refusal_for_file``: the summary, topic, speaker
identification and manual speaker re-detection tasks skip a quarantined file before their
first real step. A pipeline's own post stage and every transcription stage (cloud ASR
included) stand down too and leave the file PENDING behind QUARANTINED, which the release
starts again (``takedown.release_restart``). Each refusal is paired with the same call on a
file that is not quarantined. Real Postgres; every step past the guard is a tripwire.
"""

from __future__ import annotations

import contextlib
import importlib
import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.task import Task
from tests.unit.support._fake_liveness_redis import install_fake_redis

TAKEN_DOWN = {"status": "skipped", "reason": "file_under_takedown", "documents": []}


@pytest.fixture
def scoped(db_session, monkeypatch):
    @contextlib.contextmanager
    def _scope():
        yield db_session
        db_session.commit()

    for target in (
        "app.db.session_utils.session_scope",
        "app.services.transcription.transcription_retry.session_scope",
        "app.tasks.transcription.run_ownership.session_scope",
    ):
        monkeypatch.setattr(target, _scope)
    install_fake_redis(monkeypatch)
    return db_session


def _file(db, owner, *, quarantined: bool, status: FileStatus = FileStatus.COMPLETED) -> MediaFile:
    row = MediaFile(
        uuid=str(uuid.uuid4()),
        filename="taken.wav",
        title="taken",
        storage_path=f"media/test/{uuid.uuid4()}.wav",
        content_type="audio/wav",
        file_size=1024,
        status=FileStatus.QUARANTINED if quarantined else status,
        pre_quarantine_status=status.value if quarantined else None,
        is_quarantined=quarantined,
        legal_hold=False,
        user_id=owner.id,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


class TripwireError(Exception):
    """The task went past the takedown guard."""


#: The first real steps a task reached (a task may catch the tripwire and report an error).
REACHED: list[str] = []


def _trip(monkeypatch, target: str) -> None:
    REACHED.clear()

    def _fail(*_a: Any, **_kw: Any) -> None:
        REACHED.append(target)
        raise TripwireError(target)

    monkeypatch.setattr(target, _fail)


def _runs_past_the_guard(task: Any, *args: Any, **kwargs: Any) -> bool:
    with contextlib.suppress(TripwireError):
        task.run(*args, **kwargs)
    return bool(REACHED)


_PER_FILE = {
    "summary": (
        "app.tasks.summaries.summarization",
        "summarize_transcript_task",
        "app.tasks.summaries.summarization._load_summarization_inputs",
    ),
    "topics": (
        "app.tasks.summaries.topic_extraction",
        "extract_topics_task",
        "app.tasks.summaries.topic_extraction._load_file_context",
    ),
    "speaker_identification": (
        "app.tasks.speakers.speaker_identification_task",
        "identify_speakers_llm_task",
        "app.tasks.speakers.speaker_identification_task._load_identification_inputs",
    ),
    "rediarize": (
        "app.tasks.diarization.rediarize_task",
        "rediarize_task",
        "app.tasks.diarization.rediarize_task._start",
    ),
}


def _task(name: str, monkeypatch) -> Any:
    module_name, task_name, first_step = _PER_FILE[name]
    _trip(monkeypatch, first_step)
    return getattr(importlib.import_module(module_name), task_name)


@pytest.mark.parametrize("name", sorted(_PER_FILE))
def test_an_ai_task_skips_a_file_taken_down_without_a_hold(name, scoped, normal_user, monkeypatch):
    task = _task(name, monkeypatch)
    taken = _file(scoped, normal_user, quarantined=True)

    assert task.run(str(taken.uuid)) == TAKEN_DOWN
    assert REACHED == []


@pytest.mark.parametrize("name", sorted(_PER_FILE))
def test_the_same_task_reaches_its_first_step_on_a_file_not_taken_down(
    name, scoped, normal_user, monkeypatch
):
    task = _task(name, monkeypatch)
    free = _file(scoped, normal_user, quarantined=False)

    assert _runs_past_the_guard(task, str(free.uuid))


@pytest.fixture
def settled(monkeypatch) -> list[int]:
    from app.services.takedown import held_content

    calls: list[int] = []

    def _settle(snapshot: Any, read: Any) -> SimpleNamespace:
        calls.append(int(snapshot.id))
        return SimpleNamespace(complete=True)

    monkeypatch.setattr(held_content, "settle_file", _settle)
    return calls


def test_a_pipeline_speaker_stage_stands_down_and_waits_for_the_release(
    scoped, normal_user, monkeypatch, settled
):
    task = _task("rediarize", monkeypatch)
    taken = _file(scoped, normal_user, quarantined=True, status=FileStatus.PROCESSING)

    result = task.run(str(taken.uuid), pipeline_completion=True)

    assert (result, REACHED) == (TAKEN_DOWN, [])
    assert settled == [taken.id]
    scoped.expire_all()
    stored = scoped.get(MediaFile, taken.id)
    assert (stored.status, stored.pre_quarantine_status) == (FileStatus.QUARANTINED, "pending")


def test_a_pipeline_speaker_stage_runs_on_a_file_not_taken_down(
    scoped, normal_user, monkeypatch, settled
):
    task = _task("rediarize", monkeypatch)
    free = _file(scoped, normal_user, quarantined=False, status=FileStatus.PROCESSING)

    assert _runs_past_the_guard(task, str(free.uuid), pipeline_completion=True)
    assert settled == []


def _queued_run(db, owner, media_file: MediaFile) -> Task:
    now = datetime.now(UTC)
    run = Task(
        id=f"td-{uuid.uuid4()}",
        user_id=owner.id,
        media_file_id=media_file.id,
        task_type="transcription",
        status="pending",
        created_at=now - timedelta(minutes=2),
        updated_at=now - timedelta(minutes=2),
    )
    db.add(run)
    db.commit()
    return run


def test_a_transcription_stage_queued_before_the_takedown_parks_its_run(scoped, normal_user):
    from app.tasks.transcription.run_ownership import SUPERSEDED
    from app.tasks.transcription.run_ownership import superseded_result

    taken = _file(scoped, normal_user, quarantined=True, status=FileStatus.PROCESSING)
    run = _queued_run(scoped, normal_user, taken)

    result = superseded_result(str(run.id), str(taken.uuid), stage="Preprocess")

    assert result is not None
    assert result["status"] == SUPERSEDED
    scoped.expire_all()
    assert scoped.get(Task, run.id).status == "failed"
    stored = scoped.get(MediaFile, taken.id)
    assert (stored.status, stored.pre_quarantine_status) == (FileStatus.QUARANTINED, "pending")


def test_a_transcription_stage_of_a_file_not_taken_down_runs(scoped, normal_user):
    from app.tasks.transcription.run_ownership import superseded_result

    free = _file(scoped, normal_user, quarantined=False, status=FileStatus.PROCESSING)
    run = _queued_run(scoped, normal_user, free)

    assert superseded_result(str(run.id), str(free.uuid), stage="Preprocess") is None
    scoped.expire_all()
    assert scoped.get(Task, run.id).status == "pending"


# --- the other per-file content tasks (shared backstop: tasks/holds/hold_skip) ------------------


@pytest.mark.parametrize("quarantined", [True, False])
def test_speaker_attribute_detection_stands_down_on_a_file_under_takedown(
    quarantined, scoped, normal_user, monkeypatch
):
    from app.tasks.holds.hold_skip import SKIPPED_UNDER_TAKEDOWN
    from app.tasks.speakers import speaker_attribute_task as sat

    _trip(monkeypatch, "app.tasks.speakers.speaker_attribute_task._resolve_file_id_for_tracking")
    media_file = _file(scoped, normal_user, quarantined=quarantined)

    if quarantined:
        result = sat.detect_speaker_attributes_task.run(str(media_file.uuid), normal_user.id)
        assert (result["status"], REACHED) == (SKIPPED_UNDER_TAKEDOWN, [])
    else:
        assert _runs_past_the_guard(
            sat.detect_speaker_attributes_task, str(media_file.uuid), normal_user.id
        )


@pytest.mark.parametrize("quarantined", [True, False])
def test_redaction_detection_stands_down_on_a_file_under_takedown(
    quarantined, scoped, normal_user, monkeypatch
):
    from app.tasks.redaction import redaction_task

    # The first step past the guards: the run's Task row.
    _trip(monkeypatch, "app.services.jobs.task_status.create_task_record")
    media_file = _file(scoped, normal_user, quarantined=quarantined)

    if quarantined:
        result = redaction_task.redaction_detect_task.run(file_id=media_file.id)
        assert (result, REACHED) == ({"status": "skipped", "reason": "file_under_takedown"}, [])
    else:
        assert _runs_past_the_guard(redaction_task.redaction_detect_task, file_id=media_file.id)


@pytest.mark.parametrize("quarantined", [True, False])
def test_auto_labelling_leaves_a_file_under_takedown_unlabelled_and_unstamped(
    quarantined, scoped, normal_user
):
    """The suggestion stays unstamped, so its labels are applied after the release."""
    from app.services.tags.auto_label_service import AutoLabelService

    media_file = _file(scoped, normal_user, quarantined=quarantined)
    from app.models.topic import TopicSuggestion

    # Never added to the session: only the stamp on it is read back.
    suggestion = TopicSuggestion(
        media_file_id=media_file.id,
        user_id=normal_user.id,
        suggested_tags=[],
        suggested_collections=[],
    )

    AutoLabelService(scoped).auto_apply_suggestions(
        media_file=media_file, suggestion=suggestion, user_id=normal_user.id
    )

    assert (suggestion.auto_apply_completed_at is None) is quarantined


# --- the release produces what stood down -------------------------------------------------------


def test_releasing_a_completed_file_queues_its_held_back_content_work(
    scoped, normal_user, monkeypatch
):
    from app.core.celery import celery_app
    from app.services.takedown import release_restart

    sent: list[tuple[str, list[Any], dict[str, Any]]] = []
    monkeypatch.setattr(
        celery_app,
        "send_task",
        lambda name, args=None, kwargs=None, **_o: sent.append((name, args, kwargs)),
    )
    released = _file(scoped, normal_user, quarantined=False)
    still_held = _file(scoped, normal_user, quarantined=True)

    assert release_restart.restart_released_content(still_held) is False
    assert release_restart.restart_released_content(released) is True

    assert sent == [
        (
            release_restart.RELEASED_CONTENT_TASK,
            [released.id, str(released.uuid), normal_user.id],
            {"media": True},
        )
    ]


@pytest.fixture
def released_dispatches(scoped, monkeypatch) -> list[tuple[str, dict[str, Any]]]:
    """What the released-content task hands to the redaction and speaker-attribute steps."""
    from app.tasks.redaction.redaction_task import redaction_detect_task
    from app.tasks.speakers import speaker_attribute_task as sat

    sent: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(sat, "session_scope", lambda: contextlib.nullcontext(scoped))
    monkeypatch.setattr(
        "app.services.redaction.config.resolve_effective_config",
        lambda *_a, **_k: SimpleNamespace(enabled=True),
    )
    monkeypatch.setattr(
        redaction_detect_task, "delay", lambda **kwargs: sent.append(("redaction", kwargs))
    )

    def _speakers(*_args: Any, **_kwargs: Any) -> str:
        sent.append(("speakers", {}))
        return "attributes"

    monkeypatch.setattr(sat, "dispatch_speaker_attribute_pipeline", _speakers)
    return sent


@pytest.mark.parametrize(
    ("predicted", "identified", "auto_identify", "speakers_queued"),
    [
        pytest.param(False, False, True, True, id="nothing-ran"),
        pytest.param(True, False, True, True, id="identification-missing"),
        pytest.param(True, True, True, False, id="nothing-missing"),
        pytest.param(False, True, True, False, id="identified-so-attribute-step-ran"),
        pytest.param(False, False, False, True, id="attributes-missing-identification-off"),
        pytest.param(True, False, False, False, id="identification-off-attributes-present"),
    ],
)
def test_the_released_content_task_queues_only_what_is_missing(
    predicted,
    identified,
    auto_identify,
    speakers_queued,
    scoped,
    normal_user,
    released_dispatches,
    monkeypatch,
):
    from app.tasks.transcription import enrich

    monkeypatch.setattr(
        "app.services.llm.auto_llm_settings.resolve_auto_llm_flags",
        lambda *_a: SimpleNamespace(speaker_identification=auto_identify),
    )
    media_file = _file(scoped, normal_user, quarantined=False)
    scoped.add(
        Speaker(
            user_id=normal_user.id,
            media_file_id=media_file.id,
            name="SPEAKER_00",
            attributes_predicted_at=datetime.now(UTC) if predicted else None,
        )
    )
    if identified:
        run = _queued_run(scoped, normal_user, media_file)
        run.task_type = "speaker_identification"
        run.status = "completed"
    scoped.commit()

    enrich.restart_released_content.run(media_file.id, str(media_file.uuid), normal_user.id)

    # only_stale: a full re-scan would withhold a transcript whose scan is current.
    redaction = (
        "redaction",
        {
            "file_id": media_file.id,
            "user_id": normal_user.id,
            "pipeline_task_id": None,
            "only_stale": True,
        },
    )
    assert released_dispatches == [redaction] + ([("speakers", {})] if speakers_queued else [])


def test_the_released_content_task_queues_no_speaker_work_without_media(
    scoped, normal_user, released_dispatches
):
    from app.tasks.transcription import enrich

    media_file = _file(scoped, normal_user, quarantined=False)

    enrich.restart_released_content.run(
        media_file.id, str(media_file.uuid), normal_user.id, media=False
    )

    assert [name for name, _ in released_dispatches] == ["redaction"]
