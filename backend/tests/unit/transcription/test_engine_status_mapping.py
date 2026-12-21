"""One row per line of the error table in the v0.8.0 engine design notes.

The engine reports a failure two ways that must mean the same thing: a gRPC status on a call
that failed before it produced an event, and a ``JobError`` event on a stream that failed after
``Accepted``. Both go through ``errors.engine_error_for``; the Celery policy is the exception's
``outcome``. The rows below are the plan's table, so a mapper that read every failure as
INTERNAL fails all but one of them.
"""

from __future__ import annotations

import grpc
import pytest
from google.protobuf import any_pb2
from google.protobuf import duration_pb2
from google.rpc import code_pb2
from google.rpc import error_details_pb2
from google.rpc import status_pb2

from app.engine_client import errors
from app.engine_client._gen import engine_pb2 as pb
from app.services.transcription.error_categorization_service import CORRUPTED_MEDIA_MESSAGE
from app.services.transcription.error_categorization_service import NO_AUDIO_TRACKS_MESSAGE
from app.services.transcription.error_categorization_service import ErrorCategorizationService
from app.services.transcription.error_categorization_service import UserErrorReason
from app.utils.error_classification import ErrorCategory

pytestmark = pytest.mark.unit

#: (gRPC status, exception class, outcome) -- the plan's table.
TABLE = [
    ("RESOURCE_EXHAUSTED", errors.EngineBusyError, errors.Outcome.RETRY_LATER),
    ("UNAVAILABLE", errors.EngineUnavailableError, errors.Outcome.REQUEUE_INFRA),
    ("INVALID_ARGUMENT", errors.EngineMediaError, errors.Outcome.FAIL_FILE),
    ("INTERNAL", errors.EngineInternalError, errors.Outcome.SPEND_RETRY_BUDGET),
    ("DEADLINE_EXCEEDED", errors.EngineDeadlineError, errors.Outcome.RETRY_ONCE),
    ("FAILED_PRECONDITION", errors.EnginePreconditionError, errors.Outcome.ALERT_OPERATOR),
]


@pytest.mark.parametrize(("status", "cls", "outcome"), TABLE)
def test_each_status_maps_to_its_exception_and_outcome(status, cls, outcome):
    exc = errors.engine_error_for(status)
    assert type(exc) is cls
    assert exc.outcome is outcome


@pytest.mark.parametrize("status", ["UNAUTHENTICATED", "PERMISSION_DENIED"])
def test_a_refused_secret_is_a_deployment_fault_never_the_files(status):
    exc = errors.engine_error_for(status)
    assert type(exc) is errors.EnginePreconditionError
    assert exc.outcome is errors.Outcome.ALERT_OPERATOR


@pytest.mark.parametrize("status", ["UNKNOWN", "NOT_FOUND", "ABORTED", "DATA_LOSS"])
def test_a_status_the_table_does_not_name_spends_the_retry_budget(status):
    assert errors.engine_error_for(status).outcome is errors.Outcome.SPEND_RETRY_BUDGET


def test_every_row_of_the_table_is_a_different_exception():
    assert len({cls for _, cls, _ in TABLE}) == len(TABLE)


def test_retry_after_is_carried_in_seconds_and_a_floor_applies():
    assert errors.engine_error_for("RESOURCE_EXHAUSTED", retry_after_ms=2500).retry_after_s == 2.5
    assert errors.engine_error_for("RESOURCE_EXHAUSTED", retry_after_ms=0).retry_after_s == (
        errors.DEFAULT_RETRY_AFTER_S
    )


@pytest.mark.parametrize(
    ("reason", "sentence"),
    [
        ("NO_AUDIO_TRACK", NO_AUDIO_TRACKS_MESSAGE),
        ("MEDIA_UNREADABLE", CORRUPTED_MEDIA_MESSAGE),
    ],
)
def test_a_media_failure_carries_the_existing_user_sentence_and_not_the_engine_text(
    reason, sentence
):
    exc = errors.engine_error_for(
        "INVALID_ARGUMENT", reason, "ffmpeg said /scratch/x/secret.mp4 broke"
    )
    assert isinstance(exc, errors.EngineMediaError)
    assert exc.user_message == sentence
    assert "secret.mp4" not in exc.user_message
    # The same sentences the ffmpeg path raises, so the file classifies identically.
    assert ErrorCategorizationService.classify_failure(exc.user_message).retry_category.value


def test_a_media_sentence_classifies_as_input_shaped_not_transient():
    exc = errors.engine_error_for("INVALID_ARGUMENT", "NO_AUDIO_TRACK")
    assert isinstance(exc, errors.EngineMediaError)
    failure = ErrorCategorizationService.classify_failure(exc.user_message)
    assert failure.reason is UserErrorReason.NO_AUDIO_TRACK


@pytest.mark.parametrize(
    ("job_code", "cls"),
    [
        (pb.ERROR_CODE_RESOURCE_EXHAUSTED, errors.EngineBusyError),
        (pb.ERROR_CODE_UNAVAILABLE, errors.EngineUnavailableError),
        (pb.ERROR_CODE_INVALID_ARGUMENT, errors.EngineMediaError),
        (pb.ERROR_CODE_INTERNAL, errors.EngineInternalError),
        (pb.ERROR_CODE_DEADLINE_EXCEEDED, errors.EngineDeadlineError),
        (pb.ERROR_CODE_FAILED_PRECONDITION, errors.EnginePreconditionError),
    ],
)
def test_a_job_error_event_means_what_the_same_status_means(job_code, cls):
    event = pb.JobError(
        code=job_code, message="m", retry_after_ms=1500, reason=pb.ERROR_REASON_QUEUE_FULL
    )
    exc = errors.error_from_job_error(event)
    assert type(exc) is cls
    assert exc.reason == "QUEUE_FULL"


