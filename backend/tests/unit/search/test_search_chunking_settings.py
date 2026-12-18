"""Chunk size and overlap resolve from the admin settings, never from the environment (#566)."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import patch

import pytest

import app.core.constants.search as search_constants
from app.core.config import Settings
from app.services.search import chunking_settings
from app.services.search.chunking_settings import ChunkParams
from app.services.search.chunking_settings import resolve_chunk_params
from app.services.search.chunking_settings import validate_chunk_params


@contextmanager
def _stored(target, overlap):
    values = {
        search_constants.SEARCH_CHUNK_TARGET_WORDS_KEY: target,
        search_constants.SEARCH_CHUNK_OVERLAP_WORDS_KEY: overlap,
    }

    def fake_get_setting_int(_db, key, default=0):
        value = values[key]
        return default if value is None else value

    with (
        patch("app.db.session_utils.session_scope") as scope,
        patch("app.services.system.system_settings_service.get_setting_int", fake_get_setting_int),
    ):
        scope.return_value.__enter__.return_value = object()
        yield


def test_unset_settings_resolve_to_the_coded_defaults():
    with _stored(None, None):
        assert resolve_chunk_params() == ChunkParams(200, 40)


def test_stored_settings_are_used():
    with _stored(350, 70):
        assert resolve_chunk_params() == ChunkParams(350, 70)


@pytest.mark.parametrize("pair", [(10, 5), (5000, 40), (100, 100), (200, -1), (200, 500)])
def test_an_unusable_stored_pair_falls_back_to_the_defaults(pair):
    with _stored(*pair):
        assert resolve_chunk_params() == ChunkParams(200, 40)


def test_validation_names_the_rule_that_fails():
    assert validate_chunk_params(200, 40) is None
    assert "target" in (validate_chunk_params(10, 0) or "")
    assert "overlap must be between" in (validate_chunk_params(200, 999) or "")
    assert "smaller" in (validate_chunk_params(60, 60) or "")


def test_the_defaults_are_inside_their_own_ranges():
    assert (
        validate_chunk_params(
            search_constants.DEFAULT_SEARCH_CHUNK_TARGET_WORDS,
            search_constants.DEFAULT_SEARCH_CHUNK_OVERLAP_WORDS,
        )
        is None
    )


def test_the_environment_no_longer_carries_the_chunk_size(monkeypatch):
    monkeypatch.setenv("SEARCH_CHUNK_TARGET_WORDS", "999")
    assert not hasattr(Settings(), "SEARCH_CHUNK_TARGET_WORDS")
    assert not hasattr(Settings(), "SEARCH_CHUNK_OVERLAP_WORDS")
    with _stored(None, None):
        assert chunking_settings.resolve_chunk_params().target_words == 200
