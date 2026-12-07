"""Indexes on ``usage_event`` that the runner builds concurrently after the upgrade (v492)."""

from __future__ import annotations

from app.db.concurrent_indexes import IndexSpec

#: The 30-day token and cost totals of a connection (`WHERE llm_config_id = ANY(:ids) AND
#: created_at >= :since`), and the lookup behind ``ON DELETE SET NULL``. Partial: most events are
#: not LLM calls on a stored connection.
LLM_CONFIG_TIME = IndexSpec(
    "ix_usage_event_llm_config_time",
    "usage_event",
    ("llm_config_id", "created_at"),
    where="llm_config_id IS NOT NULL",
)

LLM_USAGE_INDEXES = (LLM_CONFIG_TIME,)
