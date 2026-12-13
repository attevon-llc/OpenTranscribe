"""The keyset list indexes: their DDL, the model declarations, and the runner that builds them.

Pure (no database): the plan tests of each list family prove the planner uses them.
"""

from __future__ import annotations

import inspect
from typing import cast

import pytest
from sqlalchemy import Table

from app.db import list_indexes
from app.db import migrations
from app.models.chat import ChatConversation
from app.models.media import MediaFile
from app.models.sharing import CollectionShare
from app.models.speaker import Speaker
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


def test_the_speaker_index_holds_exactly_the_expression_the_list_sorts_on():
    from sqlalchemy.dialects import postgresql

    from app.services.speaker_list_queries import SPEAKER_NUMBER
    from app.services.speaker_list_queries import SPEAKER_NUMBER_PATTERN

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
    }


def test_every_gallery_sort_has_its_owner_index():
    from app.services.file_route_queries import _GALLERY_SORTS

    led = {s.columns[1] for s in list_indexes.MEDIA_FILE_LIST_INDEXES if s.columns[0] == "user_id"}
    assert set(_GALLERY_SORTS) <= led, sorted(set(_GALLERY_SORTS) - led)
