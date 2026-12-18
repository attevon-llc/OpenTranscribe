"""The statements ``clean`` and ``reset-run`` delete a dataset's rows with (plan 7.7).

Everything is selected by the dataset's mark: logins ``<dataset>-<n>@loadtest.invalid`` and
organizations by exact slug. Rows are removed child-first in bounded batches
(``id IN (SELECT id ... LIMIT n)``), never one statement per row.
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


def user_ids(engine: Engine, pattern: str) -> list[int]:
    """The ids of the accounts whose email matches ``pattern``."""
    with engine.connect() as conn:
        return [r[0] for r in conn.execute(_users(pattern))]


def delete_run_tables(
    engine: Engine, pattern: str, id_ranges: dict[str, list[int]] | None = None
) -> dict[str, int]:
    """Delete the dataset's rows from every run table, children first; rows removed per table.

    With ``id_ranges`` (the built id blocks) only rows above a table's block go: what a run added.
    """
    removed: dict[str, int] = {}
    for table, cond in _RUN_TABLES:
        where = cond(pattern)
        if id_ranges is not None and table in id_ranges:
            # A table the build wrote nothing to (or whose id is not an integer) has no block.
            where = (_t(table).c.id > int(id_ranges[table][1])) & where
        removed[table] = _delete_batched(engine, table, where)
    return removed


def delete_memberships(engine: Engine, pattern: str) -> int:
    """Delete the organization memberships of the dataset's accounts."""
    member = _t("organization_membership")
    return _delete_batched(engine, "organization_membership", member.c.user_id.in_(_users(pattern)))


def delete_users(engine: Engine, pattern: str) -> int:
    """Delete the dataset's accounts."""
    user = _t("user")
    return _delete_batched(engine, "user", user.c.email.regexp_match(pattern))


def delete_organizations(engine: Engine, dataset: str) -> int:
    """Delete the dataset's organizations (exact slug)."""
    return _delete_batched(engine, "organization", _orgs(dataset))
