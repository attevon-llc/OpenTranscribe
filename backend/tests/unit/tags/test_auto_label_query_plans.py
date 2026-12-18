"""Behaviour and plans of the auto-label reads (``auto_label_queries``)."""

from __future__ import annotations

import pytest
from app_plan import capture

from app.models.collection import Collection
from app.models.collection import CollectionMember
from app.models.topic import TopicSuggestion
from app.models.upload_batch import UploadBatch
from app.services.tags.auto_label_queries import batch_files
from app.services.tags.auto_label_queries import collection_member
from app.services.tags.auto_label_queries import suggestions_for_files
from app.services.tags.auto_label_queries import tenant_collection_names
from app.services.tags.auto_label_queries import upload_batch
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_user
from tests.unit.tags._plans import assert_indexed
from tests.unit.tags._plans import assert_plans_cleanly

pytestmark = pytest.mark.unit


@pytest.fixture
def world(db_session):
    owner = make_user(db_session, "alq_owner")
    batch = UploadBatch(user_id=owner.id, source="upload")
    db_session.add(batch)
    db_session.commit()
    media_file = make_file(db_session, owner)
    media_file.upload_batch_id = batch.id
    collection = Collection(name="alq-collection", user_id=owner.id)
    db_session.add(collection)
    db_session.commit()
    db_session.add(CollectionMember(collection_id=collection.id, media_file_id=media_file.id))
    db_session.add(TopicSuggestion(media_file_id=media_file.id, user_id=owner.id))
    db_session.commit()
    return owner, batch, media_file, collection


def test_the_reads_find_the_batch_its_files_and_the_collection(db_session, world):
    owner, batch, media_file, collection = world

    assert upload_batch(db_session, batch.id) == batch
    assert batch_files(db_session, batch.id) == [media_file]
    assert [s.media_file_id for s in suggestions_for_files(db_session, [media_file.id])] == [
        media_file.id
    ]
    assert suggestions_for_files(db_session, []) == []
    assert collection_member(db_session, collection.id, media_file.id) is not None
    assert (collection.id, "alq-collection") in tenant_collection_names(db_session, owner.id, None)


def test_the_reads_are_served_by_indexes(db_session, world):
    owner, batch, media_file, collection = world

    assert_indexed(db_session, capture(db_session, lambda: upload_batch(db_session, batch.id)))
    assert_indexed(db_session, capture(db_session, lambda: batch_files(db_session, batch.id)))
    assert_indexed(
        db_session,
        capture(db_session, lambda: suggestions_for_files(db_session, [media_file.id])),
    )
    assert_indexed(
        db_session,
        capture(db_session, lambda: collection_member(db_session, collection.id, media_file.id)),
    )
    assert_plans_cleanly(
        db_session, capture(db_session, lambda: tenant_collection_names(db_session, owner.id, None))
    )
