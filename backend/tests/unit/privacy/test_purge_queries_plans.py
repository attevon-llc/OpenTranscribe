"""Every statement of the purge pass, residual, scope, file-guard and pending repositories uses an index.

Each public function is called on a seeded world, every statement it issued is EXPLAINed as the
request role with ``enable_seqscan = off``, and a plan that still reads one of the purge's tables
sequentially has no usable index (``tests/app_plan.py``). Needs Postgres: run with
``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from sqlalchemy import select
from sqlalchemy import update

from app.models.media import MediaFile
from app.models.privacy_purge_pending import PrivacyPurgePending
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.services.privacy import purge_file_guard_queries as guard_q
from app.services.privacy import purge_pending_queries as pending_q
from app.services.privacy import purge_profile_scope_queries as profile_q
from app.services.privacy import purge_queries as purge_q
from app.services.privacy import purge_residual_queries as residual_q
from app.services.privacy import purge_scope_queries as scope_q
from app.services.privacy.purge_scope import PurgeScope
from tests.fixtures.speaker_cleanup_seams import make_file
from tests.fixtures.speaker_cleanup_seams import make_speaker
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit

_TABLES = (
    "speaker",
    "speaker_profile",
    "speaker_cluster",
    "speaker_cluster_member",
    "speaker_match",
    "speaker_identity_event",
    "media_file",
    "privacy_purge_pending",
)
_MODULES = (purge_q, residual_q, scope_q, profile_q, guard_q, pending_q)


@pytest.fixture
def world(db_session) -> dict[str, Any]:
    user = make_user(db_session, "pqplan")
    media = make_file(db_session, user)
    profile = SpeakerProfile(uuid=uuid.uuid4(), user_id=user.id, name="pqplan-p")
    db_session.add(profile)
    db_session.flush()
    speaker = make_speaker(db_session, user, media, name="SPEAKER_00", profile_id=profile.id)
    db_session.add(PrivacyPurgePending(task_id="pqplan-task", scope={}, cluster_uuids=[]))
    db_session.commit()
    return {
        "user": PurgeScope(kind="user", user_id=user.id),
        "files": PurgeScope(kind="files", file_ids=(media.id,)),
        "profile": PurgeScope(
            kind="profile",
            profile_ids=(profile.id,),
            profile_uuids=(str(profile.uuid),),
            speaker_ids=(speaker.id,),
        ),
        "speaker": speaker.id,
        "media": media.id,
        "profile_id": profile.id,
    }


def _calls(db, w: dict[str, Any]) -> dict[str, Callable[[], Any]]:
    user, files, profile = w["user"], w["files"], w["profile"]
    now = datetime.now(UTC)
    return {
        "id_in": lambda: db.execute(
            select(Speaker.id).where(purge_q.id_in(Speaker.id, [w["speaker"]]))
        ).all(),
        "rowcount": lambda: purge_q.rowcount(
            db, update(SpeakerProfile).where(SpeakerProfile.id == -1).values(embedding_count=0)
        ),
        "clear_inferred_gender": lambda: purge_q.clear_inferred_gender(db, user),
        "count_inferred_gender": lambda: purge_q.count_inferred_gender(db, user),
        "speakers_with_profile": lambda: list(purge_q.speakers_with_profile(db, [w["speaker"]])),
        "update_speaker_statuses": lambda: purge_q.update_speaker_statuses(
            db, [{"id": w["speaker"], "computed_status": "unlabeled"}]
        ),
        "file_triples": lambda: purge_q.file_triples(db, [w["media"]]),
        "profile_uuids": lambda: purge_q.profile_uuids(db, [w["profile_id"]]),
        "zero_profile_embedding_counts": lambda: purge_q.zero_profile_embedding_counts(
            db, [w["profile_id"]]
        ),
        "voiceprint_residual_counts": lambda: residual_q.voiceprint_residual_counts(db, user),
        "files_by_id": lambda: db.execute(
            select(MediaFile.id).where(*scope_q.files_by_id(files.file_ids))
        ).all(),
        "speakers_of_scope_files": lambda: db.execute(
            select(Speaker.id).where(*scope_q.speakers_of_scope_files(user))
        ).all(),
        "tenant_filters": lambda: db.execute(
            select(MediaFile.id).where(*profile_q.tenant_filters(profile, MediaFile))
        ).all(),
        "sql_filters": lambda: db.execute(
            select(MediaFile.id).where(*profile_q.sql_filters(profile, MediaFile))
        ).all(),
        "speaker_clauses": lambda: db.execute(
            select(Speaker.id).where(*profile_q.speaker_clauses(profile, Speaker))
        ).all(),
        "linked_speaker_clause": lambda: db.execute(
            select(Speaker.id).where(profile_q.linked_speaker_clause(profile, Speaker))
        ).all(),
        "quarantined_file_ids": lambda: guard_q.quarantined_file_ids(db, [w["media"]]),
        "profile_keeps_protected_voice": lambda: db.execute(
            select(SpeakerProfile.id).where(guard_q.profile_keeps_protected_voice())
        ).all(),
        "count_files_held": lambda: guard_q.count_files_held(db, user),
        "count_files_quarantined": lambda: guard_q.count_files_quarantined(db, user),
        "count_profiles_retained": lambda: guard_q.count_profiles_retained(db, user),
        "get_row": lambda: pending_q.get_row(db, "pqplan-task", for_update=True),
        "insert_row": lambda: pending_q.insert_row(db, "pqplan-new", {}, []),
        "delete_rows": lambda: pending_q.delete_rows(db, ["pqplan-task"]),
        "bump_reverify": lambda: pending_q.bump_reverify(db, ["pqplan-task"], now),
        "due_rows": lambda: pending_q.due_rows(db, now, 100),
    }


def _public_functions() -> set[str]:
    return {
        name
        for module in _MODULES
        for name, fn in inspect.getmembers(module, inspect.isfunction)
        if not name.startswith("_") and fn.__module__ == module.__name__
    }


def test_every_public_function_has_a_plan_case(db_session, world):
    assert set(_calls(db_session, world)) == _public_functions()


@pytest.mark.parametrize("name", sorted(_public_functions()))
def test_no_sequential_scan(db_session, world, name):
    statements = capture(db_session, _calls(db_session, world)[name])
    assert statements, f"{name} issued no statement"
    for statement in statements:
        if statement.statement.lstrip().upper().startswith(("INSERT", "SAVEPOINT")):
            continue
        assert_no_seq_scan(app_explain(db_session, statement, forced=True), _TABLES)
