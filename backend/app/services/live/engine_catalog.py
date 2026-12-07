"""The engine selector's view: which live engines exist, which are usable, and how fast.

``installed`` and ``capacity_free`` come from the engine (``engine_pick.read_live_capacity``).
The engine advertises a kind only when its weights are installed and, for a gated model, its
licence is accepted, so a listed kind is both installed and licence-accepted; a kind it does not
advertise is neither, from here. When the model-licence record of lane L4-I is merged this view
reads it directly instead.

Languages: Parakeet's are the catalog's (``core/local_asr_catalog``), Whisper's the Whisper
table's. The NVIDIA streaming model has no catalog entry yet (lane L2-L): English only until
its entry names them.
"""

from __future__ import annotations

from app.core.languages import WHISPER_LANGUAGES
from app.core.local_asr_catalog import PARAKEET_V3_LANGUAGES
from app.schemas.live import LiveEngineInfo
from app.services.live import engine_pick
from app.services.live.engine_pick import LiveCapacity
from app.services.live.errors import NoFreeSlotError

_LATENCY_CLASS = {"nvidia_streaming": "low", "parakeet": "medium", "whisper": "high"}
_LANGUAGES: dict[str, tuple[str, ...]] = {
    "nvidia_streaming": ("en",),
    "parakeet": PARAKEET_V3_LANGUAGES,
    "whisper": tuple(code for code in WHISPER_LANGUAGES if code != "auto"),
}


def list_engines() -> list[LiveEngineInfo]:
    """One row per live engine kind, in the order ``auto`` prefers them."""
    try:
        capacity = engine_pick.read_live_capacity()
    except NoFreeSlotError:
        capacity = LiveCapacity(engine_id="", slots_free=0, offered=())
    return [
        LiveEngineInfo.model_validate(
            {
                "engine": kind,
                "installed": kind in capacity.offered,
                "licence_accepted": kind in capacity.offered,
                "languages": list(_LANGUAGES[kind]),
                "latency_class": _LATENCY_CLASS[kind],
                "capacity_free": capacity.slots_free if kind in capacity.offered else 0,
            }
        )
        for kind in engine_pick.PREFERENCE
    ]
