"""Stand-ins and builders the tag suites share.

Every committed tag change ends in ``TagChange.announce``, which drops cached lists and
enqueues ``update_file_tags_index``. :func:`record_changes` captures the announcements
instead of performing them; :func:`record_reindex` captures only the Celery call, for tests
that want the real announcement. :func:`rights_for` and friends build the services bound to
a caller the way a request would. The share helper grants access to one file through a
single-file collection, the only file-share path the permission service knows.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from typing import Any

from app.services.tags.tag_catalog import TagCatalog
from app.services.tags.tag_operations import TagMutations
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_scope import TagWriteRights
from app.services.tags.tag_service import TagChange
from fixtures.auth_read_commit import is_auth_read_commit
from fixtures.media_rows import add_collection_share


@dataclass
class ReindexRecorder:
    """Stands in for the Celery task: the ids of every ``delay`` call, one list per call."""

    calls: list[list[int]] = field(default_factory=list)

    def delay(self, file_ids: Any) -> None:
        self.calls.append(list(file_ids))


def record_reindex(monkeypatch) -> ReindexRecorder:
    """Swap ``update_file_tags_index`` for a recorder where the announcement looks it up."""
    from app.tasks.search import search_file_field_tasks

    stand_in = ReindexRecorder()
    monkeypatch.setattr(search_file_field_tasks, "update_file_tags_index", stand_in)
    return stand_in


@dataclass
class ChangeRecorder:
    """Every ``TagChange`` announced while installed, in order; none is performed."""

    changes: list[TagChange] = field(default_factory=list)

    @property
    def calls(self) -> list[dict[str, Any]]:
        """The announcements as plain data: changed files, acting user, vocabulary-wide flag."""
        return [
            {
                "files": change.affected_files(),
                "actor_id": change.actor_id,
                "vocabulary_wide": change.vocabulary_wide,
            }
            for change in self.changes
        ]


def record_changes(monkeypatch) -> ChangeRecorder:
    """Capture every ``TagChange.announce`` instead of touching Redis or Celery."""
    seen = ChangeRecorder()

    def capture(change: TagChange, db) -> list[int]:
        seen.changes.append(change)
        return change.affected_files()

    monkeypatch.setattr(TagChange, "announce", capture)
    return seen


def rights_for(
    user_id: int,
    organization_id: int | None = None,
    *,
    can_write_system: bool = False,
    is_org_admin: bool = False,
    refused: bool = False,
) -> TagWriteRights:
    """The write rights a request by ``user_id`` in ``organization_id`` would carry."""
    return TagWriteRights(
        scope=TagScope(user_id, organization_id),
        can_write_system=can_write_system,
        is_org_admin=is_org_admin,
        refused=refused,
    )


def mutations_for(db, user_id: int, organization_id: int | None = None, **rights) -> TagMutations:
    """:class:`TagMutations` for a caller (see :func:`rights_for` for the keyword rights)."""
    return TagMutations(db, rights_for(user_id, organization_id, **rights))


def catalog_for(db, user_id: int, organization_id: int | None = None, **rights) -> TagCatalog:
    """:class:`TagCatalog` for a caller (see :func:`rights_for` for the keyword rights)."""
    return TagCatalog(db, rights_for(user_id, organization_id, **rights))


def count_commits(monkeypatch, db) -> list[int]:
    """Wrap ``db.commit`` so a test can tell whether (and how often) a handler ran it.

    The auth dependencies end their read transaction with a commit
    (``end_read_transaction``); that is connection hygiene, not a write, so it is not counted.
    """
    seen: list[int] = []
    real_commit = db.commit

    def commit_and_count():
        if not is_auth_read_commit():
            seen.append(1)
        return real_commit()

    monkeypatch.setattr(db, "commit", commit_and_count)
    return seen


def share_file(db, owner, target, media_file, permission: str = "viewer") -> None:
    """Give ``target`` ``permission`` on ``media_file`` via a one-file collection of ``owner``."""
    add_collection_share(db, owner, media_file, target, permission=permission)
