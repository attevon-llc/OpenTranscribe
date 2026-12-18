"""Pins for tag-service behaviour no other test covers.

Each test names the behaviour it pins. They exercise the public service functions only, so
they hold for any implementation that keeps the documented contract.
"""

from __future__ import annotations

import pytest
from fixtures.tag_recorders import catalog_for
from fixtures.tag_recorders import count_commits
from fixtures.tag_recorders import mutations_for
from fixtures.tag_recorders import record_changes
from fixtures.tag_recorders import record_reindex
from fixtures.tag_world import attach
from fixtures.tag_world import build_org_world
from fixtures.tag_world import make_file
from fixtures.tag_world import make_tag
from fixtures.tag_world import make_user
from fixtures.tag_world import word

from app.models.sharing import TagShare
from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.access.platform_bypass import PlatformBypass
from app.services.tags import tag_operations
from app.services.tags import tag_service
from app.services.tags.tag_bulk import ADD_TAG_ACTION
from app.services.tags.tag_bulk import BulkTagger
from app.services.tags.tag_bulk import BulkTagOutcome
from app.services.tags.tag_fold_queries import lock_tags
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_service import TagChange


def _hold(db, media_file) -> None:
    media_file.legal_hold = True
    db.commit()


def _links(db, media_file) -> list[FileTag]:
    db.expire_all()
    rows: list[FileTag] = db.query(FileTag).filter(FileTag.media_file_id == media_file.id).all()
    return rows


# --- tag_bulk.BulkTagger.apply / finish ------------------------------------------------------


def _tagger(db, user) -> BulkTagger:
    return BulkTagger(db, TagScope(user.id, None), PlatformBypass.none())


def test_applying_a_tag_to_a_held_file_fails_that_file_only(db_session, normal_user):
    held = make_file(db_session, normal_user)
    free = make_file(db_session, normal_user)
    _hold(db_session, held)
    tagger = _tagger(db_session, normal_user)
    tagger.tag = make_tag(db_session, word("held"), user_id=normal_user.id)

    refused = tagger.apply(held.id, add=True)
    applied = tagger.apply(free.id, add=True)

    assert refused.outcome is BulkTagOutcome.FAILED
    assert refused.message == "Tag change failed (HoldRefusedError)"
    assert refused.error == "TAG_UPDATE_FAILED"
    assert refused.success is False
    assert _links(db_session, held) == []
    assert applied.outcome is BulkTagOutcome.ADDED
    assert len(_links(db_session, free)) == 1


def test_finish_keeps_a_created_tag_that_has_a_share_grant_and_always_commits(
    db_session, normal_user, other_user, monkeypatch
):
    record_reindex(monkeypatch)
    kept_tagger, dropped_tagger = _tagger(db_session, normal_user), _tagger(db_session, normal_user)
    kept_tagger.prepare(ADD_TAG_ACTION, word("kept"))
    dropped_tagger.prepare(ADD_TAG_ACTION, word("dropped"))
    shared, orphan = kept_tagger.tag, dropped_tagger.tag
    assert shared is not None and orphan is not None
    db_session.add(
        TagShare(
            tag_id=shared.id,
            shared_by_id=normal_user.id,
            target_type="user",
            target_user_id=other_user.id,
        )
    )
    db_session.commit()
    shared_id, orphan_id = shared.id, orphan.id
    commits = count_commits(monkeypatch, db_session)

    kept_tagger.finish([])
    kept_commits = len(commits)
    dropped_tagger.finish([])

    db_session.expire_all()
    assert db_session.get(Tag, shared_id) is not None
    assert db_session.get(Tag, orphan_id) is None
    assert kept_commits >= 1, "the commit happens even when nothing was deleted"


# --- tag_fold.lock_tags ----------------------------------------------------------------------


def test_lock_tags_writes_pending_changes_before_it_re_reads(db_session, normal_user):
    tag = make_tag(db_session, word("lock"), user_id=normal_user.id)
    pending = word("pending")
    tag.name = pending

    locked = lock_tags(db_session, [tag.id])

    assert locked[tag.id] is tag
    assert tag.name == pending


# --- tag_service.TagChange.announce ----------------------------------------------------------


class _OrderedCache:
    def __init__(self, fail_on: int | None = None) -> None:
        self.events: list[tuple[str, int | None]] = []
        self.fail_on = fail_on

    def _note(self, name: str, uid: int | None = None) -> None:
        self.events.append((name, uid))
        if self.fail_on is not None and len(self.events) == self.fail_on:
            raise ConnectionError("cache down")

    def invalidate_tags_global(self) -> None:
        self._note("global")

    def invalidate_tags(self, uid: int) -> None:
        self._note("tags", uid)

    def invalidate_user_files(self, uid: int) -> None:
        self._note("files", uid)


def _install_cache(monkeypatch, cache) -> None:
    from app.services.system import redis_cache_service

    for attr in ("invalidate_tags_global", "invalidate_tags", "invalidate_user_files"):
        monkeypatch.setattr(redis_cache_service.redis_cache, attr, getattr(cache, attr))


def test_caches_drop_per_user_in_ascending_id_order_tags_before_files(db_session, monkeypatch):
    record_reindex(monkeypatch)
    first, second = make_user(db_session, "ord1"), make_user(db_session, "ord2")
    file_of_second = make_file(db_session, second)
    file_of_first = make_file(db_session, first)
    cache = _OrderedCache()
    _install_cache(monkeypatch, cache)

    TagChange([file_of_second.id, file_of_first.id]).announce(db_session)

    low, high = sorted((first.id, second.id))
    assert cache.events == [("tags", low), ("files", low), ("tags", high), ("files", high)]


