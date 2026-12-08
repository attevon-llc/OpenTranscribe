"""The local models the engine serves now, for the model pickers.

A local model can be chosen only when the engine serves it: its manifest set is installed in the
engine's models directory and the engine loaded it at start (``CapacityResponse.loaded_models``,
read through ``engine_install.served_engine_ids``). A model is never offered when the engine
cannot be asked.
"""

from __future__ import annotations

from app.core import local_asr_catalog
from app.services.local_models import engine_install


def served_local_models() -> list[dict]:
    """The catalog models the engine serves now, sorted by id.

    Returns:
        Dicts with ``short_name`` (the catalog id), ``repo_id`` and ``downloaded`` (always True:
        the wire name the pickers read for "usable now").
    """
    loaded = engine_install.served_engine_ids() or frozenset()
    found = [
        {"short_name": m.id, "repo_id": m.repo_id, "downloaded": True}
        for m in local_asr_catalog.LOCAL_ASR_MODELS
        if m.engine_id in loaded
    ]
    return sorted(found, key=lambda m: m["short_name"])
