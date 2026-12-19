"""``python -m app.scripts.scale_dataset <subcommand>``: dispatch to what each subcommand does."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from app.core.env import env_str
from app.scripts.corpus_injection import env as inj_env
from app.scripts.scale_dataset.cli_args import build_parser
from app.scripts.scale_dataset.isolation import require_isolated_target

EXIT_FAILED = 1
EXIT_NOT_MEASURED = 4


def _emit(value: Any) -> None:
    sys.stdout.write(json.dumps(value, indent=2, sort_keys=True, default=str) + "\n")


def _bundle_path(root: Path, bundle: str) -> Path:
    given = Path(bundle)
    return given if (given / "SHA256SUMS").is_file() else root / "seed" / bundle


def _stack() -> tuple[Any, Any]:
    """The target's database engine and OpenSearch client (settings are read from the environment)."""
    from app.db.base import engine
    from app.scripts.cli_db import release_cli_statement_timeout
    from app.services.opensearch_service import client as os_client

    release_cli_statement_timeout()

    if os_client.opensearch_client is None:
        raise SystemExit("OpenSearch client is not available on this target")
    return engine, os_client.opensearch_client


def _cmd_plan(args: Any) -> int:
    from app.scripts.scale_dataset.population import Population
    from app.scripts.scale_dataset.population import plan_totals

    pop = Population.load()
    tier = pop.tier(args.tier) if args.tier else None
    users = tier.users if tier else args.users
    _emit(
        {
            "dataset": args.dataset,
            "tier": args.tier,
            "active_bots": tier.active_bots if tier else None,
            "rows": plan_totals(pop, args.dataset, users),
        }
    )
    return 0


def _cmd_seed(args: Any) -> int:
    from app.scripts.scale_dataset.export_seed import export_from_stack
    from app.scripts.scale_dataset.seed_synthetic import seed_synthetic
    from app.services.search.index_schema import CHUNKS_ALIAS_NAME

    engine, client = _stack()
    out = args.results_dir / "seed"
    if args.command == "seed-synthetic":
        path = seed_synthetic(
            engine,
            client,
            CHUNKS_ALIAS_NAME,
            out,
            args.name,
            owner_email=args.owner,
            seed=args.seed,
            meetings=args.meetings,
            data_dir=args.data_dir,
        )
    else:
        owner_id = _owner_id(engine, args.owner) if args.owner else None
        shapes = _seed_shapes(engine, args) if args.api_url else None
        path = export_from_stack(
            engine,
            client,
            CHUNKS_ALIAS_NAME,
            out,
            args.name,
            owner_id=owner_id,
            limit=args.limit,
            phrasebook=args.phrasebook,
            shapes=shapes,
        )
    _emit({"bundle": str(path)})
    return 0


def _owner_id(engine: Any, email: str) -> int:
    from app.scripts.scale_dataset.cli_queries import user_id_by_email

    with engine.connect() as conn:
        return user_id_by_email(conn, email)


def _seed_shapes(engine: Any, args: Any) -> dict[str, Any]:
    from app.scripts.scale_dataset import verify_api
    from app.scripts.scale_dataset.cli_queries import first_completed_file_uuid

    password = env_str("OTLOAD_SEED_OWNER_PASSWORD")
    if not (password and args.owner):
        raise SystemExit("--api-url needs --owner and env OTLOAD_SEED_OWNER_PASSWORD")
    with engine.connect() as conn:
        file_uuid = first_completed_file_uuid(conn, args.owner)
    session = verify_api.login(args.api_url, args.owner, password)
    return verify_api.capture_shapes(session, args.api_url, str(file_uuid))


