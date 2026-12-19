"""Wire schemas of ``GET /api/speakers`` (one array, two shapes chosen by ``for_filter``)."""

from typing import Any

from pydantic import BaseModel
from pydantic import Field

from app.schemas.speaker import SpeakerIdentity
from app.schemas.speaker import SpeakerMetadataHint
from app.schemas.speaker import SpeakerSuggestion


class SpeakerListProfile(BaseModel):
    """The speaker profile a listed speaker is assigned to."""

    uuid: str | None = None
    name: str
    description: str | None = None


class SpeakerListItem(BaseModel):
    """One speaker of the full or per-file listing, with the display flags the SPA reads."""

    uuid: str
    name: str
    display_name: str
    suggested_name: str | None = None
    verified: bool
    user_id: str
    confidence: float | None = None
    suggestion_source: str | None = None
    created_at: str | None = None
    media_file_id: str | None = None
    profile: SpeakerListProfile | None = None
    profile_suggestions: list[dict[str, Any]]
    cross_video_matches: list[dict[str, Any]]
    needs_cross_media_call: bool = Field(alias="needsCrossMediaCall")
    segment_count: int
    segment_timestamps: list[dict[str, Any]]
    predicted_gender: str | None = None
    predicted_age_range: str | None = None
    attribute_confidence: dict[str, float] | None = None
    attributes_predicted_at: str | None = None
    gender_alignment: str | None = None
    gender_alignment_hint: str | None = None
    metadata_hints: list[SpeakerMetadataHint]
    has_llm_suggestion: bool
    total_suggestions: int
    show_suggestions_section: bool
    is_high_confidence: bool
    is_medium_confidence: bool
    input_placeholder: str
    show_profile_badge: bool
    identity: SpeakerIdentity | None = None
    suggestion: SpeakerSuggestion | None = None


class SpeakerFilterOption(BaseModel):
    """One entry of the ``for_filter`` listing: a speaker name grouped across files."""

    uuid: str
    name: str
    display_name: str | None = None
    media_count: int
    is_unnamed: bool
    profile_id: str | None = None
