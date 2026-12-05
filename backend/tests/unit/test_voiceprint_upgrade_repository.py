"""Behaviour of the voiceprint upgrade repository against a real Postgres.

Covers what the query-plan test does not: the phase rule, the up-front privacy skips, idempotent
creation, atomic totals, the claim cursor and the review queue. Needs Postgres
(``scripts/run-backend-tests.sh --throwaway-db``).
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.vocab import CsvKind
from app.services.voiceprint_upgrade.vocab import ItemReason
from app.services.voiceprint_upgrade.vocab import ItemStatus
from app.services.voiceprint_upgrade.vocab import LegacyKind
from app.services.voiceprint_upgrade.vocab import Phase
from app.services.voiceprint_upgrade.vocab import ReviewReason
from app.services.voiceprint_upgrade.vocab import ReviewResolution
from app.services.voiceprint_upgrade.vocab import RunState

pytestmark = pytest.mark.unit


def _some[T](value: T | None) -> T:
    assert value is not None
    return value


def _file(db, owner_id: int, consent: str = "unspecified", org_id: int | None = None) -> int:
    return int(
        db.execute(
            text(
                "INSERT INTO media_file (user_id, organization_id, filename, storage_path, "
                "file_size, content_type, status, voiceprint_consent) VALUES (:u, :o, 'f.wav', "
                "'vpu/' || gen_random_uuid(), 1, 'audio/wav', 'completed', :c) RETURNING id"
            ),
            {"u": owner_id, "o": org_id, "c": consent},
        ).scalar_one()
    )


def _speaker(db, owner_id: int, file_id: int, profile_id: int | None = None, source=None) -> int:
    return int(
        db.execute(
            text(
                "INSERT INTO speaker (user_id, media_file_id, name, profile_id, identity_source) "
                "VALUES (:u, :f, 'S' || gen_random_uuid(), :p, :s) RETURNING id"
            ),
            {"u": owner_id, "f": file_id, "p": profile_id, "s": source},
        ).scalar_one()
    )


def _profile(db, owner_id: int) -> int:
    return int(
        db.execute(
            text(
                "INSERT INTO speaker_profile (uuid, user_id, name) "
                "VALUES (gen_random_uuid(), :u, 'P' || gen_random_uuid()) RETURNING id"
            ),
            {"u": owner_id},
        ).scalar_one()
    )


@pytest.fixture
def run(db_session):
    created, was_created = repo.create_run_if_absent(db_session, LegacyKind.V4, "speakers_v4")
    assert was_created
    return created


def test_a_second_create_returns_the_open_run(db_session, run):
    again, created = repo.create_run_if_absent(db_session, LegacyKind.V3, "speakers_v3")
    assert not created
    assert again.id == run.id and again.legacy_kind == "v4"
    open_ = _some(repo.open_run(db_session))
    assert open_ is not None and open_.id == run.id
    by_uuid = _some(repo.get_run(db_session, run.uuid))
    assert by_uuid is not None and by_uuid.id == run.id
    assert run.totals["by_phase"]["1"]["done"] == 0


def test_a_new_run_can_start_once_the_last_one_ended(db_session, run):
    ended = _some(repo.set_run_state(db_session, run.id, RunState.COMPLETE))
    assert ended.finished_at is not None and repo.open_run(db_session) is None
    again, created = repo.create_run_if_absent(db_session, LegacyKind.V4, "speakers_v4")
    assert created and again.id != run.id and _some(repo.latest_run(db_session)).id == again.id


def test_set_run_state_is_a_compare_and_set(db_session, run):
    paused = _some(
        repo.set_run_state(
            db_session,
            run.id,
            RunState.PAUSED,
            pause_reason="engine_model_changed",
            expect=[RunState.RUNNING],
        )
    )
    assert paused.state == "paused" and paused.pause_reason == "engine_model_changed"
    # Already paused: a second pause that expects 'running' changes nothing.
    assert (
        repo.set_run_state(db_session, run.id, RunState.PAUSED, expect=[RunState.RUNNING]) is None
    )
    resumed = _some(
        repo.set_run_state(db_session, run.id, RunState.RUNNING, expect=[RunState.PAUSED])
    )
    assert resumed.pause_reason is None and resumed.finished_at is None


def test_bump_totals_adds_atomically_and_rejects_unknown_paths(db_session, run):
    repo.bump_totals(db_session, run.id, {"done": 3, "by_phase.2.done": 3, "failed": 1})
    totals = repo.bump_totals(db_session, run.id, {"done": 2, "by_phase.2.done": -1})
    assert totals["done"] == 5 and totals["failed"] == 1 and totals["by_phase"]["2"]["done"] == 2
    assert totals["by_phase"]["1"]["done"] == 0, "other counters are untouched"
    with pytest.raises(ValueError):
        repo.bump_totals(db_session, run.id, {"nope": 1})
    with pytest.raises(ValueError):
        repo.bump_totals(db_session, run.id, {})


def test_the_phase_is_the_lowest_rank_of_the_files_speakers(db_session, run, normal_user):
    uid = normal_user.id
    profile = _profile(db_session, uid)
    f_human = _file(db_session, uid)
    s_human = _speaker(db_session, uid, f_human, profile, "human")
    s_plain = _speaker(db_session, uid, f_human)
    f_null = _file(db_session, uid)
    s_null = _speaker(db_session, uid, f_null, profile, None)  # NULL with a profile reads as human
    f_machine = _file(db_session, uid)
    s_machine = _speaker(db_session, uid, f_machine, profile, "voiceprint_link")
    f_none = _file(db_session, uid)
    s_none = _speaker(db_session, uid, f_none)

    counts = repo.insert_items_page(
        db_session, run.id, [s_human, s_plain, s_null, s_machine, s_none, s_none]
    )
    assert (counts.pending, counts.skipped_privacy, counts.not_inserted) == (5, 0, 0)
    phases = dict(
        db_session.execute(
            text("SELECT speaker_id, phase FROM voiceprint_upgrade_item WHERE run_id = :r"),
            {"r": run.id},
        ).all()
    )
    assert phases == {s_human: 1, s_plain: 1, s_null: 1, s_machine: 2, s_none: 3}
    assert repo.item_status_counts(db_session, run.id) == {
        (1, "pending"): 3,
        (2, "pending"): 1,
        (3, "pending"): 1,
    }


def test_a_file_split_across_pages_gets_one_phase(db_session, run, normal_user):
    uid = normal_user.id
    profile = _profile(db_session, uid)
    fid = _file(db_session, uid)
    linked = _speaker(db_session, uid, fid, profile, "human")
    plain = _speaker(db_session, uid, fid)
    repo.insert_items_page(db_session, run.id, [plain])
    repo.insert_items_page(db_session, run.id, [linked])
    assert repo.harmonize_file_phases(db_session, run.id) == 1
    assert {
        p
        for (p,) in db_session.execute(
            text("SELECT phase FROM voiceprint_upgrade_item WHERE run_id = :r"), {"r": run.id}
        )
    } == {1}
    assert repo.harmonize_file_phases(db_session, run.id) == 0


def test_denied_scopes_and_declined_files_are_skipped_up_front(db_session, run, normal_user):
    uid = normal_user.id
    allowed = _speaker(db_session, uid, _file(db_session, uid))
    declined = _speaker(db_session, uid, _file(db_session, uid, consent="declined"))
    org = db_session.execute(
        text("INSERT INTO organization (uuid, name) VALUES (gen_random_uuid(), 'o') RETURNING id")
    ).scalar_one()
    denied = _speaker(db_session, uid, _file(db_session, uid, org_id=org))
    ids = [allowed, declined, denied]
    scopes = repo.scopes_of_speakers(db_session, ids)
    assert sorted(scopes, key=str) == sorted([(uid, None), (uid, org)], key=str)

    counts = repo.insert_items_page(db_session, run.id, ids, denied_scopes=[(uid, org)])
    assert (counts.pending, counts.skipped_privacy) == (1, 2)
    rows = dict(
        (sid, (status, reason))
        for sid, status, reason in db_session.execute(
            text(
                "SELECT speaker_id, status, reason FROM voiceprint_upgrade_item WHERE run_id = :r"
            ),
            {"r": run.id},
        )
    )
    assert rows == {
        allowed: ("pending", None),
        declined: ("skipped_privacy", "consent_declined"),
        denied: ("skipped_privacy", "policy_off"),
    }
    # A personal-scope denial does not catch the organization's file (NULL is its own scope).
    again = repo.insert_items_page(db_session, run.id, ids, denied_scopes=[(uid, None)])
    assert again.not_inserted == 3, "idempotent: nothing is inserted twice"


def test_claim_walks_files_newest_first_then_wraps_to_stragglers(db_session, run, normal_user):
    uid = normal_user.id
    files = [_file(db_session, uid) for _ in range(3)]
    speakers = {f: [_speaker(db_session, uid, f), _speaker(db_session, uid, f)] for f in files}
    repo.insert_items_page(db_session, run.id, [s for ss in speakers.values() for s in ss])

    first = _some(repo.claim_next_file(db_session, run.id, 3))
    assert first.media_file_id == max(files) and len(first.items) == 2 and not first.wrapped
    second = _some(repo.claim_next_file(db_session, run.id, 3, first.cursor))
    assert (
        second.media_file_id == sorted(files)[1]
        and second.cursor.file_order > first.cursor.file_order
    )

    # The newest file's speakers finish; the middle file is left pending (a transient failure).
    repo.mark_items(
        db_session,
        run.id,
        [repo.ItemUpdate(s, ItemStatus.DONE, quality=0.8) for s in speakers[files[2]]]
        + [repo.ItemUpdate(s, ItemStatus.DONE) for s in speakers[files[0]]],
    )
    wrapped = _some(repo.claim_next_file(db_session, run.id, 3, repo.Cursor(3, -files[0], 10**6)))
    assert wrapped.media_file_id == files[1] and wrapped.wrapped
    repo.mark_items(
        db_session,
        run.id,
        [
            repo.ItemUpdate(s, ItemStatus.FAILED, ItemReason.ENGINE_FAILED, attempts_delta=5)
            for s in speakers[files[1]]
        ],
    )
    assert repo.claim_next_file(db_session, run.id, 3) is None


def test_mark_items_records_status_reason_quality_and_attempts(db_session, run, normal_user):
    uid = normal_user.id
    sid = _speaker(db_session, uid, _file(db_session, uid))
    repo.insert_items_page(db_session, run.id, [sid])
    changed = repo.mark_items(
        db_session,
        run.id,
        [repo.ItemUpdate(sid, ItemStatus.REVIEW, ItemReason.LOW_QUALITY, 0.31, attempts_delta=1)],
    )
    assert changed == 1
    row = db_session.execute(
        text("SELECT status, reason, quality, attempts FROM voiceprint_upgrade_item")
    ).one()
    assert (row[0], row[1], round(row[2], 2), row[3]) == ("review", "low_quality", 0.31, 1)
    assert repo.mark_items(db_session, run.id, []) == 0


def test_reviews_are_idempotent_listed_newest_first_and_resolved_once(db_session, run, normal_user):
    uid = normal_user.id
    rows = []
    for _ in range(3):
        fid = _file(db_session, uid)
        rows.append(
            repo.NewReview(
                _speaker(db_session, uid, fid),
                fid,
                uid,
                ReviewReason.OUTLIER,
                confidence=0.3,
                run_id=run.id,
            )
        )
    assert repo.insert_reviews(db_session, rows) == 3
    assert repo.insert_reviews(db_session, rows) == 0, "a resumed run opens nothing twice"
    scope = repo.ReviewScope(owner_user_id=uid)
    assert repo.count_open_reviews(db_session, scope) == 3
    page = repo.list_reviews(db_session, scope, limit=2)
    assert len(page) == 2
    rest = repo.list_reviews(db_session, scope, repo.ReviewCursor(page[-1].created_at, page[-1].id))
    assert len(rest) == 1 and rest[0].id not in {r.id for r in page}

    target = _some(repo.get_review(db_session, page[0].uuid))
    assert target.reason == "outlier" and target.confidence == pytest.approx(0.3)
    assert repo.resolve_review(db_session, target.id, resolution=ReviewResolution.KEPT, user_id=uid)
    assert not repo.resolve_review(
        db_session, target.id, resolution=ReviewResolution.KEPT, user_id=uid
    )
    assert repo.count_open_reviews(db_session, scope) == 2
    # The resolved question may be asked again for the same speaker and reason.
    again = repo.NewReview(target.speaker_id, target.media_file_id, uid, ReviewReason.OUTLIER)
    assert repo.insert_reviews(db_session, [again]) == 1
    assert repo.count_open_reviews(db_session, scope) == 3


def test_the_org_admin_sees_the_orgs_queue_without_double_counting(db_session, run, normal_user):
    uid = normal_user.id
    org = db_session.execute(
        text("INSERT INTO organization (uuid, name) VALUES (gen_random_uuid(), 'o') RETURNING id")
    ).scalar_one()
    fid = _file(db_session, uid, org_id=org)
    repo.insert_reviews(
        db_session,
        [
            repo.NewReview(
                _speaker(db_session, uid, fid),
                fid,
                uid,
                ReviewReason.LOW_CONFIDENCE,
                organization_id=org,
            )
        ],
    )
    both = repo.ReviewScope(owner_user_id=uid, organization_ids=(org,))
    assert repo.count_open_reviews(db_session, both) == 1
    assert len(repo.list_reviews(db_session, both)) == 1
    admin_only = repo.ReviewScope(owner_user_id=None, organization_ids=(org,))
    assert len(repo.list_reviews(db_session, admin_only)) == 1
    assert repo.count_open_reviews(db_session, repo.ReviewScope(owner_user_id=uid + 10**6)) == 0


def test_csv_rows_carry_ids_and_numbers_only(db_session, run, normal_user):
    uid = normal_user.id
    fid = _file(db_session, uid)
    sid = _speaker(db_session, uid, fid)
    repo.insert_items_page(db_session, run.id, [sid])
    repo.mark_items(
        db_session,
        run.id,
        [repo.ItemUpdate(sid, ItemStatus.SKIPPED_MEDIA_MISSING, ItemReason.MEDIA_MISSING)],
    )
    page = repo.review_csv_page(db_session, run.id, CsvKind.SKIPPED, None, 10)
    assert page.next_after is None and len(page.rows) == 1
    row = page.rows[0]
    assert (row.status, row.reason) == ("skipped_media_missing", "media_missing")
    uuid.UUID(row.speaker_uuid)
    uuid.UUID(row.media_file_uuid)
    assert {f for f in row.__dataclass_fields__} == {
        "speaker_uuid",
        "media_file_uuid",
        "status",
        "reason",
        "confidence",
        "created_at",
    }


def test_the_rebuild_and_rematch_scans_return_what_the_run_wrote(db_session, run, normal_user):
    uid = normal_user.id
    profile = _profile(db_session, uid)
    fid = _file(db_session, uid)
    machine = _speaker(db_session, uid, fid, profile, "voiceprint")
    human = _speaker(db_session, uid, fid, profile, "human")
    unlinked = _speaker(db_session, uid, fid)
    repo.insert_items_page(db_session, run.id, [machine, human, unlinked])
    repo.mark_items(
        db_session,
        run.id,
        [repo.ItemUpdate(s, ItemStatus.DONE) for s in (machine, human, unlinked)],
    )

    assert [p.id for p in repo.profiles_to_rebuild(db_session, run.id, 1, 0, 50)] == [profile]
    assert repo.profiles_to_rebuild(db_session, run.id, 1, profile, 50) == []
    assert [s.speaker_id for s in repo.machine_identity_speakers(db_session, run.id, 0, 50)] == [
        machine
    ]
    assert [s.speaker_id for s in repo.human_linked_speakers(db_session, run.id, 0, 50)] == [human]
    assert repo.machine_identity_speakers(db_session, run.id, machine, 50) == []
    cluster = db_session.execute(
        text(
            "INSERT INTO speaker_cluster (uuid, user_id) VALUES (gen_random_uuid(), :u) RETURNING id"
        ),
        {"u": uid},
    ).scalar_one()
    db_session.execute(
        text(
            "INSERT INTO speaker_cluster_member (uuid, cluster_id, speaker_id) "
            "VALUES (gen_random_uuid(), :c, :s)"
        ),
        {"c": cluster, "s": unlinked},
    )
    assert [c.id for c in repo.clusters_to_rebuild(db_session, run.id, 0, 50)] == [cluster]


def test_cursor_round_trips_through_json():
    cursor = repo.Cursor(2, -77, 9)
    assert repo.Cursor.from_json(cursor.to_json()) == cursor
    assert repo.Cursor.from_json({}) is None and repo.Cursor.from_json(None) is None


def test_progress_and_fingerprint_are_stored(db_session, run):
    repo.set_run_progress(db_session, run.id, Phase.EMBED_2, repo.Cursor(2, -5, 3).to_json())
    repo.set_throttle(db_session, run.id, 50)
    repo.set_engine_fingerprint(db_session, run.id, {"model_revision": "abc"})
    fresh = _some(repo.get_run(db_session, run.uuid))
    assert (fresh.phase, fresh.throttle_pct, fresh.engine_fingerprint) == (
        "embed_2",
        50,
        {"model_revision": "abc"},
    )
    assert repo.Cursor.from_json(fresh.cursor) == repo.Cursor(2, -5, 3)
