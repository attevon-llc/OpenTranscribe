"""Which engine family a local run uses (docs plan section 8.3).

The engine is the only local transcription runtime, on its GPU or (``native.device = "cpu"``)
its CPU threads. The route is decided once at dispatch, next to the pipeline plan, and carried
in the stage context as ``engine_route`` so no stage re-reads a setting mid-run. A cloud
provider keeps its own link; a cloud or BYO transcript uses the engine for its speakers through
the diarization provider factory.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.core import local_asr_catalog
from app.engine_client.client import get_client
from app.engine_client.errors import EngineError
from app.services.engine_roles.engine_switch import enabled_families
from app.services.local_models.catalog_profile import require_offered
from app.services.local_models.licence_acceptance import require_accepted
from app.services.transcription.pipeline_plan import PipelinePlan

from .hooks import DispatchBlockedError
from .user_settings import _get_user_transcription_settings

logger = logging.getLogger(__name__)

#: ``detail["code"]`` of the refusal of a model whose family cannot run here.
ASR_FAMILY_UNAVAILABLE = "asr_family_unavailable"

#: The ``AdminService.Capacity`` feature of an engine that fetches and decodes the original media itself
#: (object-store reads and its decoder child). An engine without it reads only a canonical 16 kHz
#: mono WAV under its scratch root, which preprocess then stages on the shared volume.
MEDIA_DECODE_FEATURE = "source.media"


def engine_decodes_media() -> bool:
    """Whether the engine decodes the original itself, so preprocess can skip the WAV.

    An engine that cannot be asked counts as one that cannot decode: preprocess then stages
    the WAV, which every engine reads, instead of sending a job the engine would refuse.
    """
    try:
        return MEDIA_DECODE_FEATURE in get_client().capacity()
    except EngineError as exc:
        logger.warning(
            "Cannot read the engine's capacity (%s); preprocess stages the 16 kHz WAV for it", exc
        )
        return False


@dataclass(frozen=True)
class EngineRoute:
    """A run that goes to the engine."""

    family: str
    #: A model the user named for this file: the engine fails rather than reroute it.
    explicit_model: bool = False

    def to_context(self) -> dict[str, Any]:
        """JSON-safe form carried between stages."""
        return asdict(self)

    @classmethod
    def from_context(cls, data: dict[str, Any] | None) -> EngineRoute | None:
        """The route in a stage context, or ``None`` for a cloud run."""
        return cls(**data) if data else None


def _family_for(
    db: Session, user_id: int, whisper_model: str | None, enabled: frozenset[str]
) -> str:
    """The family a file asks the engine for: its named model's catalog family, else the user's.

    ``auto`` stays ``auto`` while both families are enabled, so the engine picks per file:
    Parakeet when it transcribes the language, Whisper otherwise (``asr.family`` AUTO, the
    language-ID routing of the wave-2 plan section 12). It needs both because the engine cannot
    send a file to a family this deployment has not enabled; with either off, ``auto`` is
    Whisper (refused when Whisper is not enabled on the engine either).
    """
    named = local_asr_catalog.find(whisper_model) if whisper_model else None
    if named is not None:
        return named.family
    chosen: str = _get_user_transcription_settings(db, user_id)["asr_family"]
    if chosen == "auto":
        return "auto" if {"parakeet", "whisper"} <= enabled else "whisper"
    return chosen


def resolve_engine_route(
    db: Session, plan: PipelinePlan, *, whisper_model: str | None, user_id: int
) -> EngineRoute | None:
    """The engine route for a local run; ``None`` for a cloud provider.

    Raises:
        DispatchBlockedError: 409 ``asr_family_unavailable``, the file's family is switched off
            (``engine.engine_families``) or this deployment runs no engine. Nothing else can
            run it, and it is never silently run on another family.
    """
    if plan.transcription.engine != "local_gpu":
        return None
    named = local_asr_catalog.find(whisper_model) if whisper_model else None
    if named is not None:
        require_offered(named, db)
        require_accepted(db, named)
    enabled = enabled_families(db)
    family = _family_for(db, user_id, whisper_model, enabled)
    if family != "auto" and family not in enabled:
        raise DispatchBlockedError(
            detail={
                "code": ASR_FAMILY_UNAVAILABLE,
                "family": family,
                "message": "This transcription model needs the engine, which is not "
                "enabled for it on this deployment. Choose another model.",
            },
            status_code=409,
        )
    return EngineRoute(family=family, explicit_model=bool(whisper_model))
