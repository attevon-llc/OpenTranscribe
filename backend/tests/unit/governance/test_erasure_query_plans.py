"""Behaviour and plans of the erasure statements (capture, store count, ledger and receipt reads)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from app_plan import capture
from sqlalchemy import select

from app.models.erasure import ErasureLedgerEntry
from app.models.erasure import ErasureReceipt
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.models.speaker import SpeakerProfile
from app.services.erasure_receipt import capture_queries as cq
from app.services.erasure_receipt import read_queries as rq
from app.services.erasure_receipt.store_queries import count_rows
from app.services.erasure_receipt.types import ErasureScope
from tests.unit.governance._world import hold_file
from tests.unit.governance._world import make_file
from tests.unit.governance._world import make_org
from tests.unit.governance._world import make_user
from tests.unit.tags._plans import assert_indexed
from tests.unit.tags._plans import assert_plans_cleanly

pytestmark = pytest.mark.unit


@pytest.fixture
def world(db_session):
    owner = make_user(db_session, "eq_owner")
    org = make_org(db_session, "eq")
    media_file = make_file(db_session, owner, org.id)
    held = make_file(db_session, owner, org.id)
    hold_file(db_session, org, held)
    speaker = Speaker(user_id=owner.id, media_file_id=held.id, name="S", uuid=uuid.uuid4())
    profile = SpeakerProfile(user_id=owner.id, name="P", avatar_path=f"avatars/{owner.id}/x.png")
    cluster = SpeakerCluster(user_id=owner.id, uuid=uuid.uuid4())
    db_session.add_all([speaker, profile, cluster])
    entry = ErasureLedgerEntry(
        subject_type="org_member",
        subject_user_id=owner.id,
        subject_organization_id=org.id,
        status="complete",
        actor_kind="super_admin",
        sla_due_at=datetime.now(UTC) + timedelta(days=30),
        counters={},
    )
    db_session.add(entry)
    db_session.flush()
    db_session.add(
        ErasureReceipt(
            ledger_entry_id=entry.id,
            attempt=1,
            phase="immediate",
            outcome="verified",
            deleted={},
            de_attributed={},
            retained={},
            ttl={},
            residual={},
            unverified={},
            inventory_version=1,
            digest="a" * 64,
        )
    )
    db_session.commit()
    return owner, org, media_file, held, speaker, profile, cluster, entry


def test_the_capture_reads_name_what_the_scope_owns(db_session, world):
    owner, org, media_file, held, speaker, profile, cluster, _ = world
    scope = ErasureScope(kind="user", user_id=owner.id)

    assert {r.id for r in cq.scope_files(db_session, scope)} == {media_file.id, held.id}
    assert [r.id for r in cq.speakers_of_files(db_session, [held.id])] == [speaker.id]
    assert cq.profile_uuids(db_session, scope) == [str(profile.uuid)]
    assert cq.cluster_uuids(db_session, scope) == [str(cluster.uuid)]
    assert cq.cluster_uuids(db_session, ErasureScope(kind="file", file_ids=(held.id,))) == []
    assert cq.user_uuid(db_session, owner.id) == owner.uuid
    assert cq.user_email(db_session, owner.id) == owner.email
    assert cq.org_hold_active(db_session, org.id) is True
    assert cq.member_export_keys(db_session, owner.id, org.id) == []
    assert cq.files_under_prefix(db_session, f"user_{owner.id}/", [media_file.id]) == []
    assert [
        str(r.uuid) for r in cq.avatars_under_prefix(db_session, f"avatars/{owner.id}/", [])
    ] == [str(profile.uuid)]
    voices = cq.held_voices(db_session, scope)
    assert voices.speaker_uuids == (str(speaker.uuid),)
    assert cq.avatar_paths(db_session, scope) == [profile.avatar_path]


def test_the_capture_reads_are_served_by_indexes(db_session, world):
    owner, org, media_file, held, _, _, _, _ = world
    scope = ErasureScope(kind="user", user_id=owner.id)

    for call in (
        lambda: cq.speakers_of_files(db_session, [held.id]),
        lambda: cq.user_uuid(db_session, owner.id),
        lambda: cq.user_email(db_session, owner.id),
        lambda: cq.org_hold_active(db_session, org.id),
        lambda: cq.member_export_keys(db_session, owner.id, org.id),
    ):
        assert_indexed(db_session, capture(db_session, call))
    # An erasure reads a whole subject: its scans are by owner, by prefix or over the held set,
    # so they are planned as the request role (no JIT, no spill) rather than forced onto an index.
    scans: list[Callable[[], object]] = [
        lambda: cq.scope_files(db_session, scope),
        lambda: cq.profile_uuids(db_session, scope),
        lambda: cq.cluster_uuids(db_session, scope),
        lambda: cq.avatar_paths(db_session, scope),
        lambda: cq.held_voices(db_session, scope),
        lambda: cq.files_under_prefix(db_session, f"user_{owner.id}/", [media_file.id]),
        lambda: cq.avatars_under_prefix(db_session, f"avatars/{owner.id}/", []),
    ]
    for scan in scans:
        assert_plans_cleanly(db_session, capture(db_session, scan))


def test_the_registry_counts_a_store_and_the_ledger_reads_find_the_entry(db_session, world):
    owner, org, _, held, _, _, _, entry = world

    assert count_rows(db_session, "media_file", "user_id = :uid", {"uid": owner.id}) == 2
    entries, cursor, latest = rq.list_ledger_page(db_session, status=None, cursor=None, limit=10)
    assert entry.id in {e.id for e in entries}
    assert cursor is None
    assert latest[entry.id] == "verified"
    assert rq.get_ledger_entry(db_session, entry.uuid) is not None
    assert rq.get_org_ledger_entry(db_session, entry.uuid, org.id) is not None
    assert [r.outcome for r in rq.list_receipts(db_session, entry)] == ["verified"]
    assert rq.find_file(db_session, held.uuid, org.id) is not None
    assert db_session.scalars(select(ErasureReceipt.id)).first() is not None


def test_the_ledger_and_receipt_reads_are_served_by_indexes(db_session, world):
    _, org, _, held, _, _, _, entry = world

    # The ledger list pages the whole (small, admin-only) ledger by ``(requested_at, id)``; no
    # index serves that order, so it is planned as the request role and not forced onto one.
    assert_plans_cleanly(
        db_session,
        capture(
            db_session,
            lambda: rq.list_ledger_page(db_session, status="complete", cursor=None, limit=10),
        ),
    )
    for call in (
        lambda: rq.get_ledger_entry(db_session, entry.uuid),
        lambda: rq.get_org_ledger_entry(db_session, entry.uuid, org.id),
        lambda: rq.list_receipts(db_session, entry),
        lambda: rq.find_file(db_session, held.uuid, org.id),
    ):
        assert_indexed(db_session, capture(db_session, call))
    assert_indexed(
        db_session,
        capture(
            db_session,
            lambda: count_rows(db_session, "media_file", "id = ANY(:fids)", {"fids": [1]}),
        ),
    )
