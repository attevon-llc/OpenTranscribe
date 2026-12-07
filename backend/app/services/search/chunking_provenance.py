"""Where the transcript chunking settings come from, recorded with each index build (#1384).

Chunk size and overlap are settings (``SEARCH_CHUNK_TARGET_WORDS`` / ``SEARCH_CHUNK_OVERLAP_WORDS``),
and a rebuild re-chunks every transcript with whatever they are at the time. Nothing recorded the
values or whether they were the shipped defaults or an operator's environment, so an index built
with one set could not be told from one built with another. The run record
(``chunk_rebuild_run.RebuildRun.chunking``) now carries what this module reports, and the
settings page compares it with the values in force.

These two settings are env-only (``Settings``), so the only sources are the coded default and
the environment; ``pydantic-settings`` puts every value it read from the environment or a dotenv
file in ``model_fields_set``, which is how a default is told from a set value.
"""

from __future__ import annotations

from typing import Any

from pydantic_settings import BaseSettings

from app.core.config import settings
from app.services.search.chunk_rebuild_run import RUN_KIND_REBUILD
from app.services.search.chunk_rebuild_run import RebuildRun
from app.services.search.chunk_rebuild_run import RebuildState
from app.services.search.chunking_service import CHUNKER_ID

SOURCE_DEFAULT = "default"
SOURCE_ENVIRONMENT = "environment"

#: Report key -> the setting that carries it.
_SETTINGS = {
    "target_words": "SEARCH_CHUNK_TARGET_WORDS",
    "overlap_words": "SEARCH_CHUNK_OVERLAP_WORDS",
}

#: A run in one of these states built the index that is (or was last) live; a failed, cancelled
#: or rolled-back run built an index that never served, or no longer does.
_LIVE_STATES = frozenset({RebuildState.SWAPPED.value, RebuildState.RETIRED.value})


def current_chunking(cfg: BaseSettings = settings) -> dict[str, Any]:
    """The chunking in force: the splitter, and each value with where it came from."""
    return {
        "splitter": CHUNKER_ID,
        **{
            key: {
                "value": int(getattr(cfg, name)),
                "source": SOURCE_ENVIRONMENT if name in cfg.model_fields_set else SOURCE_DEFAULT,
            }
            for key, name in _SETTINGS.items()
        },
    }


def differing_settings(recorded: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Names of the chunking parameters whose VALUE differs (a source change alone is not one)."""
    differing: list[str] = []
    if recorded.get("splitter") != current.get("splitter"):
        differing.append("splitter")
    for key in _SETTINGS:
        if (recorded.get(key) or {}).get("value") != (current.get(key) or {}).get("value"):
            differing.append(key)
    return differing


def chunking_report(current: dict[str, Any], recent_runs: list[RebuildRun]) -> dict[str, Any]:
    """The values in force, the values the live index was built with (if recorded), and the gap.

    ``recent_runs`` is newest first. ``built_with`` is ``None`` when no live-index run recorded
    its chunking (an index built before the record, or a copy, which moves chunks unchanged),
    and then nothing is claimed about a difference. A tenant move builds one tenant's own index
    family, not the instance's index, so only rebuilds count.
    """
    built = next(
        (
            r.chunking
            for r in recent_runs
            if r.kind == RUN_KIND_REBUILD and r.state in _LIVE_STATES and r.chunking is not None
        ),
        None,
    )
    return {
        "current": current,
        "built_with": built,
        "differs": differing_settings(built, current) if built is not None else [],
    }
