"""Wire contract of the voiceprint upgrade: the admin run status, the banner, the review queue.

Built from the service dataclasses (``services/voiceprint_upgrade/control.RunStatus`` /
``BannerStatus``, ``review_queue.ReviewView``) with the display fields computed here, so the SPA
renders and never recomputes (``frontend/CLAUDE.md``, fat backend). Enumerated values are the
``vocab.py`` StrEnums, so the generated OpenAPI enum and the i18n key families share one source.
Every score is RAW cosine (``confidence``); ``confidence_display`` is it as a percentage.

It lives in the API layer, not ``app/schemas``, because it is built from the service layer's
vocabulary and dataclasses and the layer contract (``backend/pyproject.toml`` import-linter,
"Application layers import downward only") forbids ``app.schemas`` importing ``app.services``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from typing import Literal
from typing import cast

from pydantic import BaseModel
from pydantic import Field

from app.services.files.formatting_service import FormattingService
from app.services.voiceprint_upgrade.control import BannerStatus
from app.services.voiceprint_upgrade.control import RunStatus
from app.services.voiceprint_upgrade.review_actions import ResolveOutcome
from app.services.voiceprint_upgrade.review_actions import ResolveResult
from app.services.voiceprint_upgrade.review_queue import ReviewPage
from app.services.voiceprint_upgrade.review_queue import ReviewView
from app.services.voiceprint_upgrade.vocab import THROTTLE_MAX
from app.services.voiceprint_upgrade.vocab import THROTTLE_MIN
from app.services.voiceprint_upgrade.vocab import ItemStatus
from app.services.voiceprint_upgrade.vocab import ReviewAction
from app.services.voiceprint_upgrade.vocab import ReviewNote
from app.services.voiceprint_upgrade.vocab import ReviewReason
from app.services.voiceprint_upgrade.vocab import ReviewResolution

#: The run state as the API reports it: a run's state, or ``none`` when there never was one.
UpgradeState = Literal["none", "running", "paused", "stopped", "verifying", "complete", "failed"]

_COUNTED = [s.value for s in ItemStatus if s is not ItemStatus.PENDING]


def _percent(done: int, total: int) -> int:
    return 100 if total <= 0 else min(100, int(100 * done / total))


def _overall_percent(state: str, done: int, total: int) -> int:
    if state == "none":
        return 0
    return 100 if state == "complete" else _percent(done, total)


class PhaseProgressOut(BaseModel):
    """Items finished and total for one item phase (1 = human-linked, 2 = machine, 3 = rest)."""

    phase: int
    done: int
    total: int
    percent: int


class VoiceprintUpgradeStatus(BaseModel):
    """``GET /admin/voiceprint-upgrade``: the run, with its display fields."""

    state: UpgradeState
    phase: str | None = None
    phases: list[PhaseProgressOut] = Field(default_factory=list)
    percent: int = 0
    rate_per_min: float = 0.0
    rate_display: str | None = None
    eta_s: int | None = None
    eta_display: str | None = None
    throttle_pct: int | None = None
    #: Counters by item status (``done``, ``skipped_media_missing``, ...) and ``total``.
    counts: dict[str, int] = Field(default_factory=dict)
    pause_reason: str | None = None
    legacy_kind: str | None = None
    engine_fingerprint: dict[str, Any] | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    #: The caller may pause, resume, stop, throttle and export (super_admin); else read-only.
    can_operate: bool = False
    #: Which control buttons apply to the current state (an empty list when none).
    available_actions: list[Literal["pause", "resume", "stop"]] = Field(default_factory=list)

    @classmethod
    def build(cls, status: RunStatus, *, can_operate: bool) -> VoiceprintUpgradeStatus:
        """The wire shape of ``status`` for a caller who may (or may not) operate the run."""
        totals = status.totals or {}
        total = int(totals.get("total", 0))
        done = sum(int(totals.get(key, 0)) for key in _COUNTED)
        counts = {"total": total, **{key: int(totals.get(key, 0)) for key in _COUNTED}}
        actions: list[Literal["pause", "resume", "stop"]] = []
        if can_operate:
            if status.state in ("running", "verifying"):
                actions = ["pause", "stop"]
            elif status.state == "paused":
                actions = ["resume", "stop"]
            elif status.state == "stopped":
                actions = ["resume"]
        return cls(
            state=cast(UpgradeState, status.state),
            phase=status.phase,
            phases=[
                PhaseProgressOut(
                    phase=p.phase, done=p.done, total=p.total, percent=_percent(p.done, p.total)
                )
                for p in status.phases
            ],
            percent=_overall_percent(status.state, done, total),
            rate_per_min=status.rate_per_min,
            rate_display=f"{status.rate_per_min:.1f}" if status.rate_per_min else None,
            eta_s=status.eta_s,
            eta_display=FormattingService.format_detailed_duration(status.eta_s),
            throttle_pct=status.throttle_pct,
            counts=counts,
            pause_reason=status.pause_reason,
            legacy_kind=status.legacy_kind,
            engine_fingerprint=status.engine_fingerprint,
            started_at=status.started_at,
            finished_at=status.finished_at,
            can_operate=can_operate,
            available_actions=actions,
        )


class ThrottleRequest(BaseModel):
    """``PUT /admin/voiceprint-upgrade/throttle``: the run's duty cycle, in percent."""

    pct: int = Field(ge=THROTTLE_MIN, le=THROTTLE_MAX)


