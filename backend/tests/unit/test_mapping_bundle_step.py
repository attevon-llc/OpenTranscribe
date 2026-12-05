"""The #1076 mapping bundle (additive step 5): one schema change for every later slice.

Pinned here: what the step adds, that the analysis its fields name is defined in the same body,
that the language set is the single constant, that the in-place walk never tries to apply it to
an open index (analysis cannot change there), and that ``backfill_pending`` reads the stamp.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

import app.services.search.index_admin as admin
import app.services.search.index_schema as schema
from app.services.search import chunk_index_topology as topology
from app.services.search import index_health
from app.services.search.derived_fields import DERIVED_FIELDS_PIPELINE_ID
from app.services.search.language_fields import LANGUAGE_ANALYZERS
from app.services.search.language_fields import SEARCH_LANGUAGE_FIELDS
from app.services.search.language_fields import content_field

# Built-in analyzers need no entry in the index's analysis settings.
_BUILTIN = {"standard", "arabic", "german", "spanish", "french", "italian", "dutch"}
_BUILTIN |= {"portuguese", "russian", "cjk"}


def _step5() -> schema.AdditiveMappingStep:
    return next(s for s in schema.ADDITIVE_MAPPING_STEPS if s.version == 5)


def _properties() -> dict[str, Any]:
    properties: dict[str, Any] = schema.TRANSCRIPT_CHUNKS_INDEX_BODY["mappings"]["properties"]
    return properties


def test_step_five_is_a_rebuild_only_step():
    step = _step5()
    assert step.needs_rebuild
    assert step.analysis, "a step with new analyzers must carry them"
    assert schema.REBUILD_STEP_VERSION == 5
    assert schema._ADDITIVE_VERSION == 5


def test_the_bundle_adds_every_field_the_later_slices_need():
    props = _properties()
    assert props["content"]["fields"]["trigram"] == {"type": "text", "analyzer": "trigram"}
    assert props["content"]["fields"]["syn"]["type"] == "text"
    assert props["title"]["fields"]["sayt"] == {"type": "search_as_you_type"}
    assert props["speaker"]["fields"]["sayt"] == {"type": "search_as_you_type"}
    assert props["embedding_space"] == {"type": "keyword"}
    for lang in SEARCH_LANGUAGE_FIELDS:
        assert props[content_field(lang)] == {"type": "text", "analyzer": LANGUAGE_ANALYZERS[lang]}


def test_merging_keeps_the_fields_the_base_already_defined():
    props = _properties()
    assert props["content"]["analyzer"] == "transcript"
    assert props["content"]["fields"]["exact"] == {"type": "text", "analyzer": "standard"}
    assert props["title"]["fields"]["keyword"] == {"type": "keyword"}
    assert props["speaker"]["type"] == "keyword"
    assert props["speaker"]["eager_global_ordinals"] is True


def _analyzers_named(node: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if key in {"analyzer", "search_analyzer"} and isinstance(value, str):
                found.add(value)
            found |= _analyzers_named(value)
    return found


def test_every_analyzer_a_field_names_is_defined_or_built_in():
    defined = set(schema.TRANSCRIPT_CHUNKS_INDEX_BODY["settings"]["analysis"]["analyzer"])
    named = _analyzers_named(_properties())
    assert named, "no analyzers named: the check below would be vacuous"
    assert named <= defined | _BUILTIN, sorted(named - defined - _BUILTIN)


def test_the_trigram_analyzer_does_not_stem_and_the_old_analyzer_is_untouched():
    analysis = schema.TRANSCRIPT_CHUNKS_INDEX_BODY["settings"]["analysis"]
    trigram = analysis["analyzer"]["trigram"]
    assert trigram["filter"] == ["lowercase", "trigram_shingle"]
    assert analysis["filter"]["trigram_shingle"]["min_shingle_size"] == 2
    assert analysis["filter"]["trigram_shingle"]["max_shingle_size"] == 3
    assert "english_snowball" not in trigram["filter"]
    assert "english_snowball" in analysis["analyzer"]["transcript"]["filter"]


def test_the_index_names_the_derived_fields_pipeline_as_its_final_pipeline():
    index = schema.TRANSCRIPT_CHUNKS_INDEX_BODY["settings"]["index"]
    assert index["final_pipeline"] == DERIVED_FIELDS_PIPELINE_ID
    assert "default_pipeline" not in index


def test_no_language_field_is_a_multi_field_of_content():
    """Every document would be analysed by every language analyzer otherwise."""
    assert not set(_properties()["content"]["fields"]) & {
        content_field(lang) for lang in SEARCH_LANGUAGE_FIELDS
    }


INDEX = "transcript_chunks_v6_0001"


class _FakeIndices:
    """Keeps the mapping a ``put_mapping`` produced, as the cluster would."""

    def __init__(self, meta: dict[str, Any]) -> None:
        self.meta = dict(meta)
        self.properties: dict[str, Any] = {}

    def get_mapping(self, index: str) -> dict[str, Any]:
        return {INDEX: {"mappings": {"_meta": self.meta, "properties": self.properties}}}

    def put_mapping(self, index: str, body: dict[str, Any]) -> None:
        self.properties.update(body.get("properties", {}))
        if "_meta" in body:
            self.meta = dict(body["_meta"])


def _client(meta: dict[str, Any]) -> MagicMock:
    return MagicMock(indices=_FakeIndices(meta))


def test_the_in_place_walk_never_puts_the_rebuild_step():
    client = _client({"version": schema._INDEX_VERSION, "additive_version": 4})
    with patch.object(admin._client, "opensearch_client", client):
        admin._apply_pending_additive_steps(INDEX)
    assert client.indices.properties == {}
    assert client.indices.meta["additive_version"] == 4


def test_the_walk_stops_before_the_rebuild_step_and_stamps_only_what_it_applied():
    client = _client({"version": schema._INDEX_VERSION, "additive_version": 2})
    with patch.object(admin._client, "opensearch_client", client):
        admin._apply_pending_additive_steps(INDEX)
    assert client.indices.meta["additive_version"] == 4
    assert "embedding_space" not in client.indices.properties
    assert "availability" in client.indices.properties


@pytest.mark.parametrize(("stamp", "pending"), [(0, True), (4, True), (5, False)])
def test_backfill_pending_reads_the_live_indexs_own_stamp(
    monkeypatch: pytest.MonkeyPatch, stamp: int, pending: bool
):
    monkeypatch.setattr(topology, "live_index", lambda client=None: "transcript_chunks_v6_0001")
    monkeypatch.setattr(
        topology, "index_meta", lambda index, client=None: {"additive_version": stamp}
    )
    assert index_health.backfill_pending() is pending


def test_backfill_is_not_pending_without_a_live_versioned_index(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(topology, "live_index", lambda client=None: None)
    assert index_health.backfill_pending() is False


def test_a_fresh_index_is_stamped_at_the_rebuild_step():
    meta = schema.TRANSCRIPT_CHUNKS_INDEX_BODY["mappings"]["_meta"]
    assert meta["additive_version"] >= schema.REBUILD_STEP_VERSION
