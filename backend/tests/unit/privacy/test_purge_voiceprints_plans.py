"""Every statement of the voiceprint purge's repository uses an index (issue #1280).

Each function of ``purge_voiceprints_queries`` is called on a seeded world, every statement it
issued is EXPLAINed as the request role with ``enable_seqscan = off``, and a plan that still reads
one of the purge's tables sequentially has no usable index (``tests/app_plan.py``). Needs
Postgres: run with ``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from sqlalchemy import select

from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.services.privacy import purge_voiceprints_queries as q
from app.services.privacy.purge_scope import PurgeScope
from tests.fixtures.speaker_cleanup_seams import make_cluster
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
    "media_file",
)


@pytest.fixture
def world(db_session) -> dict[str, Any]:
    user = make_user(db_session, "vpplan")
    media = make_file(db_session, user)
    profile = SpeakerProfile(uuid=uuid.uuid4(), user_id=user.id, name="vpplan-p")
    db_session.add(profile)
    db_session.flush()
    speaker = make_speaker(
        db_session,
        user,
        media,
        display_name="Voice Name",
        identity_source="voiceprint",
        profile_id=profile.id,
    )
    other = make_speaker(db_session, user, media, name="SPEAKER_01")
    promoted = make_cluster(db_session, user, speaker, promoted_to=profile.id)
    loose = make_cluster(db_session, user, other)
    db_session.commit()
    return {
        "scope": PurgeScope(kind="user", user_id=user.id),
        "speakers": [speaker.id, other.id],
        "profile": profile.id,
        "clusters": [promoted.id, loose.id],
        "cluster_uuids": [str(promoted.uuid), str(loose.uuid)],
    }


def _calls(db, w: dict[str, Any]) -> dict[str, Callable[[], Any]]:
    scope, speakers, clusters = w["scope"], w["speakers"], w["clusters"]
    return {
        "scope_speaker_ids": lambda: db.execute(q.scope_speaker_ids(scope)).all(),
        "matches_touching": lambda: db.execute(
            q.matches_touching(q.scope_speaker_ids(scope))
        ).all(),
        "not_in_scope": lambda: db.execute(
            select(Speaker.id).where(q.not_in_scope(scope, Speaker.id))
        ).all(),
        "speaker_uuids_in_scope": lambda: q.speaker_uuids_in_scope(db, scope),
        "speaker_ids_in_scope": lambda: q.speaker_ids_in_scope(db, scope),
        "profile_ids_and_uuids_in_scope": lambda: q.profile_ids_and_uuids_in_scope(db, scope),
        "profile_ids_keeping_protected_voice": lambda: q.profile_ids_keeping_protected_voice(
            db, scope
        ),
        "profile_ids_linked_to_scope_speakers": lambda: q.profile_ids_linked_to_scope_speakers(
            db, scope
        ),
        "machine_identity_counts": lambda: q.machine_identity_counts(db, scope),
        "revert_voiceprint_identities": lambda: q.revert_voiceprint_identities(db, scope),
        "unlink_voiceprint_links": lambda: q.unlink_voiceprint_links(db, scope),
        "count_remaining_suggestion_details": lambda: q.count_remaining_suggestion_details(
            db, scope
        ),
        "clear_remaining_suggestions": lambda: q.clear_remaining_suggestions(
            db, scope, already_recorded=[]
        ),
        "promoted_clusters_of_speakers": lambda: q.promoted_clusters_of_speakers(db, speakers),
        "delete_promoted_memberships": lambda: q.delete_promoted_memberships(db, speakers),
        "unlink_speakers_from_promoted_clusters": lambda: q.unlink_speakers_from_promoted_clusters(
            db, speakers
        ),
        "recount_clusters": lambda: q.recount_clusters(db, clusters),
        "cluster_summaries": lambda: q.cluster_summaries(db, clusters),
        "cluster_owner_ids": lambda: q.cluster_owner_ids(db, clusters),
        "delete_clusters": lambda: q.delete_clusters(db, clusters),
        "cluster_uuids_promoted_to": lambda: q.cluster_uuids_promoted_to(db, [w["profile"]]),
        "unpromoted_cluster_candidates": lambda: q.unpromoted_cluster_candidates(db, scope),
        "clusters_with_outside_speakers": lambda: q.clusters_with_outside_speakers(
            db, scope, clusters
        ),
        "cluster_uuids": lambda: q.cluster_uuids(db, clusters),
        "cluster_uuids_and_owners": lambda: q.cluster_uuids_and_owners(db, clusters),
        "owners_of_cluster_uuids": lambda: q.owners_of_cluster_uuids(db, w["cluster_uuids"]),
        "delete_cluster_members": lambda: q.delete_cluster_members(db, clusters),
        "unlink_speakers_from_clusters": lambda: q.unlink_speakers_from_clusters(db, clusters),
        "delete_in_scope_members": lambda: q.delete_in_scope_members(db, scope, clusters),
        "unlink_in_scope_speakers": lambda: q.unlink_in_scope_speakers(db, scope, clusters),
        "delete_matches_inside_scope": lambda: q.delete_matches_inside_scope(db, scope),
        "delete_matches_touching_scope": lambda: q.delete_matches_touching_scope(db, scope),
        "reset_profile_embedding_counters": lambda: q.reset_profile_embedding_counters(db, scope),
    }


def _public_functions() -> set[str]:
    return {
        name
        for name, fn in inspect.getmembers(q, inspect.isfunction)
        if not name.startswith("_") and fn.__module__ == q.__name__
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
