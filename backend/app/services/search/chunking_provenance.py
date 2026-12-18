"""Where the transcript chunking settings come from, recorded with each index build (#1384).

Chunk size and overlap are admin settings (``search.chunk_target_words`` /
``search.chunk_overlap_words``, ``chunking_settings``), and a rebuild re-chunks every transcript
with whatever they are at the time. Nothing recorded the values, so an index built with one set
could not be told from one built with another. The run record
(``chunk_rebuild_run.RebuildRun.chunking``) carries what this module reports, and the settings
page compares it with the values in force.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.services.search.chunk_rebuild_run import RUN_KIND_REBUILD
from app.services.search.chunk_rebuild_run import RebuildRun
from app.services.search.chunk_rebuild_run import RebuildState
from app.services.search.chunking_service import CHUNKER_ID
from app.services.search.chunking_settings import ChunkParams
from app.services.search.chunking_settings import resolve_chunk_params

#: The chunking values a run records, each as ``{"value": n}``.
_PARAMS = ("target_words", "overlap_words")

#: A run in one of these states built the index that is (or was last) live; a failed, cancelled
#: or rolled-back run built an index that never served, or no longer does.
_LIVE_STATES = frozenset({RebuildState.SWAPPED.value, RebuildState.RETIRED.value})


def current_chunking(
    params: ChunkParams | None = None, *, db: Session | None = None
) -> dict[str, Any]:
    """The chunking in force: the splitter and each value (read with ``db`` when given)."""
    params = params or resolve_chunk_params(db)
    return {
        "splitter": CHUNKER_ID,
        "target_words": {"value": params.target_words},
        "overlap_words": {"value": params.overlap_words},
    }


def differing_settings(recorded: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Names of the chunking parameters whose VALUE differs (a source change alone is not one)."""
    differing: list[str] = []
    if recorded.get("splitter") != current.get("splitter"):
        differing.append("splitter")
    differing.extend(
        key
        for key in _PARAMS
        if (recorded.get(key) or {}).get("value") != (current.get(key) or {}).get("value")
    )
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
