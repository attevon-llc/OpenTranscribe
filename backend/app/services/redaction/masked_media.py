"""Whether a reader gets the audio-masked copy of a recording, and which object that is (#1196).

The decision half of phase 2; the render half is :mod:`masked_render`. Everything here answers
one question for one reader and one file: **serve the original, serve the cached masked copy,
wait for it to render, or withhold** (:class:`MaskState`).

The copy is served to exactly the readers whose TEXT is masked for categories that have spans in
this file, and only when they opted in (``redaction.mask_audio``) or an admin forced it:

* a policy that masks nothing, or masks nothing in this file, leaves the original;
* the owner may reveal non-locked categories (the intervals then leave them out, audited by the
  caller); ``export_locked`` removes every reveal, owner included, and a locked category is never
  revealed (:func:`~app.services.redaction.audio_mask.intervals_for`);
* while the span scan is incomplete the answer is :attr:`MaskState.WITHHELD`, exactly as a text
  export is (``export_masking_is_pending``): a copy rendered from no spans would be the original
  with nothing in it to say so;
* a span that cannot be read withholds too, for the same reason it refuses the render.

Whether the original may be offered while the copy renders is the CALLER's call (``forced``): an
admin-forced mask blocks playback, a user's opt-in offers the original with a notice.
"""

from __future__ import annotations

import enum
import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Protocol

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from app.core.redaction_config import EffectiveRedactionConfig
from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment
from app.services.redaction.audio_mask import AudioMaskError
from app.services.redaction.audio_mask import Interval
from app.services.redaction.audio_mask import SpanSegment
from app.services.redaction.audio_mask import audio_mask_fingerprint
from app.services.redaction.audio_mask import intervals_for
from app.services.redaction.export_policy import export_masking_is_pending

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

CONTAINER_VIDEO = "mp4"
CONTAINER_AUDIO = "m4a"
CONTENT_TYPES = {CONTAINER_VIDEO: "video/mp4", CONTAINER_AUDIO: "audio/mp4"}


def download_variant(fingerprint: str) -> str:
    """The ``variant`` the download dispatch guard and SSE events carry for a masked copy.

    Two readers whose policies silence different intervals must not dedupe onto one render or
    receive each other's copy, exactly as two burned-in-subtitle policies must not (#85).
    """
    return f"amask-{fingerprint}"


def burn_in_fingerprint(text_fingerprint: str, audio_fingerprint: str | None) -> str:
    """The redaction fingerprint a burned-in-subtitle render is keyed and routed by. Pure.

    The text policy's own fingerprint (``export_policy_fingerprint``) when the reader hears the
    original; otherwise a digest of it and the masked copy's audio fingerprint, so a render over
    the masked sound never shares a cache object, a dispatch guard or an event with one over the
    original (or over other silenced intervals). Hex, as the derived-cache sweep expects.
    """
    if not audio_fingerprint:
        return text_fingerprint
    material = f"{text_fingerprint}|{audio_fingerprint}".encode()
    return hashlib.sha256(material).hexdigest()[:12]


def download_filename(original_filename: str, container: str) -> str:
    """What the reader's browser saves the masked copy as: the original's name, marked."""
    base = original_filename.rsplit(".", 1)[0] if "." in original_filename else original_filename
    return f"{base}_redacted.{container}"


class MaskedCopyCache(Protocol):
    """What the decision asks of the derived cache (``VideoProcessingService`` answers it)."""

    def audio_mask_cache_key(
        self, file_id: int, original_filename: str, fingerprint: str, container: str
    ) -> str:
        """The key a file's masked copy has in the cache."""
        ...

    def is_video_cached(self, cache_key: str) -> bool:
        """Whether the object is in the cache."""
        ...


class MaskState(enum.StrEnum):
    """What a reader gets for this file's media."""

    NOT_MASKED = "not_masked"  # the original: nothing to mask, or the reader did not opt in
    READY = "ready"  # the cached masked copy
    RENDERING = "rendering"  # no copy yet: a render is needed
    WITHHELD = "withheld"  # the copy cannot be produced yet or at all (409)


