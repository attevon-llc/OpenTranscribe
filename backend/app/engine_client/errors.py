"""Engine failures as typed exceptions, and the Celery outcome each one means.

The engine reports a failure two ways, and both mean the same thing: a gRPC status on a call
that failed before it produced an event (``error_from_rpc``), and a ``JobError`` event on a
stream that failed after ``Accepted`` (``error_from_job_error``). The table of
the v0.8.0 engine design notes is :data:`OUTCOMES`; ``engine_error_for`` is the
one place a status becomes an exception, and the Celery side reads only ``exc.outcome``.
"""

from __future__ import annotations

import enum
import logging
from typing import Final

import grpc
from google.rpc import error_details_pb2
from grpc_status import rpc_status

from app.engine_client._gen import engine_pb2 as pb
from app.services.transcription.error_categorization_service import CORRUPTED_MEDIA_MESSAGE
from app.services.transcription.error_categorization_service import EXTRACT_AUDIO_FAILED_MESSAGE
from app.services.transcription.error_categorization_service import MODEL_EXCEEDS_GPU_MESSAGE
from app.services.transcription.error_categorization_service import MODEL_NOT_INSTALLED_MESSAGE
from app.services.transcription.error_categorization_service import NO_AUDIO_TRACKS_MESSAGE

logger = logging.getLogger(__name__)

#: Wait before a refused job is offered again when the engine named no delay.
DEFAULT_RETRY_AFTER_S: Final = 5.0


class Outcome(enum.StrEnum):
    """What the Celery task does with a failure (plan section 4.3)."""

    RETRY_LATER = "retry_later"  # self.retry(countdown=retry_after + jitter); not a stage failure
    REQUEUE_INFRA = "requeue_infra"  # infrastructure requeue, own budget
    FAIL_FILE = "fail_file"  # the file's input is unusable: ERROR with the user sentence
    SPEND_RETRY_BUDGET = "spend_retry_budget"  # through the one retry policy
    RETRY_ONCE = "retry_once"  # transient, one more attempt
    ALERT_OPERATOR = "alert_operator"  # never marks the file; retried elsewhere


class EngineError(RuntimeError):
    """Any failure of a call to the engine.

    Attributes:
        status: The gRPC status name (``RESOURCE_EXHAUSTED``, ...).
        reason: The ``ErrorReason`` name without its prefix (``QUEUE_FULL``), or ``""``.
        retry_after_s: How long to wait before another attempt, when one makes sense.
    """

    outcome: Outcome = Outcome.SPEND_RETRY_BUDGET

    def __init__(
        self,
        message: str = "",
        *,
        status: str = "",
        reason: str = "",
        retry_after_s: float | None = None,
    ) -> None:
        """Keep the engine's own text for logs; it is never shown to a user."""
        super().__init__(message or status or type(self).__name__)
        self.status = status
        self.reason = reason
        self.retry_after_s = retry_after_s


class EngineBusyError(EngineError):
    """RESOURCE_EXHAUSTED: refused at admission. Not a stage failure."""

    outcome = Outcome.RETRY_LATER


class EngineUnavailableError(EngineError):
    """UNAVAILABLE: draining, a device fault, or a broken stream."""

    outcome = Outcome.REQUEUE_INFRA


class EngineMediaError(EngineError):
    """INVALID_ARGUMENT: the request or the media is unusable.

    Attributes:
        user_message: A fixed sentence safe to store on the file and show.
    """

    outcome = Outcome.FAIL_FILE
    user_message: str = EXTRACT_AUDIO_FAILED_MESSAGE


class EngineInternalError(EngineError):
    """INTERNAL, or a status the contract does not name."""

    outcome = Outcome.SPEND_RETRY_BUDGET


class EngineDeadlineError(EngineError):
    """DEADLINE_EXCEEDED."""

    outcome = Outcome.RETRY_ONCE


class EnginePreconditionError(EngineError):
    """FAILED_PRECONDITION (contract, feature or model revision) or a refused secret."""

    outcome = Outcome.ALERT_OPERATOR


class EngineCapacityError(EnginePreconditionError):
    """FAILED_PRECONDITION, ``EXCEEDS_VRAM_BUDGET``: the model can never be held on the engine's card.

    No retry helps (the engine sends no retry delay and marks the job error not retryable): only a
    bigger VRAM budget, fewer pinned models or a smaller model does. The file fails with a fixed
    sentence the retry policy reads as a configuration problem; the engine's figures stay in the
    log.

    Attributes:
        user_message: The fixed sentence stored on the file.
    """

    outcome = Outcome.FAIL_FILE
    user_message: str = MODEL_EXCEEDS_GPU_MESSAGE


class EngineModelNotServedError(EnginePreconditionError):
    """FAILED_PRECONDITION, ``MODEL_NOT_SERVED``: the engine does not serve the chosen model.

    The per-file choice, the model chosen in the settings or ``WHISPER_MODEL`` names a model that
    is not installed. No retry serves it (it used to loop as an operator alert for about two
    hours): the file fails with a fixed sentence the retry policy reads as a configuration
    problem, and the engine's text, which names the model, stays in the log.

    Attributes:
        user_message: The fixed sentence stored on the file.
    """

    outcome = Outcome.FAIL_FILE
    user_message: str = MODEL_NOT_INSTALLED_MESSAGE


