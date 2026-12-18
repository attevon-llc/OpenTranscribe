"""The cross-tenant repair reads once per batch, and each read is served by an index."""

from __future__ import annotations

import pytest
from app_plan import capture

from app.models.tag import FileTag
from app.services.tags.tag_tenant_repair import repair_cross_tenant_file_tags
from app.services.tags.tag_tenant_repair_queries import find_tag
from app.services.tags.tag_tenant_repair_queries import links_for_pairs
from app.services.tags.tag_tenant_repair_queries import stray_links
from tests.fixtures.tag_world import attach
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_tag
from tests.fixtures.tag_world import make_user
from tests.unit.tags._plans import assert_indexed

pytestmark = pytest.mark.unit


def _strays(db, label: str, how_many: int):
    """``how_many`` org files, each carrying the same personal tag (another tenant's)."""
    owner = make_user(db, label)
    org = make_org(db, label)
    personal = make_tag(db, f"{label}-word", user_id=owner.id)
    for _ in range(how_many):
        attach(db, make_file(db, owner, org.id), personal)
    return owner, org, personal


def test_the_reads_find_the_strays_and_their_pairs(db_session):
    owner, org, personal = _strays(db_session, "ttr_find", 2)

    rows = stray_links(db_session, 0, 10)
    mine = [r for r in rows if r.tag.id == personal.id]
    assert len(mine) == 2 and all(r.file_organization_id == org.id for r in mine)
    pairs = {(r.file_id, personal.id) for r in mine}
    assert set(links_for_pairs(db_session, pairs)) == pairs
    assert links_for_pairs(db_session, []) == {}
    assert find_tag(db_session, personal.name, None, owner.id) == personal


def test_the_reads_are_served_by_indexes(db_session):
    owner, _org, personal = _strays(db_session, "ttr_plan", 1)
    link = db_session.query(FileTag).filter(FileTag.tag_id == personal.id).one()
    pair = (int(link.media_file_id), personal.id)

    assert_indexed(
        db_session, capture(db_session, lambda: find_tag(db_session, "x", None, owner.id))
    )
    assert_indexed(db_session, capture(db_session, lambda: links_for_pairs(db_session, [pair])))
    assert_indexed(db_session, capture(db_session, lambda: stray_links(db_session, 0, 5)), "tag")


def _repair_selects(db, label: str, how_many: int) -> int:
    _strays(db, label, how_many)
    statements = capture(db, lambda: repair_cross_tenant_file_tags(db))
    return sum(1 for c in statements if c.statement.lstrip().upper().startswith("SELECT"))


def test_the_selects_do_not_grow_with_the_number_of_strays(db_session):
    few = _repair_selects(db_session, "ttr_few", 2)
    many = _repair_selects(db_session, "ttr_many", 8)

    assert many <= few + 2, (few, many)
