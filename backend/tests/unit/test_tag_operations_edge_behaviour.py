"""Characterization of rename-with-system-tags, impact preview and sweep (service level).

Written before the tags backend rewrite. ``pins_current_behaviour`` names pin D13 (a
duplicated id yields a duplicated impact entry) which the rewrite may change.
"""

from __future__ import annotations

import pytest
from fixtures.tag_recorders import count_commits
from fixtures.tag_recorders import mutations_for
from fixtures.tag_recorders import record_changes
from fixtures.tag_world import attach
from fixtures.tag_world import build_org_world
from fixtures.tag_world import make_file
from fixtures.tag_world import make_tag
from fixtures.tag_world import word

from app.models.tag import FileTag
from app.models.tag import Tag


@pytest.fixture
def changes(monkeypatch):
    return record_changes(monkeypatch)


@pytest.fixture
def commits(monkeypatch, db_session) -> list[int]:
    seen: list[int] = count_commits(monkeypatch, db_session)
    return seen


def _row(db, tag_id: int) -> Tag | None:
    db.expire_all()
    row: Tag | None = db.query(Tag).filter(Tag.id == tag_id).first()
    return row


def _stored(db, tag_id: int) -> Tag:
    row = _row(db, tag_id)
    assert row is not None
    return row


# ---------------------------------------------------------------------------
# Rename collisions that involve system tags
# ---------------------------------------------------------------------------


def test_personal_tag_renamed_onto_a_system_name_is_held(db_session, normal_user, changes, commits):
    system = make_tag(db_session, word("sys-held"), user_id=None)
    mine = make_tag(db_session, word("mine-held"), user_id=normal_user.id)
    media_file = make_file(db_session, normal_user)
    attach(db_session, media_file, mine)
    commits.clear()
    old_name = mine.name

    result = mutations_for(db_session, normal_user.id).rename(
        mine.id, system.name.upper(), confirm_merge=False
    )

    assert (result.requires_confirmation, result.merged) == (True, False)
    assert result.tag is not None and result.tag.uuid == system.uuid
    assert result.tag.ownership == "system"
    assert [(e.uuid, e.total_file_count) for e in result.impact.tags] == [(mine.uuid, 1)]
    assert commits == [] and changes.calls == []
    assert _stored(db_session, mine.id).name == old_name


def test_personal_tag_renamed_onto_a_system_name_and_confirmed_folds_into_the_system_tag(
    db_session, normal_user, changes
):
    system = make_tag(db_session, word("sys-fold"), user_id=None)
    mine = make_tag(db_session, word("mine-fold"), user_id=normal_user.id)
    media_file = make_file(db_session, normal_user)
    attach(db_session, media_file, mine)
    mine_uuid, mine_id = mine.uuid, mine.id

    result = mutations_for(db_session, normal_user.id).rename(
        mine_id, system.name, confirm_merge=True
    )

    assert result.merged is True
    assert result.tag is not None and result.tag.uuid == system.uuid
    assert result.deleted_uuids == [mine_uuid]
    assert _row(db_session, mine_id) is None
    carried = db_session.query(FileTag).filter(FileTag.tag_id == system.id).one()
    assert carried.media_file_id == media_file.id
    assert changes.calls[-1]["vocabulary_wide"] is True


def test_system_tag_renamed_onto_another_system_name_is_held_then_merged(
    db_session, normal_user, changes
):
    keeper = make_tag(db_session, word("sys-keeper"), user_id=None)
    moving = make_tag(db_session, word("sys-moving"), user_id=None)
    moving_id, moving_uuid = moving.id, moving.uuid
    ops = mutations_for(db_session, normal_user.id, can_write_system=True)

    held = ops.rename(moving_id, keeper.name, confirm_merge=False)
    assert held.requires_confirmation is True and held.tag is not None
    assert held.tag.uuid == keeper.uuid
    assert _row(db_session, moving_id) is not None

    confirmed = ops.rename(moving_id, keeper.name, confirm_merge=True)
    assert confirmed.merged is True
    assert confirmed.deleted_uuids == [moving_uuid]
    assert _row(db_session, moving_id) is None


