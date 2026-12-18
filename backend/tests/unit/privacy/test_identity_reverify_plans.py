"""Every statement of ``identity_reverify_queries`` reads through an index (#1334).

Each public function is called on a seeded world and every statement it issued is EXPLAINed as the
request role with ``enable_seqscan = off`` (``tests/app_plan.py``). Needs Postgres: run with
``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import app_plan
import pytest
from sqlalchemy import select

from app.models.speaker import Speaker
from app.services.privacy import identity_reverify_queries as q
from tests.fixtures.speaker_cleanup_seams import make_file
from tests.fixtures.speaker_cleanup_seams import make_speaker
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user
from tests.unit.privacy.erasure_plan_support import assert_no_seq_scans
from tests.unit.privacy.erasure_plan_support import public_functions

pytestmark = pytest.mark.unit

_TABLES = ("speaker", "speaker_profile", "media_file", "system_settings")
_CLAUSES = ("shape_clause", "evidence_clause", "backfill_stamp_clause")


@pytest.fixture
def world(db_session) -> dict[str, Any]:
    user = make_user(db_session, "revplan")
    org = make_org(db_session, "revplan")
    media = make_file(db_session, user)
    speaker = make_speaker(db_session, user, media, name="SPEAKER_00")
    return {"user": user, "org": org, "speaker": speaker}


def _calls(db, w: dict[str, Any]) -> dict[str, Callable[[], Any]]:
    user, org, speaker = w["user"], w["org"], w["speaker"]
    scope = q.scope_filters(org.id, user.id)
    return {
        "scope_filters": lambda: db.execute(select(Speaker.id).where(*scope)).all(),
        "recorded_backfill": lambda: q.recorded_backfill(db),
        "stamped_speakers": lambda: q.stamped_speakers(db, scope),
        "unmarked_shape_counts": lambda: q.unmarked_shape_counts(db, scope),
        "files_with_voiceprint_summary": lambda: q.files_with_voiceprint_summary(db, scope),
        "count_protected": lambda: q.count_protected(db, [speaker.id]),
        "clear_backfill_stamps": lambda: q.clear_backfill_stamps(
            db, [speaker.id], detail={"origin": "plan"}
        ),
    }


def test_every_public_function_has_a_plan_case(db_session, world):
    assert set(_calls(db_session, world)) == public_functions(q, not_sql=_CLAUSES)


@pytest.mark.parametrize("name", sorted(public_functions(q, not_sql=_CLAUSES)))
def test_no_sequential_scan(db_session, world, name):
    assert_no_seq_scans(app_plan, db_session, _calls(db_session, world)[name], _TABLES)
