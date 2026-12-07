"""Semantic passage marks: the sentence of a semantic hit most similar to the query (#1076 SQ-H).

The pick runs on the unmasked snippet inside the deployment and is applied as a
``<mark class="semantic">`` around that sentence BEFORE ``mask_snippets`` runs, so whatever the
viewer's redaction policy masks is masked inside the mark too. A slow or failing provider only
costs the marks, never the page.
"""

from __future__ import annotations

import dataclasses
import threading
import time
from collections.abc import Sequence

import pytest

from app.core.redaction_config import EffectiveRedactionConfig
from app.services.embeddings.types import EmbeddingProviderError
from app.services.search import semantic_highlight
from app.services.search.highlighting import _apply_semantic_highlights
from app.services.search.search_types import SearchHit
from app.services.search.search_types import SearchOccurrence
from app.services.search.snippet_redaction import mask_snippets
from tests.fixtures.space_handles import original_space

pytestmark = pytest.mark.usefixtures("fake_text_engine")

QUERY = "money problems"
SNIPPET = "We met on Tuesday. The budget was cut. Lunch followed."
MARKED = 'We met on Tuesday. <mark class="semantic">The budget was cut.</mark> Lunch followed.'


class _Provider:
    """Sentences about the budget point at the query; everything else is orthogonal."""

    server_side = False

    def __init__(self, error: Exception | None = None) -> None:
        self.hold = False
        self.release = threading.Event()
        self.error = error
        self.batches: list[list[str]] = []

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.batches.append(list(texts))
        if self.hold:
            self.release.wait(timeout=2)
        if self.error:
            raise self.error
        return [[1.0, 0.0] if "budget" in t else [0.0, 1.0] for t in texts]


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> _Provider:
    fake = _Provider()
    monkeypatch.setattr(semantic_highlight, "query_vector", lambda _q, _space: [1.0, 0.0])
    return fake


def _space(provider: object):
    return original_space(provider)


def _occ(snippet: str, *, keyword: bool = False) -> SearchOccurrence:
    return SearchOccurrence(
        snippet=snippet,
        speaker="",
        start_time=0.0,
        end_time=1.0,
        chunk_index=0,
        score=1.0,
        has_keyword_match=keyword,
    )


def _hit(*occurrences: SearchOccurrence) -> SearchHit:
    return SearchHit(
        file_uuid="f",
        file_id=1,
        title="t",
        speakers=[],
        tags=[],
        upload_time="",
        language="en",
        occurrences=list(occurrences),
    )


def test_marks_the_most_similar_sentence_of_a_semantic_occurrence_only(provider: _Provider) -> None:
    semantic, keyword = _occ(SNIPPET), _occ(SNIPPET, keyword=True)
    marked = semantic_highlight.mark_semantic_sentences(
        [_hit(semantic, keyword)], QUERY, _space(provider)
    )
    assert semantic.snippet == MARKED
    assert keyword.snippet == SNIPPET
    assert marked == {id(semantic)}
    assert provider.batches == [["We met on Tuesday.", "The budget was cut.", "Lunch followed."]]


def test_a_one_sentence_snippet_is_left_alone(provider: _Provider) -> None:
    only = _occ("The budget was cut.")
    assert (
        semantic_highlight.mark_semantic_sentences([_hit(only)], QUERY, _space(provider)) == set()
    )
    assert only.snippet == "The budget was cut."


def test_entities_are_decoded_for_the_embedding_and_kept_in_the_snippet(
    provider: _Provider,
) -> None:
    occ = _occ("It&#x27;s Tuesday. The budget &amp; plan. Done.")
    semantic_highlight.mark_semantic_sentences([_hit(occ)], QUERY, _space(provider))
    assert provider.batches[0][:2] == ["It's Tuesday.", "The budget & plan."]
    assert occ.snippet == (
        'It&#x27;s Tuesday. <mark class="semantic">The budget &amp; plan.</mark> Done.'
    )


