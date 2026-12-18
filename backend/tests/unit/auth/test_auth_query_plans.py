"""The auth and session statements plan the way a sign-in needs them, on a library-sized world.

Every statement of ``app/auth/refresh_token_queries.py`` (the session plane), and of the MFA,
auth-config, group, group-mapping, invitation and service-token query modules, is captured and
explained in natural mode as the request role over ``plan_worlds.LIBRARY_SEED``: 20,000
directory accounts beside 52 owners, and ``refresh_token`` rows the way rotation leaves them
(thousands per heavy owner, ten of them live). Needs Postgres.

Where it applies: (a) the index that should serve the statement is read, (b) no sequential scan
of a big table (``user``, ``media_file``), (c) the account column is in the index condition,
(d) no spill and no JIT (``app_plan``), (e) a user's live sessions are found without reading
their spent ones. The configuration tables (``auth_config``, ``group_mapping``,
``user_invitation``, ``service_token``) hold a handful of rows on any deployment; their plans
are read for (b) and (d) only.

The negative cases drop the index under test inside the test's own transaction (rolled back)
and require the same assertion to fail: proof the assertion can see the index go.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from typing import Any

import plan_worlds as pw
import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import assert_scope_in_index_cond
from app_plan import explain_last
from app_plan import render
from app_plan import rows_read
from plan_worlds import LIBRARY_SEED
from plan_worlds import index_names_read
from plan_worlds import indexes_led_by
from sqlalchemy import text

from app.auth import refresh_token_queries as rq
from app.services.access import group_queries
from app.services.accounts import service_token_queries
from app.services.auth import auth_config_queries
from app.services.auth import group_mapping_queries
from app.services.auth import invitation_queries
from app.services.auth import mfa_queries
from tests.fixtures.query_budget import count_at_two_sizes

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED

BIG_TABLES = ("user", "media_file", "speaker", "transcript_segment", "chat_message")
ACTIVE_INDEX = "idx_refresh_token_active"


def _plan(db, call) -> dict[str, Any]:
    plan: dict[str, Any] = explain_last(db, call, analyze=True)
    assert_no_seq_scan(plan, BIG_TABLES)
    return plan


def _reads_one_of(plan: dict[str, Any], names: set[str]) -> None:
    assert index_names_read(plan) & names, f"none of {sorted(names)} read\n{render(plan)}"


def _scalar(db, sql: str, **params) -> Any:
    return db.execute(text(sql), params).scalar()


def _drop(db, index: str) -> None:
    db.execute(text(f'DROP INDEX "{index}"'))


# --- the session plane ----------------------------------------------------------------------


def _live_sessions_found_without_the_spent_ones(db, user_id: int, call) -> None:
    plan = _plan(db, call)
    assert_index_used(plan, ACTIVE_INDEX)
    assert_scope_in_index_cond(plan, "refresh_token", "user_id")
    read = rows_read(plan, "refresh_token")
    assert read <= 2 * pw.ACTIVE_SESSIONS_BIG, f"{read} session rows read\n{render(plan)}"


@pytest.mark.parametrize("dropped", [False, True], ids=["indexed", "index-dropped"])
def test_a_users_live_sessions_skip_their_spent_rows(seed_session, seed_handle, dropped):
    db, user_id = seed_session, seed_handle["big_a"]
    assert len(rq.list_active_sessions(db, user_id)) == pw.ACTIVE_SESSIONS_BIG
    assert len(rq.lock_active_sessions(db, user_id)) == pw.ACTIVE_SESSIONS_BIG
    calls = (
        lambda: rq.list_active_sessions(db, user_id),
        lambda: rq.lock_active_sessions(db, user_id),
    )
    if dropped:
        _drop(db, ACTIVE_INDEX)
        for call in calls:
            with pytest.raises(AssertionError):
                _live_sessions_found_without_the_spent_ones(db, user_id, call)
        return
    for call in calls:
        _live_sessions_found_without_the_spent_ones(db, user_id, call)


def test_the_session_ceiling_ranks_only_live_sessions(seed_session, seed_handle):
    db, user_id = seed_session, seed_handle["big_a"]

    revoked = rq.revoke_beyond_newest(db, user_id, 4, None)
    assert len(revoked) == pw.ACTIVE_SESSIONS_BIG - 4
    plan = _plan(db, lambda: rq.revoke_beyond_newest(db, user_id, 2, None))
    assert_index_used(plan, ACTIVE_INDEX)
    assert rows_read(plan, "refresh_token") <= 4 * pw.ACTIVE_SESSIONS_BIG, render(plan)


def test_a_bulk_revoke_and_a_family_revoke_start_from_the_live_rows(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    ceiling = db.execute(
        text(
            "SELECT absolute_expires_at FROM refresh_token WHERE user_id = :u "
            "AND revoked_at IS NULL AND expires_at > now() ORDER BY id LIMIT 1"
        ),
        {"u": h["big_b"]},
    ).scalar_one()

    live = rq.live_tokens(db, h["big_b"])
    assert len(live) > pw.ACTIVE_SESSIONS_BIG
    assert [t for t in live if t.revoked_at is not None] == []
    family = rq.revoke_live_family(db, h["big_b"], ceiling)
    assert len(family) == pw.ACTIVE_SESSIONS_BIG  # control: every live row shares the far ceiling
    for call in (
        lambda: rq.live_tokens(db, h["big_a"]),
        lambda: rq.revoke_live_family(db, h["big_a"], ceiling),
        lambda: rq.revoke_live_family(db, h["big_a"], None),
    ):
        plan = _plan(db, call)
        assert_index_used(plan, ACTIVE_INDEX)
        assert_scope_in_index_cond(plan, "refresh_token", "user_id")


def test_a_presented_token_is_found_by_its_unique_keys(seed_session, seed_handle):
    db, user_id = seed_session, seed_handle["big_a"]
    row = db.execute(
        text(
            "SELECT token_hash, jti FROM refresh_token WHERE user_id = :u "
            "AND revoked_at IS NULL AND expires_at > now() ORDER BY id LIMIT 1"
        ),
        {"u": user_id},
    ).one()
    token_hash, jti = str(row[0]), str(row[1])

    by_hash = rq.get_by_token_hash(db, token_hash)
    by_jti = rq.get_by_jti(db, jti)
    assert by_hash is not None
    assert by_jti is not None
    assert (by_hash.jti, by_jti.token_hash) == (jti, token_hash)
    plan = _plan(db, lambda: rq.get_by_token_hash(db, token_hash))
    _reads_one_of(plan, indexes_led_by(db, "refresh_token", "token_hash"))
    plan = _plan(db, lambda: rq.get_by_jti(db, jti))
    _reads_one_of(plan, indexes_led_by(db, "refresh_token", "jti"))
    assert rq.claim_unrevoked(db, jti) is not None
    assert rq.claim_unrevoked(db, jti) is None  # control: a spent token claims nothing
    plan = _plan(db, lambda: rq.claim_unrevoked(db, jti))
    _reads_one_of(plan, indexes_led_by(db, "refresh_token", "jti"))


def test_the_expiry_sweep_and_the_user_reads_are_keyed(seed_session, seed_handle):
    db, user_id = seed_session, seed_handle["big_a"]
    by_id = indexes_led_by(db, "user", "id")

    assert rq.user_uuid(db, user_id) == str(
        _scalar(db, 'SELECT uuid FROM "user" WHERE id = :u', u=user_id)
    )
    plan = _plan(db, lambda: rq.user_uuid(db, user_id))
    _reads_one_of(plan, by_id)
    plan = _plan(db, lambda: rq.lock_user_row(db, user_id))
    _reads_one_of(plan, by_id)
    swept = rq.delete_expired(db, datetime.now(UTC))
    assert swept > 0
    assert rq.delete_expired(db, datetime.now(UTC)) == 0
    _plan(db, lambda: rq.delete_expired(db, datetime.now(UTC)))


# --- MFA, auth configuration, invitations ---------------------------------------------------


def test_an_accounts_mfa_row_is_one_index_probe(seed_session):
    db = seed_session
    enrolled = int(_scalar(db, "SELECT min(user_id) FROM user_mfa"))

    assert mfa_queries.get_user_mfa(db, enrolled) is not None
    assert mfa_queries.count_totp_enabled(db) > 0
    plan = _plan(db, lambda: mfa_queries.get_user_mfa(db, enrolled))
    _reads_one_of(plan, indexes_led_by(db, "user_mfa", "user_id"))
    _plan(db, lambda: mfa_queries.count_totp_enabled(db))


def test_configuration_and_invitation_reads_touch_no_big_table(seed_session, seed_handle):
    from app.models.auth_config import AuthConfig
    from app.models.invitation import UserInvitation

    db = seed_session
    key = f"plan-{uuid_pkg.uuid4().hex[:10]}"
    db.add(AuthConfig(config_key=key, category="plan-world", config_value="1"))
    db.add(
        UserInvitation(
            email=f"{key}@example.com",
            token_hash=uuid_pkg.uuid4().hex,
            expires_at=datetime(2099, 1, 1, tzinfo=UTC),
            created_by_id=seed_handle["big_a"],
        )
    )
    db.flush()

    assert [
        c.config_key
        for c in auth_config_queries.configs_by_category(db, ["plan-world"])["plan-world"]
    ] == [key]
    assert list(auth_config_queries.get_configs_by_keys(db, [key, "absent"])) == [key]
    assert f"{key}@example.com" in {
        i.email for i in invitation_queries.list_invitations(db, include_inactive=False)
    }
    _plan(db, lambda: auth_config_queries.configs_by_category(db, ["plan-world"]))
    _plan(db, lambda: auth_config_queries.get_configs_by_keys(db, [key]))
    _plan(db, lambda: invitation_queries.list_invitations(db, include_inactive=False))
    _plan(db, lambda: invitation_queries.list_invitations(db, include_inactive=True))


# --- groups and group mappings --------------------------------------------------------------


def test_group_membership_reads_are_keyed_by_group_and_member(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    group = h["group_a"]
    member = int(
        _scalar(db, "SELECT min(user_id) FROM user_group_member WHERE group_id = :g", g=group)
    )
    org_groups = [
        int(r[0])
        for r in db.execute(
            text("SELECT id FROM user_group WHERE organization_id = :o"), {"o": h["org_a"]}
        )
    ]

    assert group_queries.get_membership(db, group, member) is not None
    assert group_queries.count_members(db, group) > 0
    assert group in {
        g.id for g in group_queries.list_groups_for_member(db, member, organization_id=h["org_a"])
    }
    assert sum(group_queries.member_counts_by_group(db, org_groups).values()) > 0
    assert group_queries.roles_by_group(db, org_groups, member) == {group: "member"}
    assert group_queries.group_name_taken(db, h["big_a"], "lib-group-1") is True
    members = group_queries.list_members_with_users(db, group)
    assert members
    assert [m for m in members if m.user is None] == []

    plan = _plan(db, lambda: group_queries.get_membership(db, group, member))
    assert_scope_in_index_cond(plan, "user_group_member", "user_id")
    for call in (
        lambda: group_queries.count_members(db, group),
        lambda: group_queries.list_members_with_users(db, group),
        lambda: group_queries.member_counts_by_group(db, org_groups),
    ):
        plan = _plan(db, call)
        assert_scope_in_index_cond(plan, "user_group_member", "group_id")
    for per_member in (
        lambda: group_queries.list_groups_for_member(db, member, organization_id=h["org_a"]),
        lambda: group_queries.roles_by_group(db, org_groups, member),
    ):
        plan = _plan(db, per_member)
        assert_scope_in_index_cond(plan, "user_group_member", "user_id")
    # The world's 20 groups are one page, which a sequential scan rightly reads whole; a
    # directory of 20,000 accounts that make groups is what the owner's index is for.
    _groups_of_directory_accounts(db)
    plan = _plan(db, lambda: group_queries.group_name_taken(db, h["big_a"], "lib-group-1"))
    _reads_one_of(plan, indexes_led_by(db, "user_group", "owner_id"))
    assert_scope_in_index_cond(plan, "user_group", "owner_id")


#: Groups the directory accounts own in ``test_group_membership_reads_are_keyed_...`` (one each).
DIRECTORY_GROUPS = 2_000


def _groups_of_directory_accounts(db) -> None:
    made = db.execute(
        text(
            "INSERT INTO user_group (uuid, name, owner_id) "
            "SELECT gen_random_uuid(), 'plan-dir-group-' || u.id, u.id FROM \"user\" u "
            "WHERE u.email LIKE 'plan-lib-dir-%' ORDER BY u.id LIMIT :n"
        ),
        {"n": DIRECTORY_GROUPS},
    ).rowcount
    assert made == DIRECTORY_GROUPS
    db.execute(text("ANALYZE user_group"))


def test_group_mapping_reads_touch_no_big_table(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    group = h["group_a"]

    assert group_mapping_queries.list_directory_member_rows(db, [group]) == []  # all manual
    assert [g.id for g in group_mapping_queries.get_groups_by_ids(db, [group])] == [group]
    _plan(db, lambda: group_mapping_queries.list_directory_member_rows(db, [group]))
    _plan(db, lambda: group_mapping_queries.list_mappings_for_source(db, "ldap"))
    _plan(db, lambda: group_mapping_queries.list_mappings(db, None))
    _plan(db, lambda: group_mapping_queries.get_groups_by_ids(db, [group]))


# --- service accounts and tokens ------------------------------------------------------------


def test_a_service_account_is_found_among_the_directory_by_its_index(seed_session, seed_handle):
    db = seed_session
    person = db.execute(
        text('SELECT uuid FROM "user" WHERE id = :u'), {"u": seed_handle["directory_a"]}
    ).scalar_one()

    assert service_token_queries.get_service_account(db, person) is None
    plan = _plan(db, lambda: service_token_queries.get_service_account(db, person))
    _reads_one_of(plan, indexes_led_by(db, "user", "uuid"))
    plan = _plan(
        db, lambda: service_token_queries.list_service_accounts(db, before_uuid=None, limit=50)
    )
    assert_index_used(plan, "ix_user_service_account_uuid")


def _in_flight(db, owner: int | None) -> int:
    scope = "" if owner is None else "AND user_id = :u "
    return int(
        _scalar(
            db,
            "SELECT count(*) FROM media_file WHERE status IN "
            f"('pending', 'queued', 'downloading', 'processing', 'cancelling') {scope}",
            u=owner,
        )
    )


def test_a_service_accounts_in_flight_files_read_its_status_index(seed_session, seed_handle):
    """An account's in-flight count never reads its finished library.

    An ordinary account owns a sliver of the platform's queue, and its count is a probe of the
    ``(user_id, status)`` index. A heavy owner here holds 40% of the queue, and the planner
    rightly reads the platform's in-flight rows by ``status`` instead (2.5x its own, far below
    its 20,000 files): asserted as that bound, not as an index name.
    """
    db, h = seed_session, seed_handle
    light, heavy = h["small_member_a"], h["big_a"]

    assert 0 < service_token_queries.count_in_flight_files(db, light) <= _in_flight(db, light)
    plan = _plan(db, lambda: service_token_queries.count_in_flight_files(db, light))
    assert_scope_in_index_cond(plan, "media_file", "user_id")
    assert_scope_in_index_cond(plan, "media_file", "status")
    assert rows_read(plan, "media_file") <= _in_flight(db, light), render(plan)

    assert 0 < service_token_queries.count_in_flight_files(db, heavy) <= _in_flight(db, heavy)
    plan = _plan(db, lambda: service_token_queries.count_in_flight_files(db, heavy))
    assert_scope_in_index_cond(plan, "media_file", "status")
    assert rows_read(plan, "media_file") <= _in_flight(db, None), render(plan)


def test_token_writes_and_lookups_touch_no_big_table(seed_session, seed_handle):
    db, owner = seed_session, seed_handle["big_a"]
    missing = uuid_pkg.uuid4()

    assert service_token_queries.get_token_for_owner(db, owner, missing, for_update=True) is None
    assert service_token_queries.uuids_for_token_ids(db, [-1]) == {}
    for call in (
        lambda: service_token_queries.get_token_for_owner(db, owner, missing, for_update=False),
        lambda: service_token_queries.uuids_for_token_ids(db, [-1]),
        lambda: service_token_queries.touch_last_used(db, -1),
        lambda: service_token_queries.mark_revoked(db, -1, owner),
        lambda: service_token_queries.shorten_expiry(db, -1, 1),
        lambda: service_token_queries.set_replaced_by(db, -1, -2),
    ):
        _plan(db, call)


def test_the_category_listing_costs_one_statement_for_any_number_of_categories(
    seed_session, seed_handle
):
    from app.models.auth_config import AuthConfig

    db = seed_session
    tag = uuid_pkg.uuid4().hex[:8]
    categories = [f"budget-{tag}-{i}" for i in range(12)]
    for category in categories:
        db.add(AuthConfig(config_key=f"{category}-key", category=category, config_value="1"))
    db.flush()
    result: dict[str, list[AuthConfig]] = {}

    def call(size: int) -> None:
        result.clear()
        result.update(auth_config_queries.configs_by_category(db, categories[:size]))

    def control(size: int) -> None:
        assert len(result) == size and all(len(rows) == 1 for rows in result.values()), (
            f"control: {len(result)} categories answered, {size} asked"
        )

    count_at_two_sizes(call, db.connection(), budget=1, control=control)