def test_system_tag_renamed_onto_a_word_only_a_tenant_owns_is_a_plain_rename(
    db_session, normal_user, changes
):
    """The collision lookup runs in the renamed tag's tenant (system), not the caller's."""
    system = make_tag(db_session, word("sys-plain"), user_id=None)
    owned_word = word("only-mine")
    personal = make_tag(db_session, owned_word, user_id=normal_user.id)

    result = mutations_for(db_session, normal_user.id, can_write_system=True).rename(
        system.id, owned_word, confirm_merge=False
    )

    assert result.requires_confirmation is False and result.merged is False
    assert result.tag is not None and result.tag.uuid == system.uuid
    assert _stored(db_session, system.id).name == owned_word
    assert _row(db_session, personal.id) is not None
    assert changes.calls[-1]["vocabulary_wide"] is True


def test_rename_to_its_own_case_variant_is_a_plain_rename_with_no_confirmation(
    db_session, normal_user, changes
):
    tag = make_tag(db_session, word("variant"), user_id=normal_user.id)
    media_file = make_file(db_session, normal_user)
    attach(db_session, media_file, tag)

    result = mutations_for(db_session, normal_user.id).rename(
        tag.id, tag.name.upper(), confirm_merge=False
    )

    assert (result.merged, result.requires_confirmation) == (False, False)
    assert _stored(db_session, tag.id).name == tag.name.upper()
    assert changes.calls == [
        {"files": [media_file.id], "actor_id": normal_user.id, "vocabulary_wide": False}
    ]


def test_rename_collision_is_resolved_in_the_renamed_tags_tenant_not_the_callers(
    db_session, normal_user, other_user, changes
):
    """Renaming another tenant's tag onto the *caller's* word is a plain rename."""
    word_mine = word("callers-word")
    make_tag(db_session, word_mine, user_id=normal_user.id)
    theirs = make_tag(db_session, word("theirs"), user_id=other_user.id)

    result = mutations_for(db_session, normal_user.id).rename(
        theirs.id, word_mine, confirm_merge=False
    )

    assert (result.merged, result.requires_confirmation) == (False, False)
    assert _stored(db_session, theirs.id).name == word_mine


# ---------------------------------------------------------------------------
# Merge that names only the target
# ---------------------------------------------------------------------------


def test_merge_of_the_target_into_itself_does_nothing(db_session, normal_user, changes, commits):
    target = make_tag(db_session, word("self"), user_id=normal_user.id, source="auto_ai")
    commits.clear()

    result = mutations_for(db_session, normal_user.id).merge(target.id, [target.id, target.id])

    assert (result.merged, result.deleted_uuids) == (False, [])
    assert result.tag is not None and result.tag.uuid == target.uuid
    assert result.impact.tags == []
    assert commits == [] and changes.calls == []
    # Not endorsed either: nothing was merged.
    assert _stored(db_session, target.id).source == "auto_ai"


# ---------------------------------------------------------------------------
# TagMutations.preview
# ---------------------------------------------------------------------------


def test_impact_of_no_ids_is_an_empty_report(db_session, normal_user):
    report = mutations_for(db_session, normal_user.id).preview([])

    assert (report.tags, report.accessible_file_count, report.total_file_count) == ([], 0, 0)


def test_impact_skips_ids_that_do_not_exist(db_session, normal_user):
    real = make_tag(db_session, word("real"), user_id=normal_user.id)

    report = mutations_for(db_session, normal_user.id).preview([2_000_000_000, real.id])

    assert [e.uuid for e in report.tags] == [real.uuid]


def test_impact_entries_follow_the_supplied_order(db_session, normal_user):
    first = make_tag(db_session, word("a"), user_id=normal_user.id)
    second = make_tag(db_session, word("b"), user_id=normal_user.id)

    report = mutations_for(db_session, normal_user.id).preview([second.id, first.id])

    assert [e.uuid for e in report.tags] == [second.uuid, first.uuid]


def test_impact_duplicates_a_duplicated_id_pins_current_behaviour(db_session, normal_user):
    """D13: the same tag twice yields two entries (counts themselves are not doubled)."""
    tag = make_tag(db_session, word("dup"), user_id=normal_user.id)
    media_file = make_file(db_session, normal_user)
    attach(db_session, media_file, tag)

    report = mutations_for(db_session, normal_user.id).preview([tag.id, tag.id])

    assert [e.uuid for e in report.tags] == [tag.uuid, tag.uuid]
    assert (report.accessible_file_count, report.total_file_count) == (1, 1)


def test_impact_union_counts_a_file_carrying_two_tags_once(db_session, normal_user):
    first = make_tag(db_session, word("u1"), user_id=normal_user.id)
    second = make_tag(db_session, word("u2"), user_id=normal_user.id)
    both, only_first = make_file(db_session, normal_user), make_file(db_session, normal_user)
    for tag in (first, second):
        attach(db_session, both, tag)
    attach(db_session, only_first, first)

    report = mutations_for(db_session, normal_user.id).preview([first.id, second.id])

    assert [(e.total_file_count) for e in report.tags] == [2, 1]
    assert (report.accessible_file_count, report.total_file_count) == (2, 2)


