"""The model library's NVIDIA streaming rows: each model, its licence, and whether the engine runs it.

The streaming models are installed on the engine host (``scripts/download-models.sh`` pulls a set
whose licence is accepted), never downloaded by the API, so a row says three things: the licence
(shown, and accepted through ``licence_acceptance``, whose record file the engine reads), whether
that acceptance is on record, and which model the engine serves live sessions on now. An engine
advertises ``live.nvidia_streaming`` only for a set that is accepted, pulled, converted and
verified, with ``live.nvidia_streaming.multilingual`` when the set is the multilingual one
(``engine_pick``), so "serving" is read from there and never guessed.
"""

from __future__ import annotations

from app.core.live_streaming_catalog import STREAMING_MODELS
from app.core.live_streaming_catalog import StreamingModel
from app.schemas.local_models import StreamingModelEntry
from app.services.live import engine_pick
from app.services.live.engine_catalog import NEMOTRON_35_STREAMING_LANGUAGES
from app.services.live.engine_pick import LiveCapacity
from app.services.live.errors import NoFreeSlotError


def _served_sets() -> tuple[bool, bool] | None:
    """``(english served, multilingual served)`` over every engine; ``None`` when none answers."""
    try:
        engines: tuple[LiveCapacity, ...] = engine_pick.read_live_capacities()
    except NoFreeSlotError:
        return None
    streaming = [e for e in engines if "nvidia_streaming" in e.offered]
    return (
        any(not e.streaming_multilingual for e in streaming),
        any(e.streaming_multilingual for e in streaming),
    )


def _language_count(model: StreamingModel) -> int:
    return len(NEMOTRON_35_STREAMING_LANGUAGES) if model.multilingual else 1


def entries(accepted: dict[str, bool]) -> list[StreamingModelEntry]:
    """One row per streaming model.

    Args:
        accepted: ``model id -> accepted`` for these models (``licence_acceptance.accepted_map``).
    """
    served = _served_sets()
    return [
        StreamingModelEntry(
            id=m.id,
            display_name=m.display_name,
            approx_bytes=m.approx_bytes,
            multilingual=m.multilingual,
            language_count=_language_count(m),
            licence_id=m.licence_id,
            licence_name=m.licence_name,
            licence_url=m.licence_url,
            model_card_url=m.model_card_url,
            licence_acceptance_required=m.acceptance_required,
            licence_accepted=accepted.get(m.id, not m.acceptance_required),
            licence_version=m.licence_sha256,
            serving=None if served is None else served[1 if m.multilingual else 0],
        )
        for m in STREAMING_MODELS
    ]