@dataclass(frozen=True)
class MaskedMediaPlan:
    """What would be rendered for one reader and one file."""

    intervals: list[Interval]
    style: str
    fingerprint: str
    container: str

    @property
    def content_type(self) -> str:
        """The MIME type of the copy."""
        return CONTENT_TYPES[self.container]


@dataclass(frozen=True)
class MaskedMediaDecision:
    """The state, and for READY / RENDERING the plan and the cache key."""

    state: MaskState
    plan: MaskedMediaPlan | None = None
    object_key: str | None = None
    forced: bool = False


def audio_mask_applies(cfg: EffectiveRedactionConfig | None) -> bool:
    """Whether this reader's policy asks for masked audio at all."""
    return bool(cfg and cfg.mask_audio and cfg.masks_anything)


def is_maskable_media(media_file: MediaFile) -> bool:
    """Whether the file is an audio or video recording that has been transcribed."""
    content_type = (media_file.content_type or "").lower()
    return media_file.status == "completed" and content_type.startswith(("audio/", "video/"))


def load_span_segments(db: Session, file_id: int) -> list[SpanSegment]:
    """The file's segments that carry cached spans (one query; the others cannot matter)."""
    rows = (
        db.query(
            TranscriptSegment.start_time,
            TranscriptSegment.end_time,
            TranscriptSegment.text,
            TranscriptSegment.words,
            TranscriptSegment.redactions,
        )
        .filter(
            TranscriptSegment.media_file_id == file_id,
            TranscriptSegment.redactions.isnot(None),
            TranscriptSegment.redactions != sa.cast(sa.literal("[]"), JSONB),
        )
        .order_by(TranscriptSegment.start_time, TranscriptSegment.end_time, TranscriptSegment.id)
        .all()
    )
    return [SpanSegment(*row) for row in rows]


def plan_masked_media(
    db: Session, media_file: MediaFile, cfg: EffectiveRedactionConfig, *, revealed: set[str]
) -> MaskedMediaPlan | None:
    """The render for this reader, or ``None`` when no interval of this file needs silencing.

    Raises:
        AudioMaskError: A cached span cannot be read.
    """
    intervals = intervals_for(load_span_segments(db, int(media_file.id)), cfg, revealed=revealed)
    if not intervals:
        return None
    style = cfg.audio_mask_style
    is_video = (media_file.content_type or "").lower().startswith("video/")
    return MaskedMediaPlan(
        intervals=intervals,
        style=style,
        fingerprint=audio_mask_fingerprint(intervals, style),
        container=CONTAINER_VIDEO if is_video else CONTAINER_AUDIO,
    )


def decide_masked_media(
    db: Session,
    media_file: MediaFile,
    cfg: EffectiveRedactionConfig,
    *,
    revealed: set[str],
    service: MaskedCopyCache,
) -> MaskedMediaDecision:
    """Which of the four states this reader is in for this file (see the module docstring).

    Args:
        db: A session; one indexed query runs when the policy asks for masked audio.
        media_file: The file.
        cfg: The reader's effective policy.
        revealed: Categories the reader may hear (the owner's reveal); ``export_locked`` and
            locked categories are the caller's and the intervals' business, not decided here.
        service: Answers whether the copy is already in the derived cache.
    """
    forced = bool(cfg.mask_audio_locked)
    if not audio_mask_applies(cfg) or not is_maskable_media(media_file):
        return MaskedMediaDecision(MaskState.NOT_MASKED, forced=forced)
    if export_masking_is_pending(cfg, getattr(media_file, "redaction_status", None)):
        return MaskedMediaDecision(MaskState.WITHHELD, forced=forced)
    try:
        plan = plan_masked_media(db, media_file, cfg, revealed=revealed)
    except AudioMaskError:
        return MaskedMediaDecision(MaskState.WITHHELD, forced=forced)
    if plan is None:
        return MaskedMediaDecision(MaskState.NOT_MASKED, forced=forced)
    key = service.audio_mask_cache_key(
        int(media_file.id), str(media_file.filename), plan.fingerprint, plan.container
    )
    state = MaskState.READY if service.is_video_cached(key) else MaskState.RENDERING
    return MaskedMediaDecision(state, plan=plan, object_key=key, forced=forced)
