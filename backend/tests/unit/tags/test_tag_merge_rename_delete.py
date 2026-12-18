"""Merge, rename and delete at the service level: what moves, what is kept, what is announced.

Each mutation commits once and then announces exactly the files whose tag set changed.
Merges keep one association per file carrying the more human origin and the higher
confidence, endorse an ``auto_ai`` survivor, refuse to fold across tenants, and rewrite
stored watch-source names. Every operation locks its rows in id order.
"""

from __future__ import annotations

import pytest
from fixtures.tag_recorders import count_commits
from fixtures.tag_recorders import mutations_for
from fixtures.tag_recorders import record_changes
from fixtures.tag_recorders import record_reindex
from fixtures.tag_world import attach
from fixtures.tag_world import build_org_world
from fixtures.tag_world import make_file
from fixtures.tag_world import make_tag
from fixtures.tag_world import word
from fixtures.tenant_rows import make_watch_source
from sqlalchemy import event

from app.models.tag import FileTag
from app.models.tag import Tag
from app.models.watch_source import WatchSource
from app.services.tags.tag_fold import higher_confidence
from app.services.tags.tag_fold import stronger_origin
from app.services.tags.tag_operations import TAG_NOT_FOUND
from app.services.tags.tag_operations import TagNotFoundError
from app.services.tags.tag_operations import TagTenantMismatchError
from app.services.tags.tag_service import InvalidTagNameError
from app.services.tags.tag_service import normalize_tag_name


@pytest.fixture
def changes(monkeypatch):
    """The tag-change announcements, captured instead of performed."""
    return record_changes(monkeypatch)


def _gone(db, tag_id: int) -> bool:
    db.expire_all()
    return db.query(Tag).filter(Tag.id == tag_id).first() is None


def _links_of(db, tag_id: int) -> list[FileTag]:
    db.expire_all()
    links: list[FileTag] = (
        db.query(FileTag).filter(FileTag.tag_id == tag_id).order_by(FileTag.media_file_id).all()
    )
    return links


def _stored_names(db, source: WatchSource) -> list:
    db.expire_all()
    return list(db.query(WatchSource).filter(WatchSource.id == source.id).one().tag_names)


# ---------------------------------------------------------------------------
# Origin and confidence when two associations collapse
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("keep", "other", "expected"),
    [
        ("auto_ai", "manual", "manual"),
        ("auto_ai", "ai_accepted", "ai_accepted"),
        ("ai_accepted", "manual", "manual"),
        ("manual", "auto_ai", "manual"),
        ("ai_accepted", "auto_ai", "ai_accepted"),
        ("auto_ai", None, "manual"),
        ("ai_accepted", None, "manual"),
        (None, "auto_ai", None),
        (None, None, None),
        ("manual", None, "manual"),
        ("auto_ai", "something-new", "something-new"),
        ("auto_ai", "auto_ai", "auto_ai"),
    ],
)
def test_stronger_origin_keeps_the_more_human_origin(keep, other, expected):
    assert stronger_origin(keep, other) == expected


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [(0.2, 0.9, 0.9), (0.9, 0.2, 0.9), (None, 0.4, 0.4), (0.4, None, 0.4), (None, None, None)],
)
def test_higher_confidence_is_the_larger_and_none_loses(a, b, expected):
    assert higher_confidence(a, b) == expected


# ---------------------------------------------------------------------------
# Merge
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("survivor_origin", "doomed_origin", "kept_origin"),
    [("auto_ai", "manual", "manual"), ("auto_ai", None, "manual"), ("manual", "auto_ai", "manual")],
)
def test_merge_collapses_a_shared_file_onto_one_association(
    db_session, normal_user, changes, survivor_origin, doomed_origin, kept_origin
):
    survivor = make_tag(db_session, word("keep"), user_id=normal_user.id)
    doomed = make_tag(db_session, word("fold"), user_id=normal_user.id)
    both = make_file(db_session, normal_user)
    attach(db_session, both, survivor, source=survivor_origin).ai_confidence = 0.3
    attach(db_session, both, doomed, source=doomed_origin).ai_confidence = 0.8
    db_session.commit()

    mutations_for(db_session, normal_user.id).merge(survivor.id, [doomed.id])

    links = _links_of(db_session, survivor.id)
    assert [(link.media_file_id, link.source, link.ai_confidence) for link in links] == [
        (both.id, kept_origin, 0.8)
    ]
    assert _gone(db_session, doomed.id)


