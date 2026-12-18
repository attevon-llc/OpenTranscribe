"""The Python callers of the engine's lexical tools (``Text.Stem``, ``Stopwords``, ``WordTokens``).

NLTK's stopword lists, Snowball stemmers and ``word_tokenize`` run in the engine; these tests
hold what each caller does with the answers: what it asks for, what it caches, and what it
does when the engine cannot answer. That the engine's answers equal NLTK's is the Rust goldens'
job (``engine/crates/ot-engine-text/tests/lexical_goldens.rs``).
"""

from __future__ import annotations

import pytest

from app.engine_client import text as engine_text
from app.services.ingest_artifacts import textrank
from app.services.search import highlighting
from app.services.summaries import text_preprocessing
from tests.fixtures.fake_text_engine import FakeTextEngine
from tests.fixtures.fake_text_engine import install_no_engine

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _fresh_caches():
    """The callers keep process-wide caches; one test's answers must not reach the next."""
    text_preprocessing._get_stopwords.cache_clear()
    for cache in (highlighting._stem_cache, textrank._stem_cache, textrank._stopword_cache):
        cache.clear()
    yield
    text_preprocessing._get_stopwords.cache_clear()
    for cache in (highlighting._stem_cache, textrank._stem_cache, textrank._stopword_cache):
        cache.clear()


# ---- topic preprocessing ------------------------------------------------------------------


def test_topic_preprocessing_filters_the_engines_tokens_by_the_engines_stopwords(
    fake_text_engine: FakeTextEngine,
):
    result = text_preprocessing.preprocess_for_topics(
        "SPEAKER_01: We should raise pricing by ten percent, um, next quarter."
    )

    assert result == "raise pricing ten percent next quarter"
    assert len(fake_text_engine.word_tokens_requests) == 1
    assert "SPEAKER_01" not in fake_text_engine.word_tokens_requests[0][0].texts[0]


def test_the_stopword_list_is_fetched_once_per_process(fake_text_engine: FakeTextEngine):
    text_preprocessing.preprocess_for_topics("the budget review")
    text_preprocessing.preprocess_for_topics("the budget review again")

    assert len(fake_text_engine.stopwords_requests) == 1


def test_topic_preprocessing_without_an_engine_raises_rather_than_degrading(monkeypatch):
    """Dropping stopwords or tokenizing by regex would feed the LLM different text silently."""
    install_no_engine(monkeypatch)

    with pytest.raises(engine_text.TextUnavailableError):
        text_preprocessing.preprocess_for_topics("raise pricing next quarter")


# ---- ingest artifacts -----------------------------------------------------------------------


def test_stems_are_asked_for_once_per_distinct_word(fake_text_engine: FakeTextEngine):
    first = textrank.tokenize("budgets budgets meetings", "en")
    textrank.tokenize("budgets meetings agenda", "en")

    assert first == ["budget", "budget", "meeting"]
    requested = [list(r.words) for r, _ in fake_text_engine.stem_requests]
    assert requested == [["budgets", "meetings"], ["agenda"]]
    assert {r.language for r, _ in fake_text_engine.stem_requests} == {"english"}


def test_a_language_without_a_stemmer_never_asks_the_engine_to_stem(
    fake_text_engine: FakeTextEngine,
):
    textrank.tokenize("שלום עולם", "he", stem=True)

    assert fake_text_engine.stem_requests == []


# ---- search highlighting --------------------------------------------------------------------


def test_query_stems_are_primed_in_one_call(fake_text_engine: FakeTextEngine):
    ctx = highlighting.QueryHighlightContext.from_query("hablando presupuesto", "es")

    assert ctx.query_stems == ["habl", "presupuest"]
    assert len(fake_text_engine.stem_requests) == 1
    assert fake_text_engine.stem_requests[0][0].language == "spanish"


def test_a_snippet_is_stemmed_with_one_call_for_all_its_unseen_words(
    fake_text_engine: FakeTextEngine,
):
    ctx = highlighting.QueryHighlightContext.from_query("running", "en")
    before = len(fake_text_engine.stem_requests)

    marked = highlighting._add_semantic_highlights(
        "we kept running the meeting and the meetings", "running", set(), ctx
    )

    assert len(fake_text_engine.stem_requests) == before + 1
    assert "<mark" in marked


def test_highlighting_degrades_to_whole_words_when_the_engine_cannot_stem(monkeypatch, caplog):
    """A cosmetic highlight must not fail a search; the warning says why it got coarser."""
    install_no_engine(monkeypatch)

    patterns = highlighting.build_word_patterns("running", "en")

    word, _, stem_pattern = patterns[0]
    assert word == "running"
    assert stem_pattern.pattern.startswith(r"\brunning")
    assert "stemming unavailable" in caplog.text
    assert highlighting._stem_cache == {}, "a failed answer must not be cached"
