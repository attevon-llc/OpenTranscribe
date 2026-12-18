"""``clean`` and ``reset-run``: remove a built dataset, or only what a run added to it (plan 7.7).

Everything is selected by the dataset's mark: logins ``<dataset>-<n>@loadtest.invalid``, the
``loadtest_dataset`` field on search documents and the ``loadtest/<dataset>/`` object prefix.
Rows are removed child-first in bounded batches (``id IN (SELECT id ... LIMIT n)``), never one
statement per row.

``reset-run`` keeps the built id blocks (recorded in the manifest as ``id_ranges``) and deletes the
rows with ids above them that belong to the dataset's users: those are what a run's bots created.
There is no raw request log to replay, so in-place edits to built rows are not reverted; restore a
snapshot for that.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.engine import Engine

from app.scripts.scale_dataset.clean_queries import delete_memberships
from app.scripts.scale_dataset.clean_queries import delete_organizations
from app.scripts.scale_dataset.clean_queries import delete_run_tables
from app.scripts.scale_dataset.clean_queries import delete_users
from app.scripts.scale_dataset.clean_queries import user_ids
from app.scripts.scale_dataset.ids import email_regex


def clean_dataset(
    engine: Engine, client: Any, index: str, dataset: str, *, drop_objects: bool
) -> dict[str, int]:
    """Delete every row, document and object of ``dataset``; returns what was removed per kind."""
    pattern = email_regex(dataset)
    dataset_users = user_ids(engine, pattern)
    removed = delete_run_tables(engine, pattern)
    removed["organization_membership"] = delete_memberships(engine, pattern)
    removed["user"] = delete_users(engine, pattern)
    removed["organization"] = delete_organizations(engine, dataset)
    marks: list[dict[str, Any]] = [{"term": {"loadtest_dataset": dataset}}]
    if dataset_users:
        marks.append({"terms": {"user_id": dataset_users}})
    resp = client.delete_by_query(
        index=index,
        body={"query": {"bool": {"should": marks, "minimum_should_match": 1}}},
        refresh=True,
        conflicts="proceed",
    )
    removed["documents"] = int(resp.get("deleted", 0))
    if drop_objects:
        import app.services.storage.objects as objects_minio_service

        objects_minio_service.delete_prefix(f"loadtest/{dataset}/")
    return removed


def reset_run(
    engine: Engine, client: Any, index: str, dataset: str, id_ranges: dict[str, list[int]]
) -> dict[str, int]:
    """Delete what a run added: dataset rows above the built id blocks, and their documents."""
    pattern = email_regex(dataset)
    removed = delete_run_tables(engine, pattern, id_ranges)
    dataset_users = user_ids(engine, pattern)
    query: dict[str, Any] = {"match_none": {}}
    if dataset_users:
        query = {
            "bool": {
                "filter": [{"terms": {"user_id": dataset_users}}],
                "must_not": [{"term": {"loadtest_dataset": dataset}}],
            }
        }
    resp = client.delete_by_query(
        index=index, body={"query": query}, refresh=True, conflicts="proceed"
    )
    removed["documents"] = int(resp.get("deleted", 0))
    return removed
