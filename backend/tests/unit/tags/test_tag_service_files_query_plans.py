"""Behaviour and plans of the name-resolution reads and the file-link reads.

``tag_service_queries`` and ``tag_files_queries``; every statement is checked for an index
(``tests/app_plan.py``). Needs the migrated Postgres.
"""

from __future__ import annotations

import pytest
from app_plan import capture

from app.services.tags.tag_files_queries import association
from app.services.tags.tag_files_queries import attached_tag_named
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_service_queries import by_forms
from app.services.tags.tag_service_queries import by_names
from app.services.tags.tag_service_queries import carried_by
from app.services.tags.tag_service_queries import file_owner_ids
from app.services.tags.tag_service_queries import first_by_form
from app.services.tags.tag_service_queries import first_by_name
from app.services.tags.tag_service_queries import tags_by_uuid
from app.services.tags.tag_service_queries import tags_in_reach
from app.services.tags.tag_service_queries import tags_in_reach_by_id
from tests.fixtures.tag_world import attach
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_tag
from tests.fixtures.tag_world import make_user
from tests.unit.tags._plans import assert_indexed
from tests.unit.tags._plans import assert_plans_cleanly

pytestmark = pytest.mark.unit


@pytest.fixture
def world(db_session):
    owner = make_user(db_session, "tsf_owner")
    media_file = make_file(db_session, owner)
    tag = make_tag(db_session, "tsf-tag", user_id=owner.id)
    attach(db_session, media_file, tag)
    return owner, media_file, tag, TagScope(owner.id, None)


def test_the_lookups_find_the_tag_by_form_name_and_file(db_session, world):
    owner, media_file, tag, scope = world

    assert first_by_form(db_session, scope, "tsf tag") == tag
    assert first_by_name(db_session, scope, "tsf-tag") == tag
    assert by_forms(db_session, scope, ["tsf tag"]) == [tag]
    assert by_names(db_session, scope, ["tsf-tag"]) == [tag]
    assert carried_by(db_session, None, media_file.id, "tsf tag") == tag
    assert tags_by_uuid(db_session, [tag.uuid]) == {tag.uuid: tag}
    assert tag in tags_in_reach(db_session, scope)
    # The reach is the owner's tags plus the system's, and a deployment's database already holds
    # the system ones (the default tags); the owner's own row is the only one this test made.
    in_reach = tags_in_reach_by_id(db_session, scope)
    assert [t.id for t in in_reach if t.user_id == owner.id] == [tag.id]
    assert {t.user_id for t in in_reach} <= {owner.id, None}
    assert [t.id for t in in_reach] == sorted(t.id for t in in_reach)
    assert file_owner_ids(db_session, [media_file.id]) == [owner.id]
    assert association(db_session, media_file.id, tag.id) is not None
    assert attached_tag_named(db_session, media_file.id, "tsf-tag") == tag
    assert association(db_session, media_file.id, tag.id + 1000) is None


def test_the_resolution_reads_are_served_by_indexes(db_session, world):
    owner, media_file, tag, scope = world

    by_uuid = capture(db_session, lambda: tags_by_uuid(db_session, [tag.uuid]))
    reach = capture(db_session, lambda: tags_in_reach(db_session, scope))
    reach_by_id = capture(db_session, lambda: tags_in_reach_by_id(db_session, scope))
    form = capture(db_session, lambda: first_by_form(db_session, scope, "tsf tag"))
    name = capture(db_session, lambda: first_by_name(db_session, scope, "tsf-tag"))
    forms = capture(db_session, lambda: by_forms(db_session, scope, ["tsf tag"]))
    names = capture(db_session, lambda: by_names(db_session, scope, ["tsf-tag"]))
    carried = capture(db_session, lambda: carried_by(db_session, None, media_file.id, "tsf tag"))
    owners = capture(db_session, lambda: file_owner_ids(db_session, [media_file.id]))
    link = capture(db_session, lambda: association(db_session, media_file.id, tag.id))
    named = capture(db_session, lambda: attached_tag_named(db_session, media_file.id, "tsf-tag"))

    assert_indexed(db_session, by_uuid)
    assert_indexed(db_session, owners)
    assert_indexed(db_session, link)
    assert_indexed(db_session, named, "file_tag")
    assert_indexed(db_session, carried, "file_tag")
    for reads in (reach, reach_by_id, form, name, forms, names):
        assert_plans_cleanly(db_session, reads)
