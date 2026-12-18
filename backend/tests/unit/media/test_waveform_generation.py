"""Tests for the standalone waveform-generation Celery task
(``app/tasks/media/waveform_generation.py``).

The task only names where the audio is (a presigned URL of the stored original) and stores
what the engine draws (``Media.Waveform``, through ``waveform_peaks.draw_waveform``); the engine's
own tests prove the peaks (``ot-engine-audio``). Follows the ``unit/transcription/test_dispatch.py``
fix-shape (``backend/tests/CLAUDE.md``): real ``MediaFile`` rows,
asserted on after the call, with only genuinely out-of-process seams patched -- ``session_scope``
(this module opens its own, twice: once in ``generate_waveform_data_task`` and once inside
``_generate_waveform_for_file``), MinIO's URL signing and the engine's drawing -- so these
tests assert THIS module's query filtering, counting, and DB-write behaviour.

The bulk task reads EVERY completed audio/video file without waveform data, so the tests run on
``ddl_session``, this module's own clone of the template database: on the shared test database a
row another xdist worker commits for a moment (``test_file_provenance_record``'s
``committed_file``) joined the count (wave Dec-13: ``total`` 2 for one file, a no-op run that
processed a stranger's ``provenance.wav``).
"""

from __future__ import annotations

import uuid as uuid_pkg
from contextlib import contextmanager
from unittest.mock import patch

import pytest

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.tasks.media.waveform_generation import _generate_waveform_for_file
from app.tasks.media.waveform_generation import generate_waveform_data_task
from app.tasks.media.waveform_generation import trigger_waveform_generation

_MODULE = "app.tasks.media.waveform_generation"
_SESSION_SCOPE = f"{_MODULE}.session_scope"
_PRESIGN = f"{_MODULE}.get_internal_presigned_url"
_DRAW = f"{_MODULE}.draw_waveform"


@contextmanager
def _yield_session(db):
    yield db


@pytest.fixture
def waveform_seams(ddl_session):
    """Patch the out-of-process seams. See the module docstring."""
    with (
        patch(_SESSION_SCOPE, lambda: _yield_session(ddl_session)),
        patch(_PRESIGN, return_value="presigned-url") as presign,
    ):
        yield {"presign": presign}


@pytest.fixture
def make_media_file(ddl_session, ddl_normal_user):
    def _make(
        *,
        status: FileStatus = FileStatus.COMPLETED,
        content_type: str = "audio/mpeg",
        waveform_data: dict | None = None,
        filename: str = "song.mp3",
    ) -> MediaFile:
        # NOTE: SQLAlchemy's JSONB type maps an explicitly-passed Python `None`
        # to the JSON *null* literal (a real, non-NULL column value) rather
        # than SQL NULL, unless the column is configured with
        # `none_as_null=True` (it is not, here). `waveform_data.is_(None)` in
        # the task's query only matches a genuine SQL NULL, so a NULL
        # waveform must be produced by leaving the kwarg unset entirely.
        kwargs = {}
        if waveform_data is not None:
            kwargs["waveform_data"] = waveform_data
        media_file = MediaFile(
            uuid=uuid_pkg.uuid4(),
            user_id=ddl_normal_user.id,
            filename=filename,
            storage_path=f"waveform_test/{uuid_pkg.uuid4()}.mp3",
            file_size=1024,
            content_type=content_type,
            status=status,
            **kwargs,
        )
        ddl_session.add(media_file)
        ddl_session.commit()
        ddl_session.refresh(media_file)
        return media_file

    return _make


