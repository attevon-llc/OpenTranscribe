"""Trigram (``pg_trgm``) GIN indexes for the substring searches; built concurrently after startup.

``ILIKE '%x%'`` cannot use a B-tree: a leading wildcard has no sorted prefix. Three searches read
every row of a table that grows with the product: the instance-wide and the organization file
pickers (``admin_file_search``: ``media_file.filename`` / ``title``), the admin account search
(``user_queries.search_users_paginated``) and the share picker (``user_queries.search_directory``:
``user.email`` / ``full_name``). A GIN index over ``gin_trgm_ops`` serves ``LIKE`` and ``ILIKE``
with a leading wildcard directly, so a plain index on the column is enough: no ``lower()``
expression, and the query compares the column as it is.

Not indexed, on purpose: every other substring search is first narrowed by an index on its tenant
or owner column and reads only that slice (chat titles by user, speaker clusters and profiles by
tenant, watch-source history by source), runs over a table that stays small (organizations, summary
prompts) or is served elsewhere (transcript text is searched in OpenSearch; a trigram index over
every transcript word would cost more on each write than the one count query it would serve).

A term under three characters has no trigram to look up, so PostgreSQL scans the whole index
(PostgreSQL docs, pgtrgm, "Index Support") and the planner usually prefers the ordered keyset walk
that stops after one page; such a term is common, so that walk ends early. It stays correct, only
unindexed, and the request's statement timeout bounds the worst case.

No detection rung keys on these: v500 creates the extension they need (its rung probes the
extension, not the indexes) and
``migrations._retry_concurrent_indexes`` builds them on every start until they exist, skipping
(with a warning) while the extension is missing.

Docs: https://www.postgresql.org/docs/17/pgtrgm.html,
https://www.postgresql.org/docs/17/sql-createindex.html#SQL-CREATEINDEX-CONCURRENTLY.
"""

from __future__ import annotations

from app.db.concurrent_indexes import IndexSpec

#: The extension the operator class ``gin_trgm_ops`` belongs to.
EXTENSION = "pg_trgm"


def _gin(name: str, table: str, column: str) -> IndexSpec:
    return IndexSpec(
        name,
        table,
        (f"{column} gin_trgm_ops",),
        method="gin",
        requires_extension=EXTENSION,
    )


#: ``title_or_filename_matches``: ``filename ILIKE p OR title ILIKE p``, one bitmap-OR of both.
MEDIA_FILE_FILENAME_TRGM = _gin("ix_media_file_filename_trgm", "media_file", "filename")
MEDIA_FILE_TITLE_TRGM = _gin("ix_media_file_title_trgm", "media_file", "title")

#: ``user_text_matches``: ``email ILIKE p OR full_name ILIKE p``.
USER_EMAIL_TRGM = _gin("ix_user_email_trgm", "user", "email")
USER_FULL_NAME_TRGM = _gin("ix_user_full_name_trgm", "user", "full_name")

MEDIA_FILE_TRIGRAM_INDEXES = (MEDIA_FILE_FILENAME_TRGM, MEDIA_FILE_TITLE_TRGM)
USER_TRIGRAM_INDEXES = (USER_EMAIL_TRGM, USER_FULL_NAME_TRGM)
TRIGRAM_INDEXES = MEDIA_FILE_TRIGRAM_INDEXES + USER_TRIGRAM_INDEXES
