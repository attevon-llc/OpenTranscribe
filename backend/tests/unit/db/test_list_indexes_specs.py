"""The runner-built list and lookup indexes: their DDL, the model declarations, the runner.

Pure (no database): the plan tests of each list family prove the planner uses them.
"""

from __future__ import annotations

import inspect
from typing import cast

import pytest
from sqlalchemy import Table

from app.db import list_indexes
from app.db import lookup_indexes
from app.db import migrations
from app.models.chat import ChatConversation
from app.models.legal_acceptance import LegalAcceptance
from app.models.media import MediaFile
from app.models.sharing import CollectionShare
from app.models.speaker import Speaker
from app.models.user import User
from app.models.watch_source import WatchSourceFile

pytestmark = pytest.mark.unit

SPECS = {
    list_indexes.GALLERY_USER_UPLOAD: (
        MediaFile,
        "CREATE INDEX CONCURRENTLY ix_media_file_user_upload_time_id "
        "ON media_file (user_id, upload_time, id)",
    ),
    list_indexes.GALLERY_USER_COMPLETED: (
        MediaFile,
        "CREATE INDEX CONCURRENTLY ix_media_file_user_completed_at_id "
        "ON media_file (user_id, completed_at, id)",
    ),
    list_indexes.GALLERY_USER_FILENAME: (
        MediaFile,
        "CREATE INDEX CONCURRENTLY ix_media_file_user_filename_id "
        "ON media_file (user_id, filename, id)",
    ),
    list_indexes.GALLERY_USER_DURATION: (
        MediaFile,
        "CREATE INDEX CONCURRENTLY ix_media_file_user_duration_id "
        "ON media_file (user_id, duration, id)",
    ),
    list_indexes.GALLERY_USER_FILE_SIZE: (
        MediaFile,
        "CREATE INDEX CONCURRENTLY ix_media_file_user_file_size_id "
        "ON media_file (user_id, file_size, id)",
    ),
    list_indexes.TRASH_USER: (
        MediaFile,
        "CREATE INDEX CONCURRENTLY ix_media_file_trash_user "
        "ON media_file (user_id, deleted_at, id) WHERE deleted_at IS NOT NULL",
    ),
    list_indexes.TRASH_ORG: (
        MediaFile,
        "CREATE INDEX CONCURRENTLY ix_media_file_trash_org "
        "ON media_file (organization_id, deleted_at, id) WHERE deleted_at IS NOT NULL",
    ),
    list_indexes.STUCK_USER: (
        MediaFile,
        "CREATE INDEX CONCURRENTLY ix_media_file_stuck_user_id ON media_file (user_id, id) "
        "WHERE status IN ('pending', 'processing', 'error', 'orphaned')",
    ),
    list_indexes.STUCK_ALL: (
        MediaFile,
        "CREATE INDEX CONCURRENTLY ix_media_file_stuck_id ON media_file (id) "
        "WHERE status IN ('pending', 'processing', 'error', 'orphaned')",
    ),
    list_indexes.CHAT_CONVERSATION_RECENCY: (
        ChatConversation,
        "CREATE INDEX CONCURRENTLY ix_chat_conversation_user_recency "
        "ON chat_conversation (user_id, (COALESCE(last_message_at, created_at)), id)",
    ),
    list_indexes.COLLECTION_SHARE_RECENT: (
        CollectionShare,
        "CREATE INDEX CONCURRENTLY ix_collection_share_collection_created "
        "ON collection_share (collection_id, created_at, id)",
    ),
    list_indexes.LEGAL_ACCEPTANCE_RECENT: (
        LegalAcceptance,
        "CREATE INDEX CONCURRENTLY ix_legal_acceptance_accepted_at_id "
        "ON legal_acceptance (accepted_at, id)",
    ),
    list_indexes.LEGAL_ACCEPTANCE_ORG_RECENT: (
        LegalAcceptance,
        "CREATE INDEX CONCURRENTLY ix_legal_acceptance_org_accepted_at_id "
        "ON legal_acceptance (organization_id, accepted_at, id)",
    ),
    list_indexes.WATCH_SOURCE_FILE_RECENT: (
        WatchSourceFile,
        "CREATE INDEX CONCURRENTLY ix_watch_source_file_source_created "
        "ON watch_source_file (watch_source_id, created_at, id)",
    ),
    list_indexes.SPEAKER_USER_NUMBER: (
        Speaker,
        "CREATE INDEX CONCURRENTLY ix_speaker_user_number ON speaker (user_id, "
        "(CASE WHEN name ~ '^SPEAKER_[0-9]{1,9}$' THEN CAST(substr(name, 9) AS INTEGER) "
        "ELSE 999 END), id)",
    ),
}


@pytest.mark.parametrize("spec", list(SPECS), ids=lambda s: s.name)
def test_each_index_is_scope_then_sort_then_id_and_the_model_declares_it(spec):
    model, sql = SPECS[spec]
    assert spec.create_sql() == sql
    assert spec.columns[-1] == "id", "the primary key must make the order total"
    assert spec.name in {i.name for i in cast(Table, model.__table__).indexes}


@pytest.mark.parametrize(
    "spec",
    [spec for spec in {**SPECS} if spec.where],
    ids=lambda s: s.name,
)
def test_the_model_declares_the_same_partial_predicate_as_the_spec(spec):
    """The runner builds the spec's DDL; the model declaration must carry the same predicate text,
    or a database built from one and a schema compared against the other drift apart."""
    model, _sql = SPECS[spec]
    index = next(i for i in cast(Table, model.__table__).indexes if i.name == spec.name)
    declared = index.dialect_options["postgresql"]["where"]
    assert str(declared) == spec.where


