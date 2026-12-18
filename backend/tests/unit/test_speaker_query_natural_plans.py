"""The speaker list, profile, cluster, label and match reads plan well on a library-sized world.

Every statement is captured and explained in natural mode as the request role (``app_plan``)
over ``plan_worlds.LIBRARY_SEED``: 52 owners, 50,000 files, 500,000 speakers, 4,200 clusters,
statistics included. Needs Postgres.

Per statement, where it applies: (a) the index that should serve it is read, (b) no sequential
scan of a big table (``media_file``, ``transcript_segment``, ``speaker``, ``chat_message``,
``user``), (c) the tenant column is in the index condition of the table it scopes, (d) no spill
and no JIT (``app_plan`` refuses both), (e) a page reads far fewer rows than the table holds,
(f) a statement budget where a call reads a set. Reads that answer a whole library (diagnostics,
retroactive matching) run for a light owner: what they must not do is read OTHER owners' rows.
``speaker_profile``, ``speaker_cluster`` and ``speaker_collection`` hold hundreds to a few
thousand rows here, so a sequential scan of them is the planner's right answer and is not
refused. Index names come from the migrated schema (``plan_worlds.indexes_led_by``).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from typing import cast

import plan_worlds as pw
import pytest
from app_plan import Captured
from app_plan import app_explain
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import assert_scope_in_index_cond
from app_plan import capture
from app_plan import render
from app_plan import rows_read
from app_plan import scanned
from library_plan import BIG_TABLES
from library_plan import plan_of
from library_plan import reads_one_of
from library_plan import sql_ids
from library_plan import sql_one
from plan_worlds import LIBRARY_SEED
from plan_worlds import indexes_led_by
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import text

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.models.speaker import SpeakerCollection
from app.models.speaker import SpeakerCollectionMember
from app.models.speaker import SpeakerProfile
from app.models.user import User
from app.services.access.permission_queries import file_ids_in_scope
from app.services.access.permission_queries import org_scope_pred
from app.services.clustering import queries as cq
from app.services.clustering import speaker_cluster_queries as scq
from app.services.files.file_availability import file_is_available
from app.services.speaker_matching import match_queries as mq
from app.services.speakers import speaker_label_queries as slab
from app.services.speakers import speaker_list_queries as slq
from app.services.speakers import speaker_profile_queries as spq
from tests.query_budget import count_at_two_sizes

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED

PAGE = 50
POINT = 10


def _plans(db, call) -> list[tuple[Captured, dict[str, Any]]]:
    """Every statement ``call`` issued with its plan; none scans a big table sequentially."""
    pairs = [(c, app_explain(db, c, analyze=True)) for c in capture(db, call)]
    assert pairs, "the call issued no statement"
    for _c, plan in pairs:
        assert_no_seq_scan(plan, BIG_TABLES)
    return pairs


def _write_plans(db, call) -> list[tuple[Captured, dict[str, Any]]]:
    """:func:`_plans` of a write, captured in a rolled-back savepoint: each statement is then
    explained against the rows it really changes, not against what the write left behind."""
    savepoint = db.begin_nested()
    try:
        captured = capture(db, call)
    finally:
        savepoint.rollback()
    pairs = [(c, app_explain(db, c, analyze=True)) for c in captured]
    assert pairs, "the call issued no statement"
    for _c, plan in pairs:
        assert_no_seq_scan(plan, BIG_TABLES)
    return pairs


def _plan_naming(pairs: list[tuple[Captured, dict[str, Any]]], needle: str) -> dict[str, Any]:
    """The plan of the one captured statement whose SQL contains ``needle``."""
    found = [plan for c, plan in pairs if needle in c.statement]
    assert len(found) == 1, f"{len(found)} statements name {needle!r}"
    return found[0]


def _owned_scope(user_id: int, org: int | None) -> list[Any]:
    """The speaker list's criteria for a caller without a platform bypass (``speakers_list``)."""
    return [
        Speaker.user_id == user_id,
        Speaker.media_file_id.in_(file_ids_in_scope(org)),
        file_is_available(Speaker.media_file_id),
    ]


