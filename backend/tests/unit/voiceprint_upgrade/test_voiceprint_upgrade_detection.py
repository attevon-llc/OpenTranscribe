"""Boot detection starts the voiceprint upgrade only when a legacy speaker index is left.

Real Postgres (the run table and its one-open-run partial unique index); OpenSearch and the
broker are the two seams: what ``speakers_v5`` records in ``_meta.migrated_from``, which legacy
indices exist, and which step messages were sent.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.core.embedding_models import get_speaker_index_v3
from app.core.embedding_models import get_speaker_index_v4
from app.core.embedding_models import get_speaker_index_v5_retired
from app.services.voiceprint_upgrade import _db
from app.services.voiceprint_upgrade import detect
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.detect import Detection
from app.services.voiceprint_upgrade.vocab import RunState
from tests.unit.support._session_lifetime_trackers import ScopeTracker

# The run table is instance-wide state: keep these tests off the other suites that write runs.
pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("voiceprint_upgrade_run")]


@pytest.fixture
def world(monkeypatch, db_session):
    """``migrated_from``, the legacy indices present, the step messages sent, and a stale v5.

    ``stale_v5`` makes the retirement seam behave as ``retire.retire_stale_v5`` does on a v5 of
    an older voiceprint identity: the copy appears and v5 records it as ``migrated_from``.
    """
    state = SimpleNamespace(migrated_from=None, legacy=[], sent=[], stale_v5=False)
    # Detection reads the whole run table, and a shared stack's holds runs other suites
    # committed (a completed run reads as "the upgrade already happened"). Each test starts from
    # an empty table inside its own transaction, which the rollback restores.
    db_session.execute(text("DELETE FROM voiceprint_upgrade_run"))

    def retire_stale_v5():
        if not state.stale_v5:
            return None
        state.stale_v5 = False
        state.legacy = [get_speaker_index_v5_retired(), *state.legacy]
        state.migrated_from = get_speaker_index_v5_retired()
        return get_speaker_index_v5_retired()

    monkeypatch.setattr(_db, "session_scope", ScopeTracker(db_session).scope)
    monkeypatch.setattr(
        detect,
        "ensure_speaker_index_v5",
        lambda: SimpleNamespace(meta={"migrated_from": state.migrated_from}),
    )
    monkeypatch.setattr(detect.source_index, "present_legacy_indices", lambda: list(state.legacy))
    monkeypatch.setattr(detect.retire, "retire_stale_v5", retire_stale_v5)
    monkeypatch.setattr(
        detect.celery_app,
        "send_task",
        lambda name, args=None, **kw: state.sent.append((name, list(args or []))),
    )
    return state


def _runs(db) -> list[tuple[str, str, str]]:
    rows = db.execute(
        text("SELECT legacy_kind, source_index, state FROM voiceprint_upgrade_run ORDER BY id")
    ).all()
    return [(str(k), str(s), str(st)) for k, s, st in rows]


def test_a_fresh_install_starts_nothing_even_with_an_embedding_mode_on_a_file(
    world, db_session, normal_user
):
    """DV-3: ``media_file.embedding_mode`` is not a detection input."""
    db_session.execute(
        text(
            "INSERT INTO media_file (user_id, filename, storage_path, file_size, content_type, "
            "status, embedding_mode) VALUES (:u, 'f.wav', 'det/' || gen_random_uuid(), 1, "
            "'audio/wav', 'completed', 'v4')"
        ),
        {"u": normal_user.id},
    )
    assert detect.detect_and_start() is Detection.FRESH
    assert _runs(db_session) == [] and world.sent == []


def test_a_legacy_index_starts_one_run_and_sends_its_first_step(world, db_session):
    world.legacy = [get_speaker_index_v3(), get_speaker_index_v4()]
    assert detect.detect_and_start() is Detection.STARTED
    assert _runs(db_session) == [("v4", get_speaker_index_v4(), "running")]
    run = repo.open_run(db_session)
    assert run is not None
    assert world.sent == [("voiceprint_upgrade.step", [run.uuid])]


def test_the_index_the_alias_left_is_the_source(world, db_session):
    """``migrated_from`` wins over the indices present: it is where the alias pointed."""
    world.migrated_from = get_speaker_index_v3()
    world.legacy = [get_speaker_index_v3(), get_speaker_index_v4()]
    assert detect.detect_and_start() is Detection.STARTED
    assert _runs(db_session) == [("v3", get_speaker_index_v3(), "running")]


def test_a_second_replica_reads_the_open_run_and_sends_nothing(world, db_session):
    world.legacy = [get_speaker_index_v4()]
    assert detect.detect_and_start() is Detection.STARTED
    assert detect.detect_and_start() is Detection.OPEN
    assert len(_runs(db_session)) == 1 and len(world.sent) == 1


def test_a_complete_run_means_the_upgrade_already_happened(world, db_session):
    world.legacy = [get_speaker_index_v4()]
    detect.detect_and_start()
    run = repo.open_run(db_session)
    assert run is not None
    db_session.execute(
        text("UPDATE voiceprint_upgrade_run SET state = :s, finished_at = now() WHERE id = :r"),
        {"s": RunState.COMPLETE.value, "r": run.id},
    )
    world.sent.clear()
    assert detect.detect_and_start() is Detection.ALREADY_COMPLETE
    assert len(_runs(db_session)) == 1 and world.sent == []


def test_no_opensearch_client_starts_nothing(world, db_session, monkeypatch):
    monkeypatch.setattr(detect, "ensure_speaker_index_v5", lambda: None)
    world.legacy = [get_speaker_index_v4()]
    assert detect.detect_and_start() is Detection.NO_INDEX
    assert _runs(db_session) == [] and world.sent == []


def _complete_the_open_run(db) -> None:
    run = repo.open_run(db)
    assert run is not None
    db.execute(
        text("UPDATE voiceprint_upgrade_run SET state = :s, finished_at = now() WHERE id = :r"),
        {"s": RunState.COMPLETE.value, "r": run.id},
    )


def test_a_v5_of_an_older_voiceprint_recipe_starts_a_run_even_after_a_complete_one(
    world, db_session
):
    """FU-25: the 0.7 upgrade completed under the old recipe; the retired v5 still re-embeds."""
    world.legacy = [get_speaker_index_v4()]
    detect.detect_and_start()
    _complete_the_open_run(db_session)
    world.legacy, world.sent = [], []
    world.stale_v5 = True
    assert detect.detect_and_start() is Detection.STARTED
    runs = _runs(db_session)
    assert runs[-1] == ("v4", get_speaker_index_v5_retired(), "running")
    run = repo.open_run(db_session)
    assert run is not None and world.sent == [("voiceprint_upgrade.step", [run.uuid])]


def test_a_finished_retirement_is_not_started_again(world, db_session):
    """After its run completes the retired copy is gone, though v5 still names it."""
    world.stale_v5 = True
    assert detect.detect_and_start() is Detection.STARTED
    _complete_the_open_run(db_session)
    world.legacy, world.sent = [], []
    assert detect.detect_and_start() is Detection.ALREADY_COMPLETE
    assert world.sent == []
