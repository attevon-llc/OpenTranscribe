"""``delete_personal_tags``: the one tag clean-up that account deletion and GDPR erasure share.

Behaviour (a user's personal tags go, the tenant's stay de-attributed, system tags are never
touched) and plans (each statement is served by an index). Needs the migrated Postgres.
"""

from __future__ import annotations

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from sqlalchemy import select

from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.tags.tag_queries import delete_personal_tags
from tests.fixtures.tag_world import attach
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_tag
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def _world(db):
    owner = make_user(db, "ptd_owner")
    colleague = make_user(db, "ptd_colleague")
    org = make_org(db, "ptd")
    colleague_file = make_file(db, colleague, org.id)
    personal = make_tag(db, "ptd-personal", user_id=owner.id)
    shared = make_tag(db, "ptd-org", user_id=owner.id, org_id=org.id)
    system = make_tag(db, "ptd-system", user_id=None)
    attach(db, colleague_file, personal)
    attach(db, colleague_file, shared)
    return owner.id, personal.id, shared.id, system.id


def test_personal_tags_go_and_org_tags_survive_without_their_author(db_session):
    owner, personal, shared, system = _world(db_session)

    deleted = delete_personal_tags(db_session, owner)
    db_session.expire_all()

    assert deleted == 1, "one personal tag was the user's"
    assert db_session.get(Tag, personal) is None
    kept = db_session.get(Tag, shared)
    assert kept is not None and kept.user_id is None and kept.organization_id is not None
    assert db_session.get(Tag, system) is not None, "system tags are shared vocabulary"
    surviving_links = db_session.scalars(select(FileTag.tag_id)).all()
    assert personal not in surviving_links and shared in surviving_links


def test_a_user_with_no_tags_deletes_nothing(db_session):
    stranger = make_user(db_session, "ptd_stranger")

    assert delete_personal_tags(db_session, stranger.id) == 0


def test_every_statement_is_served_by_an_index(db_session):
    owner, *_ = _world(db_session)

    captured = capture(db_session, lambda: delete_personal_tags(db_session, owner))

    assert len(captured) == 4, [c.statement for c in captured]
    for statement in captured:
        plan = app_explain(db_session, statement, forced=True)
        assert_no_seq_scan(plan, "file_tag" if "file_tag" in statement.statement else "tag")