class TestGenerateWaveformForFile:
    """Direct unit tests of the per-file helper."""

    def test_success_saves_waveform_data_to_the_db(
        self, ddl_session, waveform_seams, ddl_normal_user
    ):
        media_file = MediaFile(
            uuid=uuid_pkg.uuid4(),
            user_id=ddl_normal_user.id,
            filename="a.mp3",
            storage_path="wf/a.mp3",
            file_size=10,
            content_type="audio/mpeg",
            status=FileStatus.COMPLETED,
        )
        ddl_session.add(media_file)
        ddl_session.commit()
        ddl_session.refresh(media_file)

        waveform_payload = {"peaks": [0.1, 0.2, 0.3], "duration": 12.5}
        with patch(_DRAW, return_value=waveform_payload):
            result = _generate_waveform_for_file(media_file.id, media_file.storage_path, "a.mp3")

        assert result is True
        ddl_session.refresh(media_file)
        assert media_file.waveform_data == waveform_payload

    def test_none_result_returns_false_and_does_not_write(
        self, ddl_session, waveform_seams, ddl_normal_user
    ):
        media_file = MediaFile(
            uuid=uuid_pkg.uuid4(),
            user_id=ddl_normal_user.id,
            filename="b.mp3",
            storage_path="wf/b.mp3",
            file_size=10,
            content_type="audio/mpeg",
            status=FileStatus.COMPLETED,
        )
        ddl_session.add(media_file)
        ddl_session.commit()
        ddl_session.refresh(media_file)

        with patch(_DRAW, return_value=None):
            result = _generate_waveform_for_file(media_file.id, media_file.storage_path, "b.mp3")

        assert result is False
        ddl_session.refresh(media_file)
        assert media_file.waveform_data is None

    def test_engine_exception_is_caught_and_returns_false(
        self, ddl_session, waveform_seams, ddl_normal_user
    ):
        media_file = MediaFile(
            uuid=uuid_pkg.uuid4(),
            user_id=ddl_normal_user.id,
            filename="c.mp3",
            storage_path="wf/c.mp3",
            file_size=10,
            content_type="audio/mpeg",
            status=FileStatus.COMPLETED,
        )
        ddl_session.add(media_file)
        ddl_session.commit()
        ddl_session.refresh(media_file)

        with patch(_DRAW, side_effect=RuntimeError("engine exploded")):
            result = _generate_waveform_for_file(media_file.id, media_file.storage_path, "c.mp3")

        assert result is False

    def test_presign_exception_is_caught_and_returns_false(self, ddl_session, ddl_normal_user):
        media_file = MediaFile(
            uuid=uuid_pkg.uuid4(),
            user_id=ddl_normal_user.id,
            filename="d.mp3",
            storage_path="wf/d.mp3",
            file_size=10,
            content_type="audio/mpeg",
            status=FileStatus.COMPLETED,
        )
        ddl_session.add(media_file)
        ddl_session.commit()
        ddl_session.refresh(media_file)

        with patch(_PRESIGN, side_effect=OSError("minio unreachable")):
            result = _generate_waveform_for_file(media_file.id, media_file.storage_path, "d.mp3")

        assert result is False

    def test_missing_media_file_row_returns_false(self, ddl_session, waveform_seams):
        """file_id has no matching row -- the ``if media_file:`` guard is hit."""
        with patch(_DRAW, return_value={"peaks": [0.0], "duration": 1}):
            result = _generate_waveform_for_file(999_999_999, "wf/nope.mp3", "nope.mp3")

        assert result is False

    def test_the_engine_reads_the_stored_original_by_presigned_url_on_the_chosen_track(
        self, ddl_session, waveform_seams, ddl_normal_user
    ):
        media_file = MediaFile(
            uuid=uuid_pkg.uuid4(),
            user_id=ddl_normal_user.id,
            filename="two.mkv",
            storage_path="wf/two.mkv",
            file_size=10,
            content_type="video/x-matroska",
            status=FileStatus.COMPLETED,
            audio_stream_index=1,
        )
        ddl_session.add(media_file)
        ddl_session.commit()
        ddl_session.refresh(media_file)

        with patch(_DRAW, return_value={"waveform_500": {"data": []}}) as draw:
            result = _generate_waveform_for_file(media_file.id, media_file.storage_path, "two.mkv")

        assert result is True
        waveform_seams["presign"].assert_called_once_with("wf/two.mkv", expires=3600)
        source = draw.call_args.args[0]
        assert source.presigned_url == "presigned-url"
        assert draw.call_args.kwargs == {"audio_stream_index": 1}


