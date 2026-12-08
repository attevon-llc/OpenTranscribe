"""Wire contract of the live session API (issue #69, plan section 3.2).

Every identifier on the wire is a UUID; the integer keys of ``live_session`` and ``media_file``
never leave the backend.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from pydantic import Field

#: ``auto`` or a language code; the same shape ``media_file.requested_source_language`` accepts.
LANGUAGE_PATTERN = r"^(auto|[a-z]{2,3})$"
LiveEngineName = Literal["nvidia_streaming", "parakeet", "whisper"]
LiveEngineChoice = Literal["auto", "nvidia_streaming", "parakeet", "whisper"]
MAX_COLLECTIONS_PER_SESSION = 50


class LiveSessionCreate(BaseModel):
    """Start a live session."""

    title: str | None = Field(default=None, max_length=255)
    language: str = Field(default="auto", pattern=LANGUAGE_PATTERN)
    engine: LiveEngineChoice = "auto"
    #: What the user said in the consent dialog; ``unset`` means the dialog was not shown.
    voiceprint_consent: Literal["granted", "declined", "unset"] = "unset"
    collection_uuids: list[UUID] = Field(
        default_factory=list, max_length=MAX_COLLECTIONS_PER_SESSION
    )


class LiveTokenResponse(BaseModel):
    """A live token and when it stops being accepted for a new connection."""

    token: str
    token_expires_at: datetime


class LiveSessionCreated(LiveTokenResponse):
    """Everything the browser needs to open the socket and render the session."""

    session_uuid: UUID
    file_uuid: UUID
    #: Same-origin path of the engine's socket: ``/engine/<engine_id>/v1/live``.
    ws_url: str
    subprotocol: Literal["ot-live.v1"] = "ot-live.v1"
    engine_id: str
    engines_available: list[LiveEngineName]
    identity_display: Literal["name_unconfirmed", "suggestion_only"]
    captions: Literal["live", "after_session"]
    max_duration_s: int


class LiveSessionStatus(BaseModel):
    """Where a session stands."""

    state: Literal["minted", "open", "ending", "ended", "abandoned", "recovered"]
    end_reason: str | None
    file_uuid: UUID
    duration_s: float | None


class LiveRecordingState(BaseModel):
    """What a finished live session says about its file's recording (the file page's offer).

    ``recoverable`` is the server's own answer to "would ``POST /live/sessions/{uuid}/recover``
    accept the browser's backup now", so the page offers it only when it can succeed.
    """

    session_uuid: UUID
    #: The engine's recording lacks audio, or could not be made.
    incomplete: bool
    #: Seconds of silence standing in for lost audio; ``None`` when no span is known.
    missing_s: float | None
    #: The server could not assemble the engine's segments into a recording at all.
    assembly_failed: bool
    #: The session is over and its audio is still being assembled into the recording: the
    #: transcript is saved but there is nothing to play yet.
    assembling: bool
    recoverable: bool


class LiveEngineInfo(BaseModel):
    """One row of the engine selector."""

    engine: LiveEngineName
    installed: bool
    licence_accepted: bool
    languages: list[str]
    latency_class: Literal["low", "medium", "high"]
    capacity_free: int
