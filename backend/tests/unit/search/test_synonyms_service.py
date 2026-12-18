"""Applying synonyms (#1076 SQ-L): write the file, reload the analyzer, then save; undo on failure."""

import json
import stat
from types import SimpleNamespace

import pytest
from opensearchpy.exceptions import OpenSearchException
from sqlalchemy.orm import Session

import app.core.constants.search as search_constants
from app.services.search import synonym_analysis
from app.services.search import synonyms
from app.services.search.synonym_rules import PLACEHOLDER_RULE
from app.services.search.synonym_rules import SynonymRuleError

ANALYZER = synonym_analysis.SYNONYM_SEARCH_ANALYZER


class _Client:
    """Records the refresh call; answers like the Refresh Search Analyzer API."""

    def __init__(self, *, refreshed=(ANALYZER,), failed=0, error=None):
        self.calls: list[tuple[str, str]] = []
        self._body = {
            "_shards": {"total": 1, "successful": 1 - failed, "failed": failed},
            "successful_refresh_details": [
                {"index": "transcript_chunks_v6_0001", "refreshed_analyzers": list(refreshed)}
            ],
        }
        self._error = error
        self.transport = SimpleNamespace(perform_request=self._perform)
        self.cleared: list[str] = []
        self.clear_error: Exception | None = None
        self.indices = SimpleNamespace(clear_cache=self._clear_cache)

    def _perform(self, method, path):
        self.calls.append((method, path))
        if self._error:
            raise self._error
        return self._body

    def _clear_cache(self, *, index, request):
        assert request is True
        if self.clear_error:
            raise self.clear_error
        self.cleared.append(index)


@pytest.fixture
def saved(monkeypatch):
    store: dict[str, str] = {}
    monkeypatch.setattr(synonyms, "get_setting", lambda db, key, default=None: store.get(key))
    monkeypatch.setattr(
        synonyms, "set_setting", lambda db, key, value, description=None: store.update({key: value})
    )
    monkeypatch.setattr(
        synonyms.topology, "live_indices", lambda client: ("transcript_chunks_v6_0001",)
    )
    return store


def _file(tmp_path):
    return tmp_path / search_constants.SEARCH_SYNONYMS_FILE_NAME


def test_apply_writes_the_file_reloads_the_live_index_and_saves(tmp_path, saved):
    client = _Client()
    state = synonyms.apply_state(
        client, enabled=True, rules=["Car, auto"], db=Session(), directory=tmp_path
    )
    assert state.active
    assert _file(tmp_path).read_text().splitlines() == [PLACEHOLDER_RULE, "Car, auto"]
    assert client.calls == [
        ("POST", "/_plugins/_refresh_search_analyzers/transcript_chunks_v6_0001")
    ]
    assert json.loads(saved[search_constants.SEARCH_SYNONYMS_SETTING_KEY]) == {
        "enabled": True,
        "rules": ["Car, auto"],
    }
    assert stat.S_IMODE(_file(tmp_path).stat().st_mode) == 0o644
    assert [p.name for p in tmp_path.iterdir()] == [search_constants.SEARCH_SYNONYMS_FILE_NAME]


def test_turning_synonyms_off_keeps_the_rules_but_writes_only_the_placeholder(tmp_path, saved):
    synonyms.apply_state(_Client(), enabled=False, rules=["a, b"], db=Session(), directory=tmp_path)
    assert _file(tmp_path).read_text().strip() == PLACEHOLDER_RULE
    assert not synonyms.load_state(Session()).active
    assert synonyms.load_state(Session()).rules == ("a, b",)


def test_an_invalid_rule_touches_nothing(tmp_path, saved):
    client = _Client()
    with pytest.raises(SynonymRuleError):
        synonyms.apply_state(
            client, enabled=True, rules=["lonely"], db=Session(), directory=tmp_path
        )
    assert not _file(tmp_path).exists()
    assert client.calls == []
    assert saved == {}


def test_a_failed_reload_restores_the_previous_file_and_saves_nothing(tmp_path, saved):
    _file(tmp_path).write_text("old, older\n")
    with pytest.raises(synonyms.SynonymsUnavailableError) as err:
        synonyms.apply_state(
            _Client(error=OpenSearchException("down")),
            enabled=True,
            rules=["a, b"],
            db=Session(),
            directory=tmp_path,
        )
    assert err.value.code == synonyms.KEY_REFRESH_FAILED
    assert _file(tmp_path).read_text() == "old, older\n"
    assert saved == {}


def test_an_index_without_the_synonym_analyzer_asks_for_the_rebuild(tmp_path, saved):
    with pytest.raises(synonyms.SynonymsUnavailableError) as err:
        synonyms.apply_state(
            _Client(refreshed=()), enabled=True, rules=["a, b"], db=Session(), directory=tmp_path
        )
    assert err.value.code == synonyms.KEY_NEEDS_REBUILD
    assert saved == {}


