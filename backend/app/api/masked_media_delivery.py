"""The audio-masked copy of a recording on the routes that hand media out (#1196 phase 2).

Every route that serves the recording itself asks :func:`masked_media_offer` first: a reader whose
policy masks audio is served the derived copy (``services/redaction/masked_media`` decides), never
the original. The routes differ only in what they do with the answer: the player's stream URL
(``endpoints/files/single_file.py``), the download preparation and its SSE stream (``media_delivery.py``) and the
speaker preview (``speaker_clusters.py``).

The states, and what the caller does (``MaskedMediaOffer.kind``):

* ``original``  - nothing is masked for this reader: serve the original as always.
* ``ready``     - serve ``object_key`` from the cache bucket.
* ``preparing`` - the copy is rendering (dispatched here, once per file and interval set). A
  FORCED mask blocks playback ("Preparing redacted media"); a user's own opt-in lets the client
  offer the original with a notice. The server never decides to serve the original in this state:
  the client asks for it by not opting in, which the owner can do in the settings.
* a ``409`` is raised when the span scan is incomplete or a span cannot be read.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.core.redaction_config import EffectiveRedactionConfig
from app.models.media import MediaFile
from app.models.user import User
from app.services.redaction.export_policy import resolve_export_reveal
from app.services.redaction.masked_media import MaskedCopyCache
from app.services.redaction.masked_media import MaskedMediaDecision
from app.services.redaction.masked_media import MaskedMediaPlan
from app.services.redaction.masked_media import MaskState
from app.services.redaction.masked_media import decide_masked_media
from app.services.redaction.masked_media import download_filename
from app.services.redaction.masked_media import download_variant
from app.services.redaction.reveal_audit import audit_unredacted_reveal

logger = logging.getLogger(__name__)

#: Seconds a client waits before asking again while the copy renders.
RETRY_AFTER_S = 3
WITHHELD_DETAIL = (
    "Content redaction has not finished for this file, so its audio could not be masked. "
    "Try again once detection completes."
)


class OfferKind(enum.StrEnum):
    """What a route does with the file's media for this reader."""

    ORIGINAL = "original"
    READY = "ready"
    PREPARING = "preparing"


@dataclass(frozen=True)
class MaskedMediaOffer:
    """The answer :func:`masked_media_offer` gives a route."""

    kind: OfferKind
    object_key: str | None = None
    plan: MaskedMediaPlan | None = None
    forced: bool = False


ORIGINAL = MaskedMediaOffer(OfferKind.ORIGINAL)


def _resolve_policy(
    db: Session, db_file: MediaFile, user: User, organization_id: int | None, under_grant: bool
) -> EffectiveRedactionConfig:
    """The reader's effective policy, or 503: an unresolvable policy never reads as "no policy"."""
    from app.services.redaction.config import resolve_effective_config

    try:
        if under_grant:
            # Support sees what the tenant's policy shows: the file OWNER's, in the file's tenant.
            return resolve_effective_config(
                db, int(db_file.user_id), organization_id=db_file.organization_id
            )
        return resolve_effective_config(db, int(user.id), organization_id=organization_id)
    except Exception as exc:
        logger.exception("Failed to resolve redaction config; refusing to serve media")
        raise HTTPException(
            status_code=503,
            detail="Redaction policy is temporarily unavailable; media withheld.",
        ) from exc


def _enqueue_render(
    db_file: MediaFile,
    user: User,
    organization_id: int | None,
    plan: MaskedMediaPlan,
    revealed: set[str],
    download_mode: str | None,
) -> None:
    """Queue the render at most once per file and interval set (the download dispatch guard)."""
    from app.core.redis import get_request_redis
    from app.services.files.download_events import download_prep_guard_key
    from app.tasks.redaction.redaction_media_task import GUARD_MODE
    from app.tasks.redaction.redaction_media_task import render_masked_media_task

    guard_key = download_prep_guard_key(int(db_file.id), GUARD_MODE, plan.fingerprint)
    try:
        first = get_request_redis().set(guard_key, "1", nx=True, ex=900)
    except Exception:
        # The key only collapses duplicate dispatches; losing it costs one redundant render.
        logger.exception("Masked-media dispatch guard unavailable; dispatching anyway")
        first = True
    if first:
        render_masked_media_task.delay(
            file_id=int(db_file.id),
            user_id=int(user.id),
            organization_id=organization_id,
            revealed_categories=sorted(revealed),
            fingerprint=plan.fingerprint,
            file_uuid=str(db_file.uuid),
            download_mode=download_mode,
        )


