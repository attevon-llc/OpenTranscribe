"""Which chain a file takes: the Python GPU task, or the engine (docs plan section 8.3).

Decided once at dispatch, next to the pipeline plan, and carried in the stage context as
``engine_route`` so no stage re-reads a setting mid-run. Only local GPU transcription is a
candidate: a lightweight CPU model and every cloud provider keep their own links. (A cloud or
BYO transcript still uses the engine for its speakers, through the diarization provider
factory, when the ``external`` family is enabled.)
"""

from __future__ import annotations

from dataclasses import asdict
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.services.engine_switch import asr_family_of
from app.services.engine_switch import enabled_families
from app.services.pipeline_plan import PipelinePlan

from .hooks import DispatchBlockedError

#: ``detail["code"]`` of the refusal of a model whose family cannot run here.
ASR_FAMILY_UNAVAILABLE = "asr_family_unavailable"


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
        """The route in a stage context, or ``None`` for a Python run."""
        return cls(**data) if data else None


def resolve_engine_route(
    db: Session, plan: PipelinePlan, *, whisper_model: str | None
) -> EngineRoute | None:
    """The engine route for a file, ``None`` for the Python path.

    Raises:
        DispatchBlockedError: 409 ``asr_family_unavailable``, a Parakeet model while Parakeet
            is not enabled. The Python path cannot run it, and it is never silently run on
            Whisper.
    """
    if plan.transcription.engine != "local_gpu":
        return None
    model = whisper_model or plan.transcription.model
    family = asr_family_of(model)
    enabled = enabled_families(db)
    if family not in enabled:
        if family == "parakeet":
            raise DispatchBlockedError(
                detail={
                    "code": ASR_FAMILY_UNAVAILABLE,
                    "family": family,
                    "message": "This transcription model needs the engine, which is not "
                    "enabled for it on this deployment. Choose another model.",
                },
                status_code=409,
            )
        return None
    return EngineRoute(family=family, explicit_model=bool(whisper_model))
