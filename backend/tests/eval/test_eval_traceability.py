"""``tests.eval.harness.traceability`` — the deterministic traceability half of task #11 /
GH #463 (representation / traceability / correctness). No LLM judge, no network, no live
stack: everything here is a pure function over a canned record shaped like the probe's own
per-question JSON (``scripts/bench/chat_probe/report.py::result_to_record``).

None of the canned text below is QMSum's or any other licensed dataset's — it is written for
this test file, exactly like ``test_eval_probe_metrics.py``.
"""

from __future__ import annotations

from typing import cast

import pytest

from tests.eval.harness import probe_metrics
from tests.eval.harness.probe_metrics import ProseLeakError
from tests.eval.harness.traceability import TurnTraceability
from tests.eval.harness.traceability import _normalise
from tests.eval.harness.traceability import assert_no_prose
from tests.eval.harness.traceability import build_traceability_results
from tests.eval.harness.traceability import build_traceability_rows
from tests.eval.harness.traceability import extract_turn_traceability
from tests.eval.harness.traceability import render_traceability_table
from tests.eval.harness.traceability import summarize_traceability_rows

pytestmark = pytest.mark.unit


def _record(**overrides: object) -> dict:
    """A well-formed raw probe record, scoring perfectly on every measure this module
    computes: no dangling markers, no scope leak, offered count matches chunks_used, and
    the one quoted claim is supported by its cited chunk's snippet.
    """
    base = {
        "label": "single-1-example",
        "category": "single_specific",
        "question": "irrelevant to traceability extraction",
        "reference_answer": "irrelevant to traceability extraction",
        "scope_file_uuids": ["file-a", "file-b"],
        "expect_refusal": False,
        "app_answer": 'The team agreed to "ship on friday"[1] and reviewed feedback [2].',
        "reasoning_text": "",
        "latency_s": 1.0,
        "error": None,
        "warnings": [],
        "msg_metadata": {"chunks_used": 2},
        "citations": [
            {"id": 1, "file_uuid": "file-a", "snippet": "we agreed to ship on friday morning"},
            {"id": 2, "file_uuid": "file-b", "snippet": "reviewed the feedback together"},
        ],
        "offered_citations": [
            {"id": 1, "file_uuid": "file-a"},
            {"id": 2, "file_uuid": "file-b"},
        ],
        "files_consulted_uuids": ["file-a", "file-b"],
        "chunks_used": 2,
        "retrieved": 12,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# _normalise — the space-before-punctuation tolerance (issue #976), tested directly
# against the edge cases named in the issue: contractions, quotation marks, ellipses,
# multiple/adjacent punctuation marks.
# ---------------------------------------------------------------------------


def test_normalise_strips_space_before_punctuation() -> None:
    assert _normalise("speech recognition , Channel one") == "speech recognition, channel one"


def test_normalise_handles_multiple_punctuation_marks_in_one_string() -> None:
    assert (
        _normalise("yeah , then you say the question ; the answer .")
        == "yeah, then you say the question; the answer."
    )


def test_normalise_leaves_contractions_untouched() -> None:
    """Contractions have no whitespace around the apostrophe in either tokenization
    convention, so the punctuation-spacing rule must not touch them."""
    assert _normalise("that's not now , don't worry") == "that's not now, don't worry"


def test_normalise_collapses_a_tokenized_ellipsis() -> None:
    """AMI/QMSum-shaped ellipsis (space before each mark) collapses to the natural
    run of periods, matching a naturally-punctuated '...' on the other side."""
    assert _normalise("and then . . . nothing") == _normalise("and then... nothing")


def test_normalise_does_not_merge_different_words_across_a_punctuation_boundary() -> None:
    """The tolerance is scoped to spacing only — it must never make two DIFFERENT
    words compare equal just because a delimiter sits between them."""
    assert _normalise("channel one , four") != _normalise("channel two , four")


def test_normalise_is_idempotent_on_already_natural_punctuation() -> None:
    """A snippet that already has natural (no-space-before) punctuation must be
    unaffected by the new rule — this is the regression guard for #976 introducing
    a false positive on ordinary text."""
    natural = "we plan to ship on friday, pending review."
    assert _normalise(natural) == _normalise(natural)
    assert _normalise(natural) == "we plan to ship on friday, pending review."


# ---------------------------------------------------------------------------
# citation_resolution — dangling [n] markers
# ---------------------------------------------------------------------------


def test_citation_resolution_must_fire_on_dangling_marker() -> None:
    """A [7] marker with only citations 1-5 rendered is dangling."""
    record = _record(
        app_answer="The team shipped on time [7].",
        citations=[{"id": i, "file_uuid": "file-a", "snippet": "x"} for i in range(1, 6)],
        offered_citations=[{"id": i, "file_uuid": "file-a"} for i in range(1, 6)],
        chunks_used=5,
    )
    metrics = extract_turn_traceability(record)
    assert metrics.markers_total == 1
    assert metrics.markers_dangling == 1
    assert metrics.citation_resolution_rate == 0.0


def test_citation_resolution_must_stay_clean_when_every_marker_resolves() -> None:
    metrics = extract_turn_traceability(_record())
    assert metrics.markers_total == 2
    assert metrics.markers_dangling == 0
    assert metrics.citation_resolution_rate == 1.0


def test_citation_resolution_rate_is_none_when_answer_cites_nothing() -> None:
    """No markers at all is 'nothing to resolve', not a measured perfect score."""
    record = _record(app_answer="No citation markers appear in this sentence.")
    metrics = extract_turn_traceability(record)
    assert metrics.markers_total == 0
    assert metrics.citation_resolution_rate is None


def test_citation_resolution_counts_repeated_markers() -> None:
    record = _record(app_answer="Ship date [1]. Confirmed again [1]. And feedback [2].")
    metrics = extract_turn_traceability(record)
    assert metrics.markers_total == 3
    assert metrics.markers_dangling == 0


# ---------------------------------------------------------------------------
# citation_validity — a citation naming a file outside the resolved scope
# ---------------------------------------------------------------------------


def test_citation_validity_must_fire_on_a_scope_leak() -> None:
    record = _record(
        scope_file_uuids=["file-a"],
        offered_citations=[
            {"id": 1, "file_uuid": "file-a"},
            {"id": 2, "file_uuid": "file-outside-scope"},
        ],
    )
    metrics = extract_turn_traceability(record)
    assert metrics.citations_total == 2
    assert metrics.citations_leaked == 1
    assert metrics.citation_validity_rate == 0.5


def test_citation_validity_must_stay_clean_when_every_citation_is_in_scope() -> None:
    metrics = extract_turn_traceability(_record())
    assert metrics.citations_total == 2
    assert metrics.citations_leaked == 0
    assert metrics.citation_validity_rate == 1.0


def test_citation_validity_leaked_is_none_when_scope_is_unresolved() -> None:
    """An empty scope cannot distinguish 'leaked' from 'all accessible' — must not
    read as a measured zero."""
    record = _record(scope_file_uuids=[])
    metrics = extract_turn_traceability(record)
    assert metrics.citations_leaked is None
    assert metrics.citation_validity_rate is None


def test_citation_validity_falls_back_to_rendered_citations_when_offered_absent() -> None:
    """A record captured before the probe carried offered_citations still gets a
    (narrower, documented) validity check over the persisted/used citations."""
    record = _record()
    del record["offered_citations"]
    record["citations"] = [
        {"id": 1, "file_uuid": "file-a", "snippet": "x"},
        {"id": 2, "file_uuid": "file-outside-scope", "snippet": "y"},
    ]
    record["app_answer"] = "Mentioned in [1] and also [2]."
    metrics = extract_turn_traceability(record)
    assert metrics.citations_total == 2
    assert metrics.citations_leaked == 1


# ---------------------------------------------------------------------------
# prompt_membership — chunks_used vs offered citation count (issue #384)
# ---------------------------------------------------------------------------


def test_prompt_membership_must_fire_on_mismatch() -> None:
    """A budget or SSE-capture regression: 3 excerpts reached the prompt but only
    2 were offered as citations."""
    record = _record(chunks_used=3, offered_citations=[{"id": 1, "file_uuid": "file-a"}])
    metrics = extract_turn_traceability(record)
    assert metrics.offered_citations_count == 1
    assert metrics.chunks_used == 3
    assert metrics.prompt_membership_matches is False


def test_prompt_membership_must_stay_clean_when_counts_match() -> None:
    metrics = extract_turn_traceability(_record())
    assert metrics.offered_citations_count == metrics.chunks_used == 2
    assert metrics.prompt_membership_matches is True


def test_prompt_membership_is_none_when_offered_citations_never_captured() -> None:
    record = _record()
    del record["offered_citations"]
    metrics = extract_turn_traceability(record)
    assert metrics.offered_citations_count is None
    assert metrics.prompt_membership_matches is None


def test_prompt_membership_is_none_when_chunks_used_missing() -> None:
    record = _record(msg_metadata={})
    del record["chunks_used"]
    metrics = extract_turn_traceability(record)
    assert metrics.chunks_used is None
    assert metrics.prompt_membership_matches is None


# ---------------------------------------------------------------------------
# quote_fidelity — a quoted span absent from its cited chunk
# ---------------------------------------------------------------------------


def test_quote_fidelity_must_fire_on_an_unsupported_quote() -> None:
    record = _record(
        app_answer='The lead engineer said "we should cancel the launch"[1].',
        citations=[{"id": 1, "file_uuid": "file-a", "snippet": "totally unrelated content"}],
        offered_citations=[{"id": 1, "file_uuid": "file-a"}],
        chunks_used=1,
    )
    metrics = extract_turn_traceability(record)
    assert metrics.quotes_total == 1
    assert metrics.quotes_unsupported == 1
    assert metrics.quote_fidelity == 0.0


def test_quote_fidelity_must_stay_clean_when_the_quote_is_supported() -> None:
    metrics = extract_turn_traceability(_record())
    assert metrics.quotes_total == 1
    assert metrics.quotes_unsupported == 0
    assert metrics.quote_fidelity == 1.0


def test_quote_fidelity_is_none_when_the_answer_makes_no_quoted_claims() -> None:
    record = _record(app_answer="The team discussed feedback [2] without quoting anyone.")
    metrics = extract_turn_traceability(record)
    assert metrics.quotes_total == 0
    assert metrics.quote_fidelity is None


def test_quote_fidelity_normalises_whitespace_and_case() -> None:
    record = _record(
        app_answer='They said "Ship   ON Friday"[1].',
        citations=[{"id": 1, "file_uuid": "file-a", "snippet": "we plan to ship on friday"}],
        offered_citations=[{"id": 1, "file_uuid": "file-a"}],
        chunks_used=1,
    )
    metrics = extract_turn_traceability(record)
    assert metrics.quotes_unsupported == 0


def test_quote_fidelity_tolerates_ami_qmsum_space_before_punctuation() -> None:
    """Issue #976: AMI/QMSum's raw tokenization puts a space before punctuation
    (``"speech recognition , Channel one , channel four , yeah ."``). A model that
    quotes the same material re-punctuates naturally (no space before the comma/
    period), and that must still be scored as a faithful quote — this is the
    documented must-fire false-negative case from the issue."""
    record = _record(
        app_answer=('They said "speech recognition, Channel one, channel four, yeah."[1].'),
        citations=[
            {
                "id": 1,
                "file_uuid": "file-a",
                "snippet": "speech recognition , Channel one , channel four , yeah .",
            }
        ],
        offered_citations=[{"id": 1, "file_uuid": "file-a"}],
        chunks_used=1,
    )
    metrics = extract_turn_traceability(record)
    assert metrics.quotes_total == 1
    assert metrics.quotes_unsupported == 0
    assert metrics.quote_fidelity == 1.0


def test_quote_fidelity_second_ami_qmsum_example_from_the_issue() -> None:
    """The issue's second worked example: 'No, that not now' quoted against a
    snippet tokenized as 'No , that not now ,'."""
    record = _record(
        app_answer='The speaker replied "No, that not now"[1].',
        citations=[{"id": 1, "file_uuid": "file-a", "snippet": "No , that not now ,"}],
        offered_citations=[{"id": 1, "file_uuid": "file-a"}],
        chunks_used=1,
    )
    metrics = extract_turn_traceability(record)
    assert metrics.quotes_unsupported == 0


def test_quote_fidelity_still_fails_a_genuinely_different_quote_despite_the_tolerance() -> None:
    """Must-stay-clean control for the #976 fix: the punctuation-spacing tolerance
    must not loosen the check enough to pass a quote whose WORDS differ from the
    snippet, even when the snippet uses AMI/QMSum-style space-before-punctuation."""
    record = _record(
        app_answer='They said "we should cancel the launch , Channel one ."[1].',
        citations=[
            {
                "id": 1,
                "file_uuid": "file-a",
                "snippet": "speech recognition , Channel one , channel four , yeah .",
            }
        ],
        offered_citations=[{"id": 1, "file_uuid": "file-a"}],
        chunks_used=1,
    )
    metrics = extract_turn_traceability(record)
    assert metrics.quotes_total == 1
    assert metrics.quotes_unsupported == 1
    assert metrics.quote_fidelity == 0.0


def test_quote_fidelity_ignores_a_quote_pointed_at_a_dangling_marker() -> None:
    """A quote cited against a marker with no rendered citation has no snippet to
    check against, so it counts as unsupported rather than being silently skipped."""
    record = _record(
        app_answer='They said "this never happened"[9].',
        citations=[{"id": 1, "file_uuid": "file-a", "snippet": "unrelated"}],
        offered_citations=[{"id": 1, "file_uuid": "file-a"}],
        chunks_used=1,
    )
    metrics = extract_turn_traceability(record)
    assert metrics.quotes_total == 1
    assert metrics.quotes_unsupported == 1


# ---------------------------------------------------------------------------
# quote_fidelity_tolerant — #532 follow-up SECONDARY metric (Unit U6).
# The PRIMARY quote_fidelity above must stay unaffected by any test here.
# ---------------------------------------------------------------------------


def test_tolerant_must_fire_on_a_markdown_escaped_quote_the_strict_metric_misses() -> None:
    """Unit U6a must-fire case from the design plan: the model's own markdown
    escaping (``L\\_C\\_D\\_``) is not a change in content. The PRIMARY strict
    metric must still fail it (unchanged behaviour); the tolerant one must not."""
    record = _record(
        app_answer='They said "dump the L\\_C\\_D\\_ screen"[1].',
        citations=[{"id": 1, "file_uuid": "file-a", "snippet": "you dump the L_C_D_ screen first"}],
        offered_citations=[{"id": 1, "file_uuid": "file-a"}],
        chunks_used=1,
    )
    metrics = extract_turn_traceability(record)
    assert metrics.quotes_unsupported == 1, "the PRIMARY metric is unaffected by U6"
    assert metrics.quote_fidelity == 0.0
    assert metrics.quotes_unsupported_tolerant == 0
    assert metrics.quote_fidelity_tolerant == 1.0


def test_tolerant_must_fire_on_an_ellipsis_elided_quote_with_fragments_in_order() -> None:
    """Unit U6b must-fire case: fragments split by an ellipsis, present IN ORDER
    in the cited snippet."""
    record = _record(
        app_answer='They said "big buttons... that is easier to use than"[1].',
        citations=[
            {
                "id": 1,
                "file_uuid": "file-a",
                "snippet": "we want big buttons because that is easier to use than tiny icons",
            }
        ],
        offered_citations=[{"id": 1, "file_uuid": "file-a"}],
        chunks_used=1,
    )
    metrics = extract_turn_traceability(record)
    assert metrics.quotes_unsupported == 1, "the PRIMARY metric does not elide ellipses"
    assert metrics.quotes_unsupported_tolerant == 0
    assert metrics.quote_fidelity_tolerant == 1.0


def test_tolerant_must_stay_clean_when_ellipsis_fragments_are_out_of_order() -> None:
    """Must-stay-clean control, the real multi-002 quote from the design plan:
    fragments exist in the snippet but in the WRONG order — never supported,
    tolerant or not. This is what keeps U6b a formatting tolerance, not a
    content one."""
    record = _record(
        app_answer='They said "… going to want... to do"[1].',
        citations=[{"id": 1, "file_uuid": "file-a", "snippet": "going to... want it to do most"}],
        offered_citations=[{"id": 1, "file_uuid": "file-a"}],
        chunks_used=1,
    )
    metrics = extract_turn_traceability(record)
    assert metrics.quotes_unsupported == 1
    assert metrics.quotes_unsupported_tolerant == 1
    assert metrics.quote_fidelity_tolerant == 0.0


def test_tolerant_must_stay_clean_when_a_fragment_is_simply_absent() -> None:
    record = _record(
        app_answer='They said "foo... bar"[1].',
        citations=[{"id": 1, "file_uuid": "file-a", "snippet": "foo but never the other word"}],
        offered_citations=[{"id": 1, "file_uuid": "file-a"}],
        chunks_used=1,
    )
    metrics = extract_turn_traceability(record)
    assert metrics.quotes_unsupported_tolerant == 1
    assert metrics.quote_fidelity_tolerant == 0.0


def test_tolerant_must_stay_clean_when_fragments_split_across_two_citations() -> None:
    """A quote's fragments existing only when pooled across TWO different
    citations must not be scored supported — each fragment is checked only
    against the ONE cited snippet, never a union of snippets."""
    record = _record(
        app_answer='They said "foo... bar"[1].',
        citations=[
            {"id": 1, "file_uuid": "file-a", "snippet": "foo appears here only"},
            {"id": 2, "file_uuid": "file-b", "snippet": "bar appears here only"},
        ],
        offered_citations=[{"id": 1, "file_uuid": "file-a"}, {"id": 2, "file_uuid": "file-b"}],
        chunks_used=2,
    )
    metrics = extract_turn_traceability(record)
    assert metrics.quotes_unsupported_tolerant == 1
    assert metrics.quote_fidelity_tolerant == 0.0


def test_tolerant_is_still_a_genuinely_faithful_check_for_a_different_quote() -> None:
    """Must-stay-clean: an outright fabricated quote (no ellipsis, no markdown
    escapes — just different words) must still fail under the tolerant metric."""
    record = _record(
        app_answer='They said "we should cancel the launch"[1].',
        citations=[{"id": 1, "file_uuid": "file-a", "snippet": "totally unrelated content"}],
        offered_citations=[{"id": 1, "file_uuid": "file-a"}],
        chunks_used=1,
    )
    metrics = extract_turn_traceability(record)
    assert metrics.quotes_unsupported_tolerant == 1
    assert metrics.quote_fidelity_tolerant == 0.0


def test_tolerant_and_strict_share_the_same_quotes_total() -> None:
    """Same total as the primary metric (same regex, same answer) — only
    which quotes are found unsupported can differ, per the module docstring."""
    record = _record()  # the default fixture's one supported, non-elided quote
    metrics = extract_turn_traceability(record)
    assert metrics.quotes_total == 1
    # Deliberately not asserting quotes_unsupported_tolerant's VALUE here beyond
    # "same total" — the shared-fixture default quote is already covered by
    # test_quote_fidelity_must_stay_clean_when_the_quote_is_supported.


def test_tolerant_is_none_when_the_answer_makes_no_quoted_claims() -> None:
    record = _record(app_answer="The team discussed feedback [2] without quoting anyone.")
    metrics = extract_turn_traceability(record)
    assert metrics.quote_fidelity_tolerant is None


# ---------------------------------------------------------------------------
# extract_turn_traceability — required fields
# ---------------------------------------------------------------------------


def test_extract_turn_traceability_missing_label_raises() -> None:
    record = _record()
    del record["label"]
    with pytest.raises(KeyError):
        extract_turn_traceability(record)


# ---------------------------------------------------------------------------
# build_traceability_rows / summarize_traceability_rows
# ---------------------------------------------------------------------------


def test_build_traceability_rows_sorted_by_query_id() -> None:
    records = [_record(label="zzz-last"), _record(label="aaa-first")]
    rows = build_traceability_rows(records)
    assert [row["query_id"] for row in rows] == ["aaa-first", "zzz-last"]


def test_summarize_traceability_rows_reports_mean_and_min_over_measured_subset() -> None:
    """A corpus mean must not hide the one turn that leaked scope — min is reported
    alongside mean for every ratio field."""
    rows = build_traceability_rows(
        [
            _record(label="perfect"),  # default scope covers both offered citations
            _record(
                label="leaked",
                scope_file_uuids=["file-a"],
                offered_citations=[
                    {"id": 1, "file_uuid": "file-a"},
                    {"id": 2, "file_uuid": "file-outside-scope"},
                ],
            ),
        ]
    )
    summary = summarize_traceability_rows(rows)
    entry = summary["single_specific"]["citation_validity_rate"]
    assert entry["coverage"] == 2
    assert entry["mean"] == pytest.approx(0.75)
    assert entry["min"] == 0.5


def test_summarize_traceability_rows_omits_stats_when_nothing_measured() -> None:
    """A category whose rows all have empty scope has nothing to average for
    citation_validity_rate — must report coverage 0, never a fabricated value."""
    rows = build_traceability_rows([_record(label="x", scope_file_uuids=[])])
    summary = summarize_traceability_rows(rows)
    entry = summary["single_specific"]["citation_validity_rate"]
    assert entry["coverage"] == 0
    assert "mean" not in entry
    assert "min" not in entry


def test_summarize_traceability_rows_reports_prompt_membership_rate() -> None:
    rows = build_traceability_rows(
        [
            _record(label="match"),
            _record(label="mismatch", offered_citations=[{"id": 1, "file_uuid": "file-a"}]),
        ]
    )
    summary = summarize_traceability_rows(rows)
    entry = summary["single_specific"]["prompt_membership_matches"]
    assert entry["coverage"] == 2
    assert entry["rate"] == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# assert_no_prose — reused guard, must-fire + must-stay-clean over THIS module's
# artifact shape
# ---------------------------------------------------------------------------


def test_build_traceability_results_clean_on_real_output() -> None:
    results = build_traceability_results(
        run_name="test-run",
        target={"host": "localhost", "port": 5274},
        records=[_record(label="a"), _record(label="b")],
    )
    assert results["schema_version"] == 1
    assert "single_specific" in results["summary"]
    assert "Traceability, not correctness" in results["scope_note"]


def test_build_traceability_results_raises_on_a_note_that_smuggles_prose() -> None:
    with pytest.raises(ProseLeakError):
        build_traceability_results(
            run_name="test-run",
            target={"host": "localhost", "port": 5274},
            records=[_record()],
            # Off-contract on purpose: a dict where a note string belongs must be refused.
            notes=cast(list[str], [{"app_answer": "smuggled via notes"}]),
        )


def test_build_traceability_results_never_contains_forbidden_keys_at_any_depth() -> None:
    """A walk that visits nothing would pass having checked nothing — the exact
    failure mode this guard exists to catch, just relocated into the guard itself.
    So the walk counts every key it actually checks and that count is asserted
    non-zero BEFORE the per-key assertions are trusted, not left implicit in the
    loop running at all."""
    results = build_traceability_results(
        run_name="test-run",
        target={"host": "localhost", "port": 5274},
        records=[_record(label="a"), _record(label="b", error="TimeoutError: slow")],
    )

    keys_checked = 0

    def _walk(node: object) -> None:
        nonlocal keys_checked
        if isinstance(node, dict):
            for key, value in node.items():
                keys_checked += 1
                assert key not in probe_metrics.FORBIDDEN_KEYS
                _walk(value)
        elif isinstance(node, (list, tuple)):
            for item in node:
                _walk(item)

    _walk(results)
    # The real artifact nests rows + a per-category summary inside the top-level
    # dict, so a genuine walk checks dozens of keys, not merely a nonzero one.
    assert keys_checked > 20, "the walk found almost nothing to check — verifies nothing"


# ---------------------------------------------------------------------------
# snippet truncation + per-cap quote_fidelity (issue #832)
# ---------------------------------------------------------------------------


def test_quote_fidelity_at_240_matches_the_pooled_metric_when_nothing_exceeds_240() -> None:
    """Identity control: no snippet in the default fixture exceeds 240 chars, so
    re-truncating to 240 changes nothing."""
    metrics = extract_turn_traceability(_record())
    assert metrics.quote_fidelity_at_240 == metrics.quote_fidelity


def test_quote_fidelity_at_240_differs_when_a_snippet_exceeds_240() -> None:
    """Must-fire: a quote that lives past the 240-char mark is supported against
    the full snippet and unsupported once that snippet is re-truncated to 240."""
    filler = "filler word " * 40  # 480 chars, well past the 240-char cap
    quote_target = "the actual quoted material"
    snippet = filler + quote_target
    assert len(snippet) > 240

    record = _record(
        app_answer=f'They said "{quote_target}"[1].',
        citations=[{"id": 1, "file_uuid": "file-a", "snippet": snippet}],
        offered_citations=[{"id": 1, "file_uuid": "file-a"}],
        chunks_used=1,
    )
    metrics = extract_turn_traceability(record)

    assert metrics.quote_fidelity == 1.0
    assert metrics.quote_fidelity_at_240 == 0.0
    assert metrics.quote_fidelity_at_240 != metrics.quote_fidelity


def test_the_truncated_and_complete_cohorts_sum_to_the_pooled_total() -> None:
    """One citation with a known-truncated snippet, one with a known-complete one —
    the two cohorts must add back up to the pooled quote_fidelity counts."""
    record = _record(
        app_answer='One point "alpha claim only"[1] and another "beta claim here"[2].',
        citations=[
            {
                "id": 1,
                "file_uuid": "file-a",
                "snippet": "alpha claim only",
                "content_chars": 500,  # > len(snippet) => truncated
            },
            {
                "id": 2,
                "file_uuid": "file-b",
                "snippet": "beta claim here",
                "content_chars": 10,  # <= len(snippet) => complete
            },
        ],
        offered_citations=[
            {"id": 1, "file_uuid": "file-a"},
            {"id": 2, "file_uuid": "file-b"},
        ],
        chunks_used=2,
    )
    metrics = extract_turn_traceability(record)

    assert metrics.quotes_truncated_total == 1
    assert metrics.quotes_complete_total == 1
    assert metrics.quotes_total == metrics.quotes_truncated_total + metrics.quotes_complete_total
    assert (
        metrics.quotes_unsupported
        == metrics.quotes_truncated_unsupported + metrics.quotes_complete_unsupported
    )


def test_a_record_with_no_content_chars_reports_none_not_zero() -> None:
    """A record simulating a pre-#832 probe row: no citation carries content_chars,
    and no snippet ends in the ellipsis. Truncation is UNKNOWN, not "0% truncated"."""
    record = _record()  # default citations carry neither signal
    metrics = extract_turn_traceability(record)
    assert metrics.citations_truncated == 0
    assert metrics.snippet_truncation_rate is None


def test_the_new_fields_pass_the_no_prose_check() -> None:
    """The #832 fields are counts/rates, never text — confirm the artifact still
    clears assert_no_prose, and that the fields actually appear (a check over an
    empty payload would prove nothing)."""
    results = build_traceability_results(
        run_name="test-run",
        target={"host": "localhost", "port": 5274},
        records=[_record(label="a")],
    )
    assert_no_prose(results)

    row = results["rows"][0]
    for key in (
        "citations_truncated",
        "snippet_truncation_rate",
        "quotes_truncated_total",
        "quotes_truncated_unsupported",
        "quote_fidelity_truncated",
        "quotes_complete_total",
        "quotes_complete_unsupported",
        "quote_fidelity_complete",
        "quotes_unsupported_at_240",
        "quote_fidelity_at_240",
        "quotes_unsupported_tolerant",
        "quote_fidelity_tolerant",
    ):
        assert key in row


# ---------------------------------------------------------------------------
# render_traceability_table
# ---------------------------------------------------------------------------


def test_render_traceability_table_contains_every_row() -> None:
    rows = build_traceability_rows([_record(label="x")])
    table = render_traceability_table(rows)
    assert "x" in table
    assert "single_specific" in table
    header_line = table.splitlines()[0]
    for forbidden in ("snippet", "answer", "question", "reference_answer"):
        assert forbidden not in header_line


def test_render_traceability_table_renders_none_as_not_applicable() -> None:
    rows = build_traceability_rows([_record(label="x", app_answer="no markers here at all")])
    table = render_traceability_table(rows)
    assert "n/a" in table


# ---------------------------------------------------------------------------
# TurnTraceability.as_json — field shape
# ---------------------------------------------------------------------------


def test_turn_traceability_as_json_field_shape() -> None:
    metrics = TurnTraceability(
        query_id="q1",
        category="single_specific",
        markers_total=2,
        markers_dangling=0,
        citation_resolution_rate=1.0,
        citations_total=2,
        citations_leaked=0,
        citation_validity_rate=1.0,
        chunks_used=2,
        offered_citations_count=2,
        prompt_membership_matches=True,
        quotes_total=1,
        quotes_unsupported=0,
        quote_fidelity=1.0,
        citations_truncated=0,
        snippet_truncation_rate=None,
        quotes_truncated_total=0,
        quotes_truncated_unsupported=0,
        quote_fidelity_truncated=None,
        quotes_complete_total=1,
        quotes_complete_unsupported=0,
        quote_fidelity_complete=1.0,
        quotes_unsupported_at_240=0,
        quote_fidelity_at_240=1.0,
        quotes_unsupported_tolerant=0,
        quote_fidelity_tolerant=1.0,
    )
    payload = metrics.as_json()
    assert set(payload) == {
        "query_id",
        "category",
        "markers_total",
        "markers_dangling",
        "citation_resolution_rate",
        "citations_total",
        "citations_leaked",
        "citation_validity_rate",
        "chunks_used",
        "offered_citations_count",
        "prompt_membership_matches",
        "quotes_total",
        "quotes_unsupported",
        "quote_fidelity",
        "citations_truncated",
        "snippet_truncation_rate",
        "quotes_truncated_total",
        "quotes_truncated_unsupported",
        "quote_fidelity_truncated",
        "quotes_complete_total",
        "quotes_complete_unsupported",
        "quote_fidelity_complete",
        "quotes_unsupported_at_240",
        "quote_fidelity_at_240",
        "quotes_unsupported_tolerant",
        "quote_fidelity_tolerant",
    }
