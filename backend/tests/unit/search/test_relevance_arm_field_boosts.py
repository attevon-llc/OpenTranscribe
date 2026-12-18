"""SQ-R arm 1: the title and speaker field boosts of the Search page's BM25 leg (#1076).

Each knob is env-only and defaults to the historical weight, so a body built with every knob at
its default is the body the SQ-Q fixture (``test_plain_query_body_unchanged``) pins. These tests
prove the other half: the body changes when, and only when, a knob is moved, and chat retrieval,
which shares ``_get_search_fields``, does not move with it.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.config import settings
from app.services.search import query_building
from app.services.search.collapse_bodies import _build_collapsed_bm25_body

pytestmark = pytest.mark.unit

_HISTORICAL = ["content.exact^3", "title^2", "speaker^3"]


def _bm25_fields(body: dict[str, Any]) -> list[str]:
    clauses = body["query"]["bool"]["must"][0]["bool"]["should"]
    fields: list[str] = clauses[0]["multi_match"]["fields"]
    return fields


def _body(**kwargs: Any) -> dict[str, Any]:
    return _build_collapsed_bm25_body("budget", [], 1, 20, kwargs.pop("speaker_filter", False))


def test_defaults_are_the_historical_weights() -> None:
    assert _bm25_fields(_body()) == _HISTORICAL


def test_title_boost_changes_only_the_title_weight(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "SEARCH_BOOST_TITLE", 4.0)
    assert _bm25_fields(_body()) == ["content.exact^3", "title^4", "speaker^3"]


def test_speaker_boost_changes_only_the_speaker_weight(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "SEARCH_BOOST_SPEAKER", 1.0)
    assert _bm25_fields(_body()) == ["content.exact^3", "title^2", "speaker^1"]


def test_a_fractional_boost_is_written_without_trailing_zeros(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "SEARCH_BOOST_TITLE", 2.5)
    assert "title^2.5" in _bm25_fields(_body())


def test_the_speaker_filter_still_drops_the_speaker_field(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "SEARCH_BOOST_SPEAKER", 1.0)
    assert _bm25_fields(_body(speaker_filter=True)) == ["content.exact^3", "title^2"]


def test_the_default_body_is_unchanged_by_the_boost_plumbing() -> None:
    plain = json.dumps(_body(), sort_keys=True)
    assert "title^2" in plain and "speaker^3" in plain
    assert "title^2.0" not in plain


def test_chat_retrieval_fields_do_not_follow_the_search_page_boosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "SEARCH_BOOST_TITLE", 6.0)
    monkeypatch.setattr(settings, "SEARCH_BOOST_SPEAKER", 1.0)
    assert query_building._get_search_fields(False, use_exact=True) == _HISTORICAL


@pytest.mark.parametrize("name", ["SEARCH_BOOST_TITLE", "SEARCH_BOOST_SPEAKER"])
@pytest.mark.parametrize("value", [0, -1])
def test_a_non_positive_boost_is_refused(name: str, value: float) -> None:
    with pytest.raises(ValidationError, match=name):
        Settings(**{name: value})
