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
from app.models.watch_source import WatchSourceFile

pytestmark = pytest.mark.unit

SPECS = {
    list_indexes.GALLERY_USER_UPLOAD: (
        MediaFile,
        "CREATE INDEX CONCURRENTLY ix_media_file_user_upload_time_id "
        "ON media_file (user_id, upload_time, id)",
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
}


@pytest.mark.parametrize("spec", list(SPECS), ids=lambda s: s.name)
def test_each_index_is_scope_then_sort_then_id_and_the_model_declares_it(spec):
    model, sql = SPECS[spec]
    assert spec.create_sql() == sql
    assert spec.columns[-1] == "id", "the primary key must make the order total"
    assert spec.name in {i.name for i in cast(Table, model.__table__).indexes}


def test_the_runner_builds_every_list_index():
    source = inspect.getsource(migrations._retry_concurrent_indexes)
    for name in (
        "MEDIA_FILE_LIST_INDEXES",
        "CHAT_CONVERSATION_RECENCY",
        "COLLECTION_SHARE_RECENT",
        "WATCH_SOURCE_FILE_RECENT",
    ):
        assert name in source, name
    assert set(list_indexes.MEDIA_FILE_LIST_INDEXES) == {
        list_indexes.GALLERY_USER_UPLOAD,
        list_indexes.TRASH_USER,
        list_indexes.TRASH_ORG,
    }
