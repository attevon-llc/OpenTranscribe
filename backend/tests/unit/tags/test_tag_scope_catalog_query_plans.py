"""Plans of the visibility and catalog reads (``tag_scope_queries``, ``tag_catalog_queries``).

Each read runs over a small world and every statement it issues is checked for an index
(``tests/app_plan.py``). Needs the migrated Postgres.
"""

from __future__ import annotations

import pytest
from app_plan import capture

from app.services.tags.tag_catalog_queries import newest_tagged_files
from app.services.tags.tag_catalog_queries import tags_on_files
from app.services.tags.tag_catalog_queries import unused_tags
from app.services.tags.tag_catalog_queries import usage_counts
from app.services.tags.tag_catalog_queries import visible_tags
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_scope_queries import openable_file_ids
from app.services.tags.tag_scope_queries import shared_with
from app.services.tags.tag_scope_queries import visible_tag_id
from app.services.tags.tag_scope_queries import visible_to
from tests.fixtures.tag_world import attach
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_tag
from tests.fixtures.tag_world import make_user
from tests.unit.tags._plans import assert_indexed
from tests.unit.tags._plans import assert_plans_cleanly

pytestmark = pytest.mark.unit


@pytest.fixture
def world(db_session):
    owner = make_user(db_session, "tsc_owner")
    media_file = make_file(db_session, owner)
    tag = make_tag(db_session, "tsc-tag", user_id=owner.id)
    attach(db_session, media_file, tag)
    return owner, media_file, tag, TagScope(owner.id, None)


def test_the_catalog_reads_find_the_tag_on_the_owners_file(db_session, world):
    owner, media_file, tag, scope = world

    assert usage_counts(db_session, scope) == {tag.id: 1}
    assert [t.id for t in visible_tags(db_session, scope, "mine")] == [tag.id]
    # Unused means no openable file carries it: the system's default tags, which a deployment's
    # database holds and a bare one does not, are unused here too; the owner's tag is not.
    unused = unused_tags(db_session, scope)
    assert tag.id not in {t.id for t in unused}
    assert all(t.user_id is None and t.organization_id is None for t in unused)
    assert [(t.id, n) for t, n in tags_on_files(db_session, scope, [media_file.id])] == [
        (tag.id, 1)
    ]
    total, files = newest_tagged_files(
        db_session, scope, tag.id, limit=5, include_quarantined=False, hidden="exclude"
    )
    assert (total, [f.id for f in files]) == (1, [media_file.id])
    assert visible_tag_id(db_session, tag.uuid, owner.id, None) == tag.id


def test_the_visibility_reads_are_served_by_indexes(db_session, world):
    owner, _media_file, tag, scope = world

    openable = capture(db_session, lambda: db_session.execute(openable_file_ids(db_session, scope)))
    shared = capture(db_session, lambda: db_session.execute(shared_with(owner.id)))
    by_uuid = capture(db_session, lambda: visible_tag_id(db_session, tag.uuid, owner.id, None))

    assert_indexed(db_session, openable)
    assert_indexed(db_session, shared)
    assert_plans_cleanly(db_session, by_uuid)
    assert visible_to(db_session, owner.id, None) is not None


def test_the_catalog_reads_are_served_by_indexes(db_session, world):
    _owner, media_file, tag, scope = world

    usage = capture(db_session, lambda: usage_counts(db_session, scope))
    visible = capture(db_session, lambda: visible_tags(db_session, scope, "all"))
    unused = capture(db_session, lambda: unused_tags(db_session, scope))
    on_files = capture(db_session, lambda: tags_on_files(db_session, scope, [media_file.id]))
    newest = capture(
        db_session,
        lambda: newest_tagged_files(
            db_session, scope, tag.id, limit=5, include_quarantined=False, hidden="exclude"
        ),
    )

    assert_indexed(db_session, usage, "file_tag")
    assert_plans_cleanly(db_session, visible)
    assert_plans_cleanly(db_session, unused)
    assert_indexed(db_session, on_files, ("tag", "file_tag"))
    assert_indexed(db_session, newest, "file_tag")
