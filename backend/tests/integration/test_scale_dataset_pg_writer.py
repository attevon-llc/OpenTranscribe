"""The fast path's Postgres writer and ``clean``, against a real database (plan 7.6, integration).

Needs only Postgres (a ``run-backend-tests.sh --throwaway-db`` instance is enough); OpenSearch is
replaced by a recording client because nothing here reads documents. The OpenSearch half of the
builder is covered by ``test_scale_dataset_build_opensearch.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.scripts.scale_dataset import clean as cleaner
from app.scripts.scale_dataset.build import claim_blocks
from app.scripts.scale_dataset.clone_user import Context
from app.scripts.scale_dataset.clone_user import count_ids
from app.scripts.scale_dataset.clone_user import stream
from app.scripts.scale_dataset.ids import IdCursor
from app.scripts.scale_dataset.ids import email_regex
from app.scripts.scale_dataset.population import Population
from app.scripts.scale_dataset.verify import check_stamps
from app.scripts.scale_dataset.writers_pg import PgWriter
from tests.fixtures.scale_seed_bundle import make_bundle

pytestmark = pytest.mark.integration


class RecordingClient:
    """Stands in for OpenSearch where nothing reads documents."""

    def __init__(self) -> None:
        self.queries: list[dict[str, Any]] = []

    def delete_by_query(self, **kw: Any) -> dict[str, int]:
        self.queries.append(kw["body"]["query"])
        return {"deleted": 0}

    def count(self, **kw: Any) -> dict[str, int]:
        return {"count": 0}


@pytest.fixture
def engine() -> Engine:
    from app.db.base import engine as app_engine

    return app_engine


@pytest.fixture
def dataset(engine: Engine) -> Iterator[str]:
    name = f"it-{uuid.uuid4().hex[:8]}"
    yield name
    cleaner.clean_dataset(engine, RecordingClient(), "idx", name, drop_objects=False)


def _build(engine: Engine, tmp_path: Path, dataset: str, orgs: int, users: int = 5) -> Context:
    ctx = Context(dataset, Population.load(), make_bundle(tmp_path), users, orgs, "x-not-a-hash", 3)
    cursor = IdCursor(claim_blocks(engine, count_ids(ctx)))
    writer = PgWriter(engine)
    try:
        for i, batch in enumerate(stream(ctx, cursor)):
            writer.add(batch.rows, force=(i == 0))
    finally:
        writer.close()
    return ctx


def _count(engine: Engine, sql: str, **p: Any) -> int:
    with engine.connect() as conn:
        return int(conn.execute(text(sql), p).scalar_one())


@pytest.mark.parametrize("orgs", [0, 2])
def test_the_planned_rows_land_with_their_foreign_keys_intact(
    engine: Engine, tmp_path: Path, dataset: str, orgs: int
) -> None:
    ctx = _build(engine, tmp_path, dataset, orgs)
    planned = count_ids(ctx)
    pattern = {"re": email_regex(dataset)}
    assert (
        _count(engine, 'SELECT count(*) FROM "user" WHERE email ~ :re', **pattern)
        == planned["user"]
    )
    own = 'SELECT id FROM "user" WHERE email ~ :re'
    assert (
        _count(engine, f"SELECT count(*) FROM media_file WHERE user_id IN ({own})", **pattern)
        == planned["media_file"]
    )
    assert (
        _count(
            engine,
            "SELECT count(*) FROM transcript_segment ts JOIN media_file mf ON mf.id = ts.media_file_id "
            f"WHERE mf.user_id IN ({own})",
            **pattern,
        )
        == planned["transcript_segment"]
    )
    assert (
        _count(engine, f"SELECT count(*) FROM comment WHERE user_id IN ({own})", **pattern)
        == planned["comment"]
    )


@pytest.mark.parametrize("orgs", [0, 2])
def test_the_stamp_check_passes_a_correct_build_and_fails_a_deliberately_broken_one(
    engine: Engine, tmp_path: Path, dataset: str, orgs: int
) -> None:
    _build(engine, tmp_path, dataset, orgs)
    assert check_stamps(engine, RecordingClient(), "idx", dataset, orgs).status == "pass"
    # A writer that skipped the tenant stamp (or stamped the wrong tenant) must be caught.
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE media_file SET organization_id = :o WHERE id = (SELECT mf.id FROM media_file mf "
                'JOIN "user" u ON u.id = mf.user_id WHERE u.email ~ :re ORDER BY mf.id LIMIT 1)'
            ),
            {"re": email_regex(dataset), "o": None if orgs else _stray_org(conn, dataset)},
        )
    broken = check_stamps(engine, RecordingClient(), "idx", dataset, orgs)
    assert broken.status == "fail"
    assert "media_file" in broken.detail


def _stray_org(conn: Any, dataset: str) -> int:
    """An organization of this dataset's slug family that no user belongs to (removed by clean)."""
    return int(
        conn.execute(
            text(
                "INSERT INTO organization (uuid, name, slug, is_active) "
                "VALUES (gen_random_uuid(), 'stray', :s, true) RETURNING id"
            ),
            {"s": f"{dataset}-org-stray"},
        ).scalar_one()
    )


def test_clean_removes_every_row_child_first_and_asks_search_for_the_marked_documents(
    engine: Engine, tmp_path: Path, dataset: str
) -> None:
    _build(engine, tmp_path, dataset, orgs=2)
    client = RecordingClient()
    removed = cleaner.clean_dataset(engine, client, "idx", dataset, drop_objects=False)
    assert removed["user"] == 5 and removed["organization"] == 2
    assert (
        _count(engine, 'SELECT count(*) FROM "user" WHERE email ~ :re', re=email_regex(dataset))
        == 0
    )
    assert (
        _count(engine, "SELECT count(*) FROM organization WHERE slug LIKE :s", s=f"{dataset}-org-%")
        == 0
    )
    assert "loadtest_dataset" in str(client.queries[0])


def test_reset_run_keeps_the_built_blocks_and_removes_only_rows_above_them(
    engine: Engine, tmp_path: Path, dataset: str
) -> None:
    ctx = Context(dataset, Population.load(), make_bundle(tmp_path), 4, 0, "x", 2)
    counts = count_ids(ctx)
    bases = claim_blocks(engine, counts)
    cursor = IdCursor(bases)
    writer = PgWriter(engine)
    for i, batch in enumerate(stream(ctx, cursor)):
        writer.add(batch.rows, force=(i == 0))
    writer.close()
    ranges = {t: [b + 1, b + counts[t]] for t, b in bases.items()}
    owner = _count(engine, 'SELECT min(id) FROM "user" WHERE email ~ :re', re=email_regex(dataset))
    tags_before = _count(engine, "SELECT count(*) FROM tag WHERE user_id = :u", u=owner)
    with engine.begin() as conn:  # what a bot would add during a run
        conn.execute(
            text(
                "INSERT INTO tag (name, normalized_name, user_id, source) VALUES ('run-made', 'run-made', :u, 'manual')"
            ),
            {"u": owner},
        )
    removed = cleaner.reset_run(engine, RecordingClient(), "idx", dataset, ranges)
    assert removed["tag"] == 1
    assert _count(engine, "SELECT count(*) FROM tag WHERE user_id = :u", u=owner) == tags_before
    assert (
        _count(engine, "SELECT count(*) FROM media_file WHERE user_id = :u", u=owner) >= 1
    )  # built rows stay
