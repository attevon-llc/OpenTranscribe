"""Duplicate clusters, the stored-normalization repair, usage counts and the tag read lists.

Every test names its tags under a fresh stem and reads back only rows under that stem, so
seeded system tags and rows from other tests cannot satisfy or break an assertion.
"""

from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any
from typing import get_args

import pytest
from fixtures.tag_recorders import catalog_for
from fixtures.tag_recorders import count_commits
from fixtures.tag_recorders import share_file
from fixtures.tag_world import attach
from fixtures.tag_world import make_file
from fixtures.tag_world import make_tag
from fixtures.tag_world import word

from app.core.config import settings
from app.models.tag import Tag
from app.services.tags.tag_catalog import TagKind
from app.services.tags.tag_collisions import colliding_ids
from app.services.tags.tag_collisions import repair_stored_forms
from app.services.tags.tag_operations import TagNotFoundError
from app.services.tags.tag_scope import TAG_OWNERSHIPS
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_service import normalize_tag_name


@pytest.fixture(autouse=True)
def _uncached_lists(monkeypatch):
    """``TagCatalog.listing`` caches the unfiltered personal list per user in Redis; a list a
    previous run left there would answer instead of the rows these tests create."""
    monkeypatch.setattr(settings, "READ_CACHE_ENABLED", False)


def _ours(clusters, stem: str):
    return [c for c in clusters if c.normalized_name.startswith(normalize_tag_name(stem))]


def _named(entries, stem: str) -> list:
    return [e for e in entries if e.name.lower().startswith(stem)]


def test_tag_kinds_are_the_list_vocabulary():
    assert get_args(TagKind) == ("all", "mine", "system", "shared_with_me")
    assert get_args(TagKind) == ("all", *TAG_OWNERSHIPS)


# ---------------------------------------------------------------------------
# Stored normalization repair
# ---------------------------------------------------------------------------


def test_the_repair_fixes_null_and_stale_forms_commits_and_is_idempotent(
    db_session, normal_user, other_user, monkeypatch
):
    stem = word("rp")
    null_form = Tag(name=f"{stem}-Null", user_id=normal_user.id, normalized_name=None)
    stale = Tag(name=f"{stem}-Edited", user_id=normal_user.id, normalized_name="old form")
    system_stale = Tag(name=f"{stem}-System", user_id=None, normalized_name="stale system")
    theirs = Tag(name=f"{stem}-Theirs", user_id=other_user.id, normalized_name="untouched")
    db_session.add_all([null_form, stale, system_stale, theirs])
    db_session.commit()
    commits = count_commits(monkeypatch, db_session)

    scope = TagScope(normal_user.id, None)
    first = repair_stored_forms(db_session, scope)
    after_first = len(commits)
    second = repair_stored_forms(db_session, scope)

    assert first >= 3
    assert second == 0
    assert after_first == 1 and len(commits) == 1
    db_session.expire_all()
    assert [
        db_session.get(Tag, t.id).normalized_name for t in (null_form, stale, system_stale)
    ] == [
        f"{normalize_tag_name(stem)} null",
        f"{normalize_tag_name(stem)} edited",
        f"{normalize_tag_name(stem)} system",
    ]
    assert db_session.get(Tag, theirs.id).normalized_name == "untouched"


# ---------------------------------------------------------------------------
# Clusters
# ---------------------------------------------------------------------------


def test_variants_cluster_with_one_survivor_and_a_near_match_is_only_a_suggestion(
    db_session, normal_user
):
    stem = word("cl")
    plain = make_tag(db_session, f"{stem}-q3-earnings", user_id=normal_user.id)
    shouty = make_tag(db_session, f"{stem.upper()}_Q3_EARNINGS", user_id=normal_user.id)
    near = make_tag(db_session, f"{stem}-q4-earnings", user_id=normal_user.id)
    used = make_file(db_session, normal_user)
    attach(db_session, used, shouty)

    clusters = _ours(catalog_for(db_session, normal_user.id).collisions(), stem)

    assert len(clusters) == 1
    cluster = clusters[0]
    assert cluster.normalized_name == f"{normalize_tag_name(stem)} q3 earnings"
    assert [(m.uuid, m.usage_count, m.suggested_survivor) for m in cluster.members] == [
        (shouty.uuid, 1, True),
        (plain.uuid, 0, False),
    ]
    assert cluster.suggested_survivor_uuid == shouty.uuid
    assert {m.ownership for m in cluster.members} == {"mine"}
    expected = round(
        SequenceMatcher(
            None,
            f"{normalize_tag_name(stem)} q3 earnings",
            f"{normalize_tag_name(stem)} q4 earnings",
        ).ratio(),
        4,
    )
    assert [(s.uuid, s.similarity) for s in cluster.suggestions] == [(near.uuid, expected)]
    assert near.uuid not in {m.uuid for m in cluster.members}


