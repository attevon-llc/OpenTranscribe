"""``verify``: the dataset is complete, consistent and isolated (plan 7.5 items 1 to 5).

Item 6, the fidelity A/B, is a pair of load runs and lives in
``scripts/bench/perf/load/tools/fidelity_ab.py``; this module only reports where to run it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.scripts.scale_dataset import dataset_files as df
from app.scripts.scale_dataset import verify_api
from app.scripts.scale_dataset.bundle import SeedBundle
from app.scripts.scale_dataset.ids import email_regex
from app.scripts.scale_dataset.verify_checks import Check
from app.scripts.scale_dataset.verify_checks import sample_every
from app.scripts.scale_dataset.writers_os import MARK_FIELD

SPOT_BOTS = 20
HEAD_FRACTION = 0.01
PAGE = 1000
FIDELITY_HINT = (
    "run scripts/bench/perf/load/tools/fidelity_ab.py REAL_RUN_DIR FAST_RUN_DIR "
    "(two load runs, one per path)"
)

_UNSTAMPED = """
SELECT count(*) FROM "{table}" t
JOIN "user" u ON u.id = t.user_id
LEFT JOIN organization_membership om ON om.user_id = u.id
WHERE u.email ~ :re AND t.organization_id IS DISTINCT FROM om.organization_id
"""


def os_file_counts(client: Any, index: str, dataset: str) -> dict[str, int]:
    """Documents per file_uuid carrying this dataset's mark (composite aggregation, paged)."""
    counts: dict[str, int] = {}
    after: dict[str, Any] | None = None
    while True:
        comp: dict[str, Any] = {"size": PAGE, "sources": [{"f": {"terms": {"field": "file_uuid"}}}]}
        if after:
            comp["after"] = after
        resp = client.search(
            index=index,
            body={
                "size": 0,
                "query": {"term": {MARK_FIELD: dataset}},
                "aggs": {"files": {"composite": comp}},
            },
        )
        agg = resp["aggregations"]["files"]
        for b in agg["buckets"]:
            counts[b["key"]["f"]] = int(b["doc_count"])
        after = agg.get("after_key")
        if not agg["buckets"] or after is None:
            return counts


def check_counts(
    engine: Engine, client: Any, index: str, dataset: str, expected: dict[str, int]
) -> Check:  # fmt: skip
    """Item 1: database files, search documents per file, and orphans on either side."""
    with engine.connect() as conn:
        db_files = {
            str(u)
            for (u,) in conn.execute(
                text(
                    'SELECT mf.uuid FROM media_file mf JOIN "user" u ON u.id = mf.user_id '
                    "WHERE u.email ~ :re"
                ),
                {"re": email_regex(dataset)},
            )
        }
    actual = os_file_counts(client, index, dataset)
    problems = []
    if db_files != expected.keys():
        problems.append(
            f"database has {len(db_files - expected.keys())} unexpected and "
            f"{len(expected.keys() - db_files)} missing files"
        )
    orphans = actual.keys() - db_files
    missing = [f for f, n in expected.items() if actual.get(f, 0) == 0 and n > 0]
    wrong = [f for f in actual.keys() & expected.keys() if actual[f] != expected[f]]
    if orphans:
        problems.append(f"{len(orphans)} orphan search files (no database row)")
    if missing:
        problems.append(f"{len(missing)} files have no search documents")
    if wrong:
        problems.append(f"{len(wrong)} files have the wrong document count")
    return Check(
        "db-vs-search-counts",
        "fail" if problems else "pass",
        "; ".join(problems) or f"{len(expected)} files agree",
    )


def check_stamps(engine: Engine, client: Any, index: str, dataset: str, orgs: int) -> Check:
    """Zero unstamped rows: every owned row carries its owner's tenant, in Postgres and in search."""
    bad: dict[str, int] = {}
    with engine.connect() as conn:
        for table in ("media_file", "speaker", "tag", "collection"):
            n = conn.execute(
                text(_UNSTAMPED.format(table=table)), {"re": email_regex(dataset)}
            ).scalar_one()
            if n:
                bad[table] = int(n)
    if orgs:
        q = {
            "bool": {
                "filter": [{"term": {MARK_FIELD: dataset}}],
                "must_not": [{"exists": {"field": "organization_id"}}],
            }
        }
        n = int(client.count(index=index, body={"query": q})["count"])
        if n:
            bad["search documents"] = n
    return Check(
        "tenant-stamps", "fail" if bad else "pass", f"unstamped: {bad}" if bad else "none unstamped"
    )


def check_objects(root: Path, dataset: str, manifest: dict[str, Any]) -> Check:
    """Item 2: HEAD a 1 % sample of the built objects (only meaningful when media was stored)."""
    if manifest["media_mode"] == "rows":
        return Check(
            "object-head-sample", "not-measured", "media mode is rows: no objects were stored"
        )
    import app.services.storage.objects as objects_minio_service

    files = list(df.read_jsonl(df.dataset_dir(root, dataset) / "files.jsonl"))
    gone = [
        f["storage_path"]
        for f in sample_every(files, HEAD_FRACTION)
        if objects_minio_service.object_exists_and_size(f["storage_path"]) is None
    ]
    return Check(
        "object-head-sample",
        "fail" if gone else "pass",
        f"missing objects: {gone[:3]}" if gone else "sample present",
    )


def run_verify(
    engine: Engine, client: Any, root: Path, dataset: str, *, api_url: str | None, password: str, index: str,
    bundle: SeedBundle | None,
) -> list[Check]:  # fmt: skip
    """Run items 1 to 5 and return every result (item 6 is the load-run comparison)."""
    manifest = df.read_manifest(root, dataset, require_complete=True)
    out = df.dataset_dir(root, dataset)
    expected = {f["file_uuid"]: f["docs"] for f in df.read_jsonl(out / "files.jsonl")}
    roster = list(df.read_jsonl(out / "roster.jsonl"))
    checks = [
        check_counts(engine, client, index, dataset, expected),
        check_stamps(engine, client, index, dataset, manifest["orgs"]),
        check_objects(root, dataset, manifest),
    ]
    if api_url is None:
        checks += [
            Check(n, "not-measured", "no --api-url")
            for n in ("index-health", "api-spot-check", "cross-tenant-file", "json-shape")
        ]
    else:
        checks.append(verify_api.index_health(api_url, roster[0]["email"], password))
        checks.append(
            verify_api.spot_check(
                api_url,
                password,
                sample_every(roster, SPOT_BOTS / max(len(roster), 1), floor=1, cap=SPOT_BOTS),
            )
        )
        checks.append(verify_api.foreign_file_refused(api_url, password, roster))
        checks.append(
            verify_api.shape_check(
                api_url, password, roster[0], bundle.shapes() if bundle else None
            )
        )
    checks.append(Check("fidelity-ab", "not-measured", FIDELITY_HINT))
    return checks