class EngineFeatureMissingError(EnginePreconditionError):
    """The request needs a feature the engine did not advertise, so it was never sent."""


class EngineCancelledError(EngineError):
    """The job ended as cancelled (a ``Cancelled`` event, or the user's cancel reached it)."""


#: gRPC status name -> exception. A status the contract does not name, or one that is not the
#: file's fault and not the engine's (a refused secret), is placed explicitly.
_BY_STATUS: Final[dict[str, type[EngineError]]] = {
    "RESOURCE_EXHAUSTED": EngineBusyError,
    "UNAVAILABLE": EngineUnavailableError,
    "INVALID_ARGUMENT": EngineMediaError,
    "INTERNAL": EngineInternalError,
    "DEADLINE_EXCEEDED": EngineDeadlineError,
    "FAILED_PRECONDITION": EnginePreconditionError,
    # The internal secret was refused: a deployment fault, never the file's.
    "UNAUTHENTICATED": EnginePreconditionError,
    "PERMISSION_DENIED": EnginePreconditionError,
}

#: ``ErrorReason`` of a model no VRAM budget of the engine can hold (``EngineCapacityError``).
_EXCEEDS_VRAM_BUDGET: Final = "EXCEEDS_VRAM_BUDGET"
#: ``ErrorReason`` of a model the engine does not serve (``EngineModelNotServedError``).
_MODEL_NOT_SERVED: Final = "MODEL_NOT_SERVED"

#: ``ErrorReason`` (without its prefix) -> the sentence a media failure shows. Anything else
#: gets the generic extraction failure. Engine text is never used: it can quote a path.
_MEDIA_SENTENCES: Final[dict[str, str]] = {
    "NO_AUDIO_TRACK": NO_AUDIO_TRACKS_MESSAGE,
    "MEDIA_UNREADABLE": CORRUPTED_MEDIA_MESSAGE,
}


def engine_error_for(
    status: str, reason: str = "", message: str = "", retry_after_ms: int = 0
) -> EngineError:
    """The exception for a status; the one mapping from the contract's table.

    Args:
        status: gRPC status name (the ``ErrorCode`` name without its prefix for a job error).
        reason: ``ErrorReason`` name without its prefix, when the engine gave one.
        message: The engine's text, kept for logs only.
        retry_after_ms: The engine's retry delay; 0 when it named none.
    """
    cls = _BY_STATUS.get(status, EngineInternalError)
    if status == "FAILED_PRECONDITION" and reason == _EXCEEDS_VRAM_BUDGET:
        cls = EngineCapacityError
    elif status == "FAILED_PRECONDITION" and reason == _MODEL_NOT_SERVED:
        cls = EngineModelNotServedError
    retry_after_s = retry_after_ms / 1000 if retry_after_ms else None
    if cls is EngineBusyError and retry_after_s is None:
        retry_after_s = DEFAULT_RETRY_AFTER_S
    exc = cls(message, status=status, reason=reason, retry_after_s=retry_after_s)
    if isinstance(exc, EngineMediaError):
        exc.user_message = _MEDIA_SENTENCES.get(reason, EXTRACT_AUDIO_FAILED_MESSAGE)
    return exc


def error_from_job_error(event: pb.JobError) -> EngineError:
    """The exception for a ``JobError`` event."""
    return engine_error_for(
        pb.ErrorCode.Name(event.code).removeprefix("ERROR_CODE_") if event.code else "",
        pb.ErrorReason.Name(event.reason).removeprefix("ERROR_REASON_") if event.reason else "",
        event.message,
        event.retry_after_ms,
    )


def error_from_rpc(exc: grpc.RpcError) -> EngineError:
    """The exception for a failed call, reading the richer error model when it is attached.

    The status carries ``google.rpc.ErrorInfo`` (``reason`` = an ``ErrorReason`` name) and
    ``google.rpc.RetryInfo`` in ``grpc-status-details-bin`` (https://grpc.io/docs/guides/error/).
    A call that carries neither still maps by its status.
    """
    code = exc.code() if isinstance(exc, grpc.Call) else grpc.StatusCode.UNKNOWN
    details = exc.details() if isinstance(exc, grpc.Call) else ""
    reason, retry_after_ms = _rich_details(exc)
    return engine_error_for(code.name, reason, details or "", retry_after_ms)


def _rich_details(exc: grpc.RpcError) -> tuple[str, int]:
    if not isinstance(exc, grpc.Call):
        return "", 0
    try:
        status = rpc_status.from_call(exc)
    except ValueError:
        logger.debug("engine status details are inconsistent", exc_info=True)
        return "", 0
    if status is None:
        return "", 0
    reason, retry_after_ms = "", 0
    info, retry = error_details_pb2.ErrorInfo(), error_details_pb2.RetryInfo()
    for detail in status.details:
        if detail.Unpack(info):
            reason = info.reason.removeprefix("ERROR_REASON_")
        elif detail.Unpack(retry):
            delay = retry.retry_delay
            retry_after_ms = delay.seconds * 1000 + delay.nanos // 1_000_000
    return reason, retry_after_ms