def masked_media_offer(
    db: Session,
    db_file: MediaFile,
    user: User,
    *,
    organization_id: int | None,
    under_grant: bool,
    admin_reveal_allowed: bool,
    reveal_requested: bool,
    for_download: bool,
    download_mode: str | None = None,
    dispatch: bool = True,
) -> MaskedMediaOffer:
    """Decide what media this reader is served for this file, and start a render if one is due.

    Args:
        db: The request's session.
        db_file: The file, already permission-checked.
        user: The reader.
        organization_id: The reader's tenant scope (``ctx.org_id``).
        under_grant: The request runs under a support-access grant.
        admin_reveal_allowed: The platform bypass lets a non-owner admin reveal.
        reveal_requested: The reader asked to hear the original (``?redact=false``). A request,
            never a grant: only the owner's non-locked categories are revealed, audited.
        for_download: A copy the reader keeps. ``export_locked`` then removes every reveal.
        download_mode: The download mode a render started here should announce its result for.
        dispatch: Start the render when one is due. False only asks (the burned-in export, whose
            worker renders the copy itself).

    Raises:
        HTTPException: 503 when the policy cannot be resolved; 409 when the copy cannot be
            produced yet (scan incomplete) or at all (an unreadable span).
    """
    cfg = _resolve_policy(db, db_file, user, organization_id, under_grant)
    if not (cfg.mask_audio and cfg.masks_anything):
        return ORIGINAL
    is_owner = int(db_file.user_id) == int(user.id)
    if for_download:
        revealed = resolve_export_reveal(
            cfg,
            reveal_requested=reveal_requested,
            is_owner=is_owner,
            admin_reveal_allowed=admin_reveal_allowed,
        )
    else:
        revealed = cfg.reveal_categories(
            requested=reveal_requested, is_owner=is_owner or admin_reveal_allowed
        )
    audit_unredacted_reveal(
        db_file, user, revealed, surface="media_download" if for_download else "media_stream"
    )
    decision = _decide(db, db_file, cfg, revealed)
    if decision.state is MaskState.WITHHELD:
        raise HTTPException(status_code=409, detail=WITHHELD_DETAIL)
    if decision.state is MaskState.NOT_MASKED or decision.plan is None:
        return ORIGINAL
    if decision.state is MaskState.READY:
        return MaskedMediaOffer(
            OfferKind.READY, decision.object_key, decision.plan, decision.forced
        )
    if dispatch:
        _enqueue_render(db_file, user, organization_id, decision.plan, revealed, download_mode)
    return MaskedMediaOffer(
        OfferKind.PREPARING, decision.object_key, decision.plan, decision.forced
    )


def _cache_service() -> MaskedCopyCache:
    from app.services.media.video_processing_service import VideoProcessingService
    from app.services.storage.minio_bucket_admin import MinIOService

    return VideoProcessingService(MinIOService())


def _decide(
    db: Session, db_file: MediaFile, cfg: EffectiveRedactionConfig, revealed: set[str]
) -> MaskedMediaDecision:
    return decide_masked_media(db, db_file, cfg, revealed=revealed, service=_cache_service())