# --- speaker_list_queries ------------------------------------------------------------------


def test_every_page_of_a_heavy_owners_list_is_a_seek_on_the_number_index(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    criteria = _owned_scope(h["big_a"], h["org_a"])

    def page(cursor: str | None) -> tuple[list[Speaker], str | None]:
        return slq.list_speakers_page(
            db, criteria, verified_only=False, file_id=None, cursor=cursor, page_size=PAGE
        )

    first, cursor = page(None)
    assert len(first) == PAGE and cursor is not None
    for after in (None, cursor):
        plan = plan_of(db, lambda after=after: page(after))
        assert_index_used(plan, "ix_speaker_user_number")
        assert_scope_in_index_cond(plan, "speaker", "user_id")
        assert scanned(plan) < 10 * PAGE, render(plan)


def test_one_files_speakers_and_their_segments_are_read_by_the_file(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    file_id = sql_one(
        db,
        "SELECT min(media_file_id) FROM transcript_segment s JOIN media_file f "
        "ON f.id = s.media_file_id WHERE f.user_id = :o",
        o=h["big_a"],
    )
    criteria = _owned_scope(h["big_a"], h["org_a"])
    speakers, cursor = slq.list_speakers_page(
        db, criteria, verified_only=False, file_id=file_id, cursor=None, page_size=PAGE
    )
    ids = [int(s.id) for s in speakers]
    assert len(ids) == pw.SPEAKERS_PER_FILE and cursor is None

    plan = plan_of(
        db,
        lambda: slq.list_speakers_page(
            db, criteria, verified_only=False, file_id=file_id, cursor=None, page_size=PAGE
        ),
    )
    # The file in the index condition, whichever index carries it: the owner's
    # ``(user_id, media_file_id, name)`` unique key serves both criteria at once.
    assert_scope_in_index_cond(plan, "speaker", "media_file_id")
    assert scanned(plan) < 10 * PAGE, render(plan)

    counts = slq.segment_counts_by_speaker(db, ids)
    assert sum(counts.values()) == pw.SEGMENTS_PER_FILE
    plan = plan_of(db, lambda: slq.segment_counts_by_speaker(db, ids))
    reads_one_of(plan, indexes_led_by(db, "transcript_segment", "speaker_id"))
    assert scanned(plan) < 10 * PAGE, render(plan)

    firsts = slq.first_segment_timestamps_by_speaker(db, ids, file_id)
    assert all(len(v) == slq.FIRST_SEGMENTS_PER_SPEAKER for v in firsts.values())
    plan = plan_of(db, lambda: slq.first_segment_timestamps_by_speaker(db, ids, file_id))
    reads_one_of(plan, indexes_led_by(db, "transcript_segment", "media_file_id"))
    assert scanned(plan) < 10 * PAGE, render(plan)


def test_a_profiles_occurrences_are_read_through_the_profile_link(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    profile_id = sql_one(db, "SELECT min(profile_id) FROM speaker WHERE user_id = :o", o=h["big_a"])
    uuid = sql_one(db, "SELECT uuid FROM speaker_profile WHERE id = :p", p=profile_id)
    tenant = org_scope_pred(MediaFile.organization_id, h["org_a"])
    profile_tenant = org_scope_pred(SpeakerProfile.organization_id, h["org_a"])

    assert (
        slq.profile_id_for_uuid(db, str(uuid), owner_user_id=h["big_a"], tenant_pred=profile_tenant)
        == profile_id
    )
    assert (
        slq.profile_id_for_uuid(
            db, str(uuid), owner_user_id=h["small_member_a"], tenant_pred=profile_tenant
        )
        is None
    )
    plan_of(
        db,
        lambda: slq.profile_id_for_uuid(
            db, str(uuid), owner_user_id=h["big_a"], tenant_pred=profile_tenant
        ),
    )

    def linked() -> list[Speaker]:
        return slq.speakers_linked_to_profile(
            db, profile_id, owner_user_id=h["big_a"], tenant_pred=tenant, include_quarantined=False
        )

    rows = linked()
    assert rows and {s.profile_id for s in rows} == {profile_id}
    pairs = _plans(db, linked)
    plan = pairs[0][1]
    reads_one_of(plan, indexes_led_by(db, "speaker", "profile_id"))
    assert scanned(plan) < 10 * PAGE, render(plan)


def test_speakers_sharing_a_display_name_are_found_by_the_name(seed_session, seed_handle):
    """``speakers_named`` / ``speakers_with_display_name``: a name is held by a few speakers of
    each owner; neither may read the owner's 200,000 speakers to find them."""
    db, h = seed_session, seed_handle
    name = "Person 1"
    tenant = org_scope_pred(MediaFile.organization_id, h["org_a"])
    held = sql_one(db, "SELECT count(*) FROM speaker WHERE display_name = :n", n=name)

    def named() -> list[Speaker]:
        return slq.speakers_named(
            db,
            name,
            excluding_speaker_id=None,
            owner_user_id=h["big_a"],
            tenant_pred=tenant,
            include_quarantined=False,
        )

    rows = named()
    assert rows and {s.display_name for s in rows} == {name}
    plan = _plans(db, named)[0][1]
    assert rows_read(plan, "speaker") <= 2 * held, render(plan)

    in_scope = Speaker.media_file_id.in_(file_ids_in_scope(h["org_a"]))

    def with_name() -> list[Speaker]:
        return slq.speakers_with_display_name(
            db, name, owner_user_id=h["big_a"], tenant_pred=in_scope, limit=10 * held
        )

    assert {s.id for s in with_name()} == {s.id for s in rows}
    plan = plan_of(db, with_name)
    assert rows_read(plan, "speaker") <= 2 * held, render(plan)


def test_the_diagnostic_reads_stay_inside_the_owners_rows(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = h["small_member_a"]

    cap = 10 * pw.SMALL_FILES
    assert len(slq.user_media_file_summaries(db, me, limit=cap)) == pw.SMALL_FILES
    plan = plan_of(db, lambda: slq.user_media_file_summaries(db, me, limit=cap))
    assert_scope_in_index_cond(plan, "media_file", "user_id")
    assert len(slq.user_media_file_summaries(db, me, limit=3)) == 3, "the cap is honoured"

    speakers = slq.user_speakers_for_diagnostics(db, me, limit=cap * pw.SPEAKERS_PER_FILE)
    assert len(speakers) == pw.SMALL_FILES * pw.SPEAKERS_PER_FILE
    plan = plan_of(db, lambda: slq.user_speakers_for_diagnostics(db, me, limit=PAGE))
    assert_scope_in_index_cond(plan, "speaker", "user_id")
    assert rows_read(plan, "speaker") <= 10 * PAGE, render(plan)
    assert len(slq.user_speakers_for_diagnostics(db, me, limit=PAGE)) == PAGE

    assert len(slq.user_profiles(db, me, limit=PAGE)) == pw.PROFILES_SMALL
    plan_of(db, lambda: slq.user_profiles(db, me, limit=PAGE))
    assert len(slq.user_profiles(db, me, limit=2)) == 2, "the cap is honoured"


def test_the_speakers_of_many_profiles_and_names_are_read_in_one_capped_statement_each(
    seed_session, seed_handle
):
    """``speakers_linked_to_profiles`` / ``speakers_named_among`` replace one query per matching
    speaker in the by-name diagnostic: any number of groups, one statement (plus the file load),
    every group capped by ``ROW_NUMBER``, none reading another owner's speakers."""
    db, h = seed_session, seed_handle
    tenant = org_scope_pred(MediaFile.organization_id, h["org_a"])
    scope: dict[str, Any] = {
        "owner_user_id": h["big_a"],
        "tenant_pred": tenant,
        "include_quarantined": None,
    }
    profile_ids = sql_ids(
        db,
        "SELECT DISTINCT profile_id FROM speaker WHERE user_id = :o AND profile_id IS NOT NULL "
        "ORDER BY profile_id LIMIT 40",
        o=h["big_a"],
    )
    assert len(profile_ids) > 20, "control: many profiles"

    def linked(per: int) -> list[Speaker]:
        return slq.speakers_linked_to_profiles(db, profile_ids, per_profile=per, **scope)

    one = linked(1)
    assert {s.profile_id for s in one} == set(profile_ids) and len(one) == len(profile_ids)
    assert len(linked(1000)) >= len(one)
    pairs = _plans(db, lambda: linked(2))
    assert len(pairs) <= 2, (
        "the groups and the files they sit in: two statements, not one per group"
    )
    reads_one_of(pairs[0][1], indexes_led_by(db, "speaker", "profile_id"))

    names = ["Person 1", "Person 2", "Person 3"]

    def named(per: int) -> list[Speaker]:
        return slq.speakers_named_among(db, names, per_name=per, **scope)

    got = named(1)
    assert {s.display_name for s in got} <= set(names) and len(got) <= len(names)
    assert len(_plans(db, lambda: named(2))) <= 2
    assert slq.speakers_linked_to_profiles(db, [], per_profile=1, **scope) == []
    assert slq.speakers_named_among(db, [], per_name=1, **scope) == []


def test_a_personal_owners_picker_ranks_only_their_readable_speakers(
    seed_session, seed_handle, monkeypatch
):
    """The filter picker (``_get_unique_speakers_for_filter``) for a personal owner: their files
    plus the one collection another light owner shared with them."""
    from app.api.endpoints.speakers import speakers_list_filters as filters

    db, h = seed_session, seed_handle
    user = db.get(User, h["small_personal"])
    calls: list[int] = []

    def picker(*args: Any, **kwargs: Any) -> list[slq.PickerGroup]:
        calls.append(1)
        return slq.speaker_picker_groups(*args, **kwargs)

    monkeypatch.setattr(filters, "speaker_picker_groups", picker)

    def groups() -> list[dict[str, Any]]:
        return filters._get_unique_speakers_for_filter(db, user, None, limit=PAGE)

    found = groups()
    assert found and calls, "control: the picker names people and went through the query"
    assert all(g["media_count"] >= 1 for g in found)
    scope = slq.accessible_file_scope(db, h["small_personal"], None)
    readable = db.execute(select(func.count()).select_from(scope.subquery())).scalar_one()
    assert readable > pw.SMALL_FILES * 9 // 10  # control: the share adds files to the owned
    for _c, plan in _plans(db, groups):
        assert scanned(plan) < 50 * pw.SMALL_FILES, render(plan)


# --- speaker_profile_queries ---------------------------------------------------------------


def test_profile_counts_for_a_page_read_only_the_linked_speakers(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    page = sql_ids(
        db,
        "SELECT id FROM speaker_profile WHERE user_id = :o ORDER BY id LIMIT :n",
        o=h["big_a"],
        n=PAGE,
    )
    linked = sql_one(
        db, "SELECT count(*) FROM speaker WHERE profile_id = ANY(CAST(:p AS integer[]))", p=page
    )

    counts = spq.profile_media_instance_counts(db, page)
    assert sum(instances for _media, instances in counts.values()) <= linked
    assert counts, "control: the page's profiles are linked"
    plan = plan_of(db, lambda: spq.profile_media_instance_counts(db, page))
    reads_one_of(plan, indexes_led_by(db, "speaker", "profile_id"))
    assert rows_read(plan, "speaker") <= 2 * linked, render(plan)

    assert {int(s.id) for s in spq.speakers_linked_to(db, page[0])} == set(
        sql_ids(db, "SELECT id FROM speaker WHERE profile_id = :p", p=page[0])
    )
    plan = plan_of(db, lambda: spq.speakers_linked_to(db, page[0]))
    reads_one_of(plan, indexes_led_by(db, "speaker", "profile_id"))


def test_owners_profiles_and_the_promoted_clusters_are_keyed_reads(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    owners = spq.users_with_ids(db, [h["big_a"], h["big_b"]])
    assert {u.id for u in owners} == {h["big_a"], h["big_b"]}
    plan = plan_of(db, lambda: spq.users_with_ids(db, [h["big_a"], h["big_b"]]))
    reads_one_of(plan, indexes_led_by(db, "user", "id"))

    assert len(spq.profile_ids_owned_by(db, h["big_a"])) == pw.PROFILES_BIG
    plan_of(db, lambda: spq.profile_ids_owned_by(db, h["big_a"]))
    own = SpeakerProfile.user_id == h["big_a"]
    assert len(spq.list_profiles(db, own)) == pw.PROFILES_BIG
    plan_of(db, lambda: spq.list_profiles(db, own))

    promoted = sql_one(
        db, "SELECT promoted_to_profile_id FROM speaker_cluster WHERE id = :c", c=h["cluster_a"]
    )
    assert [c.id for c in spq.clusters_promoted_to(db, promoted)] == [h["cluster_a"]]
    plan = plan_of(db, lambda: spq.clusters_promoted_to(db, promoted))
    assert scanned(plan) < POINT, render(plan)

    total = sql_one(db, "SELECT count(*) FROM speaker_profile")
    assert len(spq.list_all_speaker_profiles(db)) == total
    plan_of(db, lambda: spq.list_all_speaker_profiles(db))


def test_speaker_collections_of_a_tenant_and_their_member_counts(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me, org = h["big_a"], h["org_a"]
    profiles = sorted(spq.profile_ids_owned_by(db, me))[:3]
    mine = SpeakerCollection(name="lib speaker set", user_id=me, organization_id=org)
    db.add(mine)
    db.flush()
    db.add_all(
        SpeakerCollectionMember(collection_id=mine.id, speaker_profile_id=p) for p in profiles
    )
    db.flush()
    ctx = SimpleNamespace(org_id=org, is_org_context=True, user=SimpleNamespace(id=me))

    assert [c.id for c in spq.user_collections(db, me, cast(Any, ctx))] == [mine.id]
    plan_of(db, lambda: spq.user_collections(db, me, cast(Any, ctx)))
    assert spq.collection_member_counts(db, [mine.id]) == {mine.id: 3}
    plan_of(db, lambda: spq.collection_member_counts(db, [mine.id]))
    assert spq.collection_by_exact_name(db, me, "lib speaker set", org) is mine
    assert spq.collection_by_exact_name(db, me, "lib speaker set", None) is None
    plan_of(db, lambda: spq.collection_by_exact_name(db, me, "lib speaker set", org))
    in_set = spq.list_profiles(db, None, collection_id=mine.id)
    assert sorted(p.id for p in in_set) == profiles
    plan_of(db, lambda: spq.list_profiles(db, None, collection_id=mine.id))


# --- speaker_cluster_queries ---------------------------------------------------------------


def test_a_speaker_by_uuid_and_its_longest_segment_are_point_reads(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    speaker_id, uuid = db.execute(
        text(
            "SELECT s.id, s.uuid FROM speaker s JOIN transcript_segment t ON t.speaker_id = s.id "
            "WHERE s.user_id = :o ORDER BY s.id LIMIT 1"
        ),
        {"o": h["big_a"]},
    ).one()

    found = scq.speaker_of_user_by_uuid(db, str(uuid), h["big_a"])
    assert found is not None and found.id == speaker_id
    assert scq.speaker_of_user_by_uuid(db, str(uuid), h["big_b"]) is None
    plan = plan_of(db, lambda: scq.speaker_of_user_by_uuid(db, str(uuid), h["big_a"]))
    reads_one_of(plan, indexes_led_by(db, "speaker", "uuid"))
    assert scanned(plan) <= 1, render(plan)

    longest = scq.longest_segment_of_speaker(db, speaker_id)
    assert longest is not None and longest.speaker_id == speaker_id
    plan = plan_of(db, lambda: scq.longest_segment_of_speaker(db, speaker_id))
    reads_one_of(plan, indexes_led_by(db, "transcript_segment", "speaker_id"))
    assert scanned(plan) < POINT * pw.SEGMENTS_PER_FILE, render(plan)


def test_the_clustering_stats_count_one_owners_rows(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me, org = h["small_member_a"], h["org_a"]
    criteria = [Speaker.user_id == me, Speaker.media_file_id.in_(file_ids_in_scope(org))]

    total, clustered = scq.speaker_totals(db, criteria)
    assert total == pw.SMALL_FILES * 9 // 10 * pw.SPEAKERS_PER_FILE
    assert 0 < clustered < total
    plan = plan_of(db, lambda: scq.speaker_totals(db, criteria))
    assert_scope_in_index_cond(plan, "speaker", "user_id")

    big = [
        SpeakerCluster.user_id == h["big_a"],
        org_scope_pred(SpeakerCluster.organization_id, org),
    ]
    assert scq.count_clusters(db, big) == pw.CLUSTERS_BIG
    plan_of(db, lambda: scq.count_clusters(db, big))
    uuid = sql_one(db, "SELECT uuid FROM speaker_cluster WHERE id = :c", c=h["cluster_a"])
    by_uuid = [SpeakerCluster.uuid == uuid, SpeakerCluster.user_id == h["big_a"]]
    found = scq.cluster_matching(db, by_uuid)
    assert found is not None and found.id == h["cluster_a"]
    plan = plan_of(db, lambda: scq.cluster_matching(db, by_uuid))
    assert scanned(plan) <= 1, render(plan)


def test_dissolving_a_cluster_touches_only_its_members(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    cluster = h["cluster_a"]
    members = sql_one(db, "SELECT count(*) FROM speaker WHERE cluster_id = :c", c=cluster)
    assert members > 0

    pairs = _write_plans(db, lambda: scq.dissolve_cluster_membership(db, cluster))
    scq.dissolve_cluster_membership(db, cluster)
    assert sql_one(db, "SELECT count(*) FROM speaker WHERE cluster_id = :c", c=cluster) == 0
    assert (
        sql_one(db, "SELECT count(*) FROM speaker_cluster_member WHERE cluster_id = :c", c=cluster)
        == 0
    )
    update = _plan_naming(pairs, "UPDATE speaker")
    reads_one_of(update, indexes_led_by(db, "speaker", "cluster_id"))
    assert rows_read(update, "speaker") <= 2 * members, render(update)
    delete = _plan_naming(pairs, "DELETE FROM speaker_cluster_member")
    reads_one_of(delete, indexes_led_by(db, "speaker_cluster_member", "cluster_id"))


# --- speaker_label_queries -----------------------------------------------------------------


def test_the_label_selections_read_one_owners_in_tenant_speakers(seed_session, seed_handle):
    """Retroactive matching for a light owner (``speaker_update``): suggestions, candidates and
    the profile gender write. Each reads that owner's rows by ``user_id``, never another's."""
    db, h = seed_session, seed_handle
    me, org = h["small_member_a"], h["org_a"]
    suggested = slab.medium_confidence_suggestions(db, me, org, "Suggested 1")
    assert suggested and {s.suggested_name for s in suggested} == {"Suggested 1"}
    plan = plan_of(db, lambda: slab.medium_confidence_suggestions(db, me, org, "Suggested 1"))
    assert_scope_in_index_cond(plan, "speaker", "user_id")

    excluded = int(suggested[0].id)
    rows = slab.candidate_speaker_rows(db, me, excluded, org)
    assert excluded not in {r.id for r in rows}
    assert len(rows) == pw.SMALL_FILES * 9 // 10 * pw.SPEAKERS_PER_FILE - 1
    plan = plan_of(db, lambda: slab.candidate_speaker_rows(db, me, excluded, org))
    assert_scope_in_index_cond(plan, "speaker", "user_id")

    profile = sql_one(db, "SELECT min(profile_id) FROM speaker WHERE user_id = :u", u=me)
    linked = sql_one(db, "SELECT count(*) FROM speaker WHERE profile_id = :p", p=profile)
    pairs = _write_plans(
        db, lambda: slab.set_gender_on_profile_speakers(db, profile, me, org, "female")
    )
    assert slab.set_gender_on_profile_speakers(db, profile, me, org, "female") >= 1
    update = _plan_naming(pairs, "UPDATE speaker")
    reads_one_of(update, indexes_led_by(db, "speaker", "profile_id"))
    assert rows_read(update, "speaker") <= 2 * linked, render(update)


# --- clustering/queries --------------------------------------------------------------------


def _clustering(db) -> Any:
    from app.services.clustering.speaker_clustering_service import SpeakerClusteringService

    return SpeakerClusteringService(db)


def test_a_heavy_owners_cluster_page_reads_its_clusters_and_their_members(
    seed_session, seed_handle
):
    db, h = seed_session, seed_handle
    service = _clustering(db)

    def page() -> dict[str, Any]:
        result: dict[str, Any] = cq.list_clusters(
            service, h["big_a"], per_page=20, organization_id=h["org_a"]
        )
        return result

    result = page()
    assert len(result["items"]) == 20 and result["next_cursor"] is not None
    pairs = _plans(db, page)
    # ``FROM``: the cluster rows' own ``speaker_cluster_member_count`` label names the table too.
    gender = _plan_naming(pairs, "FROM speaker_cluster_member")
    assert scanned(gender) < 10 * PAGE, render(gender)
    reads_one_of(gender, indexes_led_by(db, "speaker_cluster_member", "cluster_id"))


def test_a_cluster_detail_probes_each_member_for_a_segment_once(seed_session, seed_handle):
    """``get_cluster_detail``'s playable-member check reads at most one segment per member: it
    counted every segment of every member."""
    db, h = seed_session, seed_handle
    service = _clustering(db)
    uuid = sql_one(db, "SELECT uuid FROM speaker_cluster WHERE id = :c", c=h["cluster_a"])
    with_segments = sql_one(
        db,
        "SELECT count(DISTINCT s.id) FROM speaker s JOIN transcript_segment t "
        "ON t.speaker_id = s.id WHERE s.cluster_id = :c",
        c=h["cluster_a"],
    )

    def detail() -> dict[str, Any] | None:
        return cq.get_cluster_detail(service, str(uuid), h["big_a"], organization_id=h["org_a"])

    found = detail()
    assert found is not None
    playable = [m for m in found["members"] if m["has_audio_clip"]]
    assert len(playable) == with_segments > 0
    probe = _plan_naming(_plans(db, detail), "transcript_segment")
    reads_one_of(probe, indexes_led_by(db, "transcript_segment", "speaker_id"))
    assert rows_read(probe, "transcript_segment") <= with_segments, render(probe)


def test_a_light_owners_inbox_page_reads_only_their_speakers(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = h["small_member_a"]

    def page() -> tuple[list[Speaker], str | None, int | None]:
        return cq.unverified_speakers_page(
            db,
            user_id=me,
            cursor=None,
            per_page=PAGE,
            include_quarantined=False,
            organization_id=h["org_a"],
        )

    speakers, cursor, total = page()
    assert len(speakers) == PAGE and cursor is not None and total and total > PAGE
    for _c, plan in _plans(db, page):
        assert_scope_in_index_cond(plan, "speaker", "user_id")


# --- speaker_matching/match_queries --------------------------------------------------------


def _matcher(db, monkeypatch, org: int) -> Any:
    from app.services.speaker_matching.speaker_matching_service import SpeakerMatchingService

    service = SpeakerMatchingService(db)
    # The privacy gate reads its own settings; the statements under test are the match reads.
    monkeypatch.setattr(service, "_scope_gate", lambda _u, _o, **_k: (True, org))
    return service


def test_an_individual_voice_match_is_one_primary_key_read(seed_session, seed_handle, monkeypatch):
    import numpy as np

    from app.services.speakers.profile_embedding_service import ProfileEmbeddingService

    db, h = seed_session, seed_handle
    named = sql_one(
        db,
        "SELECT min(id) FROM speaker WHERE user_id = :o AND verified AND display_name IS NOT NULL",
        o=h["big_a"],
    )
    service = _matcher(db, monkeypatch, h["org_a"])
    monkeypatch.setattr(
        ProfileEmbeddingService, "calculate_profile_similarity", staticmethod(lambda *a, **k: [])
    )
    monkeypatch.setattr(
        mq, "find_matching_speaker", lambda *a, **k: {"speaker_id": named, "confidence": 0.8}
    )
    embedding = np.zeros(4)

    def match() -> dict[str, Any] | None:
        return mq.match_speaker_to_known_speakers(
            service, embedding, h["big_a"], organization_id=h["org_a"]
        )

    found = match()
    assert found is not None and found["speaker_id"] == named
    plan = plan_of(db, match)
    reads_one_of(plan, indexes_led_by(db, "speaker", "id"))
    assert scanned(plan) <= 1, render(plan)


def test_a_profile_voice_match_reads_the_profile_and_one_linked_speaker(
    seed_session, seed_handle, monkeypatch
):
    import numpy as np

    from app.services.speakers.profile_embedding_service import ProfileEmbeddingService

    db, h = seed_session, seed_handle
    profile = sql_one(
        db,
        "SELECT min(profile_id) FROM speaker WHERE user_id = :o AND verified",
        o=h["big_a"],
    )
    service = _matcher(db, monkeypatch, h["org_a"])
    best = {"profile_id": profile, "similarity": 0.9, "profile_name": "P", "embedding_count": 3}
    monkeypatch.setattr(
        ProfileEmbeddingService,
        "calculate_profile_similarity",
        staticmethod(lambda *a, **k: [best]),
    )
    embedding = np.zeros(4)

    def match() -> dict[str, Any] | None:
        return mq.match_speaker_to_profiles(
            service, embedding, h["big_a"], organization_id=h["org_a"]
        )

    found = match()
    assert found is not None and found["profile_id"] == profile
    assert found["speaker_id"] is not None
    pairs = _plans(db, match)
    representative = pairs[-1][1]
    reads_one_of(representative, indexes_led_by(db, "speaker", "profile_id"))
    assert scanned(representative) < 10 * PAGE, render(representative)


def test_a_page_of_profile_counts_costs_the_same_statements_for_any_page_size(
    seed_session, seed_handle
):
    db, h = seed_session, seed_handle
    ids = sql_ids(
        db,
        "SELECT DISTINCT profile_id FROM speaker WHERE user_id = :o AND profile_id IS NOT NULL "
        "ORDER BY profile_id LIMIT 12",
        o=h["big_a"],
    )
    result: dict[int, tuple[int, int]] = {}

    def call(size: int) -> None:
        result.clear()
        result.update(spq.profile_media_instance_counts(db, ids[:size]))

    def control(size: int) -> None:
        assert len(result) == size, f"control: {len(result)} profiles counted, {size} asked"

    count_at_two_sizes(call, db.connection(), budget=3, control=control)


def test_a_profiles_files_are_the_distinct_file_ids_read_by_the_profile_index(
    seed_session, seed_handle
):
    db, h = seed_session, seed_handle
    profile = sql_one(
        db,
        "SELECT profile_id FROM speaker WHERE user_id = :o AND profile_id IS NOT NULL "
        "GROUP BY profile_id ORDER BY count(*) DESC, profile_id LIMIT 1",
        o=h["big_a"],
    )
    expected = set(
        sql_ids(
            db,
            "SELECT DISTINCT media_file_id FROM speaker WHERE profile_id = :p",
            p=profile,
        )
    )
    found = spq.media_file_ids_linked_to(db, profile)
    assert found == expected and len(found) > 1
    assert len(found) == len({s.media_file_id for s in spq.speakers_linked_to(db, profile)})
    plan = plan_of(db, lambda: spq.media_file_ids_linked_to(db, profile))
    reads_one_of(plan, indexes_led_by(db, "speaker", "profile_id"))
    assert_no_seq_scan(plan, BIG_TABLES)