class TestGenerateWaveformDataTask:
    """The Celery entry point: query filtering, counting, error isolation."""

    def test_no_eligible_files_returns_the_no_op_result(self, ddl_session, waveform_seams):
        result = generate_waveform_data_task(file_uuid=None, skip_existing=True)
        assert result == {
            "status": "success",
            "message": "No files need waveform generation",
            "processed": 0,
        }

    def test_processes_all_eligible_files_and_counts_success_and_failure(
        self, ddl_session, waveform_seams, make_media_file
    ):
        succeeding = make_media_file(filename="ok.mp3")
        failing = make_media_file(filename="bad.mp3")

        calls = {"count": 0}

        def fake_draw(*_args, **_kwargs):
            call_count = calls["count"]
            calls["count"] += 1
            # First file processed succeeds, second fails.
            return {"peaks": [1.0]} if call_count == 0 else None

        with patch(_DRAW, side_effect=fake_draw):
            result = generate_waveform_data_task(file_uuid=None, skip_existing=True)

        assert result["status"] == "success"
        assert result["total"] == 2
        assert result["processed"] + result["errors"] == 2
        assert result["processed"] == 1
        assert result["errors"] == 1

        ddl_session.refresh(succeeding)
        ddl_session.refresh(failing)
        waveform_values = {succeeding.waveform_data is not None, failing.waveform_data is not None}
        assert waveform_values == {True, False}

    def test_non_audio_video_content_type_is_excluded(
        self, ddl_session, waveform_seams, make_media_file
    ):
        make_media_file(content_type="text/plain", filename="notes.txt")

        result = generate_waveform_data_task(file_uuid=None, skip_existing=True)

        assert result == {
            "status": "success",
            "message": "No files need waveform generation",
            "processed": 0,
        }

    def test_video_content_type_is_included(self, ddl_session, waveform_seams, make_media_file):
        make_media_file(content_type="video/mp4", filename="clip.mp4")

        with patch(_DRAW, return_value={"peaks": [1.0]}):
            result = generate_waveform_data_task(file_uuid=None, skip_existing=True)

        assert result["total"] == 1
        assert result["processed"] == 1

    def test_incomplete_status_is_excluded(self, ddl_session, waveform_seams, make_media_file):
        make_media_file(status=FileStatus.PROCESSING, filename="mid.mp3")

        result = generate_waveform_data_task(file_uuid=None, skip_existing=True)

        assert result["message"] == "No files need waveform generation"

    def test_skip_existing_true_excludes_files_with_waveform_data(
        self, ddl_session, waveform_seams, make_media_file
    ):
        make_media_file(waveform_data={"peaks": [9.9]}, filename="already.mp3")

        result = generate_waveform_data_task(file_uuid=None, skip_existing=True)

        assert result["message"] == "No files need waveform generation"

    def test_skip_existing_false_reprocesses_files_with_waveform_data(
        self, ddl_session, waveform_seams, make_media_file
    ):
        media_file = make_media_file(waveform_data={"peaks": [9.9]}, filename="already.mp3")

        # Scoped by file_uuid: an unscoped skip_existing=False call has no
        # waveform_data filter at all, so it also sweeps up whatever COMPLETED
        # audio/video files already exist in the (live dev-stack) database --
        # this test only cares about re-processing behaviour for ITS file.
        new_payload = {"peaks": [5.0, 6.0]}
        with patch(_DRAW, return_value=new_payload):
            result = generate_waveform_data_task(
                file_uuid=str(media_file.uuid), skip_existing=False
            )

        assert result["total"] == 1
        assert result["processed"] == 1
        ddl_session.refresh(media_file)
        assert media_file.waveform_data == new_payload

    def test_file_uuid_scopes_to_a_single_file(self, ddl_session, waveform_seams, make_media_file):
        target = make_media_file(filename="target.mp3")
        make_media_file(filename="other.mp3")

        with patch(_DRAW, return_value={"peaks": [1.0]}):
            result = generate_waveform_data_task(file_uuid=str(target.uuid), skip_existing=True)

        assert result["total"] == 1
        assert result["processed"] == 1
        ddl_session.refresh(target)
        assert target.waveform_data == {"peaks": [1.0]}

    def test_unknown_file_uuid_returns_error_status(self, ddl_session, waveform_seams):
        result = generate_waveform_data_task(file_uuid=str(uuid_pkg.uuid4()), skip_existing=True)

        assert result["status"] == "error"
        assert "message" in result


