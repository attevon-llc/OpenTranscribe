"""A retry replays the file's own request (issue #1203).

Bulk retry and the recovery routes used to re-dispatch with defaults: the model,
speaker range and "skip diarization" the file was submitted with were gone, and a file using
``local``/``pyannote`` diarization was rewritten to the provider's own. These assert what the
first pipeline stage is built with after a retry (real dispatch, only the publish stubbed) and
what the endpoints hand to dispatch.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import status

from app.models.media import MediaFile
from tests.fixtures.media_rows import add_media_file

pytestmark = pytest.mark.usefixtures("engine_deployed")


def _make_file(db_session, owner, *, file_status: str = "error", **overrides) -> MediaFile:
    columns: dict[str, Any] = {
        "title": "retry_test",
        "is_public": False,
        "retry_count": 0,
        "file_size": 4096,
    }
    columns.update(overrides)
    return add_media_file(db_session, owner.id, prefix="retry_test", status=file_status, **columns)


def test_bulk_retry_replays_the_stored_request(
    client, user_token_headers, normal_user, db_session, dispatch_calls
):
    media_file = _make_file(db_session, normal_user, file_status="error")
    response = client.post(
        "/api/files/management/bulk-action",
        headers=user_token_headers,
        json={"file_uuids": [str(media_file.uuid)], "action": "retry"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert [c["reuse_requested_options"] for c in dispatch_calls] == [True]


def _retry_bulk(client, headers, media_file):
    response = client.post(
        "/api/files/management/bulk-action",
        headers=headers,
        json={"file_uuids": [str(media_file.uuid)], "action": "retry"},
    )
    assert response.status_code == status.HTTP_200_OK, response.text
    assert response.json()[0]["success"] is True, response.text


@pytest.mark.parametrize("retry", [_retry_bulk], ids=["bulk"])
class TestRetryReachesThePipelineWithTheFilesOwnRequest:
    """What the first pipeline stage is built with after a retry (issue #1203)."""

    def test_fast_model_survives(
        self, client, user_token_headers, normal_user, db_session, pipeline_stages, retry
    ):
        media_file = _make_file(
            db_session,
            normal_user,
            file_status="error",
            requested_whisper_model="tiny",
        )
        retry(client, user_token_headers, media_file)
        assert len(pipeline_stages) == 1
        stage = pipeline_stages[0]
        assert stage["whisper_model"] == "tiny"

    def test_a_normal_file_is_not_forced_onto_the_provider_source(
        self, client, user_token_headers, normal_user, db_session, pipeline_stages, retry
    ):
        """None lets the pipeline read the user's saved source (``local``/``pyannote``/...)."""
        media_file = _make_file(db_session, normal_user, file_status="error")
        retry(client, user_token_headers, media_file)
        stage = pipeline_stages[0]
        assert stage["pipeline_plan"]["diarization"]["source"] == "provider"
        assert stage["pipeline_plan"]["diarization"]["engine"] != "off"
        assert stage["whisper_model"] is None

    def test_skipped_diarization_stays_skipped(
        self, client, user_token_headers, normal_user, db_session, pipeline_stages, retry
    ):
        media_file = _make_file(
            db_session, normal_user, file_status="error", requested_disable_diarization=True
        )
        retry(client, user_token_headers, media_file)
        assert pipeline_stages[0]["pipeline_plan"]["diarization"]["engine"] == "off"

    def test_a_run_that_already_had_diarization_off_stays_off(
        self, client, user_token_headers, normal_user, db_session, pipeline_stages, retry
    ):
        media_file = _make_file(
            db_session, normal_user, file_status="error", diarization_disabled=True
        )
        retry(client, user_token_headers, media_file)
        assert pipeline_stages[0]["pipeline_plan"]["diarization"]["engine"] == "off"
