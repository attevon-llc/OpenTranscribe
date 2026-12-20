"""Which ``msg_metadata`` keys survive when an answer is withdrawn or hidden (issue #1213).

The metadata is diagnostics, but several keys carry text derived from the recording or the
question: the speaker names a turn resolved, the speaker filter, the rewritten query, the plan's
sub-questions. A withdrawn or taken-down answer keeps only an allow-list of keys that hold counts,
ids, codes and timings, so a key added later is removed by default and not kept by default.
"""

from __future__ import annotations

import pytest

from app.services.chat import metadata_policy as policy

TEXT_BEARING = {
    "speaker_resolution": {"matched": ["Dana Whitfield"]},
    "speakers_filtered": ["Dana Whitfield"],
    "rewritten_query": "what did Dana Whitfield say about the merger",
    "plan": {"steps": ["speaker:Dana Whitfield", "merger terms"]},
}
SAFE = {
    "timings_ms": {"total": 12},
    "retrieved": 40,
    "reranked": 8,
    "files_searched": 3,
    "error_code": "llm_error",
    "scope_files_dropped": 1,
    "route": {"intent": "lookup"},
    "aggregation": {"shape": "count", "count": 4},
    "overview": {"reducer": "tree", "files_total": 3},
    "recurrence": {"groups": 2},
    "output_redaction": {"masked": 1},
    "llm_calls": 2,
    "chunks_used": 6,
    "chunks_dropped_for_budget": 0,
    "map_source": "tree",
    "map_files_no_content": 1,
}


def test_every_text_bearing_key_is_removed_and_every_count_key_kept():
    shown = policy.without_derived_text({**SAFE, **TEXT_BEARING})

    assert shown == SAFE


def test_a_key_nobody_listed_is_removed():
    assert policy.without_derived_text({"timings_ms": {}, "brand_new_diagnostic": "words"}) == {
        "timings_ms": {}
    }


def test_the_stored_dict_is_never_changed():
    stored = {**SAFE, **TEXT_BEARING}

    policy.without_derived_text(stored)

    assert stored == {**SAFE, **TEXT_BEARING}


@pytest.mark.parametrize("not_an_object", [None, [], "x", 3])
def test_a_value_that_is_not_an_object_is_returned_as_it_is(not_an_object):
    assert policy.without_derived_text(not_an_object) == not_an_object


def test_the_sql_patterns_match_the_python_prefixes():
    assert policy.SAFE_LIKE_PATTERNS == ["chunks\\_%", "map\\_%"]
