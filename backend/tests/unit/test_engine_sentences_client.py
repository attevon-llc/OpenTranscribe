"""Search chunking's sentences come from the engine, through one client and one splitter module.

``engine_client.text.sentences`` builds the ``Text.Sentences`` request and reads the ranges back;
``search.sentence_splitter.split_into_sentences`` cuts the text by them. That the engine splits
where NLTK does is held by the Rust goldens; these tests hold the Python side: what is sent,
what is done with the reply, and that nothing stands in when the engine cannot answer.
"""

from __future__ import annotations

import pytest

from app.engine_client import errors
from app.engine_client import text as engine_text
from app.services.search import sentence_splitter
from tests.fixtures.fake_text_engine import FakeTextEngine
from tests.fixtures.fake_text_engine import install_fake_text_engine
from tests.fixtures.fake_text_engine import install_no_engine

pytestmark = pytest.mark.unit


def test_the_request_carries_the_language_and_an_unknown_one_is_empty(fake_text_engine):
    engine_text.sentences(["A. B."], "de", priority=engine_text.BULK, timeout_s=5.0)
    engine_text.sentences(["A. B."], None, priority=engine_text.BULK, timeout_s=5.0)

    languages = [request.language for request, _ in fake_text_engine.sentences_requests]
    assert languages == ["de", ""]


def test_more_than_the_texts_bound_is_sent_in_several_calls_and_comes_back_in_order(
    fake_text_engine,
):
    texts = [f"Text {i}. Again." for i in range(engine_text.MAX_TEXTS + 6)]

    result = engine_text.sentences(texts, "en", priority=engine_text.BULK, timeout_s=5.0)

    assert [len(r.texts) for r, _ in fake_text_engine.sentences_requests] == [64, 6]
    assert [item[0] for item in result.items] == [(0, len(f"Text {i}.")) for i in range(70)]
    assert result.revision == "fake-punkt"


def test_a_text_over_the_document_bound_is_refused_before_it_is_sent(fake_text_engine):
    too_long = "a" * (engine_text.MAX_DOCUMENT_CODE_POINTS + 1)

    with pytest.raises(ValueError, match="exceeds"):
        engine_text.sentences([too_long], "en", priority=engine_text.BULK, timeout_s=5.0)

    assert fake_text_engine.sentences_requests == []


def test_a_reply_that_does_not_line_up_with_the_request_is_an_error(monkeypatch):
    class Short(FakeTextEngine):
        def sentences(self, request, *, timeout_s):
            reply = super().sentences(request, timeout_s=timeout_s)
            del reply.items[0]
            return reply

    install_fake_text_engine(monkeypatch, Short())

    with pytest.raises(errors.EngineError, match="answered 1 items for 2 texts"):
        engine_text.sentences(["A.", "B."], "en", priority=engine_text.BULK, timeout_s=5.0)


def test_no_engine_means_unavailable_and_no_substitute_splitter(monkeypatch):
    install_no_engine(monkeypatch)

    with pytest.raises(engine_text.TextUnavailableError):
        sentence_splitter.split_into_sentences("One. Two.", "en")


def test_an_engine_without_the_role_is_unavailable(monkeypatch):
    install_fake_text_engine(monkeypatch, FakeTextEngine(features={"text.pii"}))

    with pytest.raises(engine_text.TextUnavailableError, match="text.sentences"):
        sentence_splitter.split_into_sentences("One. Two.", "en")


def test_an_engine_failure_reaches_the_caller(monkeypatch):
    def broken(_text: str) -> list[tuple[int, int]]:
        raise RuntimeError("splitter exploded")

    install_fake_text_engine(monkeypatch, FakeTextEngine(splitter=broken))

    with pytest.raises(errors.EngineError):
        sentence_splitter.split_into_sentences("One. Two.", "en")


def test_the_text_is_cut_by_the_ranges_the_engine_returns(fake_text_engine):
    fake_text_engine.splitter = lambda text: [(0, 5), (6, len(text))]

    assert sentence_splitter.split_into_sentences("Hello world today", "en") == [
        "Hello",
        "world today",
    ]


def test_blank_text_is_not_sent(fake_text_engine):
    assert sentence_splitter.split_into_sentences("", "en") == []
    assert sentence_splitter.split_into_sentences("  \n\t", "en") == []

    assert fake_text_engine.sentences_requests == []


def test_an_unknown_language_is_not_coerced_to_english(fake_text_engine):
    sentence_splitter.split_into_sentences("团队发布了产品。", None)

    assert fake_text_engine.sentences_requests[0][0].language == ""


def test_a_text_over_the_bound_is_cut_between_words_and_loses_nothing(
    fake_text_engine, monkeypatch
):
    monkeypatch.setattr(engine_text, "MAX_DOCUMENT_CODE_POINTS", 40)
    monkeypatch.setattr(sentence_splitter, "_WINDOW_SLACK", 15)
    fake_text_engine.splitter = lambda text: [(0, len(text))]
    text = " ".join(f"word{i:02d}" for i in range(30))

    pieces = sentence_splitter.split_into_sentences(text, "en")

    assert len(pieces) > 1
    assert "".join(pieces) == text
    assert all(len(p) <= 40 for p in pieces)
    assert all(p.endswith(" ") for p in pieces[:-1]), "a cut fell inside a word"