def test_merge_repoints_associations_and_reports_the_doomed_uuids_in_id_order(
    db_session, normal_user, changes, monkeypatch
):
    commits = count_commits(monkeypatch, db_session)
    survivor = make_tag(db_session, word("t"), user_id=normal_user.id)
    second = make_tag(db_session, word("s2"), user_id=normal_user.id)
    first = make_tag(db_session, word("s1"), user_id=normal_user.id)
    only_survivor, f_second, f_first = (make_file(db_session, normal_user) for _ in range(3))
    attach(db_session, only_survivor, survivor)
    attach(db_session, f_second, second)
    attach(db_session, f_first, first)
    commits.clear()

    result = mutations_for(db_session, normal_user.id).merge(survivor.id, [first.id, second.id])

    assert result.merged is True
    assert result.tag is not None and result.tag.uuid == survivor.uuid
    assert result.deleted_uuids == [second.uuid, first.uuid]
    assert {entry.uuid: entry.total_file_count for entry in result.impact.tags} == {
        second.uuid: 1,
        first.uuid: 1,
    }
    assert result.impact.total_file_count == 2
    carried = {link.media_file_id for link in _links_of(db_session, survivor.id)}
    assert carried == {only_survivor.id, f_second.id, f_first.id}
    assert len(_links_of(db_session, survivor.id)) == 3
    assert commits == [1]
    assert len(changes.calls) == 1
    announced = changes.calls[0]
    assert sorted(announced["files"]) == sorted([f_second.id, f_first.id])
    assert (announced["actor_id"], announced["vocabulary_wide"]) == (normal_user.id, False)


def test_merge_enqueues_one_reindex_of_exactly_the_affected_files(
    db_session, normal_user, monkeypatch
):
    reindex = record_reindex(monkeypatch)
    survivor = make_tag(db_session, word("rx"), user_id=normal_user.id)
    doomed = make_tag(db_session, word("rd"), user_id=normal_user.id)
    untouched, moved = make_file(db_session, normal_user), make_file(db_session, normal_user)
    attach(db_session, untouched, survivor)
    attach(db_session, moved, doomed)

    mutations_for(db_session, normal_user.id).merge(survivor.id, [doomed.id])

    assert reindex.calls == [[moved.id]]


def test_the_second_of_two_opposite_merges_fails_and_keeps_the_first_survivor(
    db_session, normal_user, changes
):
    a = make_tag(db_session, word("a"), user_id=normal_user.id)
    b = make_tag(db_session, word("b"), user_id=normal_user.id)
    ops = mutations_for(db_session, normal_user.id)
    ops.merge(a.id, [b.id])

    with pytest.raises(TagNotFoundError) as raised:
        ops.merge(b.id, [a.id])

    assert str(raised.value) == TAG_NOT_FOUND
    assert not _gone(db_session, a.id)
    assert _gone(db_session, b.id)


def test_merge_with_a_vanished_source_raises_and_deletes_nothing(db_session, normal_user, changes):
    a = make_tag(db_session, word("va"), user_id=normal_user.id)
    b = make_tag(db_session, word("vb"), user_id=normal_user.id)

    with pytest.raises(TagNotFoundError):
        mutations_for(db_session, normal_user.id).merge(a.id, [b.id, 2_000_000_000])

    assert not _gone(db_session, b.id)
    assert changes.calls == []


@pytest.mark.parametrize(("origin", "endorsed"), [("auto_ai", "ai_accepted"), ("manual", "manual")])
def test_merge_endorses_an_ai_survivor(db_session, normal_user, changes, origin, endorsed):
    survivor = make_tag(db_session, word("en"), user_id=normal_user.id, source=origin)
    doomed = make_tag(db_session, word("ed"), user_id=normal_user.id)

    mutations_for(db_session, normal_user.id).merge(survivor.id, [doomed.id])

    db_session.expire_all()
    assert db_session.get(Tag, survivor.id).source == endorsed


