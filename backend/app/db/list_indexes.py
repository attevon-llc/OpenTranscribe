"""Indexes that serve the user-facing keyset-paged lists; the runner builds them concurrently.

Each one is ``(scope key, sort key, id)``: the equality the list always filters on, then the
sort, then the primary key that makes the order total. A B-tree is read in either direction, so
an ascending index serves both ``ASC NULLS LAST`` and ``DESC NULLS FIRST`` (PostgreSQL 17 docs,
"Indexes and ORDER BY"), which is the NULL placement every one of these lists keeps. No
revision: they add no column or constraint, so there is nothing for the detection ladder to key
on, and ``migrations._retry_concurrent_indexes`` builds them on every start until they exist
(``CREATE INDEX CONCURRENTLY``, so a build never blocks writes).

Docs: https://www.postgresql.org/docs/17/indexes-ordering.html,
https://www.postgresql.org/docs/17/indexes-expressional.html
"""

from __future__ import annotations

from app.core.enums import STUCK_CANDIDATE_STATUSES
from app.db.concurrent_indexes import IndexSpec

#: ``GET /files`` "mine" in its default sort, newest upload first.
GALLERY_USER_UPLOAD = IndexSpec(
    "ix_media_file_user_upload_time_id", "media_file", ("user_id", "upload_time", "id")
)

#: ``GET /files`` "mine" in each other sort of the gallery's menu (``file_route_queries.
#: _GALLERY_SORTS``). Without them a heavy owner's every keyset page read all of their files and
#: sorted them (``tests/unit/files/test_gallery_query_plans.py``).
GALLERY_USER_COMPLETED = IndexSpec(
    "ix_media_file_user_completed_at_id", "media_file", ("user_id", "completed_at", "id")
)
GALLERY_USER_FILENAME = IndexSpec(
    "ix_media_file_user_filename_id", "media_file", ("user_id", "filename", "id")
)
GALLERY_USER_DURATION = IndexSpec(
    "ix_media_file_user_duration_id", "media_file", ("user_id", "duration", "id")
)
GALLERY_USER_FILE_SIZE = IndexSpec(
    "ix_media_file_user_file_size_id", "media_file", ("user_id", "file_size", "id")
)

#: ``GET /files/trash`` for a member (their own trash) ...
TRASH_USER = IndexSpec(
    "ix_media_file_trash_user",
    "media_file",
    ("user_id", "deleted_at", "id"),
    where="deleted_at IS NOT NULL",
)
#: ... and for an organization admin (the organization's whole trash). Partial, so both stay
#: as small as the trash.
TRASH_ORG = IndexSpec(
    "ix_media_file_trash_org",
    "media_file",
    ("organization_id", "deleted_at", "id"),
    where="deleted_at IS NOT NULL",
)

#: ``GET /files/management/stuck``: the files that may be stuck (``STUCK_CANDIDATE_STATUSES``),
#: by key. Partial, so each holds only the unfinished files and a page walks from its cursor
#: instead of reading and sorting the whole stuck set. The first serves a caller's own files (the
#: owner is the leading key), the second a platform role that lists every owner's.
_STUCK_STATUSES = ", ".join(f"'{s.value}'" for s in STUCK_CANDIDATE_STATUSES)
_STUCK_WHERE = f"status IN ({_STUCK_STATUSES})"
STUCK_USER = IndexSpec(
    "ix_media_file_stuck_user_id", "media_file", ("user_id", "id"), where=_STUCK_WHERE
)
STUCK_ALL = IndexSpec("ix_media_file_stuck_id", "media_file", ("id",), where=_STUCK_WHERE)

MEDIA_FILE_LIST_INDEXES = (
    GALLERY_USER_UPLOAD,
    GALLERY_USER_COMPLETED,
    GALLERY_USER_FILENAME,
    GALLERY_USER_DURATION,
    GALLERY_USER_FILE_SIZE,
    TRASH_USER,
    TRASH_ORG,
    STUCK_USER,
    STUCK_ALL,
)

