"""A live recording the server could not assemble is its own failure reason (issue #69).

The file leaves ``PROCESSING`` with a fixed sentence that says the recording is missing on the
server and the browser's backup can replace it, and it is permanent for the automatic retry paths:
running the batch pass again cannot succeed, there is no recording.
"""

from __future__ import annotations

import pytest

from app.services.transcription.error_categorization_service import LIVE_RECORDING_FAILED_MESSAGE
from app.services.transcription.error_categorization_service import ErrorCategorizationService
from app.services.transcription.error_categorization_service import UserErrorReason
from app.utils.error_classification import ErrorCategory

pytestmark = pytest.mark.unit


def test_the_fixed_sentence_reads_back_as_its_own_reason() -> None:
    info = ErrorCategorizationService.get_error_info(LIVE_RECORDING_FAILED_MESSAGE)
    assert info["category"] == UserErrorReason.LIVE_RECORDING_FAILED.value
    assert info["user_message"] == LIVE_RECORDING_FAILED_MESSAGE
    assert info["is_retryable"] is False


def test_the_suggestions_name_the_browser_backup_not_a_retry() -> None:
    info = ErrorCategorizationService.get_error_info(LIVE_RECORDING_FAILED_MESSAGE)
    text = " ".join(info["suggestions"]).lower()
    assert "backup" in text
    assert "retry" not in text


def test_classifying_it_is_permanent_so_nothing_retries_a_file_with_no_recording() -> None:
    failure = ErrorCategorizationService.classify_failure(LIVE_RECORDING_FAILED_MESSAGE)
    assert failure.reason is UserErrorReason.LIVE_RECORDING_FAILED
    assert failure.retry_category is ErrorCategory.INVALID_MEDIA
    assert failure.user_message == LIVE_RECORDING_FAILED_MESSAGE