def test_a_model_the_catalog_profile_does_not_offer_is_an_operator_alert_never_retried():
    event = pb.JobError(
        code=pb.ERROR_CODE_FAILED_PRECONDITION, reason=pb.ERROR_REASON_MODEL_NOT_OFFERED
    )
    exc = errors.error_from_job_error(event)
    assert type(exc) is errors.EnginePreconditionError
    assert exc.reason == "MODEL_NOT_OFFERED"
    assert exc.outcome is errors.Outcome.ALERT_OPERATOR


def _exceeds_budget(text: str = "it needs 3167 MiB of VRAM; the budget for leases is 2597 MiB"):
    return errors.engine_error_for("FAILED_PRECONDITION", "EXCEEDS_VRAM_BUDGET", text)


def test_a_model_no_vram_budget_can_hold_fails_the_file_and_is_never_retried():
    """The R6a run: a refusal no retry changes, answered as retry-later, looped for hours."""
    exc = _exceeds_budget()
    assert isinstance(exc, errors.EngineCapacityError)
    assert exc.outcome is errors.Outcome.FAIL_FILE
    assert exc.retry_after_s is None
    # The fixed sentence, never the engine's figures.
    assert "MiB" not in exc.user_message
    failure = ErrorCategorizationService.classify_failure(exc.user_message)
    assert failure.user_message == exc.user_message
    assert failure.retry_category is ErrorCategory.CONFIGURATION_REQUIRED


def test_the_same_refusal_as_a_job_error_event_means_the_same():
    event = pb.JobError(
        code=pb.ERROR_CODE_FAILED_PRECONDITION,
        retryable=False,
        message="it needs 3167 MiB",
        reason=pb.ERROR_REASON_EXCEEDS_VRAM_BUDGET,
    )
    exc = errors.error_from_job_error(event)
    assert type(exc) is errors.EngineCapacityError
    assert exc.reason == "EXCEEDS_VRAM_BUDGET"


def test_another_precondition_failure_is_still_an_operator_alert():
    exc = errors.engine_error_for("FAILED_PRECONDITION", "MODEL_REVISION")
    assert type(exc) is errors.EnginePreconditionError
    assert exc.outcome is errors.Outcome.ALERT_OPERATOR


class _FailedCall(grpc.RpcError, grpc.Call):
    """What a failed unary call raises: a status, details and trailing metadata."""

    def __init__(self, code, details, status_bin=None):
        self._code = code
        self._details = details
        self._trailing = (("grpc-status-details-bin", status_bin),) if status_bin else ()

    def code(self):
        return self._code

    def details(self):
        return self._details

    def trailing_metadata(self):
        return self._trailing

    def initial_metadata(self):
        return ()

    def is_active(self):
        return False

    def time_remaining(self):
        return None

    def cancel(self):
        return False

    def add_callback(self, callback):
        return False


def _rich_status(reason: str, retry_ms: int) -> bytes:
    info = any_pb2.Any()
    info.Pack(error_details_pb2.ErrorInfo(reason=reason, domain="ot-engine.v1"))
    retry = any_pb2.Any()
    retry.Pack(
        error_details_pb2.RetryInfo(
            retry_delay=duration_pb2.Duration(
                seconds=retry_ms // 1000, nanos=(retry_ms % 1000) * 10**6
            )
        )
    )
    return bytes(
        status_pb2.Status(
            code=code_pb2.RESOURCE_EXHAUSTED, message="queue full", details=[info, retry]
        ).SerializeToString()
    )


def test_a_failed_call_is_read_through_the_richer_error_model():
    call = _FailedCall(
        grpc.StatusCode.RESOURCE_EXHAUSTED,
        "queue full",
        _rich_status("ERROR_REASON_QUEUE_FULL", 4200),
    )
    exc = errors.error_from_rpc(call)
    assert type(exc) is errors.EngineBusyError
    assert exc.reason == "QUEUE_FULL"
    assert exc.retry_after_s == pytest.approx(4.2)


def test_a_failed_call_without_details_still_maps_by_status():
    exc = errors.error_from_rpc(_FailedCall(grpc.StatusCode.UNAVAILABLE, "draining"))
    assert type(exc) is errors.EngineUnavailableError
    assert exc.reason == ""


def test_the_engine_message_is_kept_for_logs_and_never_becomes_the_user_message():
    exc = errors.engine_error_for("INTERNAL", message="panic at /models/engine/x")
    assert "panic" in str(exc)
    assert not isinstance(exc, errors.EngineMediaError)


def test_a_model_the_engine_does_not_serve_fails_the_file_with_a_configuration_sentence():
    """D-062 review R1: a chosen model that is not installed looped as an operator alert for hours."""
    exc = errors.engine_error_for(
        "FAILED_PRECONDITION", "MODEL_NOT_SERVED", 'Whisper model "whisper-medium" is not served'
    )
    assert isinstance(exc, errors.EngineModelNotServedError)
    assert exc.outcome is errors.Outcome.FAIL_FILE
    assert "whisper-medium" not in exc.user_message
    failure = ErrorCategorizationService.classify_failure(exc.user_message)
    assert failure.user_message == exc.user_message
    assert failure.retry_category is ErrorCategory.CONFIGURATION_REQUIRED
    event = pb.JobError(
        code=pb.ERROR_CODE_FAILED_PRECONDITION, reason=pb.ERROR_REASON_MODEL_NOT_SERVED
    )
    assert type(errors.error_from_job_error(event)) is errors.EngineModelNotServedError
