"""The importer's statements plan over a library-sized world and do not query per speaker.

Every statement of ``import_queries`` is captured and explained in natural mode as the request
role (``app_plan``) over ``plan_worlds.LIBRARY_SEED``. Needs Postgres. ``get_or_create_speakers``
used to read each label with its own SELECT; it now reads all labels of a file in one.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from plan_worlds import LIBRARY_SEED
from sqlalchemy import text

from app.models.media import MediaFile
from app.services.transcript_import import import_queries as iq
from app.services.transcript_import.writer import get_or_create_speakers

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED
BIG_TABLES = ("media_file", "transcript_segment", "speaker")

CASES: dict[str, Callable[[Any, int, int], object]] = {
    "media_file_by_uuid": lambda db, uid, fid: iq.media_file_by_uuid(db, uuid.uuid4()),
    "speakers_by_label": lambda db, uid, fid: iq.speakers_by_label(
        db, uid, fid, ["SPEAKER_00", "SPEAKER_01", "Nobody"]
    ),
    "replace_segments": lambda db, uid, fid: iq.replace_segments(db, fid, []),
}


def _file_of(db: Any, user_id: int) -> int:
    return int(
        db.execute(
            text("SELECT min(id) FROM media_file WHERE user_id = :u"), {"u": user_id}
        ).scalar_one()
    )


@pytest.mark.parametrize("name", list(CASES))
def test_each_import_statement_plans_without_a_big_table_scan(seed_session, seed_handle, name):
    db = seed_session
    uid = seed_handle["big_a"]
    fid = _file_of(db, uid)
    statements = capture(db, lambda: CASES[name](db, uid, fid))
    assert len(statements) == 1
    for statement in statements:
        assert_no_seq_scan(app_explain(db, statement, analyze=True), BIG_TABLES)


def test_speakers_of_a_file_are_read_with_one_select(seed_session, seed_handle):
    db = seed_session
    uid = seed_handle["big_a"]
    media_file = db.get(MediaFile, _file_of(db, uid))
    labels = [f"IMPORT_{i}" for i in range(6)]
    statements = capture(
        db,
        lambda: get_or_create_speakers(
            db, labels, media_file, uid, lambda label: uuid.uuid5(uuid.NAMESPACE_DNS, label)
        ),
    )
    selects = [s for s in statements if s.statement.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1, [s.statement[:80] for s in selects]
