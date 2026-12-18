"""Embedding and search-readiness metrics (issue #1232)."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from prometheus_client import REGISTRY

from app.core import metrics
from app.services.search import index_retry

pytestmark = pytest.mark.unit


def _sample(name: str, labels: dict | None = None) -> float:
    return REGISTRY.get_sample_value(name, labels or {}) or 0.0


def test_observe_embedding_records_by_provider_and_kind():
    labels = {"provider": "remote", "kind": "query"}
    before = _sample("search_embedding_request_seconds_count", labels)
    metrics.observe_embedding("remote", "query", 0.05)
    assert _sample("search_embedding_request_seconds_count", labels) == before + 1
    assert _sample("search_embedding_request_seconds_sum", labels) >= 0.05


def test_embedding_error_and_fallback_counters():
    err = {"provider": "remote", "reason": "timeout"}
    fb = {"reason": "timeout"}
    e0 = _sample("search_embedding_errors_total", err)
    f0 = _sample("search_semantic_fallback_total", fb)
    metrics.count_embedding_error("remote", "timeout")
    metrics.count_semantic_fallback("timeout")
    assert _sample("search_embedding_errors_total", err) == e0 + 1
    assert _sample("search_semantic_fallback_total", fb) == f0 + 1


def test_set_parity_publishes_both_gauges():
    metrics.set_parity(False, 0.9998)
    assert _sample("search_embedding_parity_ok") == 0
    assert _sample("search_embedding_parity_min_cosine") == pytest.approx(0.9998)
    metrics.set_parity(True, 0.99995)
    assert _sample("search_embedding_parity_ok") == 1


class TestSearchReadyLatency:
    def test_observes_seconds_since_transcript_saved(self):
        now = datetime(2026, 1, 1, tzinfo=UTC)
        before_n = _sample("search_ready_latency_seconds_count")
        before_s = _sample("search_ready_latency_seconds_sum")
        index_retry.record_search_ready(now - timedelta(seconds=12), now=now)
        assert _sample("search_ready_latency_seconds_count") == before_n + 1
        assert _sample("search_ready_latency_seconds_sum") == pytest.approx(before_s + 12)

    def test_naive_timestamp_is_treated_as_utc(self):
        now = datetime(2026, 1, 1, tzinfo=UTC)
        before = _sample("search_ready_latency_seconds_count")
        index_retry.record_search_ready(datetime(2025, 12, 31, 23, 59, 50), now=now)
        assert _sample("search_ready_latency_seconds_count") == before + 1

    @pytest.mark.parametrize(
        "age",
        [None, timedelta(seconds=-5), timedelta(days=3)],
        ids=["unknown", "future", "manual-reindex"],
    )
    def test_skips_values_that_are_not_time_until_searchable(self, age):
        now = datetime(2026, 1, 1, tzinfo=UTC)
        before = _sample("search_ready_latency_seconds_count")
        index_retry.record_search_ready(None if age is None else now - age, now=now)
        assert _sample("search_ready_latency_seconds_count") == before


def test_semantic_highlight_skip_counter():
    labels = {"reason": "timeout"}
    before = _sample("search_semantic_highlight_skipped_total", labels)
    metrics.count_semantic_highlight_skipped("timeout")
    assert _sample("search_semantic_highlight_skipped_total", labels) == before + 1
