"""Where the transcript chunking settings came from, recorded with each index build (#1384).

An index built with 200-word chunks cannot be told from one built with 400 unless the build
records its values and where each came from. These tests pin the record on the run, its
round trip through the row, and the comparison the settings page warns from.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.core.settings_search import SearchSettings
from app.services.embeddings.types import EmbeddingSpec
from app.services.search import chunk_index_topology as topology
from app.services.search import chunk_rebuild
from app.services.search import chunk_rebuild_run as runs
from app.services.search.chunking_provenance import SOURCE_DEFAULT
from app.services.search.chunking_provenance import SOURCE_ENVIRONMENT
from app.services.search.chunking_provenance import chunking_report
from app.services.search.chunking_provenance import current_chunking
from app.services.search.chunking_provenance import differing_settings
from tests.unit._fake_liveness_redis import FakeRedis
from tests.unit._rebuild_run_store import MemoryRunStore

LIVE = "transcript_chunks_v6_0001"
SPEC = EmbeddingSpec(
    "sentence-transformers/all-MiniLM-L6-v2", None, 384, 128, "cosinesimil", "remote"
)


def _chunking(target: int = 200, overlap: int = 40, source: str = SOURCE_DEFAULT) -> dict[str, Any]:
    return {
        "splitter": "speaker_turns",
        "target_words": {"value": target, "source": source},
        "overlap_words": {"value": overlap, "source": source},
    }


def test_an_unset_value_is_a_default_and_an_env_value_is_the_environment(monkeypatch):
    monkeypatch.delenv("SEARCH_CHUNK_TARGET_WORDS", raising=False)
    monkeypatch.setenv("SEARCH_CHUNK_OVERLAP_WORDS", "55")

    chunking = current_chunking(SearchSettings())

    assert chunking["target_words"] == {"value": 200, "source": SOURCE_DEFAULT}
    assert chunking["overlap_words"] == {"value": 55, "source": SOURCE_ENVIRONMENT}


def test_a_source_change_with_the_same_value_is_not_a_difference():
    assert (
        differing_settings(_chunking(source=SOURCE_DEFAULT), _chunking(source=SOURCE_ENVIRONMENT))
        == []
    )


def test_a_changed_value_is_named():
    assert differing_settings(_chunking(target=200), _chunking(target=300)) == ["target_words"]


def test_a_changed_splitter_is_named():
    other = {**_chunking(), "splitter": "sentences"}

    assert differing_settings(_chunking(), other) == ["splitter"]


def _run(chunking: dict[str, Any] | None, **kw: Any) -> runs.RebuildRun:
    return runs.RebuildRun(
        run_id=kw.pop("run_id", "5b0c1f7e-3a52-4c1d-9a55-0f2d4f1f6a10"),
        state=kw.pop("state", runs.RebuildState.SWAPPED.value),
        source_index=LIVE,
        target_index="transcript_chunks_v6_0002",
        model_name="m",
        previous_model_name="m",
        spec=SPEC,
        ml_model_id=None,
        previous_ml_model_id=None,
        build_pipeline=None,
        triggered_by=1,
        chunking=chunking,
        **kw,
    )


def test_the_run_row_carries_the_chunking_beside_the_spec_and_reads_it_back():
    values = runs._row_values(_run(_chunking(target=300)))
    row = SimpleNamespace(
        uuid="5b0c1f7e-3a52-4c1d-9a55-0f2d4f1f6a10",
        state="swapped",
        source_index=LIVE,
        target_index="t",
        model_name="m",
        previous_model_name="m",
        spec=values["spec"],
        ml_model_id=None,
        previous_ml_model_id=None,
        build_pipeline=None,
        triggered_by=1,
        created_at=None,
        swapped_at=None,
        finished_at=None,
        total_batches=0,
        error=None,
        kind="rebuild",
        organization_id=None,
        source_space_id=None,
        target_space_id=None,
    )

    back = runs._from_row(row)

    assert back is not None
    assert back.chunking == _chunking(target=300)
    assert back.spec == SPEC, "the chunking block must not leak into the embedding spec"


def test_a_run_recorded_before_this_field_reads_back_without_chunking():
    values = runs._row_values(_run(None))

    assert "chunking" not in values["spec"]


def test_the_report_warns_when_the_live_index_was_built_with_other_values():
    built = _run(_chunking(target=300), state=runs.RebuildState.SWAPPED.value)

    report = chunking_report(_chunking(target=200), [built])

    assert report["built_with"] == _chunking(target=300)
    assert report["differs"] == ["target_words"]


def test_the_report_ignores_runs_that_never_became_the_live_index():
    failed = _run(_chunking(target=999), state=runs.RebuildState.FAILED.value)
    rolled_back = _run(_chunking(target=888), state=runs.RebuildState.ROLLED_BACK.value)

    report = chunking_report(_chunking(), [failed, rolled_back])

    assert report["built_with"] is None
    assert report["differs"] == []


def test_the_report_ignores_a_tenant_move_which_builds_another_index_family():
    move = _run(_chunking(target=999), kind=runs.RUN_KIND_TENANT_MOVE)

    assert chunking_report(_chunking(), [move])["built_with"] is None


def test_the_report_has_no_warning_when_nothing_is_recorded():
    assert chunking_report(_chunking(), []) == {
        "current": _chunking(),
        "built_with": None,
        "differs": [],
    }


@pytest.fixture
def begin_world(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunk_rebuild._client, "opensearch_client", MagicMock())
    monkeypatch.setattr(
        topology,
        "describe",
        lambda c=None: topology.ChunkTopology(
            legacy=False, read_indices=(LIVE,), write_index=LIVE, rewrite_indices=(LIVE,)
        ),
    )
    monkeypatch.setattr(
        topology,
        "index_meta",
        lambda index, client=None: {"embedding": topology.spec_to_meta(SPEC)},
    )
    monkeypatch.setattr(topology, "list_versioned_indices", lambda c=None: [LIVE])
    monkeypatch.setattr(chunk_rebuild, "disk_refusal", lambda c, i: None)
    monkeypatch.setattr(chunk_rebuild, "apply_alias_actions", lambda c, a: None)
    monkeypatch.setattr(runs, "store", MemoryRunStore())
    monkeypatch.setattr(runs, "get_request_redis", lambda: FakeRedis())
    import app.services.search.index_admin as admin

    monkeypatch.setattr(admin, "create_versioned_index", lambda index, spec, **kw: None)
    monkeypatch.setattr(chunk_rebuild, "build_pipeline_id", lambda target: None, raising=False)


def _begin(kind: str) -> runs.RebuildRun:
    from app.core.embedding_models import OPENSEARCH_EMBEDDING_MODELS

    return chunk_rebuild.begin_rebuild(
        model_name=next(iter(OPENSEARCH_EMBEDDING_MODELS)),
        ml_model_id=None,
        previous_model_name="m",
        previous_ml_model_id=None,
        triggered_by=1,
        kind=kind,
    )


def test_a_rebuild_records_the_chunking_it_re_chunks_with(begin_world):
    run = _begin(runs.RUN_KIND_REBUILD)

    assert run.chunking == current_chunking()


def test_a_copy_moves_chunks_as_they_are_and_records_none(begin_world):
    assert _begin(runs.RUN_KIND_COPY).chunking is None
