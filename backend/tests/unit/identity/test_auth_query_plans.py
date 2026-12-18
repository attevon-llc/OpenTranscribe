"""The auth services' statements plan over a library-sized world, and batch where they loop.

Every statement of the queries modules under ``services/auth`` is captured and explained as the
request role (``app_plan``) over ``plan_worlds.LIBRARY_SEED``, which holds live ``refresh_token``
and ``user_mfa`` rows. Needs Postgres.

Asserted per statement: (a) the planner has an index to use for every table it reads (explained
forced off sequential scans, which proves an index *can* serve the statement even where the
seeded table is too small for the planner to choose it), (b) no spill and no JIT (``app_plan``
refuses both when it explains).

The per-row reads the services used to issue are one statement now: the session-cap sweep reads
every offender's address at once and the env migration reads every existing key at once
(``test_the_batched_reads_issue_one_statement_however_many_keys``).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from plan_worlds import LIBRARY_SEED

from app.auth import auth_config_queries
from app.auth.auth_config_service import AUDIT_KEYSET
from app.services.accounts import user_queries as uq
from app.services.auth import auth_mail_queries as amq
from app.services.auth import auth_token_queries as atq
from app.services.auth import demo_session_queries as dsq
from app.services.auth import directory_sync_queries as dyq
from app.services.auth import group_mapping_queries as gmq
from app.services.auth import invitation_queries as iq
from app.services.auth import mfa_queries as mq
from app.services.auth import session_cap_queries as scq

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED


def _calls(db: Any, h: Any) -> dict[str, Callable[[], object]]:
    uid = h["big_a"]
    now = datetime.now(UTC)
    return {
        "get_config": lambda: auth_config_queries.get_config(db, "ldap_enabled"),
        "list_category": lambda: auth_config_queries.list_category(db, "ldap"),
        "existing_config_keys": lambda: auth_config_queries.existing_config_keys(
            db, ["a", "b", "c"]
        ),
        "audit_rows": lambda: auth_config_queries.audit_rows(
            db,
            config_key=None,
            config_keys=["a", "b"],
            after=None,
            order_by=AUDIT_KEYSET.order_by(),
            limit=51,
        ),
        "find_email_config": lambda: amq.find_email_config(
            db, "00000000-0000-0000-0000-000000000000"
        ),
        "demo_licence_rows": lambda: dsq.demo_licence_rows(db, uid),
        "active_ldap_users_below_super_admin": lambda: dyq.active_ldap_users_below_super_admin(db),
        "get_enabled_totp": lambda: mq.get_enabled_totp(db, h["small_member_a"]),
        "users_over_session_limit": lambda: scq.users_over_session_limit(db, 5),
        "get_email_by_user_id": lambda: uq.get_email_by_user_id(db, [uid, h["big_b"]]),
        "count_verification_tokens_since": lambda: atq.count_verification_tokens_since(
            db, uid, now - timedelta(hours=1)
        ),
        "find_verification_token": lambda: atq.find_verification_token(db, "0" * 64),
        "count_reset_tokens_since": lambda: atq.count_reset_tokens_since(
            db, uid, now - timedelta(hours=1)
        ),
        "find_live_reset_token": lambda: atq.find_live_reset_token(db, "0" * 64, now),
        "retire_other_reset_tokens": lambda: atq.retire_other_reset_tokens(db, uid, -1, now),
        "get_invitation": lambda: iq.get_invitation(db, 1),
        "find_invitation_by_token_hash": lambda: iq.find_invitation_by_token_hash(db, "0" * 64),
        "list_memberships_of_user": lambda: gmq.list_memberships_of_user(db, uid),
        "list_mappings_for_source": lambda: gmq.list_mappings_for_source(db, "ldap"),
    }


CASE_NAMES = [
    "get_config",
    "list_category",
    "existing_config_keys",
    "audit_rows",
    "find_email_config",
    "demo_licence_rows",
    "active_ldap_users_below_super_admin",
    "get_enabled_totp",
    "users_over_session_limit",
    "get_email_by_user_id",
    "count_verification_tokens_since",
    "find_verification_token",
    "count_reset_tokens_since",
    "find_live_reset_token",
    "retire_other_reset_tokens",
    "get_invitation",
    "find_invitation_by_token_hash",
    "list_memberships_of_user",
    "list_mappings_for_source",
]


@pytest.mark.parametrize("name", CASE_NAMES)
def test_each_auth_statement_has_an_index_to_use(seed_session, seed_handle, name):
    calls = _calls(seed_session, seed_handle)
    assert set(calls) == set(CASE_NAMES)
    captured = [
        c for c in capture(seed_session, calls[name]) if "SAVEPOINT" not in c.statement.upper()
    ]
    assert captured, "the call issued no statement"
    for statement in captured:
        assert_no_seq_scan(app_explain(seed_session, statement, forced=True))


def test_the_batched_reads_issue_one_statement_however_many_keys(seed_session, seed_handle):
    db = seed_session
    ids = [seed_handle["big_a"], seed_handle["big_b"], seed_handle["small_member_a"]]
    for count in (3, 300):
        keys = [f"key_{i}" for i in range(count)]
        for call in (
            lambda keys=keys: auth_config_queries.existing_config_keys(db, keys),
            lambda ids=ids * (count // 3): uq.get_email_by_user_id(db, ids),
        ):
            statements = [c for c in capture(db, call) if "SAVEPOINT" not in c.statement.upper()]
            assert len(statements) == 1, [c.statement[:80] for c in statements]
