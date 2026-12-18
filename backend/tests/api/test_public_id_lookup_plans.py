"""The id-to-uuid reads that keep integer keys off the wire use the primary keys (BE-10a).

``timing_public_ids`` (the admin timing routes) and ``file_uuids_by_id`` (the stuck-file
cleanup messages) run one set-based read per table; each statement, EXPLAINed with
``enable_seqscan = off``, must not read ``media_file`` or ``user`` sequentially. Needs Postgres
(pending the wave run).
"""

from __future__ import annotations

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from app_plan import explain_last

from app.models.pipeline_timing import FilePipelineTiming
from app.services.jobs.task_endpoint_queries import file_uuids_by_id
from app.services.transcription.pipeline_timing_queries import timing_public_ids
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def _timing_row(db, owner):
    media = make_file(db, owner)
    row = FilePipelineTiming(task_id=f"plan-{media.uuid}", file_id=media.id, user_id=owner.id)
    db.add(row)
    db.commit()
    return row, media


def test_timing_public_ids_name_the_file_and_owner_in_two_primary_key_reads(db_session):
    owner = make_user(db_session, "timing-ids")
    row, media = _timing_row(db_session, owner)

    files, users = timing_public_ids(db_session, [row])

    assert files == {media.id: str(media.uuid)}
    assert users == {owner.id: str(owner.uuid)}
    statements = capture(db_session, lambda: timing_public_ids(db_session, [row]))
    assert len(statements) == 2
    for captured in statements:
        assert_no_seq_scan(app_explain(db_session, captured, forced=True), ('"user"', "media_file"))


def test_file_uuids_by_id_is_one_primary_key_read(db_session):
    owner = make_user(db_session, "stuck-ids")
    media = make_file(db_session, owner)

    assert file_uuids_by_id(db_session, [media.id]) == {media.id: str(media.uuid)}
    assert file_uuids_by_id(db_session, []) == {}
    plan = explain_last(db_session, lambda: file_uuids_by_id(db_session, [media.id]), forced=True)
    assert_no_seq_scan(plan, ("media_file",))
