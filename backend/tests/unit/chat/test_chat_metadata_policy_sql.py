"""The SQL that rewrites a withdrawn row cuts ``msg_metadata`` exactly as the Python view does.

``metadata_policy.safe_metadata_sql`` is generated from the same ``SPEC`` as
``without_derived_text``; a case table is run through both and compared, so the stored row and the
read-time view cannot drift (issue #1213). Needs Postgres.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from app.services.chat import metadata_policy as policy

pytestmark = pytest.mark.unit

NAME = "Zara Whitfield"

CASES = [
    {},
    {"files_searched": 2, "speaker_resolution": {"matched": [NAME]}, "plan": {"steps": [NAME]}},
    {"aggregation": {"shape": "t", "count": 3, "coverage": {"speaker_not_found": NAME, "n": 2}}},
    {"aggregation": {"declined": True}, "overview": {"reducer": "tree", "note": NAME, "files": 3}},
    {
        "route": {
            "intent": "lookup",
            "tiers": ["chunk", "digest"],
            "temporal": {"matched": NAME, "relative": "last-month", "year": 2026, "month": None},
            "literal": True,
        }
    },
    {"route": {"tiers": [{"x": NAME}], "signals": [NAME, 3]}},
    {"recurrence": {"groups": 1, "declined_languages": ["zh", "ja"], "declined": NAME}},
    {"timings_ms": {"total": 5, "rewrite": NAME}, "leg_timings_ms": {"a": 1.5}},
    {"retrieved": NAME, "llm_calls": 2, "chunks_used": NAME, "chunks_dropped": 1},
    {"map_source": "tree", "map_leg": "scope_map", "map_other": NAME, "map_n": 4},
    {"legs_failed": ["summary"], "evidence_blocks_dropped": [{"a": 1}], "error_code": "x"},
    {"files_searched": "all", "cache_hit": False, "context_window": 8192, "unlisted": 1},
    {"aggregation": "not an object", "route": ["not", "an", "object"], "overview": None},
    {"output_redaction": {"masked_spans": 1, "withheld_spans": 0}, "plan": {"failed": True}},
]


_QUERY = "SELECT @CUT@ FROM (SELECT CAST(:m AS jsonb) AS msg_metadata) AS t"


def _cut_by_sql(db_session, document: str):
    statement = _QUERY.replace("@CUT@", policy.safe_metadata_sql("msg_metadata"))
    return db_session.execute(text(statement), {"m": document}).scalar()


@pytest.mark.parametrize("case", CASES, ids=range(len(CASES)))
def test_the_sql_and_the_python_view_agree(db_session, case):
    assert _cut_by_sql(db_session, json.dumps(case)) == policy.without_derived_text(case)


@pytest.mark.parametrize("not_an_object", ["null", "[]", '"x"', "3"])
def test_the_sql_leaves_a_value_that_is_not_an_object_alone(db_session, not_an_object):
    assert _cut_by_sql(db_session, not_an_object) == json.loads(not_an_object)