def test_impact_separates_accessible_from_total(db_session, normal_user, other_user):
    tag = make_tag(db_session, word("split"), user_id=normal_user.id)
    mine, theirs = make_file(db_session, normal_user), make_file(db_session, other_user)
    attach(db_session, mine, tag)
    attach(db_session, theirs, tag)

    report = mutations_for(db_session, normal_user.id).preview([tag.id])

    assert [(e.accessible_file_count, e.total_file_count) for e in report.tags] == [(1, 2)]
    assert (report.accessible_file_count, report.total_file_count) == (1, 2)


def test_impact_none_organization_means_personal_scope_not_unscoped(db_session):
    world = build_org_world(db_session)
    tag = make_tag(db_session, word("scope"), user_id=world.alice.id, org_id=world.org_a.id)
    org_file = make_file(db_session, world.alice, world.org_a.id)
    attach(db_session, org_file, tag)

    personal = mutations_for(db_session, world.alice.id).preview([tag.id])
    in_org = mutations_for(db_session, world.alice.id, world.org_a.id).preview([tag.id])

    assert (personal.accessible_file_count, personal.total_file_count) == (0, 1)
    assert (in_org.accessible_file_count, in_org.total_file_count) == (1, 1)


# ---------------------------------------------------------------------------
# TagMutations.sweep_unused
# ---------------------------------------------------------------------------


def test_sweep_in_an_org_removes_only_the_actors_unused_tags_of_that_org(db_session, changes):
    world = build_org_world(db_session)
    mine = make_tag(db_session, word("mine"), user_id=world.alice.id, org_id=world.org_a.id)
    colleague = make_tag(db_session, word("colleague"), user_id=world.bob.id, org_id=world.org_a.id)
    other_org = make_tag(
        db_session, word("other-org"), user_id=world.alice.id, org_id=world.org_b.id
    )
    personal = make_tag(db_session, word("personal"), user_id=world.alice.id)
    system = make_tag(db_session, word("system"), user_id=None)
    used = make_tag(db_session, word("used"), user_id=world.alice.id, org_id=world.org_a.id)
    attach(db_session, make_file(db_session, world.alice, world.org_a.id), used)
    ids = {t.id for t in (colleague, other_org, personal, system, used)}
    mine_id = mine.id

    deleted = mutations_for(db_session, world.alice.id, world.org_a.id).sweep_unused(
        all_users=False
    )

    assert deleted == 1
    assert _row(db_session, mine_id) is None
    assert all(_row(db_session, kept) is not None for kept in ids)


def test_sweep_that_deletes_nothing_skips_commit_and_announcement(
    db_session, normal_user, changes, commits
):
    make_tag(db_session, word("system-exempt"), user_id=None)
    used = make_tag(db_session, word("used"), user_id=normal_user.id)
    attach(db_session, make_file(db_session, normal_user), used)
    commits.clear()

    deleted = mutations_for(db_session, normal_user.id).sweep_unused(all_users=False)

    assert deleted == 0
    assert commits == [] and changes.calls == []


def test_sweep_that_deletes_commits_and_announces_without_files(
    db_session, normal_user, changes, commits
):
    make_tag(db_session, word("unused"), user_id=normal_user.id)
    commits.clear()

    deleted = mutations_for(db_session, normal_user.id).sweep_unused(all_users=False)

    assert deleted == 1
    assert commits
    assert changes.calls == [{"files": [], "actor_id": normal_user.id, "vocabulary_wide": False}]


def test_sweep_all_users_removes_everyones_but_system_and_is_vocabulary_wide(
    db_session, normal_user, other_user, changes
):
    mine = make_tag(db_session, word("mine"), user_id=normal_user.id)
    theirs = make_tag(db_session, word("theirs"), user_id=other_user.id)
    system = make_tag(db_session, word("system"), user_id=None)
    mine_id, theirs_id = mine.id, theirs.id

    deleted = mutations_for(db_session, normal_user.id).sweep_unused(all_users=True)

    assert deleted >= 2
    assert _row(db_session, mine_id) is None and _row(db_session, theirs_id) is None
    assert _row(db_session, system.id) is not None
    assert changes.calls == [{"files": [], "actor_id": normal_user.id, "vocabulary_wide": True}]
