"""``build``: clone the seed bundle into N users (plan 7.1 fast path, 7.3, 7.4).

Order: size the id reservation, claim the blocks (one ``setval`` per table, so a concurrent writer
cannot land inside them), then stream the library through the Postgres and OpenSearch writers,
and finally restore index settings, ``ANALYZE`` and write the dataset records.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy.engine import Engine

from app.scripts.scale_dataset import dataset_files as df
from app.scripts.scale_dataset import media_objects
from app.scripts.scale_dataset.build_queries import alembic_head
from app.scripts.scale_dataset.build_queries import count_users_with_email
from app.scripts.scale_dataset.bundle import SeedBundle
from app.scripts.scale_dataset.clone_user import Context
from app.scripts.scale_dataset.clone_user import count_ids
from app.scripts.scale_dataset.clone_user import stream
from app.scripts.scale_dataset.ids import IdCursor
from app.scripts.scale_dataset.ids import check_dataset_id
from app.scripts.scale_dataset.ids import user_email
from app.scripts.scale_dataset.population import Population
from app.scripts.scale_dataset.roster import RosterCollector
from app.scripts.scale_dataset.tables import FK_ORDER
from app.scripts.scale_dataset.writers_os import OsRouter
from app.scripts.scale_dataset.writers_pg import PgWriter
from app.scripts.scale_dataset.writers_pg_queries import analyze_tables

logger = logging.getLogger(__name__)


class DatasetExistsError(RuntimeError):
    """The dataset id already has users; ``clean`` it first."""


def make_context(
    dataset: str,
    bundle: SeedBundle,
    tier: str | None,
    users: int | None,
    orgs: int,
    password_hash: str,
) -> Context:
    """Resolve tier or explicit user count into a build context."""
    pop = Population.load()
    if (tier is None) == (users is None):
        raise ValueError("give exactly one of --tier or --users")
    t = pop.tier(tier) if tier else None
    n_users = t.users if t else int(users or 0)
    active = t.active_bots if t else max(1, n_users // 4)
    if n_users < 1:
        raise ValueError("users must be at least 1")
    return Context(check_dataset_id(dataset), pop, bundle, n_users, orgs, password_hash, active)


def claim_blocks(engine: Engine, counts: dict[str, int]) -> dict[str, int]:
    """Reserve ``counts[table]`` ids per table on its sequence; returns each block's base."""
    from app.db.base import Base
    from app.scripts.scale_dataset.pg_synthetic_queries import _claim_ids

    bases: dict[str, int] = {}
    with engine.begin() as conn:
        for table in FK_ORDER:
            if counts.get(table):
                bases[table] = _claim_ids(conn, Base.metadata.tables[table], counts[table])
    return bases


def refuse_existing(engine: Engine, dataset: str) -> None:
    """Raise unless no user of this dataset id exists yet."""
    with engine.connect() as conn:
        found = count_users_with_email(conn, user_email(dataset, 1))
    if found:
        raise DatasetExistsError(
            f"dataset {dataset!r} already exists on this stack (a build that failed part way "
            "included); `clean --yes` it first"
        )


def migration_head(engine: Engine) -> str:
    """The alembic revision the target database is at."""
    with engine.connect() as conn:
        return alembic_head(conn)


def run_build(
    ctx: Context,
    engine: Engine,
    root: Path,
    *,
    media: str,
    tier: str | None,
    os_router: OsRouter,
    progress: Callable[[str], None] = logger.info,
) -> dict[str, Any]:
    """Build the dataset and return its manifest."""
    started = time.monotonic()
    refuse_existing(engine, ctx.dataset)
    counts = count_ids(ctx)
    progress(f"planned rows: {counts}")
    bases = claim_blocks(engine, counts)
    cursor = IdCursor(bases)
    out = df.dataset_dir(root, ctx.dataset)
    out.mkdir(parents=True, exist_ok=True)
    # Before the first commit: `clean` and `reset-run` read it, so a build that dies part way
    # (a bulk error, a COPY error, Ctrl-C) can be undone with the tool instead of hand-written SQL.
    df.write_manifest(
        root,
        ctx.dataset,
        {
            "dataset": ctx.dataset,
            "complete": False,
            "tier": tier,
            "users": ctx.users,
            "orgs": ctx.orgs,
            "media_mode": media,
            "id_ranges": {t: [b + 1, b + counts[t]] for t, b in bases.items()},
        },
    )
    (out / "files.jsonl").write_text("", encoding="utf-8")
    roster = RosterCollector(ctx.active_bots)
    pg = PgWriter(engine)
    os_router.prepare()
    docs_written = 0
    try:
        for i, batch in enumerate(stream(ctx, cursor, roster)):
            pg.add(batch.rows, force=(i == 0))  # users must exist before anything refers to them
            docs_written += os_router.write(batch.docs)
            media_objects.materialize(media, batch.files)
            df.write_jsonl(out / "files.jsonl", batch.files, append=True)
    finally:
        # A failed final flush must not leave the chunk aliases at refresh_interval -1: new
        # documents on that stack would never become searchable.
        try:
            pg.close()
        finally:
            os_router.restore()
    if cursor.taken != counts_taken(counts):
        raise RuntimeError(f"id use {dict(cursor.taken)} differs from the planned {counts}")
    analyze_tables(engine, [t for t in FK_ORDER if counts.get(t)])
    emails = {n: user_email(ctx.dataset, n) for n in range(1, ctx.active_bots + 1)}
    groups = {
        n: (f"{ctx.dataset}-org-{(ctx.org_index(n) or 0) + 1}" if ctx.orgs else "personal")
        for n in emails
    }
    df.write_jsonl(out / "roster.jsonl", roster.rows(emails, groups))
    manifest = {
        "dataset": ctx.dataset,
        "complete": True,
        "tier": tier,
        "users": ctx.users,
        "orgs": ctx.orgs,
        "active_bots": ctx.active_bots,
        "media_mode": media,
        "seed_bundle": {"name": ctx.bundle.manifest.get("name"), "sha256": ctx.bundle.sha256},
        "core_sha": df.core_sha(),
        "migration_head": migration_head(engine),
        "id_ranges": {t: [b + 1, b + counts[t]] for t, b in bases.items()},
        "rows": pg.written,
        "documents": docs_written,
        "seconds": round(time.monotonic() - started, 1),
    }
    df.write_manifest(root, ctx.dataset, manifest)
    return manifest


def counts_taken(counts: dict[str, int]) -> dict[str, int]:
    """The planned counts without empty tables, comparable to ``IdCursor.taken``."""
    return {t: n for t, n in counts.items() if n}
