"""The four lists that reached the wire unbounded page by keyset cursor (ruling K11, BE-10a).

The SCIM token list, both watch-source email config lists and the speaker profile list each
walk ``limit=10`` pages over 25 seeded rows: every row once, in the list's order, the last
cursor ``None``. Each statement is then EXPLAINed with ``enable_seqscan = off``: the index the
v504 revision (or the primary key) provides must serve it. Before BE-10a these functions took
no ``limit`` and returned every row. Needs Postgres (pending the wave run).
"""

from __future__ import annotations

import uuid as uuid_pkg

import pytest
from app_plan import assert_no_seq_scan
from app_plan import explain_last

from app.models.email_notification_config import EmailNotificationConfig
from app.models.email_notification_config import WatchSourceEmail
from app.models.speaker import SpeakerProfile
from app.services.scim import scim_token_service
from app.services.scim.scim_token_queries import token_page
from app.services.speakers import speaker_profile_queries as spq
from app.services.watch_sources import watch_email_queries as weq
from tests.fixtures.cursor_pages import walk_pages
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user
from tests.fixtures.tenant_rows import make_watch_source

pytestmark = pytest.mark.unit

SEEDED = 25
LIMIT = 10


def assert_walk_exact(pages: list[list], cursors: list[str | None], expected: list[int]) -> None:
    assert [len(p) for p in pages] == [LIMIT, LIMIT, SEEDED - 2 * LIMIT]
    assert [c is None for c in cursors] == [False, False, True]
    assert [row.id for page in pages for row in page] == expected


# --- SCIM tokens ------------------------------------------------------------------------


def _seed_tokens(db) -> list[int]:
    return [
        int(scim_token_service.issue_token(db, name=f"t-{n}", created_by=None)[0].id)
        for n in range(SEEDED)
    ]


def test_scim_tokens_walk_newest_first(db_session):
    ids = set(_seed_tokens(db_session))
    pages, cursors = walk_pages(
        lambda c: scim_token_service.list_tokens(db_session, limit=LIMIT, cursor=c)
    )
    seen = [row.id for page in pages for row in page if row.id in ids]
    assert seen == sorted(ids, reverse=True)
    assert cursors[-1] is None


def test_scim_token_page_reads_the_primary_key(db_session):
    _seed_tokens(db_session)
    plan = explain_last(
        db_session, lambda: token_page(db_session, limit=LIMIT, cursor=None), forced=True
    )
    assert_no_seq_scan(plan, ("scim_token",))


# --- watch-source email configs -------------------------------------------------------


def _seed_configs(db, prefix: str) -> list[EmailNotificationConfig]:
    rows = [
        EmailNotificationConfig(name=f"{prefix}-{n:02d}", provider="smtp") for n in range(SEEDED)
    ]
    db.add_all(rows)
    db.commit()
    return rows


def _only(prefix: str, pages: list[list]) -> list[list]:
    return [[r for r in page if r.name.startswith(prefix)] for page in pages]


def test_email_configs_walk_in_name_order(db_session):
    prefix = f"aaa-{uuid_pkg.uuid4().hex[:6]}"
    rows = _seed_configs(db_session, prefix)
    pages, cursors = walk_pages(
        lambda c: weq.list_email_configs_with_links(db_session, limit=LIMIT, cursor=c)
    )
    names = [r.name for page in _only(prefix, pages) for r in page]
    assert names == sorted(r.name for r in rows)
    assert cursors[-1] is None


def test_available_configs_exclude_the_linked_ones_and_page(db_session):
    owner = make_user(db_session, "avail")
    source = make_watch_source(db_session, user_id=owner.id, org_id=None)
    prefix = f"aab-{uuid_pkg.uuid4().hex[:6]}"
    rows = _seed_configs(db_session, prefix)
    db_session.add(WatchSourceEmail(watch_source_id=source.id, email_config_id=rows[3].id))
    db_session.commit()

    pages, cursors = walk_pages(
        lambda c: weq.list_configs_not_linked(db_session, source.id, limit=LIMIT, cursor=c)
    )
    names = [r.name for page in _only(prefix, pages) for r in page]
    assert names == sorted(r.name for r in rows if r.id != rows[3].id)
    assert cursors[-1] is None


@pytest.mark.parametrize("which", ["with_links", "not_linked"])
def test_email_config_pages_read_the_name_index(db_session, which):
    owner = make_user(db_session, "plan")
    source = make_watch_source(db_session, user_id=owner.id, org_id=None)
    _seed_configs(db_session, f"plan-{uuid_pkg.uuid4().hex[:6]}")
    call = {
        "with_links": lambda: weq.list_email_configs_with_links(db_session, limit=LIMIT),
        "not_linked": lambda: weq.list_configs_not_linked(db_session, source.id, limit=LIMIT),
    }[which]
    plan = explain_last(db_session, call, forced=True)
    assert_no_seq_scan(plan, ("email_notification_config",))


# --- speaker profiles ------------------------------------------------------------------


def _seed_profiles(db, org_id: int | None) -> list[int]:
    owner = make_user(db, "profiles")
    rows = [
        SpeakerProfile(user_id=owner.id, organization_id=org_id, name=f"p-{n:02d}")
        for n in range(SEEDED)
    ]
    db.add_all(rows)
    db.commit()
    return [int(r.id) for r in rows]


def test_speaker_profiles_walk_newest_first(db_session):
    org = make_org(db_session, "profiles")
    ids = _seed_profiles(db_session, org.id)
    scope = SpeakerProfile.organization_id == org.id
    pages, cursors = walk_pages(
        lambda c: spq.list_profiles(db_session, scope, limit=LIMIT, cursor=c)
    )
    assert_walk_exact(pages, cursors, sorted(ids, reverse=True))


def test_speaker_profile_page_reads_the_tenant_index(db_session):
    org = make_org(db_session, "profiles-plan")
    _seed_profiles(db_session, org.id)
    scope = SpeakerProfile.organization_id == org.id
    plan = explain_last(
        db_session, lambda: spq.list_profiles(db_session, scope, limit=LIMIT), forced=True
    )
    assert_no_seq_scan(plan, ("speaker_profile",))


@pytest.mark.parametrize("which", ["find_email_config", "links_of_source", "find_link"])
def test_the_other_email_reads_use_an_index(db_session, which):
    owner = make_user(db_session, "email-reads")
    source = make_watch_source(db_session, user_id=owner.id, org_id=None)
    (config,) = _seed_configs(db_session, f"one-{uuid_pkg.uuid4().hex[:6]}")[:1]
    db_session.add(WatchSourceEmail(watch_source_id=source.id, email_config_id=config.id))
    db_session.commit()
    call = {
        "find_email_config": lambda: weq.find_email_config(db_session, str(config.uuid)),
        "links_of_source": lambda: weq.links_of_source(db_session, source.id),
        "find_link": lambda: weq.find_link(db_session, source.id, config.id),
    }[which]
    assert call() is not None
    plan = explain_last(db_session, call, forced=True)
    assert_no_seq_scan(plan, ("email_notification_config", "watch_source_email"))
