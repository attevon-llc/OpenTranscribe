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

from collections.abc import Callable
from typing import Any

from sqlalchemy import ColumnElement
from sqlalchemy import Select
from sqlalchemy import delete
from sqlalchemy import select
from sqlalchemy.engine import Engine

from app.db.base import Base
from app.scripts.scale_dataset.ids import email_regex
from app.scripts.scale_dataset.ids import org_slug_regex

BATCH = 20_000
Cond = Callable[[str], ColumnElement[bool]]


def _t(name: str) -> Any:
    return Base.metadata.tables[name]


def _users(pattern: str) -> Select[Any]:
    user = _t("user")
    return select(user.c.id).where(user.c.email.regexp_match(pattern))


def _files(pattern: str) -> Select[Any]:
    mf = _t("media_file")
    return select(mf.c.id).where(mf.c.user_id.in_(_users(pattern)))


def _conversations(pattern: str) -> Select[Any]:
    c = _t("chat_conversation")
    return select(c.c.id).where(c.c.user_id.in_(_users(pattern)))


def _messages(pattern: str) -> Select[Any]:
    m = _t("chat_message")
    return select(m.c.id).where(m.c.conversation_id.in_(_conversations(pattern)))


def _collections(pattern: str) -> Select[Any]:
    c = _t("collection")
    return select(c.c.id).where(c.c.user_id.in_(_users(pattern)))


#: Tables a run's bots may add rows to, children first, with the predicate selecting the dataset's.
_RUN_TABLES: tuple[tuple[str, Cond], ...] = (
    ("chat_message_source", lambda p: _t("chat_message_source").c.message_id.in_(_messages(p))),
    ("chat_message", lambda p: _t("chat_message").c.conversation_id.in_(_conversations(p))),
    ("chat_conversation", lambda p: _t("chat_conversation").c.user_id.in_(_users(p))),
    ("collection_share", lambda p: _t("collection_share").c.collection_id.in_(_collections(p))),
    ("collection_member", lambda p: _t("collection_member").c.media_file_id.in_(_files(p))),
    ("file_tag", lambda p: _t("file_tag").c.media_file_id.in_(_files(p))),
    (
        "comment",
        lambda p: (
            _t("comment").c.media_file_id.in_(_files(p)) | _t("comment").c.user_id.in_(_users(p))
        ),
    ),
    ("task", lambda p: _t("task").c.media_file_id.in_(_files(p))),
    ("analytics", lambda p: _t("analytics").c.media_file_id.in_(_files(p))),
    ("transcript_segment", lambda p: _t("transcript_segment").c.media_file_id.in_(_files(p))),
    ("speaker", lambda p: _t("speaker").c.media_file_id.in_(_files(p))),
    ("media_file", lambda p: _t("media_file").c.user_id.in_(_users(p))),
    ("collection", lambda p: _t("collection").c.user_id.in_(_users(p))),
    ("tag", lambda p: _t("tag").c.user_id.in_(_users(p))),
)


def _orgs(dataset: str) -> ColumnElement[bool]:
    """This dataset's organizations, by exact slug (a prefix would also match a longer dataset id)."""
    match: ColumnElement[bool] = _t("organization").c.slug.regexp_match(org_slug_regex(dataset))
    return match


def _delete_batched(engine: Engine, table: str, cond: ColumnElement[bool]) -> int:
    t = _t(table)
    stmt = delete(t).where(t.c.id.in_(select(t.c.id).where(cond).limit(BATCH)))
    total = 0
    while True:
        with engine.begin() as conn:
            done = conn.execute(stmt).rowcount
        total += done
        if done < BATCH:
            return total


def clean_dataset(
    engine: Engine, client: Any, index: str, dataset: str, *, drop_objects: bool
) -> dict[str, int]:
    """Delete every row, document and object of ``dataset``; returns what was removed per kind."""
    pattern = email_regex(dataset)
    user, member = _t("user"), _t("organization_membership")
    with engine.connect() as conn:
        user_ids = [r[0] for r in conn.execute(_users(pattern))]
    removed = {t: _delete_batched(engine, t, cond(pattern)) for t, cond in _RUN_TABLES}
    removed["organization_membership"] = _delete_batched(
        engine, "organization_membership", member.c.user_id.in_(_users(pattern))
    )
    removed["user"] = _delete_batched(engine, "user", user.c.email.regexp_match(pattern))
    removed["organization"] = _delete_batched(engine, "organization", _orgs(dataset))
    marks: list[dict[str, Any]] = [{"term": {"loadtest_dataset": dataset}}]
    if user_ids:
        marks.append({"terms": {"user_id": user_ids}})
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
    removed: dict[str, int] = {}
    for table, cond in _RUN_TABLES:
        # A table the build wrote nothing to (or whose id is not an integer) has no block to keep.
        above = _t(table).c.id > int(id_ranges[table][1]) if table in id_ranges else None
        where = cond(pattern) if above is None else (above & cond(pattern))
        removed[table] = _delete_batched(engine, table, where)
    with engine.connect() as conn:
        user_ids = [r[0] for r in conn.execute(_users(pattern))]
    query: dict[str, Any] = {"match_none": {}}
    if user_ids:
        query = {
            "bool": {
                "filter": [{"terms": {"user_id": user_ids}}],
                "must_not": [{"term": {"loadtest_dataset": dataset}}],
            }
        }
    resp = client.delete_by_query(
        index=index, body={"query": query}, refresh=True, conflicts="proceed"
    )
    removed["documents"] = int(resp.get("deleted", 0))
    return removed
