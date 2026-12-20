"""Which ``chat_message.msg_metadata`` keys outlive a withdrawn or hidden answer (issue #1213).

``msg_metadata`` is diagnostics, but some keys hold text derived from the recording or from the
question (the speaker names a turn resolved, the speaker filter, the rewritten query, the plan's
sub-questions, and whatever is added next). A withdrawn answer, or one hidden by a takedown,
keeps only the keys on this allow-list, which hold counts, ids, codes and timings. An allow-list
and not a deny-list, so a key added later is removed by default.

The same list drives the read-time view here and the SQL that rewrites the stored row
(``message_source_queries.withdraw_messages_for_files``, the backfill), so the two cannot drift.
No FastAPI or database import.
"""

from __future__ import annotations

from typing import Any

#: Keys of ``msg_metadata`` that hold counts, ids, codes and timings only.
SAFE_KEYS: tuple[str, ...] = (
    "aggregation",
    "budget_chars",
    "cache_hit",
    "chunk_leg_reduced_to",
    "context_dropped",
    "context_window",
    "digest_retrieval_failed",
    "digests_retrieved",
    "error_code",
    "evidence_blocks_dropped",
    "files_searched",
    "leg_count",
    "leg_timings_ms",
    "legs_failed",
    "llm_calls",
    "output_redaction",
    "overview",
    "recurrence",
    "reranked",
    "retrieval_failed",
    "retrieved",
    "route",
    "scope_files_dropped",
    "subquestion_legs_with_evidence",
    "timings_ms",
)

#: Families of count keys (``chunks_used``, ``chunks_dropped_empty_after_masking``,
#: ``map_source``, ``map_files_no_content``, ...).
SAFE_PREFIXES: tuple[str, ...] = ("chunks_", "map_")

#: The prefixes as SQL ``LIKE`` patterns (``_`` escaped, default escape character).
SAFE_LIKE_PATTERNS: list[str] = [prefix.replace("_", "\\_") + "%" for prefix in SAFE_PREFIXES]


def is_safe_key(key: str) -> bool:
    """Whether ``key`` holds counts, ids, codes or timings only."""
    return key in SAFE_KEYS or key.startswith(SAFE_PREFIXES)


def without_derived_text(msg_metadata: Any) -> Any:
    """A copy of ``msg_metadata`` with every key off the allow-list removed.

    Anything that is not an object (``None``, or the JSON ``null`` an ORM ``None`` is stored as)
    is returned as it is. The stored dict is never changed.
    """
    if not isinstance(msg_metadata, dict):
        return msg_metadata
    return {k: v for k, v in msg_metadata.items() if is_safe_key(k)}
