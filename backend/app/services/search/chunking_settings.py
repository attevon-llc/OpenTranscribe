"""The transcript chunk size and overlap: DB-backed settings with coded defaults (#566).

``SystemSettings`` rows ``search.chunk_target_words`` / ``search.chunk_overlap_words`` are read
through the settings cache (``app.services.system.settings_cache``), so an admin edit applies
without a restart. A value outside its range, or an overlap that is not below the target, is never used:
the stored number could have been written by hand, and a chunker handed ``overlap >= target``
would not make progress.

A change only affects files indexed afterwards. A batch that must chunk one set of files one way
resolves the values once (:func:`resolve_chunk_params`) and passes them down, instead of letting
each file re-read the setting while an admin edits it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.orm import Session

import app.core.constants.search as search_constants
from app.db.session_utils import session_or_own

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChunkParams:
    """Words per chunk and the overlap between the pieces of a long speaker turn."""

    target_words: int = search_constants.DEFAULT_SEARCH_CHUNK_TARGET_WORDS
    overlap_words: int = search_constants.DEFAULT_SEARCH_CHUNK_OVERLAP_WORDS


def validate_chunk_params(target_words: int, overlap_words: int) -> str | None:
    """Why this pair is not allowed, or ``None`` when it is."""
    lo, hi = search_constants.SEARCH_CHUNK_TARGET_WORDS_RANGE
    if not lo <= target_words <= hi:
        return f"chunk target must be between {lo} and {hi} words"
    lo, hi = search_constants.SEARCH_CHUNK_OVERLAP_WORDS_RANGE
    if not lo <= overlap_words <= hi:
        return f"chunk overlap must be between {lo} and {hi} words"
    if overlap_words >= target_words:
        return "chunk overlap must be smaller than the chunk target"
    return None


def resolve_chunk_params(db: Session | None = None) -> ChunkParams:
    """The chunking in force: the stored settings, or the coded defaults for an unusable pair.

    A request passes its session; a worker passes none (a short session of its own is read).
    """
    from app.services.system.system_settings_service import get_setting_int

    with session_or_own(db) as session:
        target = get_setting_int(
            session,
            search_constants.SEARCH_CHUNK_TARGET_WORDS_KEY,
            search_constants.DEFAULT_SEARCH_CHUNK_TARGET_WORDS,
        )
        overlap = get_setting_int(
            session,
            search_constants.SEARCH_CHUNK_OVERLAP_WORDS_KEY,
            search_constants.DEFAULT_SEARCH_CHUNK_OVERLAP_WORDS,
        )
    problem = validate_chunk_params(target, overlap)
    if problem:
        logger.warning("Stored chunking settings ignored (%s); using the defaults", problem)
        return ChunkParams()
    return ChunkParams(target, overlap)