def test_members_tied_on_usage_are_ordered_by_name(db_session, normal_user):
    stem = word("tie")
    underscore = make_tag(db_session, f"{stem}_alpha", user_id=normal_user.id)
    dash = make_tag(db_session, f"{stem}-Alpha", user_id=normal_user.id)
    clusters = _ours(catalog_for(db_session, normal_user.id).collisions(), stem)
    assert [m.uuid for m in clusters[0].members] == [dash.uuid, underscore.uuid]
    assert clusters[0].suggested_survivor_uuid == dash.uuid


def test_clusters_are_ordered_by_normalized_name_and_stable(db_session, normal_user):
    stem = word("ord")
    for name in (f"{stem}-zeta", f"{stem}_ZETA", f"{stem}-alpha", f"{stem}_Alpha"):
        make_tag(db_session, name, user_id=normal_user.id)

    catalog = catalog_for(db_session, normal_user.id)
    first = _ours(catalog.collisions(), stem)
    second = _ours(catalog.collisions(), stem)

    assert [c.normalized_name for c in first] == [
        f"{normalize_tag_name(stem)} alpha",
        f"{normalize_tag_name(stem)} zeta",
    ]
    assert first == second


def test_another_accounts_same_named_tag_is_not_a_member(db_session, normal_user, other_user):
    stem = word("own")
    make_tag(db_session, f"{stem}-solo", user_id=normal_user.id)
    make_tag(db_session, f"{stem}_SOLO", user_id=other_user.id)
    assert _ours(catalog_for(db_session, normal_user.id).collisions(), stem) == []


def test_colliding_ids_are_exactly_the_cluster_members(db_session, normal_user):
    stem = word("cid")
    a = make_tag(db_session, f"{stem}-pair", user_id=normal_user.id)
    b = make_tag(db_session, f"{stem} PAIR", user_id=normal_user.id)
    lone = make_tag(db_session, f"{stem}-lone", user_id=normal_user.id)
    ids = colliding_ids(db_session, TagScope(normal_user.id, None))
    assert {a.id, b.id} <= ids
    assert lone.id not in ids


# ---------------------------------------------------------------------------
# Usage and lists
# ---------------------------------------------------------------------------


def test_usage_counts_distinct_accessible_files_only(db_session, normal_user, other_user):
    tag = make_tag(db_session, word("use"), user_id=normal_user.id)
    hidden_only = make_tag(db_session, word("hid"), user_id=normal_user.id)
    mine_1, mine_2 = make_file(db_session, normal_user), make_file(db_session, normal_user)
    theirs = make_file(db_session, other_user)
    for media_file in (mine_1, mine_2, theirs):
        attach(db_session, media_file, tag)
    attach(db_session, theirs, hidden_only)

    usage = catalog_for(db_session, normal_user.id).usage()

    assert usage[tag.id] == 2
    assert hidden_only.id not in usage


def test_scopes_partition_the_list_and_all_is_their_union(db_session, normal_user, other_user):
    stem = word("sc")
    mine = make_tag(db_session, f"{stem}-mine", user_id=normal_user.id)
    system = make_tag(db_session, f"{stem}-system", user_id=None)
    shared_file = make_file(db_session, other_user)
    theirs = make_tag(db_session, f"{stem}-theirs", user_id=other_user.id)
    attach(db_session, shared_file, theirs)
    share_file(db_session, other_user, normal_user, shared_file)

    catalog = catalog_for(db_session, normal_user.id)
    by_scope = {
        kind: {e.uuid: e.ownership for e in _named(catalog.listing(kind=kind), stem)}
        for kind in get_args(TagKind)
    }

    assert by_scope["mine"] == {mine.uuid: "mine"}
    assert by_scope["system"] == {system.uuid: "system"}
    assert by_scope["shared_with_me"] == {theirs.uuid: "shared_with_me"}
    assert by_scope["all"] == {
        **by_scope["mine"],
        **by_scope["system"],
        **by_scope["shared_with_me"],
    }


def test_an_unknown_kind_is_rejected(db_session, normal_user):
    unknown: dict[str, Any] = {"kind": "ours"}
    with pytest.raises(ValueError):
        catalog_for(db_session, normal_user.id).listing(**unknown)


def test_unused_and_colliding_filters_combine(db_session, normal_user):
    stem = word("fl")
    used_twin = make_tag(db_session, f"{stem}-twin", user_id=normal_user.id)
    unused_twin = make_tag(db_session, f"{stem}_TWIN", user_id=normal_user.id)
    lone = make_tag(db_session, f"{stem}-lone", user_id=normal_user.id)
    attach(db_session, make_file(db_session, normal_user), used_twin)

    catalog = catalog_for(db_session, normal_user.id)

    def names(**filters) -> list[str]:
        return sorted(e.name for e in _named(catalog.listing(**filters), stem))

    assert names(unused=True) == sorted([unused_twin.name, lone.name])
    assert names(colliding=True) == sorted([used_twin.name, unused_twin.name])
    assert names(unused=True, colliding=True) == [unused_twin.name]