def test_the_speaker_index_holds_exactly_the_expression_the_list_sorts_on():
    from sqlalchemy.dialects import postgresql

    from app.services.speakers.speaker_list_queries import SPEAKER_NUMBER
    from app.services.speakers.speaker_list_queries import SPEAKER_NUMBER_PATTERN

    compiled = str(
        SPEAKER_NUMBER.element.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert compiled == (
        f"CASE WHEN (speaker.name ~ '{SPEAKER_NUMBER_PATTERN}') "
        "THEN CAST(substr(speaker.name, 9) AS INTEGER) ELSE 999 END"
    )
    assert f"name ~ '{SPEAKER_NUMBER_PATTERN}'" in list_indexes.SPEAKER_USER_NUMBER.columns[1]


def test_the_runner_builds_every_list_index():
    source = inspect.getsource(migrations._retry_concurrent_indexes)
    for name in (
        "MEDIA_FILE_LIST_INDEXES",
        "CHAT_CONVERSATION_RECENCY",
        "COLLECTION_SHARE_RECENT",
        "LEGAL_ACCEPTANCE_INDEXES",
        "WATCH_SOURCE_FILE_RECENT",
        "SPEAKER_USER_NUMBER",
    ):
        assert name in source, name
    assert set(list_indexes.MEDIA_FILE_LIST_INDEXES) == {
        list_indexes.GALLERY_USER_UPLOAD,
        list_indexes.GALLERY_USER_COMPLETED,
        list_indexes.GALLERY_USER_FILENAME,
        list_indexes.GALLERY_USER_DURATION,
        list_indexes.GALLERY_USER_FILE_SIZE,
        list_indexes.TRASH_USER,
        list_indexes.TRASH_ORG,
        list_indexes.STUCK_USER,
        list_indexes.STUCK_ALL,
    }


def test_every_gallery_sort_has_its_owner_index():
    from app.services.files.file_route_queries import _GALLERY_SORTS

    led = {s.columns[1] for s in list_indexes.MEDIA_FILE_LIST_INDEXES if s.columns[0] == "user_id"}
    assert set(_GALLERY_SORTS) <= led, sorted(set(_GALLERY_SORTS) - led)


#: The other runner-built indexes the listing plan tests proved: not (scope, sort, id) shaped.
OTHER_SPECS = {
    list_indexes.USER_NAME_ORDER: (
        User,
        'CREATE INDEX CONCURRENTLY ix_user_lower_full_name_id ON "user" ((lower(full_name)), id)',
    ),
    list_indexes.TAKEDOWN_REVIEW: (
        MediaFile,
        "CREATE INDEX CONCURRENTLY ix_media_file_takedown_review ON media_file "
        "(quarantined_at DESC NULLS LAST, id DESC) WHERE is_quarantined OR legal_hold",
    ),
    list_indexes.ORG_TAKEDOWN_REVIEW: (
        MediaFile,
        "CREATE INDEX CONCURRENTLY ix_media_file_org_takedown_review ON media_file "
        "(organization_id, quarantined_at DESC NULLS LAST, id DESC) "
        "WHERE is_quarantined OR legal_hold",
    ),
    lookup_indexes.USER_LOWER_EMAIL_UNIQUE: (
        User,
        'CREATE UNIQUE INDEX CONCURRENTLY uq_user_lower_email ON "user" ((lower(email)))',
    ),
    lookup_indexes.USER_SUPER_ADMIN: (
        User,
        'CREATE INDEX CONCURRENTLY ix_user_super_admin_id ON "user" (id) '
        "WHERE role = 'super_admin'",
    ),
}


@pytest.mark.parametrize("spec", list(OTHER_SPECS), ids=lambda s: s.name)
def test_each_lookup_and_review_index_has_its_ddl_and_the_model_declares_it(spec):
    model, sql = OTHER_SPECS[spec]
    assert spec.create_sql() == sql
    assert spec.name in {i.name for i in cast(Table, model.__table__).indexes}


def test_the_runner_builds_the_lookup_and_review_indexes():
    source = inspect.getsource(migrations._retry_concurrent_indexes)
    for name in ("TAKEDOWN_REVIEW_INDEXES", "USER_NAME_ORDER", "USER_LOOKUP_INDEXES"):
        assert name in source, name
    assert set(list_indexes.TAKEDOWN_REVIEW_INDEXES) == {
        list_indexes.TAKEDOWN_REVIEW,
        list_indexes.ORG_TAKEDOWN_REVIEW,
    }
    assert set(lookup_indexes.USER_LOOKUP_INDEXES) == {lookup_indexes.USER_SUPER_ADMIN}
    assert "ensure_email_index" in source
    assert lookup_indexes.USER_LOWER_EMAIL.create_sql() == (
        'CREATE INDEX CONCURRENTLY ix_user_lower_email ON "user" ((lower(email)))'
    )


@pytest.mark.parametrize("with_holds", [True, False])
def test_the_review_lists_filter_on_the_review_index_predicate(with_holds):
    """Word for word the index predicate (or, takedowns only, one arm that implies it)."""
    from sqlalchemy.dialects import postgresql

    from app.services.files.admin_file_queries import takedown_review_pred

    compiled = str(
        takedown_review_pred(include_legal_holds=with_holds).compile(dialect=postgresql.dialect())
    ).replace("media_file.", "")
    where = list_indexes.TAKEDOWN_REVIEW.where
    assert where is not None and where == list_indexes.ORG_TAKEDOWN_REVIEW.where
    assert compiled == (where if with_holds else where.split(" OR ")[0])
