"""Query-side relevance arms of the Search page (#1076 SQ-R, plan section 8.2).

Each arm is an env-only measurement knob (``core/settings_search.py``, #566) that defaults to
"off" or to the historical value, so a deployment that sets none of them builds the same request
bodies as before (``tests/unit/search/test_plain_query_body_unchanged.py`` pins that). The benchmark
(``scripts/bench/benchmark_rag.py --surface search``) sets them per run; a winner flips a default in a
later wave. The result-side arms (file-level scoring) live in ``file_rerank``.

Only the Search page reads these. Chat retrieval shares ``_get_search_fields`` and keeps the
historical weights, because its own A/B (#363) measured a different surface.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.config import settings


@dataclass(frozen=True)
class FieldBoosts:
    """Boosts on the metadata fields of the BM25 leg (``content`` keeps its tuned weights)."""

    title: float = 2.0
    speaker: float = 3.0


#: What every caller that does not name boosts gets: the weights tuned through #606.
HISTORICAL_BOOSTS = FieldBoosts()


def field_boosts() -> FieldBoosts:
    """The configured title and speaker boosts (arm 1)."""
    return FieldBoosts(title=settings.SEARCH_BOOST_TITLE, speaker=settings.SEARCH_BOOST_SPEAKER)


def boost_suffix(weight: float) -> str:
    """``2.0`` -> ``"2"``, ``2.5`` -> ``"2.5"``: the form the historical field list uses."""
    return f"{weight:g}"


def boosted(field: str, weight: float) -> str:
    """``title`` and ``4.0`` -> ``"title^4"``."""
    return f"{field}^{boost_suffix(weight)}"


def recency_decayed(text_clause: dict[str, Any]) -> dict[str, Any]:
    """Wrap a BM25 text clause in a Gaussian decay on ``upload_time`` (arm 2); off = unchanged.

    The decay multiplies the clause's score (``function_score``, default ``boost_mode``
    ``multiply``), so within one file, whose chunks share an ``upload_time``, the order of
    chunks does not move; across files a newer one outranks an older one of equal text score.
    It goes inside the leg's ``bool.must`` so everything that reads that structure (the split
    keyword execution, the page highlight pass) still finds it. A browse (``match_all``) has no
    text score to decay and is left alone.

    Docs: https://docs.opensearch.org/latest/query-dsl/compound/function-score/ (decay functions:
    ``origin`` defaults to ``now`` on a date field, ``scale`` takes a unit, ``decay`` is the
    multiplier at ``scale`` from the origin).
    """
    if not settings.SEARCH_RECENCY_ENABLED or text_clause == {"match_all": {}}:
        return text_clause
    return {
        "function_score": {
            "query": text_clause,
            "functions": [
                {
                    "gauss": {
                        "upload_time": {
                            "origin": "now",
                            "scale": f"{settings.SEARCH_RECENCY_SCALE_DAYS}d",
                            "decay": settings.SEARCH_RECENCY_DECAY,
                        }
                    }
                }
            ],
            "boost_mode": "multiply",
        }
    }