def test_merge_refuses_to_fold_across_tenants_and_changes_nothing(db_session, changes):
    w = build_org_world(db_session)
    org_a_tag = make_tag(db_session, word("oa"), user_id=w.alice.id, org_id=w.org_a.id)
    org_b_tag = make_tag(db_session, word("ob"), user_id=w.alice.id, org_id=w.org_b.id)
    personal = make_tag(db_session, word("pa"), user_id=w.alice.id)
    system = make_tag(db_session, word("sy"), user_id=None)
    ops = mutations_for(db_session, w.alice.id, w.org_a.id)

    for doomed in (org_b_tag, personal, system):
        with pytest.raises(TagTenantMismatchError):
            ops.merge(org_a_tag.id, [doomed.id])

    survivors = [not _gone(db_session, t.id) for t in (org_a_tag, org_b_tag, personal, system)]
    assert survivors == [True, True, True, True]
    assert changes.calls == []


def test_anything_may_be_folded_into_a_system_tag(db_session, changes):
    w = build_org_world(db_session)
    system = make_tag(db_session, word("sys"), user_id=None)
    org_tag = make_tag(db_session, word("org"), user_id=w.alice.id, org_id=w.org_a.id)
    personal = make_tag(db_session, word("own"), user_id=w.bob.id)
    ops = mutations_for(db_session, w.alice.id, w.org_a.id, can_write_system=True)

    result = ops.merge(system.id, [personal.id, org_tag.id])

    assert result.merged is True
    assert result.deleted_uuids == [org_tag.uuid, personal.uuid]
    assert [call["vocabulary_wide"] for call in changes.calls] == [True]


def test_merge_rewrites_stored_names_to_the_survivor_and_it_persists(
    db_session, normal_user, changes
):
    survivor = make_tag(db_session, word("Survivor"), user_id=normal_user.id)
    doomed = make_tag(db_session, word("Doomed"), user_id=normal_user.id)
    source = make_watch_source(
        db_session,
        user_id=normal_user.id,
        org_id=None,
        names=["first", doomed.name.upper(), "last"],
    )

    mutations_for(db_session, normal_user.id).merge(survivor.id, [doomed.id])

    assert _stored_names(db_session, source) == ["first", survivor.name, "last"]


# ---------------------------------------------------------------------------
# Rename
# ---------------------------------------------------------------------------


def test_a_plain_rename_updates_name_normalization_and_stored_names(
    db_session, normal_user, changes, monkeypatch
):
    commits = count_commits(monkeypatch, db_session)
    tag = make_tag(db_session, word("before"), user_id=normal_user.id)
    media_file = make_file(db_session, normal_user)
    attach(db_session, media_file, tag)
    source = make_watch_source(
        db_session, user_id=normal_user.id, org_id=None, names=[tag.name, "other"]
    )
    new_name = f"  {word('After_Name')}  "
    commits.clear()

    result = mutations_for(db_session, normal_user.id).rename(tag.id, new_name, confirm_merge=False)

    db_session.expire_all()
    stored = db_session.get(Tag, tag.id)
    assert stored.name == new_name.strip()
    assert stored.normalized_name == normalize_tag_name(new_name)
    assert result.tag is not None and result.tag.uuid == tag.uuid
    assert result.tag.name == new_name.strip()
    assert (result.merged, result.requires_confirmation) == (False, False)
    assert [(e.uuid, e.total_file_count) for e in result.impact.tags] == [(tag.uuid, 1)]
    assert _stored_names(db_session, source) == [new_name.strip(), "other"]
    assert commits == [1]
    assert changes.calls == [
        {"files": [media_file.id], "actor_id": normal_user.id, "vocabulary_wide": False}
    ]


def test_a_held_rename_changes_nothing_and_a_confirmed_one_merges(db_session, normal_user, changes):
    existing = make_tag(db_session, word("Existing"), user_id=normal_user.id)
    renamed = make_tag(db_session, word("Renamed"), user_id=normal_user.id)
    media_file = make_file(db_session, normal_user)
    attach(db_session, media_file, renamed)
    old_name = renamed.name
    renamed_uuid = renamed.uuid
    ops = mutations_for(db_session, normal_user.id)

    held = ops.rename(renamed.id, existing.name.lower(), confirm_merge=False)

    assert held.requires_confirmation is True and held.merged is False
    assert held.tag is not None and held.tag.uuid == existing.uuid
    assert held.impact.total_file_count == 1 and held.impact.accessible_file_count == 1
    assert changes.calls == []
    db_session.expire_all()
    assert db_session.get(Tag, renamed.id).name == old_name

    confirmed = ops.rename(renamed.id, existing.name, confirm_merge=True)

    assert confirmed.merged is True
    assert confirmed.tag is not None and confirmed.tag.uuid == existing.uuid
    assert confirmed.deleted_uuids == [renamed_uuid]
    assert [link.media_file_id for link in _links_of(db_session, existing.id)] == [media_file.id]