def test_shard_failures_in_the_reload_are_an_error(tmp_path, saved):
    with pytest.raises(synonyms.SynonymsUnavailableError) as err:
        synonyms.apply_state(
            _Client(failed=1), enabled=True, rules=["a, b"], db=Session(), directory=tmp_path
        )
    assert err.value.code == synonyms.KEY_REFRESH_FAILED


def test_a_missing_shared_directory_is_reported_not_created(tmp_path, saved):
    with pytest.raises(synonyms.SynonymsUnavailableError) as err:
        synonyms.apply_state(
            _Client(), enabled=True, rules=["a, b"], db=Session(), directory=tmp_path / "absent"
        )
    assert err.value.code == synonyms.KEY_FILE_UNAVAILABLE
    assert not (tmp_path / "absent").exists()


def test_a_managed_domain_cannot_apply_synonyms(tmp_path, saved, monkeypatch):
    monkeypatch.setattr(synonym_analysis.settings, "OPENSEARCH_AUTH", "sigv4")
    with pytest.raises(synonyms.SynonymsUnavailableError) as err:
        synonyms.apply_state(
            _Client(), enabled=True, rules=["a, b"], db=Session(), directory=tmp_path
        )
    assert err.value.code == synonyms.KEY_UNSUPPORTED


def test_ensure_creates_the_placeholder_file_once_and_never_overwrites(tmp_path):
    synonyms.ensure_synonym_file(tmp_path)
    assert _file(tmp_path).read_text().strip() == PLACEHOLDER_RULE
    _file(tmp_path).write_text("kept, rule\n")
    synonyms.ensure_synonym_file(tmp_path)
    assert _file(tmp_path).read_text() == "kept, rule\n"


def test_ensure_skips_a_process_without_the_shared_directory(tmp_path):
    synonyms.ensure_synonym_file(tmp_path / "absent")
    assert not (tmp_path / "absent").exists()


@pytest.mark.parametrize(
    "raw", ["not json", '{"enabled": true}', '{"enabled": true, "rules": [1]}']
)
def test_an_unreadable_saved_value_reads_as_off(raw):
    assert synonyms._parse_state(raw) == synonyms.SynonymState()


def test_no_opensearch_client_is_a_reload_failure_that_undoes_the_file(tmp_path, saved):
    with pytest.raises(synonyms.SynonymsUnavailableError) as err:
        synonyms.apply_state(None, enabled=True, rules=["a, b"], db=Session(), directory=tmp_path)
    assert err.value.code == synonyms.KEY_REFRESH_FAILED
    assert _file(tmp_path).read_text().strip() == PLACEHOLDER_RULE


def test_every_vector_spaces_live_index_reloads_the_instance_wide_rules(
    tmp_path, saved, monkeypatch
):
    monkeypatch.setattr(
        synonyms.topology,
        "live_indices",
        lambda client: ("transcript_chunks_v6_0001", "transcript_chunks__mpnet-768_0001"),
    )
    client = _Client()

    synonyms.apply_state(
        client, enabled=True, rules=["Car, auto"], db=Session(), directory=tmp_path
    )

    assert [path for _, path in client.calls] == [
        "/_plugins/_refresh_search_analyzers/transcript_chunks_v6_0001",
        "/_plugins/_refresh_search_analyzers/transcript_chunks__mpnet-768_0001",
    ]


def test_a_space_whose_live_index_has_no_synonym_analyzer_needs_its_rebuild(
    tmp_path, saved, monkeypatch
):
    monkeypatch.setattr(
        synonyms.topology,
        "live_indices",
        lambda client: ("transcript_chunks__mpnet-768_0001",),
    )

    with pytest.raises(synonyms.SynonymsUnavailableError) as err:
        synonyms.apply_state(
            _Client(refreshed=()), enabled=True, rules=["a, b"], db=Session(), directory=tmp_path
        )

    assert err.value.code == synonyms.KEY_NEEDS_REBUILD


def test_a_reload_clears_the_request_cache_of_every_index_it_reloaded(tmp_path, saved):
    """A cached count keeps the old rules until the reader changes; an analyzer reload does
    not change it (``integration/test_synonyms_refresh_opensearch.py`` measured the stale 0)."""
    client = _Client()

    synonyms.apply_state(
        client, enabled=True, rules=["Car, auto"], db=Session(), directory=tmp_path
    )

    assert client.cleared == ["transcript_chunks_v6_0001"]


def test_a_failed_cache_clear_is_a_reload_failure_that_undoes_the_file(tmp_path, saved):
    client = _Client()
    client.clear_error = OpenSearchException("cache clear refused")

    with pytest.raises(synonyms.SynonymsUnavailableError) as err:
        synonyms.apply_state(
            client, enabled=True, rules=["Car, auto"], db=Session(), directory=tmp_path
        )

    assert err.value.code == synonyms.KEY_REFRESH_FAILED
    assert _file(tmp_path).read_text().splitlines() == [PLACEHOLDER_RULE]
    assert search_constants.SEARCH_SYNONYMS_SETTING_KEY not in saved
