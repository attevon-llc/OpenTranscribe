"""The chunk index's synonym search analyzer (#1076 SQ-L): updatable, search-time only."""

import app.core.constants.search as search_constants
from app.services.search import synonym_analysis
from app.services.search.index_schema import TRANSCRIPT_CHUNKS_INDEX_BODY


def _analysis():
    return TRANSCRIPT_CHUNKS_INDEX_BODY["settings"]["analysis"]


def test_the_synonym_filter_is_an_updatable_graph_filter_over_the_shared_file():
    flt = _analysis()["filter"][synonym_analysis.SYNONYM_FILTER]
    assert flt["type"] == "synonym_graph"
    # `updateable` is what lets _refresh_search_analyzers reload it; the page also says an
    # updateable filter is legal only in a SEARCH analyzer.
    assert flt["updateable"] is True
    assert flt["synonyms_path"] == f"analysis/{search_constants.SEARCH_SYNONYMS_FILE_NAME}"
    assert flt["lenient"] is True


def test_the_synonym_analyzer_is_the_search_analyzer_of_content_syn_only():
    props = TRANSCRIPT_CHUNKS_INDEX_BODY["mappings"]["properties"]
    syn = props["content"]["fields"]["syn"]
    assert syn["search_analyzer"] == synonym_analysis.SYNONYM_SEARCH_ANALYZER
    # The INDEX analyzer has no synonym filter: existing documents are never re-analysed.
    assert syn["analyzer"] == "standard"
    chain = _analysis()["analyzer"][synonym_analysis.SYNONYM_SEARCH_ANALYZER]["filter"]
    assert chain == ["lowercase", synonym_analysis.SYNONYM_FILTER]
    assert "search_analyzer" not in props["content"]
    assert "search_analyzer" not in props["content"]["fields"]["exact"]


def test_a_managed_domain_gets_no_file_backed_filter(monkeypatch):
    # sigv4 means a managed OpenSearch domain, where a node-local file cannot be placed.
    monkeypatch.setattr(synonym_analysis.settings, "OPENSEARCH_AUTH", "sigv4")
    assert synonym_analysis.synonym_analysis() == {}
    assert synonym_analysis.content_syn_field() == {"type": "text", "analyzer": "standard"}
