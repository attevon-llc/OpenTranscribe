"""Plans and results of the legal lookups: acceptances, the processing gate, file owners.

Each repository function of ``legal/acceptance_queries.py`` (the page has its own natural-plan
module, ``tests/unit/privacy/test_legal_acceptance_query_plans.py``) and ``legal/processing_gate_queries.py``
runs under ``explain_last(..., forced=True)`` (``tests/app_plan.py``): a plan that still scans a
named table sequentially has no usable index. Results are asserted beside the plans so a plan
of the wrong statement cannot pass. Needs Postgres.
"""

from __future__ import annotations

import pytest
from app_plan import assert_no_seq_scan
from app_plan import explain_last

from app.legal import acceptance_queries as aq
from app.legal import processing_gate_queries as gq
from app.legal import registry
from app.legal.acceptance import record_acceptance
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def _doc() -> registry.LegalDocument:
    return registry.list_documents()[0]


def test_a_users_and_an_organizations_acceptance_are_found_by_index(db_session):
    db, doc = db_session, _doc()
    org = make_org(db, "legal-plan")
    user, other = make_user(db, "legal-plan"), make_user(db, "legal-plan-other")
    mine, _ = record_acceptance(db, user.id, doc, None)
    for_org, _ = record_acceptance(
        db,
        user.id,
        doc,
        None,
        organization_id=org.id,
        organization_uuid=org.uuid,
        scope="organization",
    )

    assert aq.find_acceptance(db, user.id, doc) == mine
    assert aq.find_acceptance(db, other.id, doc) is None
    assert aq.find_org_acceptance(db, org.uuid, doc) == for_org
    assert aq.organization_uuid(db, org.id) == org.uuid
    docs = registry.list_documents()
    assert aq.user_acceptances(db, user.id, docs) == {doc.key: mine}
    assert aq.user_acceptances(db, other.id, docs) == {}
    assert aq.org_acceptances(db, org.uuid, docs) == {doc.key: for_org}
    assert aq.user_acceptances(db, user.id, []) == {}
    for call in (
        lambda: aq.find_acceptance(db, user.id, doc),
        lambda: aq.find_org_acceptance(db, org.uuid, doc),
        lambda: aq.user_acceptances(db, user.id, docs),
        lambda: aq.org_acceptances(db, org.uuid, docs),
    ):
        assert_no_seq_scan(explain_last(db, call, forced=True), "legal_acceptance")
    plan = explain_last(db, lambda: aq.organization_uuid(db, org.id), forced=True)
    assert_no_seq_scan(plan, "organization")


def test_the_gate_probes_are_index_lookups(db_session):
    db, doc = db_session, _doc()
    org = make_org(db, "gate-plan")
    user, other = make_user(db, "gate-plan"), make_user(db, "gate-plan-other")
    record_acceptance(db, user.id, doc, None)
    record_acceptance(
        db,
        other.id,
        doc,
        None,
        organization_id=org.id,
        organization_uuid=org.uuid,
        scope="organization",
    )

    docs = registry.list_documents()
    assert gq.user_accepted_keys(db, user.id, docs) == {doc.key}
    assert gq.user_accepted_keys(db, other.id, docs) == set()  # an org acceptance is not personal
    assert gq.org_accepted_keys(db, org.id, docs) == {doc.key}
    assert gq.org_accepted_keys(db, org.id + 1_000_000, docs) == set()
    assert gq.user_accepted_keys(db, user.id, []) == set()
    for call in (
        lambda: gq.user_accepted_keys(db, user.id, docs),
        lambda: gq.org_accepted_keys(db, org.id, docs),
    ):
        assert_no_seq_scan(explain_last(db, call, forced=True), "legal_acceptance")


def test_a_files_owner_and_row_are_read_by_a_unique_key(db_session):
    db = db_session
    org = make_org(db, "gate-file")
    owner = make_user(db, "gate-file")
    media = make_file(db, owner, org.id)

    assert gq.file_owner(db, file_id=media.id) == (owner.id, org.id)
    assert gq.file_owner(db, file_uuid=str(media.uuid)) == (owner.id, org.id)
    assert gq.file_owner(db, file_id=-1) is None
    assert gq.media_file(db, media.id) is media
    db.expunge(media)
    for call in (
        lambda: gq.file_owner(db, file_id=media.id),
        lambda: gq.file_owner(db, file_uuid=str(media.uuid)),
        lambda: gq.media_file(db, media.id),
    ):
        assert_no_seq_scan(explain_last(db, call, forced=True), "media_file")
