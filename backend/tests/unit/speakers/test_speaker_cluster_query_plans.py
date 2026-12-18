"""Plans and statement counts of the clustering reads (``speaker_cluster_queries``)."""

from __future__ import annotations

import pytest
from app_plan import capture
from sqlalchemy import select

from app.models.media import MediaFile
from app.services.clustering import speaker_cluster_queries as q
from tests.unit.speakers._world import build_world
from tests.unit.tags._plans import assert_indexed

pytestmark = pytest.mark.unit

NO_SUCH_CLUSTER = 999999


def _ids(w):
    """Plain values: reading an expired ORM attribute inside a captured call adds a statement."""
    return {
        "cluster_id": w.cluster.id,
        "cluster_uuid": str(w.cluster.uuid),
        "a": w.speaker_a.id,
        "a_uuid": str(w.speaker_a.uuid),
        "b": w.speaker_b.id,
        "loner": w.loner.id,
        "loner_uuid": str(w.loner.uuid),
        "file": w.file.id,
    }


def test_the_reads_return_what_the_world_holds(db_session, normal_user):
    w = build_world(db_session, normal_user)
    i = _ids(w)

    found = q.scoped_cluster_query(db_session, i["cluster_uuid"], normal_user.id).one()
    assert found.id == i["cluster_id"]
    assert (
        q.scoped_cluster_query(
            db_session, i["cluster_uuid"], normal_user.id, NO_SUCH_CLUSTER
        ).first()
        is None
    )
    assert {m.speaker_id for m in q.cluster_member_rows(db_session, i["cluster_id"])} == {
        i["a"],
        i["b"],
    }
    assert len(q.cluster_member_rows_with_speakers(db_session, i["cluster_id"])) == 2
    assert q.cluster_member_speaker_ids(db_session, i["cluster_id"]) == {i["a"], i["b"]}
    assert q.cluster_member_speaker_ids(db_session, i["cluster_id"], [i["a"], i["loner"]]) == {
        i["a"]
    }
    mine = q.speakers_of_user_by_uuids(
        db_session,
        [i["a_uuid"], i["loner_uuid"]],
        normal_user.id,
        select(MediaFile.id).where(MediaFile.id == i["file"]),
    )
    assert [s.id for s in mine] == [i["a"]]
    assert q.organization_ids_of_files(db_session, [i["file"]]) == {None}
    assert q.organization_ids_of_files(db_session, []) == set()
    assert q.tenants_with_clusters_or_speakers(db_session, normal_user.id) == {None}
    by_uuid = q.clusters_of_user_by_uuids(db_session, [i["cluster_uuid"]], normal_user.id)
    assert {k: v.id for k, v in by_uuid.items()} == {i["cluster_uuid"]: i["cluster_id"]}
    grouped = q.member_speaker_ids_by_cluster(db_session, [i["cluster_id"], NO_SUCH_CLUSTER])
    assert set(grouped[i["cluster_id"]]) == {i["a"], i["b"]}
    assert grouped[NO_SUCH_CLUSTER] == []


def test_unlinking_clears_every_speaker_of_the_clusters_in_one_statement(db_session, normal_user):
    w = build_world(db_session, normal_user)
    i = _ids(w)

    statements = capture(
        db_session, lambda: q.unlink_speakers_from_clusters(db_session, [i["cluster_id"]])
    )

    assert len([s for s in statements if s.statement.lstrip().upper().startswith("UPDATE")]) == 1
    db_session.refresh(w.speaker_a)
    assert w.speaker_a.cluster_id is None


def test_the_reads_are_served_by_indexes(db_session, normal_user):
    w = build_world(db_session, normal_user)
    i = _ids(w)
    calls = [
        lambda: q.scoped_cluster_query(db_session, i["cluster_uuid"], normal_user.id).all(),
        lambda: q.cluster_member_rows(db_session, i["cluster_id"]),
        lambda: q.cluster_member_rows_with_speakers(db_session, i["cluster_id"]),
        lambda: q.cluster_member_speaker_ids(db_session, i["cluster_id"], [i["a"]]),
        lambda: q.speakers_of_user_by_uuids(
            db_session, [i["a_uuid"]], normal_user.id, select(MediaFile.id)
        ),
        lambda: q.organization_ids_of_files(db_session, [i["file"]]),
        lambda: q.clusters_of_user_by_uuids(db_session, [i["cluster_uuid"]], normal_user.id),
        lambda: q.unlink_speakers_from_clusters(db_session, [i["cluster_id"]]),
        lambda: q.member_speaker_ids_by_cluster(db_session, [i["cluster_id"]]),
    ]
    for call in calls:
        assert_indexed(db_session, capture(db_session, call))


def test_a_batch_of_clusters_is_one_statement(db_session, normal_user):
    w = build_world(db_session, normal_user)
    i = _ids(w)
    uuids = [i["cluster_uuid"], "00000000-0000-4000-8000-000000000001"]
    user_id = normal_user.id

    by_uuid = capture(db_session, lambda: q.clusters_of_user_by_uuids(db_session, uuids, user_id))
    members = capture(
        db_session,
        lambda: q.member_speaker_ids_by_cluster(db_session, [i["cluster_id"], NO_SUCH_CLUSTER]),
    )

    assert len(by_uuid) == 1 and len(members) == 1