class VoiceprintUpgradeBanner(BaseModel):
    """``GET /voiceprint-upgrade/banner``: ``state = none`` hides the banner."""

    state: UpgradeState
    percent: int
    my_open_reviews: int
    show: bool

    @classmethod
    def build(cls, banner: BannerStatus) -> VoiceprintUpgradeBanner:
        """The wire shape of ``banner``."""
        return cls(
            state=cast(UpgradeState, banner.state),
            percent=banner.percent,
            my_open_reviews=banner.my_open_reviews,
            show=banner.state != "none",
        )


class SpeakerReviewItem(BaseModel):
    """One open review, as the review queue shows it."""

    uuid: str
    reason: ReviewReason
    created_at: datetime
    speaker_uuid: str
    file_uuid: str
    file_title: str | None
    speaker_label: str
    current_profile_uuid: str | None
    current_profile_name: str | None
    candidate_profile_uuid: str | None
    candidate_profile_name: str | None
    #: RAW cosine (a match score, or for ``low_quality`` the voice's own quality).
    confidence: float | None
    confidence_display: str | None
    #: Exactly the actions the resolve route accepts for this review now.
    actions: list[ReviewAction]
    note: ReviewNote | None
    #: The existing speaker-preview route, for the file's owner; ``None`` for anyone else.
    preview_url: str | None

    @classmethod
    def build(cls, view: ReviewView) -> SpeakerReviewItem:
        """The wire shape of one review view."""
        data = {k: getattr(view, k) for k in cls.model_fields if k != "actions"}
        return cls(**data, actions=list(view.actions))


class SpeakerReviewPage(BaseModel):
    """``GET /speaker-reviews``: newest first; pass ``next_cursor`` back as ``cursor``."""

    items: list[SpeakerReviewItem]
    next_cursor: str | None

    @classmethod
    def build(cls, page: ReviewPage) -> SpeakerReviewPage:
        """The wire shape of a page."""
        return cls(
            items=[SpeakerReviewItem.build(v) for v in page.items], next_cursor=page.next_cursor
        )


class ResolveReviewRequest(BaseModel):
    """``POST /speaker-reviews/{uuid}/resolve``."""

    action: ReviewAction


class ResolveReviewResponse(BaseModel):
    """``resolved`` closed the review; ``reembed_queued`` leaves it open until a vector lands."""

    review_uuid: str
    outcome: ResolveOutcome
    resolution: ReviewResolution | None

    @classmethod
    def build(cls, review_uuid: str, result: ResolveResult) -> ResolveReviewResponse:
        """The wire shape of an answer."""
        return cls(review_uuid=review_uuid, outcome=result.outcome, resolution=result.resolution)
