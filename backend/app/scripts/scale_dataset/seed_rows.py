"""``seed-rows``: seed the #1337 synthetic query-review dataset (Postgres rows only) into an isolated Postgres."""

from __future__ import annotations

import argparse
import time
from dataclasses import fields

from app.scripts.corpus_injection import env as inj_env
from app.scripts.scale_dataset.isolation import require_isolated_target


def build_parser() -> argparse.ArgumentParser:
    """The ``seed-rows`` parser: its own flags plus one per ``Shape`` field."""
    from app.scripts.scale_dataset import pg_synthetic as pg

    parser = argparse.ArgumentParser(prog="scale_dataset seed-rows", description=__doc__)
    parser.add_argument("--seed", default="perf1337", help="seed id, stored on every file")
    parser.add_argument("--fresh", metavar="NAME", help="a ./opentr.sh --fresh deployment")
    parser.add_argument(
        "--activity-only",
        action="store_true",
        help="add only comments, per-user tags and waveforms to a database that already holds "
        "the seed (a restored snapshot); existing rows are untouched",
    )
    parser.add_argument(
        "--throwaway-db", action="store_true", help="a run-backend-tests throwaway DB"
    )
    for f in fields(pg.Shape):
        parser.add_argument(
            "--" + f.name.replace("_", "-"), type=int, default=f.default, dest=f.name
        )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Seed the query-review dataset; returns the exit status."""
    inj_env.bootstrap()  # before anything imports app.core.config
    from app.scripts.scale_dataset import pg_synthetic as pg
    from app.scripts.scale_dataset.pg_governance import seed_activity_only
    from app.scripts.scale_dataset.pg_governance import seed_all

    args = build_parser().parse_args(argv)
    require_isolated_target(args.fresh, args.throwaway_db)
    shape = pg.Shape(**{f.name: getattr(args, f.name) for f in fields(pg.Shape)})

    from sqlalchemy import create_engine
    from sqlalchemy import text

    from app.core.config import settings
    from app.core.security import get_password_hash

    print(f"Target: {inj_env.describe_target()['postgres']}  seed={args.seed}  shape={shape}")
    engine = create_engine(settings.DATABASE_URL)
    started = time.monotonic()
    with engine.begin() as conn:
        if args.activity_only:
            counts = seed_activity_only(conn, shape, args.seed)
        else:
            counts = seed_all(conn, shape, args.seed, get_password_hash("loadtest-password"))
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        for table in pg.ANALYZE_TABLES:
            conn.execute(text(f'ANALYZE "{table}"'))
    print(f"Seeded in {time.monotonic() - started:.1f}s: {counts}")
    print(
        "Identities: perf-1@loadtest.invalid (admin), perf-2@... (heavy), password loadtest-password"
    )
    return 0
