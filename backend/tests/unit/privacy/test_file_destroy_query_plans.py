"""Plans and statement counts of the SQL behind a file destroy and its neighbours (BE-9b.P).

``chat/citation_scrub_queries``, ``files/file_cleanup_queries``,
``opensearch_service/speaker_tenancy_queries`` and ``speakers/profile_embedding_queries`` hold the
statements that ``purge_media_file`` and the profile-embedding recompute used to build inline.
Each is proven on ``plan_worlds.LIBRARY_SEED`` as the request role (``app_plan``); the citation
probe also proves it is ONE statement however many files are named. Needs Postgres.
"""

from __future__ import annotations

import re
import uuid as uuid_pkg

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from app_plan import explain_last
from app_plan import render
from app_plan import scanned
from plan_worlds import LIBRARY_SEED
from plan_worlds import index_names_read
from plan_worlds import indexes_led_by
from sqlalchemy import text

from app.models.media import MediaFile
from app.services.chat import citation_scrub_queries as citations
from app.services.files import file_cleanup_queries as cleanup
from app.services.opensearch_service import speaker_tenancy_queries as tenancy
from app.services.speakers import profile_embedding_queries as embeddings
from app.services.voiceprint_upgrade.vocab import VoiceState

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED

BIG_TABLES = ("media_file", "transcript_segment", "speaker", "chat_message", "user")


def _file_and_owner(db, owner: int) -> tuple[int, int]:
    row = db.execute(
        text("SELECT id, user_id FROM media_file WHERE user_id = :o ORDER BY id LIMIT 1"),
        {"o": owner},
    ).one()
    return int(row[0]), int(row[1])


def test_the_destroy_reads_are_keyed_on_the_file(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    file_id, owner = _file_and_owner(db, h["big_a"])
    assert cleanup.lock_file_row(db, file_id) is True
    assert cleanup.lock_file_row(db, -1) is False
    plan = explain_last(db, lambda: cleanup.lock_file_row(db, file_id))
    assert_no_seq_scan(plan, BIG_TABLES)
    assert scanned(plan) < 10, render(plan)

    assert cleanup.file_is_eligible(db, file_id, MediaFile.user_id == owner) is True
    assert cleanup.file_is_eligible(db, file_id, MediaFile.user_id == owner + 10**6) is False
    assert_no_seq_scan(
        explain_last(db, lambda: cleanup.file_is_eligible(db, file_id, MediaFile.user_id == owner)),
        BIG_TABLES,
    )

    expected = int(
        db.execute(
            text("SELECT count(*) FROM speaker WHERE media_file_id = :f"), {"f": file_id}
        ).scalar_one()
    )
    assert len(cleanup.speaker_ids_of_file(db, file_id)) == expected > 0
    plan = explain_last(db, lambda: cleanup.speaker_ids_of_file(db, file_id))
    assert_no_seq_scan(plan, BIG_TABLES)
    assert index_names_read(plan) & indexes_led_by(db, "speaker", "media_file_id"), render(plan)


def test_a_profiles_member_speakers_and_its_state_write_are_keyed(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    speaker, file_id, profile = db.execute(
        text(
            "SELECT id, media_file_id, profile_id FROM speaker WHERE user_id = :o "
            "AND profile_id IS NOT NULL ORDER BY id LIMIT 1"
        ),
        {"o": h["big_a"]},
    ).one()
    found = embeddings.member_speakers_in_scope(db, profile, [file_id])
    assert speaker in {s.id for s in found}
    assert embeddings.member_speakers_in_scope(db, profile, [-1]) == []
    plan = explain_last(db, lambda: embeddings.member_speakers_in_scope(db, profile, [file_id]))
    assert_no_seq_scan(plan, BIG_TABLES)
    assert index_names_read(plan) & indexes_led_by(db, "speaker", "profile_id"), render(plan)

    assert embeddings.write_embedding_state(
        db, profile, embedding_count=3, last_embedding_update=None, voice_state=VoiceState.OK
    )
    assert not embeddings.write_embedding_state(
        db, -1, embedding_count=3, last_embedding_update=None, voice_state=VoiceState.OK
    )
    (written,) = capture(
        db,
        lambda: embeddings.write_embedding_state(
            db, profile, embedding_count=1, last_embedding_update=None, voice_state=VoiceState.OK
        ),
    )
    plan = app_explain(db, written)
    assert_no_seq_scan(plan, ("speaker_profile",))


def test_the_organization_file_gate_read_is_ordered_bounded_and_indexed(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    ids = tenancy.organization_file_ids_of(db, (h["big_a"],), 100)
    assert ids == sorted(ids) and 0 < len(ids) <= 100
    expected = db.execute(
        text(
            "SELECT id FROM media_file WHERE user_id = :o AND organization_id IS NOT NULL "
            "ORDER BY id LIMIT 100"
        ),
        {"o": h["big_a"]},
    ).scalars()
    assert ids == [int(i) for i in expected]
    plan = explain_last(db, lambda: tenancy.organization_file_ids_of(db, (h["big_a"],), 100))
    assert_no_seq_scan(plan, BIG_TABLES)


def _gin(db) -> None:
    # The runner builds this index after the upgrade (chat_indexes.py), so a plan world has none.
    db.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_chat_message_citations_gin "
            "ON chat_message USING gin (citations jsonb_path_ops)"
        )
    )


def test_the_citation_probe_is_one_statement_through_the_gin_index(seed_session):
    db = seed_session
    _gin(db)
    many = [str(uuid_pkg.uuid4()) for _ in range(450)]
    log = capture(db, lambda: citations.citations_name_any_file(db, many))
    assert len(log) == 1, [c.statement for c in log]
    assert citations.citations_name_any_file(db, many) is False

    db.execute(text("SET LOCAL enable_seqscan = off"))
    plan = explain_last(db, lambda: citations.citations_name_any_file(db, many[:3]))
    assert "ix_chat_message_citations_gin" in index_names_read(plan), render(plan)


def test_the_citation_rewrites_reach_media_file_by_its_uuid_index(seed_session):
    db = seed_session
    _gin(db)
    stray = str(uuid_pkg.uuid4())
    assert citations.remove_citations_of_files(db, [stray]) == 0
    explain_last(db, lambda: citations.remove_citations_of_files(db, [stray]))

    assert citations.remove_orphaned_citations(db) == 0
    # The daily sweep scans every message by design (a worker, not a request): what matters is
    # that each cited uuid reaches media_file by its index. JIT off, as the plan helper refuses it.
    db.execute(text("SET LOCAL jit = off"))
    plan = explain_last(db, lambda: citations.remove_orphaned_citations(db))
    assert_no_seq_scan(plan, ("media_file",))
    assert re.search(r"media_file", render(plan)), render(plan)
