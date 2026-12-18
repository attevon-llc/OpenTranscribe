"""Every statement of the privacy modules' repository functions uses an index (BE-9a.2r).

Each public function of the listed ``*_queries`` modules is called on a seeded world, every
statement it issued is EXPLAINed as the request role with ``enable_seqscan = off``, and a plan that
still reads a named table sequentially has no usable index (``tests/app_plan.py``). Needs Postgres:
run with ``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Callable
from types import ModuleType
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from sqlalchemy import select

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.services.privacy import export_collect_queries
from app.services.privacy import export_queries
from app.services.privacy import label_reindex_queries
from app.services.privacy import migration_scope_queries
from app.services.privacy import policy_admin_queries
from app.services.privacy import policy_queries
from app.services.privacy import profile_consent_gate
from app.services.privacy import profile_consent_queries
from app.services.privacy import profile_privacy_queries
from app.services.privacy import redact_view_queries
from app.services.privacy import settings_queries
from app.services.privacy.label_reindex import ResyncScope
from tests.fixtures.privacy_switches import make_org
from tests.fixtures.speaker_cleanup_seams import make_file
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit

#: Modules created by this lane: every public function needs a case. Functions this lane added to
#: older modules are listed in ``_calls`` too (their older siblings are pinned elsewhere).
_MODULES: tuple[ModuleType, ...] = (
    settings_queries,
    migration_scope_queries,
    policy_queries,
    redact_view_queries,
)
_TABLES = (
    "system_settings",
    "speaker_profile",
    "user",
    "privacy_export",
    "media_file",
    "organization_policy",
    "user_setting",
)


@pytest.fixture
def world(db_session) -> dict[str, Any]:
    user = make_user(db_session, "privplan")
    profile = SpeakerProfile(uuid=uuid.uuid4(), user_id=user.id, name="privplan-p")
    db_session.add(profile)
    db_session.commit()
    media = make_file(db_session, user)
    org = make_org(db_session)
    db_session.commit()
    return {"user": user.id, "profile": profile.id, "file": media.id, "org": org.id}


def _calls(db, w: dict[str, Any]) -> dict[str, Callable[[], Any]]:
    uid, fid = w["user"], w["file"]
    oid, pid = w["org"], w["profile"]
    return {
        "policy_admin_queries.organization_public_uuid": lambda: (
            policy_admin_queries.organization_public_uuid(db, oid)
        ),
        "policy_admin_queries.user_setting_value": lambda: policy_admin_queries.user_setting_value(
            db, uid, "privacy.user_a"
        ),
        "policy_admin_queries.user_setting_row": lambda: policy_admin_queries.user_setting_row(
            db, uid, "privacy.user_a"
        ),
        "policy_admin_queries.organization_policy_row": lambda: (
            policy_admin_queries.organization_policy_row(db, oid)
        ),
        "policy_admin_queries.lock_organization_policy_row": lambda: (
            policy_admin_queries.lock_organization_policy_row(db, oid)
        ),
        "profile_consent_queries.passing_profile_ids": lambda: (
            profile_consent_queries.passing_profile_ids(
                db, [pid], profile_consent_gate.profile_consent_clause(True)
            )
        ),
        "profile_consent_queries.profile_state": lambda: profile_consent_queries.profile_state(
            db, pid
        ),
        "profile_consent_queries.sharing_granted_profile_ids": lambda: (
            profile_consent_queries.sharing_granted_profile_ids(db, [pid])
        ),
        "label_reindex_queries.files_labelled_by_voiceprints": lambda: (
            label_reindex_queries.files_labelled_by_voiceprints(
                db, ResyncScope("user", user_id=uid), after_id=0, limit=500
            )
        ),
        "label_reindex_queries.lock_setting": lambda: label_reindex_queries.lock_setting(
            db, "privacy.plan_test.pending", "[]", "plan test"
        ),
        "label_reindex_queries.setting_value": lambda: label_reindex_queries.setting_value(
            db, "privacy.plan_test.pending"
        ),
        "label_reindex_queries.user_email": lambda: label_reindex_queries.user_email(db, uid),
        "label_reindex_queries.speaker_label_rows": lambda: (
            label_reindex_queries.speaker_label_rows(db, [fid])
        ),
        "redact_view_queries.file_scope_rows": lambda: redact_view_queries.file_scope_rows(
            db, [fid]
        ),
        "redact_view_queries.scopes_carrying": lambda: redact_view_queries.scopes_carrying(
            db, select(MediaFile.id), Speaker.identity_source == "voiceprint"
        ),
        "redact_view_queries.files_of_off_scopes": lambda: db.execute(
            redact_view_queries.files_of_off_scopes(select(MediaFile.id), {None: {uid}, 1: {uid}})
        ).all(),
        "redact_view_queries.majority_gender_rows": lambda: (
            redact_view_queries.majority_gender_rows(db, [w["profile"]], [w["profile"] + 1])
        ),
        "policy_queries.instance_switch_values": lambda: policy_queries.instance_switch_values(
            db, ["privacy.a"]
        ),
        "policy_queries.instance_setting_row": lambda: policy_queries.instance_setting_row(
            db, "privacy.a"
        ),
        "policy_queries.organization_policy_flags": lambda: (
            policy_queries.organization_policy_flags(db, [1, 2])
        ),
        "policy_queries.user_switch_values": lambda: policy_queries.user_switch_values(
            db, [uid], ["privacy.user_a"]
        ),
        "policy_queries.file_consent_state": lambda: policy_queries.file_consent_state(db, fid),
        "policy_queries.file_owner_scope": lambda: policy_queries.file_owner_scope(db, fid),
        "policy_queries.file_consent_states": lambda: policy_queries.file_consent_states(db, [fid]),
        "policy_queries.profile_owner_rows": lambda: policy_queries.profile_owner_rows(
            db, [w["profile"]]
        ),
        "migration_scope_queries.completed_files_by_scope": lambda: (
            migration_scope_queries.completed_files_by_scope(db, w["user"])
        ),
        "export_collect_queries.profile_by_id": lambda: export_collect_queries.profile_by_id(
            db, w["profile"]
        ),
        "export_queries.mark_expired_batch": lambda: export_queries.mark_expired_batch(db, [1, 2]),
        "profile_privacy_queries.profiles_by_ids": lambda: profile_privacy_queries.profiles_by_ids(
            db, [w["profile"]]
        ),
        "settings_queries.stored_values": lambda: settings_queries.stored_values(
            db, ["privacy.a", "privacy.b"]
        ),
        "settings_queries.legal_acceptance_retention_days": lambda: (
            settings_queries.legal_acceptance_retention_days(db)
        ),
    }


def _public_functions() -> set[str]:
    return {
        f"{m.__name__.rsplit('.', 1)[-1]}.{name}"
        for m in _MODULES
        for name, fn in inspect.getmembers(m, inspect.isfunction)
        if not name.startswith("_") and fn.__module__ == m.__name__
    }


def test_every_public_function_has_a_plan_case(db_session, world):
    assert _public_functions() <= set(_calls(db_session, world))


@pytest.mark.parametrize(
    "name", sorted(_calls(None, {"user": 0, "profile": 0, "file": 0, "org": 0}))
)
def test_no_sequential_scan(db_session, world, name):
    statements = capture(db_session, _calls(db_session, world)[name])
    assert statements, f"{name} issued no statement"
    for statement in statements:
        if statement.statement.lstrip().upper().startswith(("INSERT", "SAVEPOINT")):
            continue
        assert_no_seq_scan(app_explain(db_session, statement, forced=True), _TABLES)
