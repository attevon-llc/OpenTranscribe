"""Which ``msg_metadata`` survives when an answer is withdrawn or hidden (issue #1213).

The metadata is diagnostics, but some of it carries text derived from the recording or the
question: the speaker names a turn resolved, the speaker filter, the rewritten query, the plan's
sub-questions, and nested values such as an aggregation's ``coverage.speaker_not_found`` (a real
speaker name). A withdrawn or taken-down answer keeps only what ``metadata_policy.SPEC`` allows,
at every depth: numbers and booleans by default, a string only at a path the spec names as a
vocabulary code. A key or a nested value nobody listed is removed, never kept.
"""

from __future__ import annotations

import json

import pytest

from app.services.chat import metadata_policy as policy

NAME = "Zara Whitfield"

TEXT_BEARING = {
    "speaker_resolution": {"matched": [NAME]},
    "speakers_filtered": [NAME],
    "rewritten_query": f"what did {NAME} say about the merger",
    "plan": {"steps": [f"speaker:{NAME}", "merger terms"]},
}
SAFE = {
    "timings_ms": {"total": 12},
    "retrieved": 40,
    "reranked": 8,
    "files_searched": 3,
    "error_code": "llm_error",
    "scope_files_dropped": 1,
    "route": {"intent": "lookup", "tiers": ["chunk"], "source": "rules", "literal": True},
    "aggregation": {"shape": "count", "mechanism": "agg", "count": 4, "coverage": {"files": 2}},
    "overview": {"reducer": "tree", "files_total": 3},
    "recurrence": {"groups": 2, "declined_languages": ["zh"]},
    "output_redaction": {"masked_spans": 1},
    "llm_calls": 2,
    "chunks_used": 6,
    "chunks_dropped_for_budget": 0,
    "map_source": "tree",
    "map_files_no_content": 1,
    "legs_failed": ["summary"],
}


def test_every_text_bearing_key_is_removed_and_every_count_key_kept():
    assert policy.without_derived_text({**SAFE, **TEXT_BEARING}) == SAFE


def test_a_key_nobody_listed_is_removed():
    assert policy.without_derived_text({"timings_ms": {}, "brand_new_diagnostic": "words"}) == {
        "timings_ms": {}
    }


def test_a_speaker_name_inside_an_aggregation_is_removed_but_its_counts_stay():
    """The finding: ``coverage["speaker_not_found"]`` is the real focus label."""
    stored = {
        "aggregation": {
            "shape": "talk_time",
            "count": 3,
            "coverage": {
                "speaker_not_found": NAME,
                "tied_at_top": 2,
                "counted_over": "transcript_segment (chunk overlap would double-count)",
                "date_sources": ["recorded_date"],
                "speakers_found": 4,
            },
        }
    }

    shown = policy.without_derived_text(stored)

    assert shown == {
        "aggregation": {
            "shape": "talk_time",
            "count": 3,
            "coverage": {"tied_at_top": 2, "speakers_found": 4},
        }
    }
    assert NAME not in json.dumps(shown)


def test_nested_text_is_removed_under_every_allow_listed_object():
    junk = {"free_text": NAME, "nested": {"deeper": NAME}, "names": [NAME]}
    stored = {
        "aggregation": {**junk, "coverage": dict(junk)},
        "overview": dict(junk),
        "recurrence": dict(junk),
        "route": {**junk, "temporal": {**junk, "matched": NAME, "relative": "last-month"}},
        "timings_ms": dict(junk),
        "leg_timings_ms": dict(junk),
        "output_redaction": dict(junk),
    }

    shown = policy.without_derived_text(stored)

    assert NAME not in json.dumps(shown)
    assert shown["route"]["temporal"] == {"relative": "last-month"}


def test_a_string_where_a_count_belongs_is_removed():
    shown = policy.without_derived_text({"retrieved": NAME, "llm_calls": 2, "chunks_used": NAME})

    assert shown == {"llm_calls": 2}


def test_a_list_of_objects_is_not_a_vocabulary_code_and_is_removed():
    shown = policy.without_derived_text(
        {"legs_failed": [{"name": NAME}], "evidence_blocks_dropped": ["a"]}
    )

    assert shown == {"evidence_blocks_dropped": ["a"]}


def test_a_map_key_that_is_not_a_listed_code_must_be_a_number():
    shown = policy.without_derived_text({"map_source": "tree", "map_note": NAME, "map_calls": 2})

    assert shown == {"map_source": "tree", "map_calls": 2}


def test_the_stored_dict_is_never_changed():
    stored = {**SAFE, **TEXT_BEARING, "aggregation": {"coverage": {"speaker_not_found": NAME}}}
    before = json.dumps(stored, sort_keys=True)

    policy.without_derived_text(stored)

    assert json.dumps(stored, sort_keys=True) == before


@pytest.mark.parametrize("not_an_object", [None, [], "x", 3])
def test_a_value_that_is_not_an_object_is_returned_as_it_is(not_an_object):
    assert policy.without_derived_text(not_an_object) == not_an_object


def test_the_sql_patterns_match_the_python_prefixes():
    """Each ``prefix*`` rule of the spec is a ``LIKE`` in the generated SQL, ``_`` escaped."""
    sql = policy.safe_metadata_sql("msg_metadata")
    prefixes = sorted(k for k in policy.SPEC if k.endswith("*") and k != "*")
    patterns = sorted(part.split(" THEN ")[0] for part in sql.split("WHEN e0.key LIKE ")[1:])

    assert prefixes == ["chunks_*", "map_*"]
    assert patterns == ["'chunks\\_%'", "'map\\_%'"]
