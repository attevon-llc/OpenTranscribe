"""The statements of the summary repository modules read an index, never a whole table (BE-9b.4).

Every public function of ``summary_prompt_queries``, ``topic_suggestion_queries`` and
``file_summary_queries`` is captured as it runs and EXPLAINed with ``enable_seqscan = off`` as
the request role (``tests/app_plan.py``): a plan that still scans a table sequentially has no
usable index for that statement. The tables are empty, so this proves an index CAN serve each
statement. Needs the migrated Postgres.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Callable
from datetime import UTC
from datetime import datetime

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from sqlalchemy import true
from sqlalchemy.exc import NoResultFound
from sqlalchemy.orm import Session

from app.services.summaries import file_summary_queries as fq
from app.services.summaries import summary_prompt_queries as pq
from app.services.summaries import topic_suggestion_queries as tq
from tests.fixtures.db_session_support import add_user

pytestmark = pytest.mark.unit

#: Name -> why a sequential scan is accepted for it.
SEQ_SCAN_ALLOWED: dict[str, str] = {
    "shared_library_tags": (
        "the shared library's tag cloud unnests the tags of every active prompt: the library is "
        "tens of rows (a prompt is hand-written text), so it is read whole and planned naturally"
    ),
}


def _calls(db: Session, uid: int) -> dict[str, Callable[[], object]]:
    some = str(uuid.uuid4())
    return {
        "prompt_matches": lambda: pq.prompt_matches(db, 1, true()),
        "active_prompt_matches_uuid": lambda: pq.active_prompt_matches_uuid(db, some, true()),
        "prompt_text_digest_by_uuid": lambda: pq.prompt_text_digest_by_uuid(db, some),
        "count_active_user_prompts": lambda: pq.count_active_user_prompts(db, uid),
        "get_active_prompt_setting": lambda: pq.get_active_prompt_setting(db, uid),
        "clear_active_prompt_settings": lambda: pq.clear_active_prompt_settings(db, 1),
        "prompt_by_id_matching": lambda: pq.prompt_by_id_matching(db, 1, true()),
        "prompt_by_uuid_or_none": lambda: pq.prompt_by_uuid_or_none(db, some),
        "default_system_prompt": lambda: pq.default_system_prompt(db),
        "usable_prompt_by_uuid": lambda: pq.usable_prompt_by_uuid(db, some, uid),
        "usable_prompt_uuids": lambda: pq.usable_prompt_uuids(db, [some], uid),
        "usable_prompt_by_id": lambda: pq.usable_prompt_by_id(db, 1, uid),
        "prompt_by_id_or_uuid": lambda: pq.prompt_by_id_or_uuid(db, some),
        "general_system_prompt": lambda: pq.general_system_prompt(db, universal_only=True),
        "linked_collection_rows": lambda: pq.linked_collection_rows(db, [1], uid),
        "users_by_id": lambda: pq.users_by_id(db, {uid}),
        "shared_library_tags": lambda: pq.shared_library_tags(db, true()),
        "collection_default_prompt_uuid": lambda: pq.collection_default_prompt_uuid(db, 1),
        "suggestion_for_file": lambda: tq.suggestion_for_file(db, 1),
        "topic_extraction_in_flight": lambda: tq.topic_extraction_in_flight(
            db, 1, datetime.now(UTC)
        ),
        "link_files_to_new_batch": lambda: tq.link_files_to_new_batch(db, [some], uid),
        "reopen_suggestion": lambda: tq.reopen_suggestion(
            db, 1, suggested_tags=[], suggested_collections=[]
        ),
        "clear_columns": lambda: fq.clear_columns(db, 1, ["summary_data"]),
    }


_CASES = [
    "prompt_matches",
    "active_prompt_matches_uuid",
    "prompt_text_digest_by_uuid",
    "count_active_user_prompts",
    "get_active_prompt_setting",
    "clear_active_prompt_settings",
    "prompt_by_id_matching",
    "prompt_by_uuid_or_none",
    "default_system_prompt",
    "usable_prompt_by_uuid",
    "usable_prompt_uuids",
    "usable_prompt_by_id",
    "prompt_by_id_or_uuid",
    "general_system_prompt",
    "linked_collection_rows",
    "users_by_id",
    "shared_library_tags",
    "collection_default_prompt_uuid",
    "suggestion_for_file",
    "topic_extraction_in_flight",
    "link_files_to_new_batch",
    "reopen_suggestion",
    "clear_columns",
]


@pytest.mark.parametrize("name", _CASES)
def test_each_summary_statement_reads_an_index_never_a_table_scan(db_session, name):
    calls = _calls(db_session, add_user(db_session, kind="user").id)
    assert set(calls) == set(_CASES)

    def run() -> None:
        with contextlib.suppress(NoResultFound):
            calls[name]()

    statements = capture(db_session, run)
    assert statements, f"{name} issued no statement"
    for statement in statements:
        if name in SEQ_SCAN_ALLOWED:
            app_explain(db_session, statement)
        else:
            assert_no_seq_scan(app_explain(db_session, statement, forced=True))
