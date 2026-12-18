"""Plans and statement counts of the cleanup and identity-rule reads."""

from __future__ import annotations

import pytest
from app_plan import capture

from app.models.speaker import SpeakerCannotLink
from app.models.speaker import SpeakerProfileBlacklist
from app.services.speakers import speaker_cleanup_queries as c
from app.services.speakers import speaker_identity_rule_queries as r
from tests.unit.speakers._world import build_world
from tests.unit.tags._plans import assert_indexed

pytestmark = pytest.mark.unit


def _world(db, owner):
    w = build_world(db, owner)
    db.add(SpeakerProfileBlacklist(speaker_id=w.speaker_b.id, profile_id=w.profile.id, reason="t"))
    db.add(
        SpeakerCannotLink(speaker_id=w.speaker_b.id, cannot_link_speaker_id=w.loner.id, reason="t")
    )
    db.commit()
    return w, {
        "user": owner.id,
        "profile": w.profile.id,
        "cluster": w.cluster.id,
        "cluster_uuid": str(w.cluster.uuid),
        "a": w.speaker_a.id,
        "b": w.speaker_b.id,
        "loner": w.loner.id,
        "file": w.file.id,
    }


def test_the_cleanup_reads_return_what_the_world_holds(db_session, normal_user):
    _w, i = _world(db_session, normal_user)

    assert c.clusters_holding_speakers(db_session, [i["a"]]) == {i["cluster_uuid"]}
    assert c.clusters_holding_speakers(db_session, []) == set()
    assert len(c.speaker_impact_rows(db_session, [i["a"], i["b"]])) == 2
    owned = c.clusters_of_owners(db_session, [i["cluster_uuid"]], [i["user"]])
    assert [x.id for x in owned] == [i["cluster"]]
    assert c.member_counts_by_cluster(db_session, [i["cluster"], 999999]) == {
        i["cluster"]: 2,
        999999: 0,
    }
    assert set(c.profile_uuids_by_id(db_session, [i["profile"], 999999])) == {i["profile"]}
    assert len(c.file_reindex_rows(db_session, [i["file"]])) == 1
    assert len(c.speaker_label_rows(db_session, [i["a"], i["b"]])) == 2
    assert c.members_linked_to_other_profiles(db_session, i["cluster"], 999999) == [i["a"]]
    assert c.remaining_member_ids(db_session, i["cluster"], [i["a"]]) == [i["b"]]


def test_the_cleanup_writes_move_and_clear_membership(db_session, normal_user):
    w, i = _world(db_session, normal_user)

    c.delete_cluster_members(db_session, i["cluster"], [i["a"]])
    c.clear_speakers_cluster(db_session, i["cluster"], [i["a"]])
    c.reset_profile_embedding_counts(db_session, [i["profile"]])
    db_session.flush()

    assert c.member_counts_by_cluster(db_session, [i["cluster"]]) == {i["cluster"]: 1}
    db_session.refresh(w.speaker_a)
    assert w.speaker_a.cluster_id is None
    assert w.profile.embedding_count == 0


def test_the_cleanup_reads_are_served_by_indexes(db_session, normal_user):
    _w, i = _world(db_session, normal_user)
    calls = [
        lambda: c.clusters_holding_speakers(db_session, [i["a"]]),
        lambda: c.speaker_impact_rows(db_session, [i["a"]]),
        lambda: c.clusters_of_owners(db_session, [i["cluster_uuid"]], [i["user"]]),
        lambda: c.member_counts_by_cluster(db_session, [i["cluster"]]),
        lambda: c.profile_uuids_by_id(db_session, [i["profile"]]),
        lambda: c.reset_profile_embedding_counts(db_session, [i["profile"]]),
        lambda: c.file_reindex_rows(db_session, [i["file"]]),
        lambda: c.speaker_label_rows(db_session, [i["a"]]),
        lambda: c.members_linked_to_other_profiles(db_session, i["cluster"], i["profile"]),
        lambda: c.delete_cluster_members(db_session, i["cluster"], [i["a"]]),
        lambda: c.clear_speakers_cluster(db_session, i["cluster"], [i["a"]]),
        lambda: c.remaining_member_ids(db_session, i["cluster"], [i["a"]]),
    ]
    for call in calls:
        assert_indexed(db_session, capture(db_session, call))


def test_counting_a_batch_of_clusters_is_one_statement(db_session, normal_user):
    _w, i = _world(db_session, normal_user)

    counts = capture(
        db_session, lambda: c.member_counts_by_cluster(db_session, [i["cluster"], 999999])
    )

    assert len(counts) == 1


def test_the_rule_reads_return_what_the_world_holds(db_session, normal_user):
    _w, i = _world(db_session, normal_user)

    assert r.blacklist_pairs(db_session, [i["b"]]) == [(i["b"], i["profile"])]
    assert r.cannot_link_pairs(db_session, [i["loner"]]) == [(i["b"], i["loner"])]
    assert r.cannot_link_pairs_within(db_session, [i["b"], i["loner"]]) == {(i["b"], i["loner"])}
    assert r.linked_profile_ids(db_session, [i["a"], i["b"]]) == {i["a"]: i["profile"]}
    assert r.profile_names(db_session, [i["profile"]]) == {i["profile"]: "Plan Person"}
    assert r.any_linked_to_profile(db_session, [i["a"]], i["profile"])
    assert not r.any_linked_to_profile(db_session, [i["b"]], i["profile"])
    assert r.any_in_cluster(db_session, [i["b"]], i["cluster"])
    assert not r.any_in_cluster(db_session, [i["loner"]], i["cluster"])
    assert r.speaker_profile_id(db_session, i["a"]) == i["profile"]
    assert r.speaker_profile_id(db_session, i["b"]) is None
    assert r.other_members_of_profile(db_session, i["profile"], i["b"]) == [i["a"]]


def test_the_rule_deletes_remove_only_what_they_name(db_session, normal_user):
    _w, i = _world(db_session, normal_user)

    r.delete_blacklist_row(db_session, i["b"], i["profile"])
    r.delete_cannot_links_between(db_session, i["b"], [i["loner"]])

    assert r.blacklist_pairs(db_session, [i["b"]]) == []
    assert r.cannot_link_pairs(db_session, [i["b"]]) == []


def test_the_rule_reads_are_served_by_indexes(db_session, normal_user):
    _w, i = _world(db_session, normal_user)
    calls = [
        lambda: r.blacklist_pairs(db_session, [i["b"]]),
        lambda: r.cannot_link_pairs(db_session, [i["b"]]),
        lambda: r.cannot_link_pairs_within(db_session, [i["b"], i["loner"]]),
        lambda: r.linked_profile_ids(db_session, [i["a"]]),
        lambda: r.profile_names(db_session, [i["profile"]]),
        lambda: r.any_linked_to_profile(db_session, [i["a"]], i["profile"]),
        lambda: r.any_in_cluster(db_session, [i["b"]], i["cluster"]),
        lambda: r.speaker_profile_id(db_session, i["a"]),
        lambda: r.other_members_of_profile(db_session, i["profile"], i["b"]),
        lambda: r.delete_blacklist_row(db_session, i["b"], i["profile"]),
        lambda: r.delete_cannot_links_between(db_session, i["b"], [i["loner"]]),
    ]
    for call in calls:
        assert_indexed(db_session, capture(db_session, call))