def test_a_slow_provider_costs_the_marks_not_the_page(
    provider: _Provider, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider.hold = True
    skipped: list[str] = []
    monkeypatch.setattr(
        semantic_highlight.telemetry, "count_semantic_highlight_skipped", skipped.append
    )
    occ = _occ(SNIPPET)
    started = time.perf_counter()
    try:
        marked = semantic_highlight.mark_semantic_sentences(
            [_hit(occ)], QUERY, _space(provider), budget_ms=20
        )
    finally:
        provider.release.set()
    assert time.perf_counter() - started < 1.5
    assert (marked, occ.snippet, skipped) == (set(), SNIPPET, ["timeout"])


def test_a_provider_error_skips_the_marks_and_does_not_raise(
    provider: _Provider, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider.error = EmbeddingProviderError("down", reason="unreachable")
    skipped: list[str] = []
    monkeypatch.setattr(
        semantic_highlight.telemetry, "count_semantic_highlight_skipped", skipped.append
    )
    occ = _occ(SNIPPET)
    assert semantic_highlight.mark_semantic_sentences([_hit(occ)], QUERY, _space(provider)) == set()
    assert (occ.snippet, skipped) == (SNIPPET, ["unreachable"])


def test_no_query_vector_means_no_marks_and_no_embedding(
    provider: _Provider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(semantic_highlight, "query_vector", lambda _q, _space: None)
    occ = _occ(SNIPPET)
    assert semantic_highlight.mark_semantic_sentences([_hit(occ)], QUERY, _space(provider)) == set()
    assert provider.batches == []


def test_a_page_embeds_at_most_the_sentence_cap(
    provider: _Provider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(semantic_highlight, "MAX_SENTENCES", 5)
    first, second = _occ(SNIPPET), _occ(SNIPPET)
    semantic_highlight.mark_semantic_sentences([_hit(first, second)], QUERY, _space(provider))
    assert len(provider.batches[0]) == 3  # whole occurrences only: the second would make 6 > 5
    assert first.snippet == MARKED
    assert second.snippet == SNIPPET  # its sentences did not fit under the cap


def test_apply_marks_sentences_and_skips_word_marks_on_them(provider: _Provider) -> None:
    occ = _occ("We met on Tuesday. The budget was cut. Lunch followed.")
    _apply_semantic_highlights([_hit(occ)], "budget", _space(provider))
    assert occ.snippet == MARKED
    assert occ.snippet.count("<mark") == 1


def test_a_marked_sentence_is_masked_by_the_viewers_policy(provider: _Provider) -> None:
    occ = _occ("We met on Tuesday. The damn budget was cut. Lunch followed.")
    semantic_highlight.mark_semantic_sentences([_hit(occ)], QUERY, _space(provider))
    assert '<mark class="semantic">' in occ.snippet
    cfg = dataclasses.replace(
        EffectiveRedactionConfig(enabled=True, enabled_categories={"profanity"})
    )
    (masked,) = mask_snippets([occ.snippet], cfg)
    assert "damn" not in masked
    assert masked.count("<mark") == masked.count("</mark>") == 1


def test_embedding_runs_off_the_request_thread_within_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    threads: list[str] = []

    class _Spy(_Provider):
        def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
            threads.append(threading.current_thread().name)
            return super().embed_documents(texts)

    monkeypatch.setattr(semantic_highlight, "query_vector", lambda _q, _space: [1.0, 0.0])
    semantic_highlight.mark_semantic_sentences([_hit(_occ(SNIPPET))], QUERY, _space(_Spy()))
    assert threads
    assert threads[0] != threading.current_thread().name


def test_sentences_are_embedded_by_the_tenants_space_not_a_global_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mine, other = _Provider(), _Provider()
    monkeypatch.setattr(semantic_highlight, "query_vector", lambda _q, _space: [1.0, 0.0])
    occ = _occ(SNIPPET)

    marked = semantic_highlight.mark_semantic_sentences([_hit(occ)], QUERY, _space(mine))

    assert marked == {id(occ)} and occ.snippet == MARKED
    assert (len(mine.batches), other.batches) == (1, [])


@pytest.mark.parametrize("space_kind", ["no_provider", "failed_check"])
def test_a_space_that_cannot_embed_gets_no_marks_and_embeds_nothing(
    monkeypatch: pytest.MonkeyPatch, space_kind: str
) -> None:
    provider = _Provider()
    monkeypatch.setattr(semantic_highlight, "query_vector", lambda _q, _space: [1.0, 0.0])
    space = (
        original_space(None)
        if space_kind == "no_provider"
        else original_space(provider, mismatch="not_served")
    )
    occ = _occ(SNIPPET)

    marked = semantic_highlight.mark_semantic_sentences([_hit(occ)], QUERY, space)

    assert (marked, occ.snippet, provider.batches) == (set(), SNIPPET, [])