def masked_stream_response(
    offer: MaskedMediaOffer, db_file: MediaFile, expires_seconds: int
) -> dict[str, Any] | JSONResponse:
    """The ``stream-url`` answer for a non-original offer.

    ``ready`` is the usual payload with ``playback: "redacted"`` and ``delivery: "progressive"``;
    ``preparing`` is a ``202`` with ``Retry-After``, which tells the client whether the mask is
    forced (block playback) or the reader's own opt-in (offer the original with a notice).
    """
    if offer.kind is OfferKind.PREPARING:
        return JSONResponse(
            status_code=202,
            headers={"Retry-After": str(RETRY_AFTER_S)},
            content={
                "status": "preparing",
                "playback": "redacted",
                "forced": offer.forced,
                "retry_after": RETRY_AFTER_S,
            },
        )
    from app.core.config import settings
    from app.services.storage.minio_service import get_presigned_download_url

    if offer.object_key is None or offer.plan is None:
        raise RuntimeError("a ready offer carries the copy's key and plan")
    url = get_presigned_download_url(
        offer.object_key,
        bucket_name=settings.CACHE_BUCKET_NAME,
        content_type=offer.plan.content_type,
        expires=expires_seconds,
    )
    return {
        "url": url,
        "expires_in": expires_seconds,
        "content_type": offer.plan.content_type,
        "playback": "redacted",
        # The copy is one M4A/MP4 file every browser plays: a plain URL, no HLS session.
        "delivery": "progressive",
        "mime": None,
        "is_public": getattr(db_file, "is_public", False),
    }


@dataclass(frozen=True)
class MaskedDownload:
    """A masked copy a download hands out in place of what the mode names."""

    object_key: str
    filename: str
    content_type: str
    variant: str


def masked_download_for(
    db: Session,
    db_file: MediaFile,
    user: User,
    *,
    organization_id: int | None,
    under_grant: bool,
    admin_reveal_allowed: bool,
    mode: str,
    reveal_requested: bool,
) -> MaskedDownload | None:
    """The masked copy this reader's download of ``mode`` is served instead, or ``None``.

    Every mode that would hand out the recording (the original, or audio extracted from it) is
    answered with the AAC copy: the format the reader asked for would need the original audio.
    The burned-in subtitle export (``video_subtitles``) is not answered with the copy: its worker
    renders the subtitles over that copy itself (``video_subtitle_burn``), and
    :func:`burn_in_audio_fingerprint` names it in the download's variant.

    Raises:
        HTTPException: The errors of :func:`masked_media_offer`.
    """
    if mode == "video_subtitles":
        return None
    offer = masked_media_offer(
        db,
        db_file,
        user,
        organization_id=organization_id,
        under_grant=under_grant,
        admin_reveal_allowed=admin_reveal_allowed,
        reveal_requested=reveal_requested,
        for_download=True,
        download_mode=mode,
    )
    if offer.kind is OfferKind.ORIGINAL:
        return None
    if offer.object_key is None or offer.plan is None:
        raise RuntimeError("a masked download carries the copy's key and plan")
    return MaskedDownload(
        object_key=offer.object_key,
        filename=download_filename(str(db_file.filename), offer.plan.container),
        content_type=offer.plan.content_type,
        variant=download_variant(offer.plan.fingerprint),
    )


def burn_in_audio_fingerprint(
    db: Session,
    db_file: MediaFile,
    user: User,
    *,
    organization_id: int | None,
    under_grant: bool,
    admin_reveal_allowed: bool,
) -> str | None:
    """The masked-audio fingerprint a burned-in export for this reader is rendered over, or ``None``.

    Nothing is revealed (the burned-in export has no reveal) and nothing is dispatched: the
    export's own worker renders the copy at run time from the reader's policy.

    Raises:
        HTTPException: The errors of :func:`masked_media_offer` (409 while the scan is unfinished).
    """
    offer = masked_media_offer(
        db,
        db_file,
        user,
        organization_id=organization_id,
        under_grant=under_grant,
        admin_reveal_allowed=admin_reveal_allowed,
        reveal_requested=False,
        for_download=True,
        dispatch=False,
    )
    if offer.kind is OfferKind.ORIGINAL or offer.plan is None:
        return None
    return offer.plan.fingerprint
