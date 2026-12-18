"""The notification funnel reads through the request's session when a request sends the event.

``send_ws_event_for_file`` / ``send_task_notification`` / ``post_processing_status.report``
each opened a short session of their own (the availability check, the file metadata, the file
lookup): up to three extra connections per speaker edit, summary request or reindex dispatch.
A Celery task, which has no request, still passes no session and gets its own.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from sqlalchemy.exc import OperationalError

from tests.unit._request_session import db_returning
from tests.unit._request_session import forbid_private_sessions


@pytest.fixture(autouse=True)
def no_private_session(monkeypatch) -> None:
    forbid_private_sessions(monkeypatch)


def test_the_availability_check_reads_through_the_given_session():
    from app.services.files import file_availability

    db = db_returning([(None, False)])

    assert file_availability.is_notification_suppressed(7, 1, db) is False
    assert db.query.call_count == 1


def test_a_failed_availability_read_fails_closed_and_frees_the_borrowed_session():
    from app.services.files import file_availability

    db = db_returning([])
    db.query.side_effect = OperationalError("SELECT", {}, Exception("gone"))

    assert file_availability.is_notification_suppressed(7, 1, db) is True
    db.rollback.assert_called_once_with()


def test_the_uuid_and_batch_checks_read_through_the_given_session(monkeypatch):
    from app.services.files import file_availability

    monkeypatch.setattr(file_availability, "is_review_admin", lambda _db, _user: False)
    file_uuid = uuid.uuid4()
    db = db_returning([(None, False)])

    assert file_availability.is_notification_suppressed_for_uuid(file_uuid, 1, db) is False
    db = db_returning([(file_uuid, None, False)])
    assert file_availability.filter_suppressed_file_uuids([file_uuid], 1, db) == [str(file_uuid)]


def test_the_file_scoped_event_hands_its_session_to_the_availability_check(monkeypatch):
    from app.services.files import file_availability
    from app.services.notifications import file_ws_event

    seen: list[object] = []

    def check(file_id: int, user_id: int, db: object = None) -> bool:
        seen.append(db)
        return True  # suppressed: nothing is published

    monkeypatch.setattr(file_availability, "is_notification_suppressed", check)
    db = MagicMock()

    assert file_ws_event.send_ws_event_for_file(1, "t", {}, file_id=5, db=db) is False
    assert seen == [db]


def test_the_task_notification_reads_availability_and_metadata_through_the_session(monkeypatch):
    from app.services.files import file_availability
    from app.services.notifications import notification_service
    from app.services.notifications import transcription_notifications as notifications

    seen: dict[str, object] = {}

    def check(file_id: int, user_id: int, db: object = None) -> bool:
        seen["availability"] = db
        return False

    def metadata(file_id: int, db: object = None) -> dict[str, Any]:
        seen["metadata"] = db
        return {"file_uuid": "u", "filename": "f", "content_type": "c", "file_size": 1}

    monkeypatch.setattr(file_availability, "is_notification_suppressed", check)
    monkeypatch.setattr(notifications, "get_file_metadata", metadata)
    monkeypatch.setattr(notification_service, "send_ws_event", lambda *_a, **_k: True)
    db = MagicMock()

    assert notification_service.send_task_notification(1, "t", file_id=5, db=db) is True
    assert seen == {"availability": db, "metadata": db}


def test_the_file_metadata_reads_through_the_given_session():
    from app.services.notifications.transcription_notifications import get_file_metadata

    media_file = MagicMock(uuid=uuid.uuid4(), filename="f.mp4", content_type="video/mp4")
    media_file.file_size = 9
    db = db_returning([media_file])

    assert get_file_metadata(5, db)["filename"] == "f.mp4"


def test_a_status_report_resolves_and_publishes_through_the_given_session(monkeypatch):
    from app.core.enums import PostProcessingState
    from app.core.enums import PostProcessingTask
    from app.services.files import post_processing_status as pps

    ref = pps.FileRef(id=5, uuid="u", owner_id=2)
    seen: dict[str, object] = {}

    def resolve(*, file_id=None, file_uuid=None, db=None):
        seen["resolve"] = db
        return ref

    def publish(_ref, _payload, db=None):
        seen["publish"] = db
        return True

    monkeypatch.setattr(pps, "resolve_file", resolve)
    monkeypatch.setattr(pps, "_publish", publish)
    monkeypatch.setattr("app.core.redis.get_request_redis", lambda: MagicMock())
    db = MagicMock()

    assert pps.report(PostProcessingTask.SUMMARY, PostProcessingState.QUEUED, file_id=5, db=db)
    assert seen == {"resolve": db, "publish": db}


def test_resolve_file_reads_through_the_given_session():
    from app.services.files.post_processing_status import resolve_file

    db = db_returning([(5, uuid.uuid4(), 2)])

    ref = resolve_file(file_id=5, db=db)

    assert ref is not None and ref.id == 5 and ref.owner_id == 2
    assert db.query.call_count == 1


def test_a_reindex_dispatch_reports_its_status_through_the_given_session(monkeypatch):
    from app.services.search import reindex_dispatch

    seen: list[object] = []
    redis = MagicMock()
    redis.set.return_value = True
    monkeypatch.setattr("app.core.redis.get_request_redis", lambda: redis)
    monkeypatch.setattr(
        "app.tasks.search.search_indexing_task.index_transcript_search_task", MagicMock()
    )
    monkeypatch.setattr(
        "app.services.files.post_processing_status.report",
        lambda *_a, db=None, **_k: seen.append(db),
    )
    db = MagicMock()

    outcome = reindex_dispatch.queue_transcript_reindex(file_id=5, file_uuid="u", user_id=2, db=db)

    assert outcome is reindex_dispatch.ReindexDispatch.QUEUED
    assert seen == [db]


def test_a_summary_mark_reports_through_the_given_session(monkeypatch):
    from app.services.files import post_processing_status as pps
    from app.services.summaries import summary_in_flight

    ref = pps.FileRef(id=5, uuid="u", owner_id=2)
    seen: list[tuple[str, object]] = []

    def resolve(*, file_id=None, file_uuid=None, db=None):
        seen.append(("resolve", db))
        return ref

    def publish(_ref, payload, db=None):
        seen.append((next(iter(payload["tasks"].values()))["state"], db))
        return True

    monkeypatch.setattr(pps, "resolve_file", resolve)
    monkeypatch.setattr(pps, "_publish", publish)
    monkeypatch.setattr("app.core.redis.get_request_redis", lambda: MagicMock())
    db = MagicMock()

    summary_in_flight.mark_summary_queued(5, db)
    summary_in_flight.mark_summary_dispatch_failed(5, db)

    assert seen == [
        ("resolve", db),
        ("queued", db),
        ("resolve", db),
        ("failed", db),
    ]


def test_the_youtube_policy_reads_through_the_given_session():
    from app.services.media_sources import youtube_policy

    db = MagicMock()
    stored = replace(
        youtube_policy.DEFAULT_POLICY,
        auto_retry_enabled=not youtube_policy.DEFAULT_POLICY.auto_retry_enabled,
    )
    with patch.object(youtube_policy, "get_youtube_policy", return_value=stored) as read:
        assert youtube_policy.current_youtube_policy(db) == stored

    read.assert_called_once_with(db)


def test_an_unreadable_youtube_policy_rolls_back_the_borrowed_session():
    from app.services.media_sources import youtube_policy

    db = MagicMock()
    failure = OperationalError("SELECT", {}, Exception("gone"))
    with patch.object(youtube_policy, "get_youtube_policy", side_effect=failure):
        assert youtube_policy.current_youtube_policy(db) is youtube_policy.DEFAULT_POLICY

    db.rollback.assert_called_once_with()


def test_the_rate_limiter_reads_its_policy_through_the_given_session(monkeypatch):
    from app.services.media_sources import youtube_policy
    from app.services.media_sources.youtube_rate_limiter import YouTubeRateLimiter

    seen: list[object] = []

    def policy(db: object = None) -> Any:
        seen.append(db)
        return MagicMock(user_rate_limit_enabled=False)

    monkeypatch.setattr(youtube_policy, "current_youtube_policy", policy)
    limiter = YouTubeRateLimiter()
    db = MagicMock()

    assert limiter.check_rate_limit(1, db) == (True, "", None)
    limiter.record_download(1, db)
    limiter.get_remaining_quota(1, db)
    assert seen == [db, db, db]


def test_the_servable_model_check_reads_the_catalog_profile_through_the_session(monkeypatch):
    from app.services.local_models import model_choice

    seen: list[object] = []
    monkeypatch.setattr(model_choice, "require_offered", lambda entry, db=None: seen.append(db))
    monkeypatch.setattr(model_choice, "_require_served_catalog_model", lambda model: model)
    db = MagicMock()

    assert model_choice.require_servable_whisper_model("tiny", db) == "tiny"
    assert seen == [db]
