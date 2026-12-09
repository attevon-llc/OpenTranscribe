"""Argument parsing for the ``scale_dataset`` subcommands (kept apart from what they do)."""

from __future__ import annotations

import argparse
from pathlib import Path

from app.core.env import env_str
from app.scripts.scale_dataset import media_objects
from app.scripts.scale_dataset.dataset_files import DEFAULT_ROOT


def _target(p: argparse.ArgumentParser) -> None:
    p.add_argument("--fresh", metavar="NAME", help="a ./opentr.sh --fresh deployment")
    p.add_argument("--throwaway-db", action="store_true", help="a run-backend-tests throwaway DB")


def _dataset(p: argparse.ArgumentParser) -> None:
    p.add_argument("--dataset", required=True, help="dataset id: lowercase letters, digits, '-'")


def build_parser() -> argparse.ArgumentParser:
    """The ``scale_dataset`` parser with one sub-parser per subcommand."""
    parser = argparse.ArgumentParser(prog="scale_dataset", description=__doc__)
    parser.add_argument(
        "--results-dir",
        type=Path,
        default=Path(env_str("LOADTEST_RESULTS_DIR", str(DEFAULT_ROOT))),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("plan", help="print the exact row counts for a tier (no stack needed)")
    _dataset(p)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--tier")
    g.add_argument("--users", type=int)

    p = sub.add_parser("seed-synthetic", help="inject the synthetic corpus, then export a bundle")
    _target(p)
    p.add_argument(
        "--owner", required=True, help="email of the account that owns the injected files"
    )
    p.add_argument("--name", required=True, help="bundle name")
    p.add_argument("--seed", default="scale")
    p.add_argument("--meetings", type=int, default=50)
    p.add_argument("--data-dir")

    p = sub.add_parser("seed-export", help="export completed files of the stack into a bundle")
    _target(p)
    p.add_argument("--from-stack", action="store_true", required=True)
    p.add_argument("--name", required=True, help="bundle name")
    p.add_argument("--owner", help="export only this account's files")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--phrasebook", type=Path)
    p.add_argument(
        "--api-url", help="record GET shapes from this API (env OTLOAD_SEED_OWNER_PASSWORD)"
    )

    p = sub.add_parser("build", help="clone a seed bundle into N users (fast path)")
    _target(p)
    _dataset(p)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--tier")
    g.add_argument("--users", type=int)
    p.add_argument("--bundle", required=True, help="bundle name under <results>/seed/, or a path")
    p.add_argument(
        "--orgs", type=int, default=0, help="organizations to spread users over (0: personal scope)"
    )
    p.add_argument("--media", choices=media_objects.MODES, default="rows")
    p.add_argument(
        "--dry-run", action="store_true", help="print the planned rows and write nothing"
    )

    p = sub.add_parser("verify", help="check a built dataset (plan 7.5 items 1 to 5)")
    _target(p)
    _dataset(p)
    p.add_argument(
        "--api-url", help="the stack's backend URL; without it the HTTP checks are not measured"
    )
    p.add_argument("--bundle", help="the bundle the dataset was built from (for the shape check)")

    for name, text in (
        ("snapshot", "copy the database and chunk indices"),
        ("restore", "return to a snapshot"),
    ):
        p = sub.add_parser(name, help=text)
        _target(p)
        p.add_argument("--name", required=True)
        p.add_argument(
            "--os-location", help="snapshot repository path inside the OpenSearch container"
        )

    p = sub.add_parser("reset-run", help="delete what a load run added to a dataset")
    _target(p)
    _dataset(p)

    p = sub.add_parser("clean", help="delete a whole dataset (rows, documents, objects)")
    _target(p)
    _dataset(p)
    p.add_argument("--yes", action="store_true", help="confirm the deletion")

    sub.add_parser("seed-rows", help="the #1337 query-review row seed (own flags; see its --help)")
    return parser
