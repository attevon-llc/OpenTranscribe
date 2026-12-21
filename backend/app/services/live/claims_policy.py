"""The policy claims of a live token: ``vp``, ``idp``, ``txt``, ``max_s``, ``wm``, ``pm`` (plan 3.3).

Each is decided from the layers the batch pipeline already honours and only ever RESTRICTS:

* ``vp``: ``services/privacy/policy.voiceprint_decision_for_file`` (platform, instance,
  organization, user, the file's own consent, the consent hooks). An error denies.
* ``idp``: ``name_unconfirmed`` only when voiceprints are allowed AND ``live.identity_display``
  is ``follow_batch`` (D17: live is never stronger than batch). Anything else, including an
  unknown stored value and the default of a fresh install (H-2: no band is measured on live
  windows yet), is ``suggestion_only``.
* ``txt``: ``after_session`` when an administrator lock forces redaction for this reader. The
  engine sends text straight to the browser and cannot mask it, so a forced redaction withholds
  the live captions (plan section 19, DV-9); the saved draft is masked on read as usual.
* ``max_s``: the user's recording limit.
* ``wm``: the deployment's chosen offline Whisper model (``asr.local_model``, the one source of
  truth), as the engine names it. Live Whisper captions run on it and the streaming model loads
  only into room beside it (owner ruling 2026-12-21). A Parakeet choice names none.
* ``pm``: when the user's files run on Parakeet (``asr_family`` ``parakeet`` or ``auto``, resolved
  as file jobs resolve it), the chosen Parakeet model: ``asr.local_model`` when it is one, else
  empty for the engine's default. The engine keeps it beside a streaming model as it keeps ``wm``,
  and a streaming session without room re-decodes on it first.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import app.core.constants.live as live_constants
from app.core import local_asr_catalog
from app.core.constants.accounts import DEFAULT_RECORDING_MAX_DURATION
from app.core.locked_settings import locked_transcription_db_keys
from app.services.accounts.user_setting_queries import user_setting_values
from app.services.local_models.model_choice import deployment_model_name
from app.services.privacy.policy import voiceprint_decision_for_file
from app.services.redaction.config import resolve_effective_config
from app.services.system.system_settings_service import get_setting
from app.services.transcription.transcription_defaults import effective_asr_family

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

IDENTITY_NAME_UNCONFIRMED = "name_unconfirmed"
IDENTITY_SUGGESTION_ONLY = "suggestion_only"
CAPTIONS_LIVE = "live"
CAPTIONS_AFTER_SESSION = "after_session"
_RECORDING_LIMIT_KEY = "recording_max_duration"


def voiceprints_claim(db: Session, file_id: int) -> bool:
    """May voiceprints be used in this session? Evaluated on the session's file row."""
    return voiceprint_decision_for_file(db, file_id).enabled


def identity_display_claim(db: Session, *, voiceprints: bool) -> str:
    """``name_unconfirmed`` or ``suggestion_only``."""
    setting = get_setting(
        db, live_constants.LIVE_IDENTITY_DISPLAY_KEY, live_constants.DEFAULT_LIVE_IDENTITY_DISPLAY
    )
    if voiceprints and setting == "follow_batch":
        return IDENTITY_NAME_UNCONFIRMED
    return IDENTITY_SUGGESTION_ONLY


def captions_claim(db: Session, user_id: int, organization_id: int | None) -> str:
    """``live``, or ``after_session`` while an administrator lock forces redaction."""
    config = resolve_effective_config(db, user_id, organization_id)
    return CAPTIONS_AFTER_SESSION if config.locked_categories else CAPTIONS_LIVE


def max_duration_s(db: Session, user_id: int) -> int:
    """The user's recording limit in seconds (``recording_max_duration`` is in minutes)."""
    stored = user_setting_values(db, user_id, [_RECORDING_LIMIT_KEY]).get(_RECORDING_LIMIT_KEY)
    try:
        minutes = int(stored) if stored is not None else DEFAULT_RECORDING_MAX_DURATION
    except ValueError:
        minutes = DEFAULT_RECORDING_MAX_DURATION
    return max(1, minutes) * 60


_ASR_FAMILY_KEY = "transcription_asr_family"


def _asr_family(db: Session, user_id: int) -> str:
    """The family the user's files run on: their own choice unless locked, else the deployment's."""
    stored = None
    if _ASR_FAMILY_KEY not in locked_transcription_db_keys():
        stored = user_setting_values(db, user_id, [_ASR_FAMILY_KEY]).get(_ASR_FAMILY_KEY)
    return effective_asr_family(stored, db)


def chosen_model_claims(db: Session, user_id: int) -> tuple[str | None, str | None]:
    """``wm`` and ``pm``: the engine ids of the chosen Whisper and Parakeet file models."""
    entry = local_asr_catalog.find(deployment_model_name(db))
    family = entry.family if entry is not None else None
    wm = entry.engine_id if entry is not None and family == "whisper" else None
    if _asr_family(db, user_id) == "whisper":
        return wm, None
    return wm, entry.engine_id if entry is not None and family == "parakeet" else ""


def offline_fallbacks(db: Session, user_id: int) -> tuple[str, ...]:
    """The live kinds a streaming session without room runs on, the chosen file model's first."""
    return ("whisper",) if _asr_family(db, user_id) == "whisper" else ("parakeet", "whisper")
