"""``collections_on_files`` reads every tenant's collections in one statement.

Red before: an ``UNSCOPED`` page spanning N tenants issued one collection read per tenant
(``tenant_collections_on_files`` inside a loop). The statement is EXPLAINed with
``enable_seqscan = off`` (``tests/app_plan.py``). Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

import pytest
from app_plan import capture

from app.services.media_collections import collection_visibility_queries as q
from app.services.media_collections.collection_visibility import collections_on_files
from tests.fixtures.media_rows import add_collection
from tests.fixtures.plan_asserts import assert_indexed
from tests.fixtures.tag_world import join
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def test_the_cross_tenant_read_uses_an_index(db_session):
    assert_indexed(
        db_session,
        capture(db_session, lambda: q.collections_on_files_in_own_tenant(db_session, [1, 2], 1)),
    )


def test_a_page_over_many_tenants_costs_the_same_number_of_statements(db_session):
    user = make_user(db_session, "cvq")
    orgs = [make_org(db_session, f"cvq{i}") for i in range(3)]
    for org in orgs:
        join(db_session, org, user)
    personal = make_file(db_session, user)
    org_files = [make_file(db_session, user, org.id) for org in orgs]
    add_collection(db_session, user, personal, name="mine")
    for org, media in zip(orgs, org_files, strict=True):
        add_collection(db_session, user, media, name=f"org-{org.id}", organization_id=org.id)
    file_ids = [personal.id, *(media.id for media in org_files)]

    collections_on_files(db_session, file_ids, user.id)  # warm the session's identity map
    one_tenant = capture(
        db_session, lambda: collections_on_files(db_session, file_ids[:1], user.id)
    )
    all_tenants = capture(db_session, lambda: collections_on_files(db_session, file_ids, user.id))

    assert len(all_tenants) == len(one_tenant)
    named = collections_on_files(db_session, file_ids, user.id)
    assert set(named) == set(file_ids)