def test_rename_to_a_blank_name_raises_before_touching_anything(db_session, normal_user, changes):
    tag = make_tag(db_session, word("keep"), user_id=normal_user.id)
    old_name = tag.name

    with pytest.raises(InvalidTagNameError):
        mutations_for(db_session, normal_user.id).rename(tag.id, " _ ", confirm_merge=False)

    db_session.expire_all()
    assert db_session.get(Tag, tag.id).name == old_name
    assert changes.calls == []


def test_rename_of_a_vanished_tag_raises_tag_not_found(db_session, normal_user):
    with pytest.raises(TagNotFoundError) as raised:
        mutations_for(db_session, normal_user.id).rename(
            2_000_000_000, word("x"), confirm_merge=False
        )
    assert str(raised.value) == TAG_NOT_FOUND


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------


def test_delete_measures_impact_first_and_removes_rows_and_associations(
    db_session, normal_user, other_user, changes
):
    first = make_tag(db_session, word("d1"), user_id=normal_user.id)
    second = make_tag(db_session, word("d2"), user_id=normal_user.id)
    mine, theirs = make_file(db_session, normal_user), make_file(db_session, other_user)
    attach(db_session, mine, first)
    attach(db_session, theirs, first)
    attach(db_session, mine, second)
    source = make_watch_source(
        db_session, user_id=normal_user.id, org_id=None, names=["a", first.name, "b", second.name]
    )

    result = mutations_for(db_session, normal_user.id).delete([second.id, first.id, second.id])

    assert result.deleted_uuids == [first.uuid, second.uuid]
    assert result.tag is None and result.merged is False
    assert (result.impact.accessible_file_count, result.impact.total_file_count) == (1, 2)
    assert _gone(db_session, first.id) and _gone(db_session, second.id)
    assert _links_of(db_session, first.id) == [] and _links_of(db_session, second.id) == []
    assert _stored_names(db_session, source) == ["a", "b"]
    assert len(changes.calls) == 1
    assert sorted(changes.calls[0]["files"]) == sorted([mine.id, theirs.id])
    assert changes.calls[0]["vocabulary_wide"] is False


def test_deleting_a_system_tag_uses_the_global_cache_scope(db_session, admin_user, changes):
    system = make_tag(db_session, word("dsys"), user_id=None)

    mutations_for(db_session, admin_user.id, can_write_system=True).delete([system.id])

    assert [call["vocabulary_wide"] for call in changes.calls] == [True]


def test_delete_of_nothing_is_an_empty_result(db_session, normal_user, changes):
    result = mutations_for(db_session, normal_user.id).delete([])

    assert result.deleted_uuids == [] and result.impact.tags == []
    assert changes.calls == []


def test_delete_with_a_vanished_id_raises_and_keeps_the_rest(db_session, normal_user, changes):
    tag = make_tag(db_session, word("dk"), user_id=normal_user.id)

    with pytest.raises(TagNotFoundError):
        mutations_for(db_session, normal_user.id).delete([tag.id, 2_000_000_000])

    assert not _gone(db_session, tag.id)
    assert changes.calls == []


# ---------------------------------------------------------------------------
# Row locks
# ---------------------------------------------------------------------------


@pytest.fixture
def statements(db_session):
    seen: list[str] = []
    engine = db_session.get_bind()

    def capture(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    yield seen
    event.remove(engine, "before_cursor_execute", capture)


def _locks_in_id_order(seen: list[str]) -> bool:
    return any("FOR UPDATE" in s and "FROM tag" in s and "ORDER BY tag.id" in s for s in seen)


@pytest.mark.parametrize("operation", ["rename", "merge", "delete", "promote"])
def test_every_mutation_locks_its_rows_in_id_order(
    db_session, normal_user, changes, statements, operation
):
    a = make_tag(db_session, word("la"), user_id=normal_user.id)
    b = make_tag(db_session, word("lb"), user_id=normal_user.id)
    ops = mutations_for(db_session, normal_user.id)
    statements.clear()

    if operation == "rename":
        ops.rename(a.id, word("lr"), confirm_merge=False)
    elif operation == "merge":
        ops.merge(a.id, [b.id])
    elif operation == "delete":
        ops.delete([b.id, a.id])
    else:
        ops.promote([a.id], across_tenants=False)

    assert _locks_in_id_order(statements)
