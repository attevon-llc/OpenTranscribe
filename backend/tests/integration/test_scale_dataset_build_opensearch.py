"""Build a small dataset end to end: Postgres rows and OpenSearch documents together (plan 7.6).

Builds from a tiny seed bundle with 384-dim vectors (the stack's index dimension), verifies it with
the real verifier, checks isolation at the index level the way two bots would see it (a search
restricted to one user's ``accessible_user_ids`` finds that user's canary and not another's), then
cleans to zero. Point it at an isolated stack, never the shared dev one::

    OPENSEARCH_PORT=5280 POSTGRES_PORT=5276 SKIP_OPENSEARCH=False \\
        pytest backend/tests/integration/test_scale_dataset_build_opensearch.py -m integration

Pending wave run: it needs OpenSearch and the production index mapping.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text

from app.scripts.scale_dataset import build as builder
from app.scripts.scale_dataset import clean as cleaner
from app.scripts.scale_dataset import dataset_files as df
from app.scripts.scale_dataset.ids import email_regex
from app.scripts.scale_dataset.verify import run_verify
from app.scripts.scale_dataset.writers_os import OsRouter
from tests.fixtures.scale_seed_bundle import make_bundle

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true",
        reason="No OpenSearch reachable (SKIP_OPENSEARCH): the builder's index half cannot be shown without one.",
    ),
]


@pytest.fixture
def stack() -> tuple[Any, Any, str]:
    from app.db.base import engine
    from app.services.opensearch_service import get_opensearch_client
    from app.services.search.index_schema import CHUNKS_ALIAS_NAME

    client = get_opensearch_client()
    if client is None:
        pytest.skip("OpenSearch client unavailable despite SKIP_OPENSEARCH=False.")
    return engine, client, CHUNKS_ALIAS_NAME


def _route(org: int | None) -> tuple[str, str]:
    from app.services.search.space_routing import resolve

    handle = resolve(org)
    return handle.write_alias, handle.stamp


@pytest.fixture
def built(
    stack: tuple[Any, Any, str], tmp_path: Path
) -> Iterator[tuple[str, Path, dict[str, Any]]]:
    engine, client, index = stack
    dataset = f"it-{uuid.uuid4().hex[:8]}"
    bundle = make_bundle(tmp_path / "seed", files=2, dim=384)
    ctx = builder.make_context(dataset, bundle, None, 4, 0, "x-not-a-hash")
    try:
        manifest = builder.run_build(
            ctx, engine, tmp_path, media="rows", tier=None, os_router=OsRouter(client, _route)
        )
        client.indices.refresh(index=index)
        yield dataset, tmp_path, manifest
    finally:
        from app.services.search import chunk_index_topology as topology

        cleaner.clean_dataset(engine, client, topology.all_alias(), dataset, drop_objects=False)


def test_verify_passes_a_correct_build(stack: tuple[Any, Any, str], built: Any) -> None:
    engine, client, index = stack
    dataset, root, manifest = built
    checks = {
        c.name: c
        for c in run_verify(
            engine, client, root, dataset, api_url=None, password="", index=index, bundle=None
        )
    }
    assert checks["db-vs-search-counts"].status == "pass", checks["db-vs-search-counts"].detail
    assert checks["tenant-stamps"].status == "pass"
    assert manifest["documents"] > 0 and manifest["rows"]["media_file"] >= 4


def test_verify_catches_a_missing_search_document(stack: tuple[Any, Any, str], built: Any) -> None:
    engine, client, index = stack
    dataset, root, _ = built
    first = next(df.read_jsonl(df.dataset_dir(root, dataset) / "files.jsonl"))
    client.delete_by_query(
        index=index, body={"query": {"term": {"file_uuid": first["file_uuid"]}}}, refresh=True
    )
    result = next(
        c
        for c in run_verify(
            engine, client, root, dataset, api_url=None, password="", index=index, bundle=None
        )
        if c.name == "db-vs-search-counts"
    )
    assert result.status == "fail" and "no search documents" in result.detail


def _hits(client: Any, index: str, user_id: int, phrase: str) -> int:
    body = {
        "query": {
            "bool": {
                "filter": [{"term": {"accessible_user_ids": user_id}}],
                "must": [{"match": {"content": phrase}}],
            }
        }
    }
    return int(client.count(index=index, body=body)["count"])


def test_a_canary_is_found_for_its_owner_and_not_for_another_user(
    stack: tuple[Any, Any, str], built: Any
) -> None:
    engine, client, index = stack
    dataset, root, _ = built
    files = list(df.read_jsonl(df.dataset_dir(root, dataset) / "files.jsonl"))
    mine = next(f for f in files if f["user"] == 1)
    with engine.connect() as conn:
        ids = dict(
            conn.execute(
                text('SELECT email, id FROM "user" WHERE email ~ :re'), {"re": email_regex(dataset)}
            ).all()
        )
    owner, other = ids[f"{dataset}-1@loadtest.invalid"], ids[f"{dataset}-2@loadtest.invalid"]
    assert _hits(client, index, owner, mine["canary"]) >= 1
    assert _hits(client, index, other, mine["canary"]) == 0


def test_clean_leaves_nothing_in_either_store(stack: tuple[Any, Any, str], built: Any) -> None:
    engine, client, index = stack
    dataset, _, _ = built
    from app.services.search import chunk_index_topology as topology

    cleaner.clean_dataset(engine, client, topology.all_alias(), dataset, drop_objects=False)
    with engine.connect() as conn:
        left = conn.execute(
            text('SELECT count(*) FROM "user" WHERE email ~ :re'), {"re": email_regex(dataset)}
        ).scalar_one()
    assert left == 0
    assert (
        client.count(index=index, body={"query": {"term": {"loadtest_dataset": dataset}}})["count"]
        == 0
    )