def test_the_list_orders_by_usage_then_name_and_reports_counts(db_session, normal_user):
    stem = word("lo")
    heavy = make_tag(db_session, f"{stem}-zz", user_id=normal_user.id)
    b = make_tag(db_session, f"{stem}-bb", user_id=normal_user.id)
    a = make_tag(db_session, f"{stem}-aa", user_id=normal_user.id)
    for _ in range(2):
        attach(db_session, make_file(db_session, normal_user), heavy)

    rows = _named(catalog_for(db_session, normal_user.id).listing(), stem)

    assert [(e.uuid, e.usage_count) for e in rows] == [(heavy.uuid, 2), (a.uuid, 0), (b.uuid, 0)]


def test_unused_rows_count_only_accessible_files_and_are_ordered_by_name(
    db_session, normal_user, other_user
):
    stem = word("un")
    on_hidden_file = make_tag(db_session, f"{stem}-b-hidden", user_id=normal_user.id)
    never_used = make_tag(db_session, f"{stem}-a-never", user_id=normal_user.id)
    on_own_file = make_tag(db_session, f"{stem}-c-own", user_id=normal_user.id)
    attach(db_session, make_file(db_session, other_user), on_hidden_file)
    attach(db_session, make_file(db_session, normal_user), on_own_file)

    rows = [t for t in catalog_for(db_session, normal_user.id).unused() if t.name.startswith(stem)]

    assert [t.uuid for t in rows] == [never_used.uuid, on_hidden_file.uuid]


# ---------------------------------------------------------------------------
# Selection and per-tag file listings
# ---------------------------------------------------------------------------


def test_tags_on_files_counts_only_accessible_files(db_session, normal_user, other_user):
    stem = word("sel")
    common = make_tag(db_session, f"{stem}-common", user_id=normal_user.id)
    single = make_tag(db_session, f"{stem}-a-single", user_id=normal_user.id)
    hidden = make_tag(db_session, f"{stem}-hidden", user_id=other_user.id)
    f1, f2 = make_file(db_session, normal_user), make_file(db_session, normal_user)
    theirs = make_file(db_session, other_user)
    attach(db_session, f1, common)
    attach(db_session, f2, common)
    attach(db_session, theirs, common)
    attach(db_session, f2, single)
    attach(db_session, theirs, hidden)

    catalog = catalog_for(db_session, normal_user.id)
    rows = catalog.on_files([f1.id, f2.id, theirs.id])

    assert [(row.uuid, row.file_count, row.selection_size) for row in rows] == [
        (common.uuid, 2, 3),
        (single.uuid, 1, 3),
    ]
    assert catalog.on_files([]) == []


def test_files_for_tag_lists_newest_first_with_the_true_total(db_session, normal_user, other_user):
    tag = make_tag(db_session, word("ff"), user_id=None)
    files = [make_file(db_session, normal_user) for _ in range(3)]
    for media_file in files:
        attach(db_session, media_file, tag)
    attach(db_session, make_file(db_session, other_user), tag)

    listed = catalog_for(db_session, normal_user.id).files_of(
        tag.uuid, limit=2, include_quarantined=False, hidden="exclude"
    )

    assert listed.total == 3
    newest_first = sorted(files, key=lambda f: (f.upload_time, f.id), reverse=True)
    assert [f.uuid for f in listed.files] == [f.uuid for f in newest_first[:2]]


def test_a_tag_reached_through_one_shared_file_lists_only_that_file(
    db_session, normal_user, other_user
):
    tag = make_tag(db_session, word("sh"), user_id=other_user.id)
    shared, private = make_file(db_session, other_user), make_file(db_session, other_user)
    attach(db_session, shared, tag)
    attach(db_session, private, tag)
    share_file(db_session, other_user, normal_user, shared)

    listed = catalog_for(db_session, normal_user.id).files_of(
        tag.uuid, limit=50, include_quarantined=False, hidden="exclude"
    )

    assert ([f.uuid for f in listed.files], listed.total) == ([shared.uuid], 1)


def test_files_of_a_tag_the_caller_cannot_see_is_not_found(db_session, normal_user, other_user):
    tag = make_tag(db_session, word("inv"), user_id=other_user.id)
    attach(db_session, make_file(db_session, other_user), tag)

    with pytest.raises(TagNotFoundError):
        catalog_for(db_session, normal_user.id).files_of(
            tag.uuid, limit=50, include_quarantined=False, hidden="exclude"
        )
