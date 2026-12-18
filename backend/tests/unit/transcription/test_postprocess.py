"""Tests for transcription postprocess: the background enrichment fan-out (`tasks/transcription/enrich.py`)."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

from app.core.enums import PostProcessingState
from app.core.enums import PostProcessingTask
from app.tasks.transcription import postprocess as postprocess_module
from app.tasks.transcription import run_ownership
from tests.unit.support._fake_liveness_redis import install_fake_redis
from tests.unit.support._plan_contexts import plan_context

_POSTPROCESS = "app.tasks.transcription.postprocess"


@pytest.fixture
def fanout(monkeypatch):
    """enrich_and_dispatch with every dispatcher recorded and the plan captured."""
    from app.services.files import post_processing_status as pps
    from app.tasks.transcription import enrich

    calls: dict[str, tuple] = {}
    plans: list[dict] = []

    def record(name, result):
        def _fn(*a, **k):
            calls[name] = (a, k)
            return result

        return _fn

    monkeypatch.setattr(enrich, "_index_transcript", record("index", PostProcessingState.QUEUED))
    monkeypatch.setattr(
        enrich, "_dispatch_redaction", record("redaction", PostProcessingState.SKIPPED)
    )
    monkeypatch.setattr(
        enrich,
        "_dispatch_speaker_attributes",
        record("attrs", {PostProcessingTask.SPEAKER_ATTRIBUTES: PostProcessingState.QUEUED}),
    )
    monkeypatch.setattr(
        enrich,
        "_dispatch_speaker_clustering",
        record("cluster", PostProcessingState.QUEUED),
    )
    monkeypatch.setattr(
        "app.tasks.transcription.core.trigger_automatic_summarization",
        record("summarize", {PostProcessingTask.ANALYTICS: PostProcessingState.QUEUED}),
    )
    monkeypatch.setattr(
        "app.tasks.ingest_artifacts.ingest_artifacts_task.dispatch_file_facts",
        record("facts", True),
    )
    monkeypatch.setattr(
        enrich.post_processing_status,
        "resolve_file",
        lambda file_id: pps.FileRef(id=file_id, uuid="u", owner_id=1),
    )
    monkeypatch.setattr(
        enrich.post_processing_status,
        "report_plan",
        lambda ref, decisions, run_at: plans.append(dict(decisions)),
    )
    return enrich, calls, plans


class TestEnrichAndDispatch:
    """Tests for enrich_and_dispatch() Celery task."""

    def test_the_fan_out_is_never_retried_automatically(self):
        """A re-run queues every downstream task again (summary, topics, speaker LLM).

        Every dispatch inside it is already contained and planned FAILED on a broker error
        (``test_an_indexing_dispatch_failure_is_planned_failed_and_does_not_block``), so an
        ``autoretry_for`` on the task could never fire, and if it ever did it would only
        duplicate the work that had already been queued.
        """
        from app.tasks.transcription.enrich import enrich_and_dispatch

        assert getattr(enrich_and_dispatch, "autoretry_for", ()) == ()

    def test_calls_all_downstream_tasks_with_the_file_params(self, fanout):
        enrich, calls, plans = fanout

        enrich.enrich_and_dispatch(file_id=42, file_uuid="abc-def-123", user_id=7)

        assert calls["index"] == ((42, "abc-def-123", 7), {"pipeline_task_id": None})
        assert calls["summarize"] == ((42, "abc-def-123"), {"tasks_to_run": None})
        assert calls["attrs"] == (("abc-def-123", 7, None), {})
        assert calls["cluster"] == (("abc-def-123", 7, None), {"file_id": 42})
        assert calls["facts"] == ((42,), {"pipeline_task_id": None})
        assert len(plans) == 1

    def test_a_media_less_file_dispatches_no_audio_work(self, fanout):
        """``media=False`` (an imported transcript): no speaker attributes, no clustering."""
        enrich, calls, plans = fanout

        enrich.enrich_and_dispatch(file_id=5, file_uuid="u-5", user_id=2, media=False)

        assert "attrs" not in calls
        assert "cluster" not in calls
        assert PostProcessingTask.SPEAKER_ATTRIBUTES not in plans[0]
        assert PostProcessingTask.SPEAKER_CLUSTERING not in plans[0]

    def test_a_media_less_file_still_gets_every_text_derived_step(self, fanout):
        enrich, calls, plans = fanout

        enrich.enrich_and_dispatch(file_id=5, file_uuid="u-5", user_id=2, media=False)

        assert {"index", "facts", "redaction", "summarize"} <= set(calls)
        assert plans[0][PostProcessingTask.SEARCH_INDEXING] is PostProcessingState.QUEUED
        assert plans[0][PostProcessingTask.FILE_FACTS] is PostProcessingState.QUEUED
        assert plans[0][PostProcessingTask.ANALYTICS] is PostProcessingState.QUEUED

    def test_passes_downstream_tasks_through(self, fanout):
        enrich, calls, _ = fanout
        downstream = ["summarization"]

        enrich.enrich_and_dispatch(
            file_id=1, file_uuid="uuid-1", user_id=1, downstream_tasks=downstream
        )

        assert calls["summarize"] == ((1, "uuid-1"), {"tasks_to_run": downstream})
        assert calls["attrs"] == (("uuid-1", 1, downstream), {})
        assert calls["cluster"] == (("uuid-1", 1, downstream), {"file_id": 1})

    def test_propagates_pipeline_task_id_to_indexing(self, fanout):
        """pipeline_task_id is forwarded into _index_transcript for benchmark markers."""
        enrich, calls, _ = fanout

        enrich.enrich_and_dispatch(
            file_id=1, file_uuid="uuid-1", user_id=1, pipeline_task_id="task-abc"
        )

        assert calls["index"] == ((1, "uuid-1", 1), {"pipeline_task_id": "task-abc"})

    def test_summarization_failure_doesnt_block_others(self, fanout, monkeypatch):
        enrich, calls, plans = fanout

        def broken(*a, **k):
            raise RuntimeError("LLM unavailable")

        monkeypatch.setattr("app.tasks.transcription.core.trigger_automatic_summarization", broken)

        enrich.enrich_and_dispatch(file_id=1, file_uuid="uuid-1", user_id=1)

        assert {"index", "attrs", "cluster", "facts"} <= set(calls)
        # The summary step decided nothing, so nothing waits for it.
        assert PostProcessingTask.ANALYTICS not in plans[0]
        assert plans[0][PostProcessingTask.SEARCH_INDEXING] is PostProcessingState.QUEUED

    def test_an_indexing_dispatch_failure_is_planned_failed_and_does_not_block(self, monkeypatch):
        """The REAL _index_transcript: a broker error becomes FAILED, never an exception."""
        from app.services.files import post_processing_status as pps
        from app.tasks.transcription import enrich

        def broken(*a, **k):
            raise ConnectionError("broker down")

        monkeypatch.setattr(
            "app.tasks.search.search_indexing_task.index_transcript_search_task.delay", broken
        )
        assert enrich._index_transcript(1, "uuid-1", 1) is PostProcessingState.FAILED
        assert pps.outcome_of({"status": "failed"}) is PostProcessingState.FAILED


@contextmanager
def _fake_session_scope():
    """A no-op DB session for tests that never touch real state."""
    yield MagicMock()


class TestSpeakerEmbeddingQueueRouting:
    """Issue #584: lite mode runs zero workers on the ``gpu`` queue.

    A cloud-ASR file whose provider already supplied diarization only needs
    ``extract_speaker_embeddings_task`` — pure embedding extraction from known
    segments, no GPU diarization model — so it must not be pinned to ``gpu``.
    A cloud-ASR file needing LOCAL diarization dispatches ``rediarize_task``
    instead, which runs the diarization pass in the engine and so rides the
    ``engine`` queue (moved there on purpose in 892db688a, with the rest of the
    engine stages; no worker runs a model in-process any more).
    """

    def _gpu_result(self, **overrides) -> dict:
        base = {
            "status": "success",
            "file_uuid": "file-uuid-1",
            "file_id": 1,
            "user_id": 7,
            "task_id": "task-1",
            "speaker_mapping": {"SPEAKER_00": 1},
            "native_embeddings": None,
            "use_native_embeddings": False,
            "asr_provider": "deepgram",
            "downstream_tasks": None,
            "diarization_disabled": False,
            "pipeline_plan": plan_context("cloud_speakers", "provider"),
        }
        base.update(overrides)
        return base

    @pytest.mark.usefixtures("privacy_allows_all")
    @patch(f"{_POSTPROCESS}.enrich_and_dispatch")
    @patch(f"{_POSTPROCESS}.send_completion_notification")
    @patch(f"{_POSTPROCESS}.send_progress_notification")
    @patch(f"{_POSTPROCESS}.update_task_status")
    @patch(f"{_POSTPROCESS}.session_scope", new=_fake_session_scope)
    @patch("app.tasks.speakers.speaker_embedding_task.extract_speaker_embeddings_task.apply_async")
    def test_cloud_asr_provider_diarization_routes_embedding_task_off_gpu(
        self,
        mock_apply_async,
        mock_update_task_status,
        mock_progress,
        mock_completion,
        mock_enrich,
    ):
        """Cloud ASR + provider diarization: embedding extraction must NOT land on 'gpu'.

        Lite mode (deploy/compose/docker-compose.lite.yml) scales celery-worker (the sole 'gpu'
        consumer) to replicas: 0, so a task pinned to that queue never runs —
        the file's voiceprints silently never materialize. The CPU worker
        (-Q cpu,utility,voiceprint-upgrade) is what stays up in lite mode.
        """
        from app.core.queues import CeleryQueues
        from app.tasks.transcription.postprocess import finalize_transcription

        result = finalize_transcription.__wrapped__(self._gpu_result())

        # Real outcome, not mock bookkeeping: the pipeline must still report
        # success — the dispatch fix must not change the task's own result.
        assert result == {"status": "success", "file_id": 1, "segment_count": 0}

        mock_apply_async.assert_called_once()
        assert mock_apply_async.call_args.kwargs["queue"] != CeleryQueues.GPU, (
            "extract_speaker_embeddings_task only reads known segments and asks the engine for "
            "their embeddings — it must route to a queue lite mode actually has a worker on"
        )
        assert mock_apply_async.call_args.kwargs["queue"] == CeleryQueues.CPU

    @patch(f"{_POSTPROCESS}.enrich_and_dispatch")
    @patch(f"{_POSTPROCESS}.send_completion_notification")
    @patch(f"{_POSTPROCESS}.send_progress_notification")
    @patch(f"{_POSTPROCESS}.update_task_status")
    @patch(f"{_POSTPROCESS}.session_scope", new=_fake_session_scope)
    @patch("app.tasks.diarization.rediarize_task.rediarize_task.apply_async")
    def test_cloud_asr_local_diarization_routes_rediarize_to_the_engine_queue(
        self,
        mock_apply_async,
        mock_update_task_status,
        mock_progress,
        mock_completion,
        mock_enrich,
    ):
        """Cloud ASR + LOCAL diarization: rediarize_task is real diarization (not just
        embedding extraction), so it goes to the engine queue, not the lite-mode-empty
        ``gpu`` queue or the embedding path's ``cpu`` queue.
        """
        from app.core.queues import CeleryQueues
        from app.tasks.transcription.postprocess import finalize_transcription

        result = finalize_transcription.__wrapped__(
            self._gpu_result(pipeline_plan=plan_context("cloud_speakers", "local"))
        )

        # Real outcome, not mock bookkeeping: still reports success even though
        # completion is deferred to rediarize_task.
        assert result == {"status": "success", "file_id": 1, "segment_count": 0}

        mock_apply_async.assert_called_once()
        assert mock_apply_async.call_args.kwargs["queue"] == CeleryQueues.ENGINE


class TestTaskRoutesQueueAssignment:
    """The static ``task_routes`` fallback must agree with the call-site fix.

    Any dispatch that omits an explicit ``queue=`` kwarg (e.g. a future call
    site, or Celery's own routing when none is passed) falls back to this
    table — it must not silently re-pin the task to 'gpu'.
    """

    def test_extract_speaker_embeddings_route_is_not_gpu(self):
        from app.core.celery import celery_app
        from app.core.queues import CeleryQueues

        assert celery_app.conf.task_routes["extract_speaker_embeddings"] == {
            "queue": CeleryQueues.CPU
        }

    def test_rediarize_route_is_the_engine_queue(self):
        """rediarize diarizes in the engine, so the static fallback is the engine queue too."""
        from app.core.celery import celery_app
        from app.core.queues import CeleryQueues

        assert celery_app.conf.task_routes["rediarize"] == {"queue": CeleryQueues.ENGINE}


# =============================================================================
# A second delivery of ``transcription.postprocess`` must not run the stage again
# =============================================================================
# ``finalize_transcription`` is late-acked with ``reject_on_worker_lost`` and sits in the
# broker-orphan reaper's requeue set, so two copies of one message can exist: the reaper put it
# back while the worker that held it was alive after all, or a redelivery came after it
# finished. Every other stage stands such a copy down through ``run_ownership``. Postprocess
# did not, so a copy queued the speaker post stage (``rediarize_task``) a second time and ran
# ``enrich_and_dispatch`` again, which queues every LLM task of the file twice. The Task row and
# the run lease are faked at their storage (a one-row session, the dict-backed Redis); the
# ownership check and the stage body are the real code.

TASK_ID = "dup-postprocess-run"
#: Both copies of a redelivered message carry the same Celery message id.
STAGE_MESSAGE_ID = "celery-msg-postprocess-1"


class _OneTaskRow:
    """The ownership check's session: every query answers with the run's own Task row."""

    def __init__(self, row: SimpleNamespace) -> None:
        self.row = row

    def query(self, *_args):
        return self

    def filter(self, *_args):
        return self

    def first(self):
        return self.row


def _dup_payload() -> dict:
    return {
        "status": "success",
        "file_uuid": "file-uuid-dup",
        "file_id": 11,
        "user_id": 7,
        "task_id": TASK_ID,
        "speaker_mapping": {},
        "native_embeddings": None,
        "use_native_embeddings": False,
        "asr_provider": "deepgram",
        "downstream_tasks": None,
        # Cloud transcript, this server's speaker detection: the post stage is dispatched.
        "pipeline_plan": plan_context("cloud_speakers", "local"),
    }


@pytest.fixture
def stage(monkeypatch):
    """The real postprocess stage with its side effects recorded."""
    install_fake_redis(monkeypatch)
    row = SimpleNamespace(status="in_progress", media_file_id=11, created_at=None)

    @contextmanager
    def _ownership_scope():
        yield _OneTaskRow(row)

    @contextmanager
    def _stage_scope():
        yield MagicMock()

    def _complete(_db, _task_id, status, **_kwargs):
        row.status = status
        return None, 1.0

    monkeypatch.setattr(run_ownership, "session_scope", _ownership_scope)
    monkeypatch.setattr("app.core.task_liveness._current_stage_id", lambda: STAGE_MESSAGE_ID)
    monkeypatch.setattr(postprocess_module, "session_scope", _stage_scope)
    monkeypatch.setattr(postprocess_module, "update_task_status_with_duration", _complete)
    monkeypatch.setattr(postprocess_module, "update_task_status", MagicMock())
    monkeypatch.setattr(postprocess_module, "send_progress_notification", MagicMock())
    monkeypatch.setattr(postprocess_module, "send_completion_notification", MagicMock())
    monkeypatch.setattr(postprocess_module, "_cleanup_temp", MagicMock())
    monkeypatch.setattr(postprocess_module, "_persist_timing_row", MagicMock())
    monkeypatch.setattr(postprocess_module, "_persist_stage_records", MagicMock())
    monkeypatch.setattr(postprocess_module, "_schedule_timing_tail_flush", MagicMock())
    enrich = MagicMock()
    monkeypatch.setattr(postprocess_module, "enrich_and_dispatch", enrich)
    post_stage_calls: list[str] = []

    def _post_stage(gpu_result, _plan):
        post_stage_calls.append(gpu_result["task_id"])
        return True

    monkeypatch.setattr(postprocess_module, "_dispatch_post_stage", _post_stage)
    return SimpleNamespace(
        row=row, enrich=enrich, post_stage_calls=post_stage_calls, monkeypatch=monkeypatch
    )


def test_a_redelivery_after_the_stage_finished_does_nothing(stage):
    first = postprocess_module.finalize_transcription.run(_dup_payload())
    second = postprocess_module.finalize_transcription.run(_dup_payload())

    assert stage.post_stage_calls == [TASK_ID]
    assert stage.enrich.delay.call_count == 1
    assert first["status"] == "success"
    assert second["status"] == run_ownership.SUPERSEDED


def test_a_copy_delivered_while_the_stage_still_runs_does_nothing(stage):
    """The reaper requeued the message while the worker holding it was alive after all."""
    copies: list[dict] = []

    def _post_stage_then_copy_arrives(gpu_result, _plan):
        stage.post_stage_calls.append(gpu_result["task_id"])
        if len(stage.post_stage_calls) == 1:
            copies.append(postprocess_module.finalize_transcription.run(_dup_payload()))
        return True

    stage.monkeypatch.setattr(
        postprocess_module, "_dispatch_post_stage", _post_stage_then_copy_arrives
    )

    result = postprocess_module.finalize_transcription.run(_dup_payload())

    assert stage.post_stage_calls == [TASK_ID]
    assert stage.enrich.delay.call_count == 1
    assert result["status"] == "success"
    assert [copy["status"] for copy in copies] == [run_ownership.SUPERSEDED]
    assert stage.row.status == "completed"
