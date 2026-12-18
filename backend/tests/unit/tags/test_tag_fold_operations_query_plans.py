"""Behaviour and plans of the fold, stored-name and vocabulary-change reads.

``tag_fold_queries``, ``tag_stored_names_queries`` and ``tag_operations_queries``; every
statement is checked for an index (``tests/app_plan.py``). Needs the migrated Postgres.
"""

from __future__ import annotations

import pytest
from app_plan import capture

from app.models.sharing import TagShare
from app.models.tag import Tag
from app.services.tags.tag_fold_queries import files_by_tag
from app.services.tags.tag_fold_queries import files_carrying
from app.services.tags.tag_fold_queries import links_of_tag_on_files
from app.services.tags.tag_fold_queries import links_of_tags
from app.services.tags.tag_fold_queries import lock_tags
from app.services.tags.tag_fold_queries import shares_of_tag
from app.services.tags.tag_fold_queries import shares_of_tags
from app.services.tags.tag_operations_queries import delete_associations
from app.services.tags.tag_operations_queries import first_system_tag
from app.services.tags.tag_operations_queries import impact_per_tag
from app.services.tags.tag_operations_queries import impact_totals
from app.services.tags.tag_operations_queries import sweep_unused_tags
from app.services.tags.tag_operations_queries import tags_with_forms
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_stored_names_queries import sources_of
from app.services.tags.tag_stored_names_queries import tenant_tags_named
from tests.fixtures.tag_world import attach
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_tag
from tests.fixtures.tag_world import make_user
from tests.unit.tags._plans import assert_indexed
from tests.unit.tags._plans import assert_plans_cleanly

pytestmark = pytest.mark.unit


@pytest.fixture
def world(db_session):
    owner = make_user(db_session, "tfo_owner")
    other = make_user(db_session, "tfo_other")
    media_file = make_file(db_session, owner)
    tag = make_tag(db_session, "tfo-tag", user_id=owner.id)
    twin = make_tag(db_session, "tfo_tag", user_id=owner.id)
    system = make_tag(db_session, "tfo-system", user_id=None)
    attach(db_session, media_file, tag)
    db_session.add(
        TagShare(
            tag_id=tag.id,
            shared_by_id=owner.id,
            target_type="user",
            target_user_id=other.id,
        )
    )
    db_session.commit()
    return owner, media_file, tag, twin, system, TagScope(owner.id, None)


def test_the_fold_and_change_reads_return_what_they_name(db_session, world):
    owner, media_file, tag, twin, system, scope = world

    assert set(lock_tags(db_session, [tag.id, twin.id])) == {tag.id, twin.id}
    assert files_carrying(db_session, [tag.id]) == [media_file.id]
    assert [link.tag_id for link in links_of_tags(db_session, [tag.id])] == [tag.id]
    assert len(links_of_tag_on_files(db_session, tag.id, [media_file.id])) == 1
    assert len(shares_of_tag(db_session, tag.id)) == 1
    assert len(shares_of_tags(db_session, [tag.id, twin.id])) == 1
    assert first_system_tag(db_session, "tfo system", besides=tag.id) == system
    assert [t.id for t in tags_with_forms(db_session, ["tfo tag"])] == [tag.id, twin.id]
    assert files_by_tag(db_session, [tag.id, twin.id]) == {tag.id: [media_file.id]}
    assert sorted(impact_per_tag(db_session, scope, [tag.id, twin.id])) == sorted(
        [(tag.id, tag.uuid, tag.name, 1, 1), (twin.id, twin.uuid, twin.name, 0, 0)]
    )
    assert impact_totals(db_session, scope, [tag.id]) == (1, 1)
    assert sources_of(db_session, ("user", owner.id)) == []
    assert tenant_tags_named(db_session, [], [owner.id], {"tfo tag"})
    assert tenant_tags_named(db_session, [], [], {"x"}) == []


def test_the_sweep_deletes_only_unused_tags_of_the_caller(db_session, world):
    _owner, _media_file, tag, twin, system, scope = world
    kept, doomed, shared_vocabulary = tag.id, twin.id, system.id

    assert sweep_unused_tags(db_session, scope, all_users=False) == 1

    db_session.expire_all()
    assert db_session.get(Tag, doomed) is None
    assert db_session.get(Tag, kept) is not None
    assert db_session.get(Tag, shared_vocabulary) is not None


def test_the_fold_and_change_reads_are_served_by_indexes(db_session, world):
    owner, media_file, tag, twin, _system, scope = world

    locked = capture(db_session, lambda: lock_tags(db_session, [tag.id, twin.id]))
    carrying = capture(db_session, lambda: files_carrying(db_session, [tag.id]))
    links = capture(db_session, lambda: links_of_tags(db_session, [tag.id]))
    on_files = capture(
        db_session, lambda: links_of_tag_on_files(db_session, tag.id, [media_file.id])
    )
    shares = capture(db_session, lambda: shares_of_tag(db_session, tag.id))
    shares_many = capture(db_session, lambda: shares_of_tags(db_session, [tag.id, twin.id]))
    per_tag = capture(db_session, lambda: impact_per_tag(db_session, scope, [tag.id]))
    totals = capture(db_session, lambda: impact_totals(db_session, scope, [tag.id]))
    removed = capture(db_session, lambda: delete_associations(db_session, [tag.id]))
    system_named = capture(db_session, lambda: first_system_tag(db_session, "x", besides=tag.id))
    with_forms = capture(db_session, lambda: tags_with_forms(db_session, ["tfo tag"]))
    by_tag = capture(db_session, lambda: files_by_tag(db_session, [tag.id, twin.id]))
    sources = capture(db_session, lambda: sources_of(db_session, ("user", owner.id)))
    tenant_tags = capture(
        db_session, lambda: tenant_tags_named(db_session, [], [owner.id], {"tfo tag"})
    )

    assert_indexed(db_session, locked)
    assert_indexed(db_session, carrying)
    assert_indexed(db_session, links)
    assert_indexed(db_session, on_files)
    assert_indexed(db_session, shares)
    assert_indexed(db_session, shares_many)
    assert_indexed(db_session, per_tag, "tag")
    assert_indexed(db_session, totals, "file_tag")
    assert_indexed(db_session, removed)
    assert_indexed(db_session, system_named)
    assert_indexed(db_session, with_forms)
    assert_indexed(db_session, by_tag)
    assert_plans_cleanly(db_session, sources)
    assert_plans_cleanly(db_session, tenant_tags)