#: ``GET /chat/conversations``: most recently active first. The expression must be the one the
#: query sorts on, ``coalesce(last_message_at, created_at)``, or the planner cannot match it.
CHAT_CONVERSATION_RECENCY = IndexSpec(
    "ix_chat_conversation_user_recency",
    "chat_conversation",
    ("user_id", "(COALESCE(last_message_at, created_at))", "id"),
)

#: ``GET /collections/{uuid}/shares``: newest share first.
COLLECTION_SHARE_RECENT = IndexSpec(
    "ix_collection_share_collection_created",
    "collection_share",
    ("collection_id", "created_at", "id"),
)

#: ``GET /watch-sources/{uuid}/files``: newest tracking row first.
WATCH_SOURCE_FILE_RECENT = IndexSpec(
    "ix_watch_source_file_source_created",
    "watch_source_file",
    ("watch_source_id", "created_at", "id"),
)

#: ``GET /speakers`` (the full list): ``SPEAKER_nn`` labels in number order, then everything else.
#: The expression is ``speaker_list_queries.SPEAKER_NUMBER`` verbatim: at most nine digits, so
#: the cast cannot overflow and an INSERT of any name can never fail on this index.
SPEAKER_USER_NUMBER = IndexSpec(
    "ix_speaker_user_number",
    "speaker",
    (
        "user_id",
        "(CASE WHEN name ~ '^SPEAKER_[0-9]{1,9}$' THEN CAST(substr(name, 9) AS INTEGER) "
        "ELSE 999 END)",
        "id",
    ),
)

#: ``GET /admin/users?sort=name``: ``lower(full_name), id``, the order ``user_queries.
#: list_users_by_name`` pages in. The expression must be the query's, ``lower(full_name)``.
USER_NAME_ORDER = IndexSpec("ix_user_lower_full_name_id", "user", ("(lower(full_name))", "id"))

#: The takedown review lists (``admin_file_queries.takedown_review_pred``): newest takedown
#: first, legal-hold-only rows (no takedown time) last, then id. Partial on the predicate the
#: lists filter on, so they hold only the rare taken-down and held files; ``is_quarantined``
#: alone implies it, so the takedowns-only list uses them too (PostgreSQL 17, "Partial
#: Indexes"). ``DESC NULLS LAST`` is spelled out: the order is not a backward scan of the
#: ascending default (https://www.postgresql.org/docs/17/indexes-ordering.html).
TAKEDOWN_REVIEW = IndexSpec(
    "ix_media_file_takedown_review",
    "media_file",
    ("quarantined_at DESC NULLS LAST", "id DESC"),
    where="is_quarantined OR legal_hold",
)
#: ... and an organization administrator's, inside the organization.
ORG_TAKEDOWN_REVIEW = IndexSpec(
    "ix_media_file_org_takedown_review",
    "media_file",
    ("organization_id", "quarantined_at DESC NULLS LAST", "id DESC"),
    where="is_quarantined OR legal_hold",
)

TAKEDOWN_REVIEW_INDEXES = (TAKEDOWN_REVIEW, ORG_TAKEDOWN_REVIEW)

#: ``GET /legal/acknowledgments`` instance-wide: newest acceptance first. Read backward, so the
#: ascending index serves ``accepted_at DESC, id DESC`` (PostgreSQL 17, "Indexes and ORDER BY").
LEGAL_ACCEPTANCE_RECENT = IndexSpec(
    "ix_legal_acceptance_accepted_at_id", "legal_acceptance", ("accepted_at", "id")
)
#: ... and ``?organization=current`` for an organization administrator.
LEGAL_ACCEPTANCE_ORG_RECENT = IndexSpec(
    "ix_legal_acceptance_org_accepted_at_id",
    "legal_acceptance",
    ("organization_id", "accepted_at", "id"),
)

LEGAL_ACCEPTANCE_INDEXES = (LEGAL_ACCEPTANCE_RECENT, LEGAL_ACCEPTANCE_ORG_RECENT)
