"""Wire shapes of the playback routes: the session request and answer, and the admin settings."""

from typing import Literal

from pydantic import BaseModel

PlaybackReasonName = Literal["server_route", "client_codec", "media_error", "expired"]
PlaybackModeName = Literal[
    "original", "remuxed", "transcoded", "converted", "audio_only", "unavailable"
]


class PlaybackSessionRequest(BaseModel):
    """Why the player wants a session: the server's own route, or a client-side failure."""

    reason: PlaybackReasonName = "server_route"


class PlaybackSessionResponse(BaseModel):
    """What to load: a presigned original (``progressive``) or an HLS playlist URL (``hls``)."""

    url: str
    content_type: str
    playback: PlaybackModeName
    delivery: Literal["progressive", "hls"]
    #: RFC 6381 type of the original for the client's ``canPlayType`` check; ``None`` when unknown.
    mime: str | None = None
    expires_in: int


class PlaybackSettingsResponse(BaseModel):
    """The instance's playback settings (the admin card)."""

    video_transcode: Literal["auto", "off"]
    max_height: Literal[480, 720, 1080]
    video_encoder: Literal["auto", "cpu"]
    storage_mode: Literal["on_demand", "pre_render"]


class PlaybackSettingsUpdate(BaseModel):
    """A partial update; an omitted field keeps its value."""

    video_transcode: Literal["auto", "off"] | None = None
    max_height: Literal[480, 720, 1080] | None = None
    video_encoder: Literal["auto", "cpu"] | None = None
    storage_mode: Literal["on_demand", "pre_render"] | None = None


class PreRenderBackfillResponse(BaseModel):
    """The answer of the admin backfill: the pass was queued."""

    status: Literal["queued"]
