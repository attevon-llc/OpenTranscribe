"""Promoting many tags reads the vocabulary once, not once per tag.

The system-tag lookup, the namesake lookup, the files lookup and the row lock ran four times per
tag (six reads per tag with the fold's own two). They run once now; only the fold's two reads per
folded group remain per tag.
"""

from __future__ import annotations

import pytest
from app_plan import capture

from app.services.tags.tag_operations import TagMutations
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_scope import TagWriteRights
from tests.fixtures.tag_world import attach
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_tag
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def _selects_for(db, label: str, how_many: int) -> int:
    owner = make_user(db, label)
    media_file = make_file(db, owner)
    ids = []
    for position in range(how_many):
        tag = make_tag(db, f"{label}-{position}", user_id=owner.id)
        make_tag(db, f"{label}_{position}", user_id=owner.id)  # a namesake to fold in
        attach(db, media_file, tag)
        ids.append(tag.id)
    mutations = TagMutations(db, TagWriteRights(TagScope(owner.id, None), can_write_system=True))
    statements = capture(db, lambda: mutations.promote(ids, across_tenants=False))
    return sum(1 for c in statements if c.statement.lstrip().upper().startswith(("SELECT", "WITH")))


FOLD_READS_PER_TAG = 2


def test_the_reads_beyond_the_fold_do_not_grow_with_the_number_of_tags(db_session):
    few = _selects_for(db_session, "psc_few", 2)
    many = _selects_for(db_session, "psc_many", 6)

    assert many - few <= FOLD_READS_PER_TAG * 4, (few, many)
