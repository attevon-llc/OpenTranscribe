"""Behaviour and plans of the bulk-rail and tag-sharing reads.

``tag_bulk_queries`` and ``tag_sharing_queries``; every statement is checked for an index
(``tests/app_plan.py``). Needs the migrated Postgres.
"""

from __future__ import annotations

import pytest
from app_plan import capture

from app.models.group import UserGroup
from app.models.group import UserGroupMember
from app.models.sharing import TagShare
from app.models.tag import Tag
from app.services.tags.tag_bulk_queries import delete_tag_if_unused
from app.services.tags.tag_bulk_queries import file_ids_by_uuid
from app.services.tags.tag_bulk_queries import file_organization_id
from app.services.tags.tag_bulk_queries import media_file_by_id
from app.services.tags.tag_sharing_queries import find_share
from app.services.tags.tag_sharing_queries import get_share
from app.services.tags.tag_sharing_queries import get_tag
from app.services.tags.tag_sharing_queries import group_exists
from app.services.tags.tag_sharing_queries import is_group_member
from app.services.tags.tag_sharing_queries import list_shares
from app.services.tags.tag_sharing_queries import user_exists
from tests.fixtures.tag_world import attach
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_tag
from tests.fixtures.tag_world import make_user
from tests.unit.tags._plans import assert_indexed

pytestmark = pytest.mark.unit


@pytest.fixture
def world(db_session):
    owner = make_user(db_session, "tbs_owner")
    other = make_user(db_session, "tbs_other")
    media_file = make_file(db_session, owner)
    tag = make_tag(db_session, "tbs-tag", user_id=owner.id)
    group = UserGroup(name="tbs-group", owner_id=owner.id)
    db_session.add(group)
    db_session.commit()
    db_session.add(UserGroupMember(group_id=group.id, user_id=owner.id))
    share = TagShare(
        tag_id=tag.id, shared_by_id=owner.id, target_type="user", target_user_id=other.id
    )
    db_session.add(share)
    db_session.commit()
    return owner, other, media_file, tag, group, share


def test_the_sharing_reads_find_the_grant_and_the_people(db_session, world):
    owner, other, _media_file, tag, group, share = world

    assert get_tag(db_session, tag.id) == tag
    assert get_share(db_session, tag.id, share.uuid) == share
    assert list_shares(db_session, tag.id) == [share]
    assert find_share(db_session, tag.id, other.id, None) == share
    assert find_share(db_session, tag.id, None, group.id) is None
    assert user_exists(db_session, owner.id) and not user_exists(db_session, -1)
    assert group_exists(db_session, group.id) and not group_exists(db_session, -1)
    assert is_group_member(db_session, group.id, owner.id)
    assert not is_group_member(db_session, group.id, other.id)


def test_the_bulk_reads_find_files_and_drop_only_an_unused_tag(db_session, world):
    owner, _other, media_file, tag, _group, _share = world
    lonely = make_tag(db_session, "tbs-lonely", user_id=owner.id)
    lonely_id, shared_id = lonely.id, tag.id
    attach(db_session, media_file, tag)

    assert media_file_by_id(db_session, media_file.id) == media_file
    assert file_organization_id(db_session, media_file.id) is None
    assert file_ids_by_uuid(db_session, [media_file.uuid]) == {media_file.uuid: media_file.id}
    assert delete_tag_if_unused(db_session, shared_id) == 0
    assert delete_tag_if_unused(db_session, lonely_id) == 1
    assert db_session.get(Tag, lonely_id) is None


def test_every_read_is_served_by_an_index(db_session, world):
    owner, other, media_file, tag, group, share = world

    db_session.expire_all()  # media_file_by_id is a primary-key get, answered by the identity map
    reads = [
        capture(db_session, lambda: get_tag(db_session, tag.id)),
        capture(db_session, lambda: get_share(db_session, tag.id, share.uuid)),
        capture(db_session, lambda: list_shares(db_session, tag.id)),
        capture(db_session, lambda: find_share(db_session, tag.id, other.id, None)),
        capture(db_session, lambda: user_exists(db_session, owner.id)),
        capture(db_session, lambda: group_exists(db_session, group.id)),
        capture(db_session, lambda: is_group_member(db_session, group.id, owner.id)),
        capture(db_session, lambda: file_organization_id(db_session, media_file.id)),
        capture(db_session, lambda: file_ids_by_uuid(db_session, [media_file.uuid])),
        capture(db_session, lambda: delete_tag_if_unused(db_session, tag.id)),
    ]

    assert media_file_by_id(db_session, media_file.id) is not None
    for captured in reads:
        assert_indexed(db_session, captured)
