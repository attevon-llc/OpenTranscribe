"""Accept one uploaded transcript: refuse it at once if it cannot be read, else queue its import.

The route hands over the bytes it already bounded, after it has run the legal processing gate
(an import leads to summaries and redaction scans of the owner's text; the gate lives with the
other API-layer entry points). This parses the file so a wrong format or a damaged file is a
422 with a closed reason code and a fixed sentence BEFORE anything is stored, stages the bytes (``staging``) and queues
the import through ``enqueue`` (the route passes ``imports.ingest_transcript``'s ``delay``, so
this package never imports a task). No row exists until the worker writes it, so a refused or
abandoned import leaves nothing behind.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID
from uuid import uuid4

from redis.exceptions import RedisError

from app.core.exceptions import ServiceUnavailableError
from app.core.languages import WHISPER_LANGUAGES
from app.services.transcript_import import staging
from app.services.transcript_import.parsers.base import TranscriptParseError
from app.services.transcript_import.reasons import ImportReason
from app.services.transcript_import.reasons import refusal
from app.services.transcript_import.service import ImportPreview
from app.services.transcript_import.service import ImportRequest
from app.services.transcript_import.service import UnknownFormatError
from app.services.transcript_import.service import parse_import
from app.services.transcript_import.service import preview_of

logger = logging.getLogger(__name__)

#: The codes a language may be declared as (the same table the transcription settings use).
_LANGUAGES = frozenset(WHISPER_LANGUAGES) - {"auto"}


#: ``enqueue(import_uuid, file_uuid, user_id, organization_id, request_payload)``.
Enqueue = Callable[[str, str, int, int | None, dict[str, Any]], object]


@dataclass(frozen=True, slots=True)
class SubmittedImport:
    """What a queued import is called, and what parsing found in it."""

    import_uuid: UUID
    file_uuid: UUID
    preview: ImportPreview


def submit_import(
    *,
    data: bytes,
    request: ImportRequest,
    user_id: int,
    organization_id: int | None,
    enqueue: Enqueue,
) -> SubmittedImport:
    """Validate ``data`` and queue its import.

    Raises:
        UnprocessableInputError: The format is unknown or the file is not valid for it (422;
            ``detail`` is a fixed ``{reason_code, message}`` that never echoes the file).
        ServiceUnavailableError: The bytes could not be staged or the task not queued (503);
            nothing is left staged.
    """
    if request.language is not None and request.language not in _LANGUAGES:
        raise refusal(ImportReason.UNSUPPORTED_LANGUAGE)
    import_uuid, file_uuid = uuid4(), uuid4()
    try:
        preview = preview_of(parse_import(data, request, meeting_id=str(file_uuid)))
    except UnknownFormatError as exc:
        raise refusal(ImportReason.UNKNOWN_FORMAT) from exc
    except TranscriptParseError as exc:
        logger.info("Transcript import %s rejected: %s", import_uuid, exc)
        raise refusal(exc.reason) from exc

    try:
        staging.stage(str(import_uuid), data)
    except RedisError as exc:
        logger.exception("Could not stage transcript import %s", import_uuid)
        raise ServiceUnavailableError("The import could not be started. Try again.") from exc
    try:
        enqueue(str(import_uuid), str(file_uuid), user_id, organization_id, request.to_payload())
    except Exception as exc:  # boundary: any broker failure must not leave the bytes staged
        staging.discard(str(import_uuid))
        logger.exception("Could not queue transcript import %s", import_uuid)
        raise ServiceUnavailableError("The import could not be started. Try again.") from exc
    return SubmittedImport(import_uuid, file_uuid, preview)