def _cmd_build(args: Any) -> int:
    from app.core.security import get_password_hash
    from app.scripts.scale_dataset import build as builder
    from app.scripts.scale_dataset import dataset_files as df
    from app.scripts.scale_dataset.bundle import SeedBundle
    from app.scripts.scale_dataset.clone_user import count_ids
    from app.scripts.scale_dataset.writers_os import OsRouter
    from app.services.search.space_routing import resolve

    bundle = SeedBundle.open(_bundle_path(args.results_dir, args.bundle))
    pw_hash = "" if args.dry_run else get_password_hash(df.bot_password())  # hashed once, reused
    ctx = builder.make_context(args.dataset, bundle, args.tier, args.users, args.orgs, pw_hash)
    if args.dry_run:
        _emit({"planned_ids": count_ids(ctx)})
        return 0
    engine, client = _stack()

    def route(org: int | None) -> tuple[str, str]:
        handle = resolve(org)
        return handle.write_alias, handle.stamp

    manifest = builder.run_build(
        ctx,
        engine,
        args.results_dir,
        media=args.media,
        tier=args.tier,
        os_router=OsRouter(client, route),
    )
    _emit(manifest)
    return 0


def _cmd_verify(args: Any) -> int:
    from app.scripts.scale_dataset import dataset_files as df
    from app.scripts.scale_dataset.bundle import SeedBundle
    from app.scripts.scale_dataset.verify import run_verify
    from app.services.search.index_schema import CHUNKS_ALIAS_NAME

    engine, client = _stack()
    bundle = SeedBundle.open(_bundle_path(args.results_dir, args.bundle)) if args.bundle else None
    checks = run_verify(
        engine,
        client,
        args.results_dir,
        args.dataset,
        api_url=args.api_url,
        password=df.bot_password() if args.api_url else "",
        index=CHUNKS_ALIAS_NAME,
        bundle=bundle,
    )
    _emit([c.__dict__ for c in checks])
    if any(c.status == "fail" for c in checks):
        return EXIT_FAILED
    return EXIT_NOT_MEASURED if any(c.status == "not-measured" for c in checks) else 0


def _cmd_snapshot(args: Any) -> int:
    from app.scripts.scale_dataset import snapshots as snap
    from app.services.search import chunk_index_topology as topology

    engine, client = _stack()
    location = args.os_location or snap.REPO_LOCATION
    if args.command == "snapshot":
        indices = sorted(client.indices.get_alias(index=topology.all_alias()))
        _emit(
            {
                "postgres": snap.pg_snapshot(engine, args.name),
                "opensearch": snap.os_snapshot(client, args.name, indices, location)["snapshot"][
                    "snapshot"
                ],
            }
        )
    else:
        # Postgres is the step that can refuse (live sessions): check it before the indices change.
        snap.pg_restore_check(engine, args.name)
        snap.os_restore(client, args.name, location)
        _emit({"postgres": snap.pg_restore(engine, args.name), "opensearch": args.name})
    return 0


def _cmd_clean(args: Any) -> int:
    from app.scripts.scale_dataset import clean as cleaner
    from app.scripts.scale_dataset import dataset_files as df
    from app.services.search import chunk_index_topology as topology

    engine, client = _stack()
    index = topology.all_alias()
    if args.command == "clean":
        if not args.yes:
            raise SystemExit("clean deletes the whole dataset; pass --yes")
        media = df.read_manifest(args.results_dir, args.dataset)["media_mode"] != "rows"
        _emit(cleaner.clean_dataset(engine, client, index, args.dataset, drop_objects=media))
    else:
        ranges = df.read_manifest(args.results_dir, args.dataset)["id_ranges"]
        _emit(cleaner.reset_run(engine, client, index, args.dataset, ranges))
    return 0


_HANDLERS = {
    "plan": _cmd_plan,
    "seed-synthetic": _cmd_seed,
    "seed-export": _cmd_seed,
    "build": _cmd_build,
    "verify": _cmd_verify,
    "snapshot": _cmd_snapshot,
    "restore": _cmd_snapshot,
    "reset-run": _cmd_clean,
    "clean": _cmd_clean,
}


def main(argv: list[str] | None = None) -> int:
    """Run one subcommand; returns the process exit status."""
    args_in = sys.argv[1:] if argv is None else argv
    inj_env.bootstrap()  # before anything imports app.core.config
    if args_in and args_in[0] == "seed-rows":
        from app.scripts.scale_dataset import seed_rows

        return seed_rows.main(args_in[1:])
    args = build_parser().parse_args(args_in)
    if args.command != "plan":
        require_isolated_target(getattr(args, "fresh", None), getattr(args, "throwaway_db", False))
    return _HANDLERS[args.command](args)