def test_the_cache_step_stops_at_the_first_failure_but_the_reindex_still_runs(
    db_session, monkeypatch
):
    reindex = record_reindex(monkeypatch)
    first, second = make_user(db_session, "stop1"), make_user(db_session, "stop2")
    files = [make_file(db_session, first), make_file(db_session, second)]
    cache = _OrderedCache(fail_on=1)
    _install_cache(monkeypatch, cache)

    result = TagChange([f.id for f in files]).announce(db_session)

    assert len(cache.events) == 1
    assert result == [f.id for f in files]
    assert reindex.calls == [[f.id for f in files]]


def test_an_unexpected_cache_error_propagates(db_session, monkeypatch):
    from app.services.system import redis_cache_service

    def boom(uid):
        raise ValueError("not a cache outage")

    monkeypatch.setattr(redis_cache_service.redis_cache, "invalidate_tags", boom)
    record_reindex(monkeypatch)

    with pytest.raises(ValueError):
        TagChange(actor_id=1).announce(db_session)


def test_an_unexpected_broker_error_propagates(db_session, monkeypatch):
    from app.tasks.search import search_file_field_tasks

    class _Task:
        def delay(self, file_ids):
            raise ValueError("not a broker outage")

    monkeypatch.setattr(search_file_field_tasks, "update_file_tags_index", _Task())
    _install_cache(monkeypatch, _OrderedCache())

    with pytest.raises(ValueError):
        TagChange([1]).announce(db_session)


# --- tag_operations: merge, promote, rename --------------------------------------------------


def test_merge_collapses_two_doomed_associations_on_one_file_to_one(
    db_session, normal_user, monkeypatch
):
    record_changes(monkeypatch)
    target = make_tag(db_session, word("keep"), user_id=normal_user.id)
    weak = make_tag(db_session, word("weak"), user_id=normal_user.id)
    strong = make_tag(db_session, word("strong"), user_id=normal_user.id)
    media_file = make_file(db_session, normal_user)
    db_session.add_all(
        [
            FileTag(
                tag_id=weak.id, media_file_id=media_file.id, source="auto_ai", ai_confidence=0.4
            ),
            FileTag(
                tag_id=strong.id, media_file_id=media_file.id, source="manual", ai_confidence=0.9
            ),
        ]
    )
    db_session.commit()

    mutations_for(db_session, normal_user.id).merge(target.id, [weak.id, strong.id])

    (link,) = _links(db_session, media_file)
    assert link.tag_id == target.id
    assert link.source == "manual"
    assert link.ai_confidence == 0.9


def test_promote_without_cross_tenant_folding_stays_in_the_original_tenant(db_session, monkeypatch):
    record_changes(monkeypatch)
    world = build_org_world(db_session)
    stem = word("fold")
    mine = make_tag(db_session, f"{stem}-Tag", user_id=world.alice.id)
    mine_variant = make_tag(db_session, f"{stem} tag", user_id=world.alice.id)
    my_org_row = make_tag(db_session, f"{stem}-tag", user_id=world.alice.id, org_id=world.org_a.id)
    bobs = make_tag(db_session, f"{stem}_tag", user_id=world.bob.id)
    variant_uuid = mine_variant.uuid
    ids = {"mine": mine.id, "org": my_org_row.id, "bob": bobs.id, "variant": mine_variant.id}

    result = mutations_for(db_session, world.alice.id, can_write_system=True).promote(
        [mine.id], across_tenants=False
    )

    db_session.expire_all()
    promoted = db_session.get(Tag, ids["mine"])
    assert promoted is not None and (promoted.user_id, promoted.organization_id) == (None, None)
    assert db_session.get(Tag, ids["variant"]) is None
    assert db_session.get(Tag, ids["org"]) is not None
    assert db_session.get(Tag, ids["bob"]) is not None
    assert result.deleted_uuids == [variant_uuid]


def test_renaming_a_tag_to_its_own_name_is_a_plain_rename(db_session, normal_user, monkeypatch):
    changes = record_changes(monkeypatch)
    tag = make_tag(db_session, word("same"), user_id=normal_user.id)
    media_file = make_file(db_session, normal_user)
    attach(db_session, media_file, tag)
    commits = count_commits(monkeypatch, db_session)

    result = mutations_for(db_session, normal_user.id).rename(tag.id, tag.name, confirm_merge=False)

    assert result.requires_confirmation is False and result.merged is False
    assert result.tag is not None and result.tag.uuid == tag.uuid
    assert commits, "an unchanged rename still commits"
    assert [c["files"] for c in changes.calls] == [[media_file.id]]


# --- TagCatalog.listing ----------------------------------------------------------------------


def test_colliding_filter_survives_the_repair_commit_it_triggers(db_session, normal_user):
    stem = word("clash")
    first = Tag(name=f"{stem}-Bar", user_id=normal_user.id, source="manual", normalized_name=None)
    second = Tag(name=f"{stem} bar", user_id=normal_user.id, source="manual", normalized_name=None)
    lonely = make_tag(db_session, word("alone"), user_id=normal_user.id)
    db_session.add_all([first, second])
    db_session.commit()

    entries = catalog_for(db_session, normal_user.id).listing(colliding=True)

    assert {entry.name for entry in entries} == {first.name, second.name}
    assert lonely.name not in {entry.name for entry in entries}
    db_session.expire_all()
    assert db_session.get(Tag, first.id).normalized_name == tag_service.normalize_tag_name(
        f"{stem} bar"
    )


def test_tag_operations_module_binds_the_names_the_rest_of_the_suite_patches():
    for name in ("TagChange", "lock_tags", "rewrite_stored_tag_names"):
        assert hasattr(tag_operations, name)