class TestPipelineRun:
    """The pipeline names ``file_id``: the file is still processing and may have a waveform."""

    def test_a_file_still_processing_is_drawn_and_overwritten(
        self, ddl_session, waveform_seams, make_media_file
    ):
        media_file = make_media_file(
            status=FileStatus.PROCESSING, waveform_data={"peaks": [9.9]}, filename="mid.mp3"
        )

        with patch(_DRAW, return_value={"peaks": [1.0]}):
            result = generate_waveform_data_task(file_id=media_file.id, task_id=None)

        assert (result["status"], result["processed"], result["total"]) == ("success", 1, 1)
        ddl_session.refresh(media_file)
        assert media_file.waveform_data == {"peaks": [1.0]}

    def test_the_shared_volume_wav_is_read_in_place_when_it_is_there(
        self, ddl_session, waveform_seams, make_media_file, tmp_path
    ):
        media_file = make_media_file(status=FileStatus.PROCESSING, filename="mid.mp3")
        wav = tmp_path / "preprocessed.wav"
        wav.write_bytes(b"RIFF")

        with patch(_DRAW, return_value={"peaks": [1.0]}) as draw:
            generate_waveform_data_task(file_id=media_file.id, local_wav_path=str(wav))

        waveform_seams["presign"].assert_not_called()
        assert draw.call_args.args[0].scratch_path == str(wav)
        assert draw.call_args.kwargs == {"audio_stream_index": None}
        ddl_session.refresh(media_file)
        assert media_file.waveform_data == {"peaks": [1.0]}

    def test_a_transient_error_of_a_targeted_run_is_raised_for_the_retry_policy(
        self, ddl_session, waveform_seams, make_media_file
    ):
        media_file = make_media_file(status=FileStatus.PROCESSING, filename="mid.mp3")

        with patch(_DRAW, side_effect=OSError("minio unreachable")), pytest.raises(OSError):
            generate_waveform_data_task(file_id=media_file.id)

    def test_a_transient_error_of_the_bulk_run_is_counted_not_raised(
        self, ddl_session, waveform_seams, make_media_file
    ):
        make_media_file(filename="bulk.mp3")

        with patch(_DRAW, side_effect=OSError("minio unreachable")):
            result = generate_waveform_data_task(file_uuid=None, skip_existing=True)

        assert result["errors"] == 1


class TestTriggerWaveformGeneration:
    """``.delay(...)`` is a no-op under ``SKIP_CELERY`` (conftest's
    ``_skip_celery_dispatch`` autouse fixture patches ``Task.apply_async``),
    so this exercises the real wrapper logic: it forwards kwargs and returns
    the dispatched task's id.
    """

    def test_returns_the_dispatched_task_id(self):
        task_id = trigger_waveform_generation(file_uuid="some-uuid", skip_existing=False)
        assert task_id == "test-task-id"

    def test_defaults_are_forwarded(self):
        # No exception, and the fake dispatch id comes back even with defaults.
        task_id = trigger_waveform_generation()
        assert task_id == "test-task-id"
