r"""Deterministic traceability metrics for a live chat-RAG probe turn (task #11 / GH #463).

The user's own framing for what an evaluation must report: **representation, accuracy,
correctness — with traceability to the data.** Of those, this module builds exactly one
column, split out because it is the one that is measurable TODAY without a judge:

| property | measurable now? | where |
|---|---|---|
| representation (did the answer draw on the whole scope?) | yes, deterministic | ``chat_instrumentation.extract_scope_coverage``, ``mapreduce/coverage.py`` |
| **traceability** (does every citation resolve to a real, in-scope chunk that was actually in the prompt?) | yes, deterministic | **this module** |
| correctness / accuracy (does the answer match the human reference?) | **no** — needs an LLM judge, and the judge is not calibrated (GH #518) | not built here, deliberately |

**This module never scores whether an answer is right.** It scores whether the answer's
*citation apparatus* is honest: every ``[n]`` marker points somewhere real, everything the
turn points the reader at is inside the scope they asked for, the citations rendered match
what the model was actually given, and a quoted claim is not a fabricated quote. A model can
pass every measure here and still be wrong about the facts — that is why this stays
"traceability", never "accuracy" or "groundedness".

Four measures, each answering a narrower question than "is this answer grounded", built from
one raw probe record (``scripts/bench/probe_chat_rag.py``'s ``Result``/``result_to_record`` shape,
same as :mod:`tests.eval.harness.probe_metrics`):

1. **``citation_resolution``** — every ``[n]`` marker in the answer must resolve to a
   citation the turn actually rendered. A marker that resolves to nothing is a DANGLING
   reference: the reader clicks a source number that names nothing. Computed from
   ``record["app_answer"]`` (regex over the literal markers) against the ``id`` field of
   ``record["citations"]`` — the PERSISTED citations, which ``citations.extract_used_citations``
   already builds by intersecting the answer's markers with the offered set. That intersection
   is exactly the set this check needs: a marker is "resolved" iff it produced an entry in
   ``citations``, so checking against ``citations`` ids is equivalent to checking against the
   full offered set for this specific question, with no probe change required.
2. **``citation_validity``** — every citation the turn renders must name a file inside the
   conversation's resolved scope (``record["scope_file_uuids"]``). A citation whose file sits
   outside scope is a LEAK: retrieval reached past the boundary the user set, not a formatting
   slip. Checked against ``record["offered_citations"]`` when the probe captured it (the full
   ``sources`` SSE frame, stripped to ``id``/``file_uuid`` — see
   ``scripts/bench/chat_probe/conversation.py::_offered_citation_refs``), because that is everything the model
   was shown, not only what the answer went on to cite. Records captured before that field
   existed fall back to ``record["citations"]`` (the rendered/used subset) — a real but narrower
   check, since a leaked-but-uncited excerpt still reached the model and just never produced a
   citation. "Exists in the index" is NOT independently re-verified here: a citation can only
   name an excerpt id assigned to a chunk that was actually retrieved
   (``citations.build_citation``), so that half is already guaranteed by construction, not by a
   second lookup this module would need a live index to perform.
3. **``prompt_membership``** — the issue #384 invariant, per turn instead of only in a unit
   test: ``chunks_used`` (``msg_metadata``) must equal the number of citations OFFERED in the
   ``sources`` SSE frame (``test_chat_sources_frame.py``'s
   ``len(offered_citations) == chunks_used`` pin). Requires
   ``scripts/bench/probe_chat_rag.py`` to have captured that frame — a record from before that change
   reports ``None`` here, never a fabricated match.
4. **``quote_fidelity``** — of the answer's ``[n]`` markers that are IMMEDIATELY preceded by a
   quoted span (``"...text..."[n]``), what fraction of those quotes appear, verbatim
   (casefolded, whitespace-collapsed, and tolerant of a space before punctuation — see
   ``_normalise``/``_PRE_PUNCTUATION_SPACE_RE``, issue #976), in the CITED citation's
   ``snippet``. Reported as
   ``quote_fidelity``, never as "groundedness" — an unquoted claim is not measured by this at
   all (most of an answer is unquoted prose, and none of it is checked here). This is a proxy
   for one narrow failure mode (a fabricated quotation attributed to a real citation), not a
   substitute for a correctness judge.

   ⚠️ **Space-before-punctuation tolerance (issue #976).** AMI/QMSum's raw transcript
   tokenization convention puts a space before punctuation (``"recognition , Channel"``
   rather than natural English ``"recognition, Channel"``); an LLM that quotes verbatim text
   naturally re-punctuates it, which false-negatived a genuinely faithful quote against that
   corpus. ``_normalise`` now strips a space immediately preceding ``,.;:!?`` on BOTH sides of
   the comparison before the substring check. This is a spacing normalisation only — it
   cannot make two quotes that differ in wording compare equal, so it does not loosen the
   check's ability to catch a genuinely fabricated quote.

   ⚠️ **The "cut mid-quote" theory is retired — it was measured and found false (issue #832).**
   A probe run found 0 of 69 failing quotes were cut by the ~240-char snippet boundary
   (``citations.SNIPPET_CHARS``); the longest quote in the corpus was 138 chars. The real defect
   was a **fixed-prefix window** with no relationship to where in the excerpt a quote actually
   lived, and it hit the digest plane hardest: a digest section is bounded at ingest to more
   words than 240 chars can ever hold, so **100% (113/113)** of digest citations were truncated
   by construction, vs 31% of chunk citations. Citations now use different caps per kind
   (``citations.DIGEST_SNIPPET_CHARS`` / ``OVERVIEW_SNIPPET_CHARS`` for a digest/overview
   citation; ``SNIPPET_CHARS`` — still 240, deliberately unchanged — for an ordinary chunk). The
   fields below (``citations_truncated``, ``quote_fidelity_truncated``/``_complete``,
   ``quote_fidelity_at_240``) exist to keep measuring this per-cap rather than assuming a single
   fixed number describes every citation kind.

   ⚠️ **``quote_fidelity`` (above) stays the PRIMARY reported number, unchanged, and it must never
   be silently replaced (#532 follow-up, decided).** ``quote_fidelity_tolerant`` /
   ``quotes_unsupported_tolerant`` are a SECONDARY, side column — computed with two additional
   normalisations the plain metric does NOT apply: (a) stripping a markdown escape backslash
   before ``_*`` `` [ ] ( ) # + - . ! `` on the quote side (the model's own markdown rendering,
   e.g. ``L\_C\_D\_``, is not a change in content — unambiguous, always applied here) and (b)
   ellipsis elision — a quote split on ``...``/``…`` is supported when every fragment (edge
   punctuation trimmed) occurs, casefolded, **in order and non-overlapping**, within the SAME
   cited snippet. (b) loosens a veto metric and was the disputed half — a quote whose fragments
   are out of order, or split across two different citations, still fails. Report both columns
   side by side; never quote the tolerant number alone as "quote fidelity".

Every extractor below reads ``app_answer`` / a citation's ``snippet`` PURELY internally, to
compute a count or a ratio — the text itself is never assigned to an output field.
:func:`tests.eval.harness.probe_metrics.assert_no_prose` (re-used, not re-implemented) is the
second, independent guard: it walks the assembled artifact and refuses to serialise it if any
forbidden key appears anywhere, so a future field added by copy-paste still cannot leak text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from tests.eval.harness.probe_metrics import assert_no_prose
from tests.eval.harness.report import dumps as _dumps_canonical

__all__ = [
    "TurnTraceability",
    "assert_no_prose",
    "build_traceability_results",
    "build_traceability_rows",
    "dumps",
    "extract_turn_traceability",
    "render_traceability_table",
    "summarize_traceability_rows",
]

#: Same convention as ``app/services/chat/citations.py``'s ``_CITATION_RE`` — a bare
#: ``[n]`` marker, 1-3 digits. Kept as its own compiled pattern rather than importing the
#: app module, so this eval-only package never depends on ``app.*`` at import time.
_CITATION_RE = re.compile(r"\[(\d{1,3})\]")

#: A double-quoted span immediately followed by a citation marker, e.g.
#: ``"we should ship friday"[3]``. The 3-character floor drops trivial/empty quotes
#: (``""[1]``) that would otherwise vacuously "match" any snippet via substring
#: containment.
_QUOTED_CITATION_RE = re.compile(r'"([^"]{3,})"\s*\[(\d{1,3})\]')

_WHITESPACE_RE = re.compile(r"\s+")

#: AMI/QMSum's raw transcript tokenization puts a space BEFORE punctuation
#: (``"recognition , Channel"`` rather than natural English ``"recognition, Channel"``).
#: An LLM that quotes verbatim text naturally re-punctuates while doing so, which defeated
#: the substring-containment check below on a faithful quote (issue #976). Collapsing
#: ``<space><punct>`` to just ``<punct>`` — after whitespace has already been collapsed to
#: single spaces — makes both tokenization conventions compare equal, on both sides of the
#: comparison (this is applied to the model's quote AND the citation's snippet alike).
#: Scoped to the punctuation marks actually seen in this corpus (``,.;:!?``) rather than a
#: broader "any space before any symbol" rule, so it stays a spacing fix, never a content
#: fix: it cannot make two quotes with different WORDS compare equal, only ones that differ
#: solely in whether a delimiter is glued to the token before it. Contractions (``don't``),
#: quotation marks (excluded from the captured group by construction — see
#: ``_QUOTED_CITATION_RE``), and multi-mark runs (``". . ."`` -> ``"..."``, applied by
#: ``re.sub`` scanning left to right) are all unaffected or handled by the same single rule.
_PRE_PUNCTUATION_SPACE_RE = re.compile(r"\s+([,.;:!?])")


def _normalise(text: str) -> str:
    """Casefold, collapse whitespace, and drop a space immediately before punctuation —
    the same tolerance ``answers.normalise_name`` applies to a name, plus the
    AMI/QMSum tokenization tolerance documented at :data:`_PRE_PUNCTUATION_SPACE_RE`
    (issue #976), used here for quote comparison."""
    collapsed = _WHITESPACE_RE.sub(" ", text).strip().casefold()
    return _PRE_PUNCTUATION_SPACE_RE.sub(r"\1", collapsed)


def _rate(total: int, bad: int) -> float | None:
    """``(total - bad) / total``, or ``None`` when there was nothing to measure.

    ``total <= 0`` means no opportunity for this check to apply this turn — reporting
    a rate of 0.0 or 1.0 would read as a measurement that never happened (the same
    "absent is not zero" rule ``chat_instrumentation`` and ``probe_metrics.coverage_ratio``
    already follow).
    """
    if total <= 0:
        return None
    return (total - bad) / total


def _citation_resolution_counts(answer: str, citations: list[dict[str, Any]]) -> tuple[int, int]:
    """``(markers_total, markers_dangling)`` — every ``[n]`` occurrence in ``answer``,
    and how many do not match a rendered citation's ``id``."""
    citation_ids = {
        int(citation["id"])
        for citation in citations
        if isinstance(citation, dict) and "id" in citation
    }
    markers = [int(match.group(1)) for match in _CITATION_RE.finditer(answer)]
    dangling = sum(1 for marker in markers if marker not in citation_ids)
    return len(markers), dangling


def _citation_validity_source(record: dict[str, Any]) -> list[dict[str, Any]]:
    """The citations to scope-check: the full OFFERED set when the probe captured it,
    else the narrower rendered/used set. See the module docstring, measure 2."""
    offered = record.get("offered_citations")
    if offered is not None:
        return list(offered)
    return list(record.get("citations") or [])


def _citation_validity_counts(
    citations: list[dict[str, Any]], scope_file_uuids: list[str]
) -> tuple[int, int | None]:
    """``(citations_total, citations_leaked)``.

    ``citations_leaked`` is ``None`` when the scope itself is empty/unresolved (0 files)
    — a leak cannot be distinguished from "no scope was set", the same ambiguity
    :func:`tests.eval.harness.probe_metrics.coverage_ratio` refuses to resolve as a
    measured zero.
    """
    total = len(citations)
    scope = {str(uuid) for uuid in scope_file_uuids}
    if not scope:
        return total, None
    leaked = sum(
        1
        for citation in citations
        if isinstance(citation, dict) and str(citation.get("file_uuid")) not in scope
    )
    return total, leaked


def _quote_fidelity_counts(answer: str, citations: list[dict[str, Any]]) -> tuple[int, int]:
    """``(quotes_total, quotes_unsupported)`` — see module docstring, measure 4.

    Matched against ``record["citations"]`` (never ``offered_citations``, which is
    deliberately stripped down to ``id``/``file_uuid``/``kind``/``content_chars`` and
    carries no ``snippet`` to check a quote against).
    """
    by_id = {
        int(citation["id"]): str(citation.get("snippet") or "")
        for citation in citations
        if isinstance(citation, dict) and "id" in citation
    }
    total = 0
    unsupported = 0
    for match in _QUOTED_CITATION_RE.finditer(answer):
        quote_text, marker_text = match.group(1), match.group(2)
        total += 1
        snippet = by_id.get(int(marker_text))
        if snippet is None or _normalise(quote_text) not in _normalise(snippet):
            unsupported += 1
    return total, unsupported


#: #532 follow-up, Unit U6a. A backslash immediately before a markdown-significant
#: character, stripped on the QUOTE side only before comparison — the model's own
#: markdown rendering (``L\_C\_D\_``) is not a change in content, and a snippet drawn
#: from the transcript never carries the escape in the first place. Unambiguous, so
#: this normalisation is always applied inside the tolerant helpers below — there is
#: no gate on it the way there is on ellipsis elision.
_MARKDOWN_ESCAPE_RE = re.compile(r"\\([_*`\[\]()#+\-.!])")

#: #532 follow-up, Unit U6b. Splits a quote into fragments at an ellipsis — either the
#: literal three-dot form or the single-character ``…``.
_ELLIPSIS_SPLIT_RE = re.compile(r"\.\.\.|…")

#: Edge punctuation/quote characters trimmed off each fragment after the ellipsis
#: split, so `'"big buttons... '` trims to `'big buttons'` before normalising.
_FRAGMENT_EDGE_CHARS = " \t\n\r,.;:!?\"'"


def _normalise_tolerant(text: str) -> str:
    """#532 follow-up (Unit U6a): everything :func:`_normalise` does, plus markdown-escape
    stripping. Used by the SECONDARY tolerant quote-fidelity check only — see the module
    docstring's amendment to measure 4. Never applied to the PRIMARY ``quote_fidelity``.
    """
    return _normalise(_MARKDOWN_ESCAPE_RE.sub(r"\1", text))


def _tolerant_quote_supported(quote_text: str, snippet: str) -> bool:
    """#532 follow-up (Unit U6): the SECONDARY, more tolerant quote-fidelity check.

    Splits ``quote_text`` on an ellipsis (:data:`_ELLIPSIS_SPLIT_RE`) and requires every
    non-empty fragment — edge punctuation trimmed, then :func:`_normalise_tolerant`-d — to
    occur in the SAME ``snippet``, **in order and non-overlapping** (each fragment's search
    starts where the previous one ended). A quote with no ellipsis at all degenerates to one
    fragment, i.e. the same substring check :func:`_quote_fidelity_counts` makes, only with
    the markdown-escape tolerance added.

    Deliberately conservative in three ways that keep this a FORMATTING tolerance, never a
    content one: fragments out of order fail (the real ``multi-002`` quote ``"… going to
    want... to do"`` against a snippet reading ``"going to... want it to do most"`` is exactly
    this — the fragments exist but in the wrong order); an absent fragment fails; and
    fragments spread across what would be two different citations never get compared to the
    wrong one (each call only ever sees the ONE cited snippet).
    """
    fragments = [
        fragment.strip(_FRAGMENT_EDGE_CHARS) for fragment in _ELLIPSIS_SPLIT_RE.split(quote_text)
    ]
    fragments = [fragment for fragment in fragments if fragment]
    if not fragments:
        return False
    norm_snippet = _normalise_tolerant(snippet)
    cursor = 0
    for fragment in fragments:
        norm_fragment = _normalise_tolerant(fragment)
        if not norm_fragment:
            return False
        found_at = norm_snippet.find(norm_fragment, cursor)
        if found_at == -1:
            return False
        cursor = found_at + len(norm_fragment)
    return True


def _quote_fidelity_tolerant_counts(
    answer: str, citations: list[dict[str, Any]]
) -> tuple[int, int]:
    """``(quotes_total, quotes_unsupported)`` — the SECONDARY tolerant metric (Unit U6).

    Same ``quotes_total`` as :func:`_quote_fidelity_counts` (same regex, same answer); only
    which quotes are found unsupported can differ, and only in the direction of FEWER
    unsupported — loosening a formatting artefact can never make a genuinely faithful quote
    start failing.
    """
    by_id = {
        int(citation["id"]): str(citation.get("snippet") or "")
        for citation in citations
        if isinstance(citation, dict) and "id" in citation
    }
    total = 0
    unsupported = 0
    for match in _QUOTED_CITATION_RE.finditer(answer):
        quote_text, marker_text = match.group(1), match.group(2)
        total += 1
        snippet = by_id.get(int(marker_text))
        if snippet is None or not _tolerant_quote_supported(quote_text, snippet):
            unsupported += 1
    return total, unsupported


def _truncation_signal(citation: dict[str, Any]) -> bool | None:
    """Whether one citation's snippet was truncated — ``True``/``False`` when
    knowable, ``None`` when neither signal is available (issue #832).

    Primary signal: ``content_chars`` (the pre-truncation length,
    ``chat/citations.py``'s field of the same name) compared against the actual
    rendered ``snippet`` length — definitive either way. Fallback, for a record
    captured before ``content_chars`` existed: ``snippet`` ending in ``"…"`` is a
    definitive POSITIVE signal (:func:`app.services.chat.citations._snippet`
    appends it if and only if it cut the text). Its ABSENCE is not a reliable
    negative signal on an old record — nothing else there rules out a different
    truncation shape that added no ellipsis — so an old record with no ellipsis
    and no ``content_chars`` reports unknown, not "not truncated".
    """
    content_chars = citation.get("content_chars")
    snippet = str(citation.get("snippet") or "")
    if content_chars is not None:
        return int(content_chars) > len(snippet)
    if snippet.endswith("…"):
        return True
    return None


def _truncation_counts(citations: list[dict[str, Any]]) -> tuple[int, int]:
    """``(citations_measured, citations_truncated)`` over citations with a knowable
    truncation signal — see :func:`_truncation_signal`. A citation with neither
    signal contributes to neither count, rather than being counted as "not
    truncated" by default.
    """
    measured = 0
    truncated = 0
    for citation in citations:
        if not isinstance(citation, dict):
            continue
        signal = _truncation_signal(citation)
        if signal is None:
            continue
        measured += 1
        if signal:
            truncated += 1
    return measured, truncated


def _quote_fidelity_split_counts(
    answer: str, citations: list[dict[str, Any]]
) -> tuple[tuple[int, int], tuple[int, int]]:
    """Split :func:`_quote_fidelity_counts` by whether the CITED citation (not just
    any citation) was truncated — see module docstring, measure 4's #832 amendment.

    Returns ``((truncated_total, truncated_unsupported), (complete_total,
    complete_unsupported))``. A quote whose cited marker is dangling, or whose
    cited citation's truncation status is unknown (:func:`_truncation_signal`
    returns ``None``), lands in NEITHER cohort — it is still counted in the
    pooled ``quotes_total``/``quotes_unsupported`` from :func:`_quote_fidelity_counts`,
    so the two cohorts sum to the pooled total only when every cited citation's
    truncation status is knowable, never assumed to always be so.
    """
    by_id = {
        int(citation["id"]): citation
        for citation in citations
        if isinstance(citation, dict) and "id" in citation
    }
    truncated_total = truncated_unsupported = 0
    complete_total = complete_unsupported = 0
    for match in _QUOTED_CITATION_RE.finditer(answer):
        quote_text, marker_text = match.group(1), match.group(2)
        citation = by_id.get(int(marker_text))
        if citation is None:
            continue
        snippet = str(citation.get("snippet") or "")
        is_unsupported = _normalise(quote_text) not in _normalise(snippet)
        signal = _truncation_signal(citation)
        if signal is True:
            truncated_total += 1
            truncated_unsupported += int(is_unsupported)
        elif signal is False:
            complete_total += 1
            complete_unsupported += int(is_unsupported)
        # signal is None: excluded from both cohorts, deliberately.
    return (truncated_total, truncated_unsupported), (complete_total, complete_unsupported)


def _truncate_local(text: str, limit: int) -> str:
    """Prefix-truncate ``text`` at ``limit`` chars, cut on a word boundary — a pure,
    LOCAL re-implementation of ``app.services.chat.citations._snippet``'s truncation
    shape, kept local rather than imported so this eval-only package never depends
    on ``app.*`` at import time (see this module's own import list / the package's
    isolation convention).

    Deliberately the SAME shape as the app function it mirrors: for any pure-prefix
    truncation function ``f``, ``f(f(t, 700), 240) == f(t, 240)`` — re-truncating an
    already-truncated string to a SMALLER limit reproduces truncating the original
    text to that smaller limit directly, because the first pass never removes
    anything before the 240-char mark. That identity is what makes
    ``quote_fidelity_at_240`` a valid, zero-nondeterminism re-score of an existing
    run's citations rather than a new measurement needing its own probe.
    """
    clean = " ".join(text.split())
    if len(clean) <= limit:
        return clean
    cut = clean[:limit]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut + "…"


#: The ordinary chunk-citation snippet cap (``citations.SNIPPET_CHARS``), duplicated
#: here as a plain int rather than imported — see :func:`_truncate_local`'s docstring
#: for why this package never imports ``app.*``.
_CHUNK_SNIPPET_CHARS_CONTROL = 240


def _quote_fidelity_at_240_unsupported(answer: str, citations: list[dict[str, Any]]) -> int:
    """``quotes_unsupported`` re-scored against every snippet re-truncated to
    :data:`_CHUNK_SNIPPET_CHARS_CONTROL` chars locally — see module docstring,
    measure 4's #832 amendment. The total is unchanged from
    :func:`_quote_fidelity_counts` (same regex, same answer), only which quotes
    are found "unsupported" can differ.
    """
    by_id = {
        int(citation["id"]): _truncate_local(
            str(citation.get("snippet") or ""), _CHUNK_SNIPPET_CHARS_CONTROL
        )
        for citation in citations
        if isinstance(citation, dict) and "id" in citation
    }
    unsupported = 0
    for match in _QUOTED_CITATION_RE.finditer(answer):
        quote_text, marker_text = match.group(1), match.group(2)
        snippet = by_id.get(int(marker_text))
        if snippet is None or _normalise(quote_text) not in _normalise(snippet):
            unsupported += 1
    return unsupported


@dataclass(frozen=True)
class TurnTraceability:
    """One chat turn's deterministic traceability record. Every field is a count, a
    ratio, a bool, or ``None`` for "not measured" — never text the app or a human wrote.

    Attributes:
        query_id: The probe's own label for this turn.
        category: The probe's query-shape bucket.
        markers_total: Total ``[n]`` occurrences in the answer (repeats counted).
        markers_dangling: Of those, how many resolve to no rendered citation.
        citation_resolution_rate: See :func:`_rate`; ``None`` when the answer cited
            nothing at all.
        citations_total: Citations checked for scope validity (offered set, or the
            rendered/used fallback — see the module docstring).
        citations_leaked: Of those, how many name a file outside the resolved scope.
            ``None`` when the scope itself is empty/unresolved.
        citation_validity_rate: See :func:`_rate`; ``None`` when ``citations_leaked``
            is ``None`` or there was nothing to check.
        chunks_used: ``msg_metadata.chunks_used``, or ``None`` if unmeasured.
        offered_citations_count: ``len(offered_citations)`` from the ``sources`` SSE
            frame, or ``None`` on a record captured before the probe carried it.
        prompt_membership_matches: ``offered_citations_count == chunks_used`` — the
            issue #384 invariant, or ``None`` when either side is unmeasured.
        quotes_total: ``[n]`` markers immediately preceded by a quoted span.
        quotes_unsupported: Of those, how many quotes are absent from their cited
            citation's snippet.
        quote_fidelity: See :func:`_rate`; ``None`` when the answer made no quoted
            claims. NOT a groundedness score — see the module docstring.
        citations_truncated: Of the rendered citations with a knowable truncation
            signal (:func:`_truncation_signal`), how many were truncated. Never
            counts a citation whose signal is unknown.
        snippet_truncation_rate: ``citations_truncated`` / the number of rendered
            citations with a knowable signal — ``None`` when nothing was
            measurable (issue #832), never a fabricated ``0.0``.
        quotes_truncated_total / quotes_truncated_unsupported / quote_fidelity_truncated:
            ``quote_fidelity`` restricted to quotes whose CITED citation was
            truncated. See :func:`_quote_fidelity_split_counts`.
        quotes_complete_total / quotes_complete_unsupported / quote_fidelity_complete:
            The complementary cohort — quotes whose cited citation was NOT
            truncated. The two cohorts sum to the pooled ``quotes_total``/
            ``quotes_unsupported`` only when every cited citation's truncation
            status is knowable.
        quotes_unsupported_at_240 / quote_fidelity_at_240: The pooled
            ``quote_fidelity`` re-scored with every snippet re-truncated to 240
            chars locally (:func:`_truncate_local`) — a paired, zero-nondeterminism
            control for comparing this run against a future run at a different cap.
        quotes_unsupported_tolerant / quote_fidelity_tolerant: #532 follow-up (Unit U6),
            a SECONDARY column — never the reported number on its own. Same
            ``quotes_total`` as ``quote_fidelity``; ``_tolerant_quote_supported`` adds
            markdown-escape stripping and ellipsis-fragment matching (module docstring's
            amendment to measure 4). Report both columns; the primary ``quote_fidelity``
            above is unaffected by this field's existence.
    """

    query_id: str
    category: str
    markers_total: int
    markers_dangling: int
    citation_resolution_rate: float | None
    citations_total: int
    citations_leaked: int | None
    citation_validity_rate: float | None
    chunks_used: int | None
    offered_citations_count: int | None
    prompt_membership_matches: bool | None
    quotes_total: int
    quotes_unsupported: int
    quote_fidelity: float | None
    citations_truncated: int
    snippet_truncation_rate: float | None
    quotes_truncated_total: int
    quotes_truncated_unsupported: int
    quote_fidelity_truncated: float | None
    quotes_complete_total: int
    quotes_complete_unsupported: int
    quote_fidelity_complete: float | None
    quotes_unsupported_at_240: int
    quote_fidelity_at_240: float | None
    quotes_unsupported_tolerant: int
    quote_fidelity_tolerant: float | None

    def as_json(self) -> dict[str, Any]:
        """JSON-safe, deterministic form. Field order matches the dataclass."""
        return {
            "query_id": self.query_id,
            "category": self.category,
            "markers_total": self.markers_total,
            "markers_dangling": self.markers_dangling,
            "citation_resolution_rate": self.citation_resolution_rate,
            "citations_total": self.citations_total,
            "citations_leaked": self.citations_leaked,
            "citation_validity_rate": self.citation_validity_rate,
            "chunks_used": self.chunks_used,
            "offered_citations_count": self.offered_citations_count,
            "prompt_membership_matches": self.prompt_membership_matches,
            "quotes_total": self.quotes_total,
            "quotes_unsupported": self.quotes_unsupported,
            "quote_fidelity": self.quote_fidelity,
            "citations_truncated": self.citations_truncated,
            "snippet_truncation_rate": self.snippet_truncation_rate,
            "quotes_truncated_total": self.quotes_truncated_total,
            "quotes_truncated_unsupported": self.quotes_truncated_unsupported,
            "quote_fidelity_truncated": self.quote_fidelity_truncated,
            "quotes_complete_total": self.quotes_complete_total,
            "quotes_complete_unsupported": self.quotes_complete_unsupported,
            "quote_fidelity_complete": self.quote_fidelity_complete,
            "quotes_unsupported_at_240": self.quotes_unsupported_at_240,
            "quote_fidelity_at_240": self.quote_fidelity_at_240,
            "quotes_unsupported_tolerant": self.quotes_unsupported_tolerant,
            "quote_fidelity_tolerant": self.quote_fidelity_tolerant,
        }


def extract_turn_traceability(record: dict[str, Any]) -> TurnTraceability:
    """Build one turn's traceability record from a raw probe result.

    Reads ``app_answer`` and a citation's ``snippet`` only to compute counts/ratios —
    neither is ever assigned to an output field. See :class:`TurnTraceability` for what
    every field means.

    Args:
        record: One raw per-question probe result (``scripts/bench/probe_chat_rag.py``'s
            ``result_to_record`` shape).

    Returns:
        This turn's traceability record.

    Raises:
        KeyError: ``record`` is missing ``"label"`` or ``"category"``.
    """
    answer = str(record.get("app_answer") or "")
    rendered_citations = record.get("citations") or []
    scope_file_uuids = record.get("scope_file_uuids") or []

    markers_total, markers_dangling = _citation_resolution_counts(answer, rendered_citations)

    validity_citations = _citation_validity_source(record)
    citations_total, citations_leaked = _citation_validity_counts(
        validity_citations, scope_file_uuids
    )

    chunks_used = record.get("chunks_used")
    offered = record.get("offered_citations")
    offered_citations_count = None if offered is None else len(offered)
    prompt_membership_matches = (
        None
        if offered_citations_count is None or chunks_used is None
        else offered_citations_count == int(chunks_used)
    )

    quotes_total, quotes_unsupported = _quote_fidelity_counts(answer, rendered_citations)

    citations_measured, citations_truncated = _truncation_counts(rendered_citations)
    snippet_truncation_rate = (
        None if citations_measured <= 0 else citations_truncated / citations_measured
    )

    (
        (quotes_truncated_total, quotes_truncated_unsupported),
        (quotes_complete_total, quotes_complete_unsupported),
    ) = _quote_fidelity_split_counts(answer, rendered_citations)

    quotes_unsupported_at_240 = _quote_fidelity_at_240_unsupported(answer, rendered_citations)

    _quotes_total_tolerant, quotes_unsupported_tolerant = _quote_fidelity_tolerant_counts(
        answer, rendered_citations
    )

    return TurnTraceability(
        query_id=str(record["label"]),
        category=str(record["category"]),
        markers_total=markers_total,
        markers_dangling=markers_dangling,
        citation_resolution_rate=_rate(markers_total, markers_dangling),
        citations_total=citations_total,
        citations_leaked=citations_leaked,
        citation_validity_rate=(
            None if citations_leaked is None else _rate(citations_total, citations_leaked)
        ),
        chunks_used=chunks_used,
        offered_citations_count=offered_citations_count,
        prompt_membership_matches=prompt_membership_matches,
        quotes_total=quotes_total,
        quotes_unsupported=quotes_unsupported,
        quote_fidelity=_rate(quotes_total, quotes_unsupported),
        citations_truncated=citations_truncated,
        snippet_truncation_rate=snippet_truncation_rate,
        quotes_truncated_total=quotes_truncated_total,
        quotes_truncated_unsupported=quotes_truncated_unsupported,
        quote_fidelity_truncated=_rate(quotes_truncated_total, quotes_truncated_unsupported),
        quotes_complete_total=quotes_complete_total,
        quotes_complete_unsupported=quotes_complete_unsupported,
        quote_fidelity_complete=_rate(quotes_complete_total, quotes_complete_unsupported),
        quotes_unsupported_at_240=quotes_unsupported_at_240,
        quote_fidelity_at_240=_rate(quotes_total, quotes_unsupported_at_240),
        quotes_unsupported_tolerant=quotes_unsupported_tolerant,
        quote_fidelity_tolerant=_rate(quotes_total, quotes_unsupported_tolerant),
    )


def build_traceability_rows(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One :class:`TurnTraceability` per record, sorted by ``query_id`` — same
    determinism rule as :func:`tests.eval.harness.probe_metrics.build_probe_rows`."""
    rows = [extract_turn_traceability(record) for record in records]
    return [row.as_json() for row in sorted(rows, key=lambda row: row.query_id)]


#: Ratio fields summarised uniformly below — mean AND min, never mean alone (a corpus
#: mean hides the one turn that cited outside scope). ``quote_fidelity_tolerant`` rides
#: alongside the primary ``quote_fidelity`` as a SECONDARY column (#532 follow-up, Unit
#: U6) — both are reported, never one in place of the other.
_RATIO_FIELDS = (
    "citation_resolution_rate",
    "citation_validity_rate",
    "quote_fidelity",
    "quote_fidelity_tolerant",
)


def summarize_traceability_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Per-category rollup: for each ratio field, ``coverage``/``total`` plus, only over
    the MEASURED subset, ``mean`` AND ``min``. ``prompt_membership_matches`` reports a
    boolean ``rate`` instead, following ``chat_instrumentation.summarize_instrumentation``.

    Args:
        rows: :class:`TurnTraceability.as_json` dicts, e.g. from
            :func:`build_traceability_rows`.

    Returns:
        A dict keyed by category. A field with zero measured rows in a category reports
        only ``coverage: 0`` — never a fabricated 0.0/1.0.
    """
    by_category: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_category.setdefault(row["category"], []).append(row)

    summary: dict[str, Any] = {}
    for category in sorted(by_category):
        members = by_category[category]
        entry: dict[str, Any] = {"queries": len(members)}

        for field_name in _RATIO_FIELDS:
            values = [row[field_name] for row in members if row[field_name] is not None]
            field_entry: dict[str, Any] = {"coverage": len(values), "total": len(members)}
            if values:
                field_entry["mean"] = round(sum(values) / len(values), 6)
                field_entry["min"] = min(values)
            entry[field_name] = field_entry

        matches = [
            row["prompt_membership_matches"]
            for row in members
            if row["prompt_membership_matches"] is not None
        ]
        match_entry: dict[str, Any] = {"coverage": len(matches), "total": len(members)}
        if matches:
            match_entry["rate"] = sum(1 for value in matches if value) / len(matches)
        entry["prompt_membership_matches"] = match_entry

        summary[category] = entry
    return summary


def build_traceability_results(
    *,
    run_name: str,
    target: dict[str, Any],
    records: list[dict[str, Any]],
    notes: list[str] | None = None,
) -> dict[str, Any]:
    """The committed, metrics-only traceability artifact. Deterministic by construction.

    Args:
        run_name: A short identifier for this run (e.g. the baseline directory name).
        target: Which stack/model config was probed, structural terms only — see
            :func:`tests.eval.harness.probe_metrics.build_probe_results`.
        records: Raw per-question probe results.
        notes: Free-text notes ABOUT THE MEASUREMENT — never question/answer text.
            Checked by :func:`tests.eval.harness.probe_metrics.assert_no_prose` like
            everything else in the artifact.

    Returns:
        The results document, already validated by ``assert_no_prose``.

    Raises:
        tests.eval.harness.probe_metrics.ProseLeakError: A forbidden field reached the
            artifact.
    """
    rows = build_traceability_rows(records)
    results: dict[str, Any] = {
        "schema_version": 1,
        "run_name": run_name,
        "target": target,
        "licence_note": (
            "Metrics only. No question text, reference answers, app answer prose, or "
            "citation snippets are recorded here — the source text is read internally to "
            "compute counts/ratios and is never assigned to an output field. See the "
            "module docstrings of tests.eval.harness.probe_metrics (issue #72) and "
            "tests.eval.harness.traceability (task #11 / GH #463)."
        ),
        "scope_note": (
            "Traceability, not correctness. citation_resolution / citation_validity / "
            "prompt_membership are structural checks against what the turn rendered and "
            "was offered. quote_fidelity checks only EXPLICITLY QUOTED spans against the "
            "citation's rendered snippet and is not a groundedness or accuracy score — and "
            "it is a function of the snippet cap the citation was built under (240 chars for "
            "an ordinary chunk, wider for a digest/overview citation since #832), so it must "
            "never be quoted in a future report without naming the cap it was measured at. "
            "Whether the answer's claims are actually correct needs an LLM judge, which "
            "is not calibrated yet (GH #518) and is deliberately not reported here."
        ),
        "rows": rows,
        "summary": summarize_traceability_rows(rows),
        "notes": list(notes or []),
    }
    assert_no_prose(results)
    return results


def render_traceability_table(rows: list[dict[str, Any]]) -> str:
    """The per-turn traceability table, as GitHub-flavoured Markdown."""
    header = [
        "query_id",
        "category",
        "citation_resolution",
        "citation_validity",
        "prompt_membership",
        "quote_fidelity",
        "quote_fidelity_tolerant",
    ]
    lines = [
        "| " + " | ".join(header) + " |",
        "|" + "|".join(["---"] * len(header)) + "|",
    ]

    def _ratio(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.4f}"

    def _bool(value: bool | None) -> str:
        return "n/a" if value is None else str(value)

    for row in rows:
        lines.append(
            "| "
            + " | ".join(
                [
                    row["query_id"],
                    row["category"],
                    _ratio(row["citation_resolution_rate"]),
                    _ratio(row["citation_validity_rate"]),
                    _bool(row["prompt_membership_matches"]),
                    _ratio(row["quote_fidelity"]),
                    _ratio(row["quote_fidelity_tolerant"]),
                ]
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def dumps(results: dict[str, Any]) -> str:
    """Canonical JSON: sorted keys, fixed separators, trailing newline. Delegates to
    ``harness.report.dumps`` — one JSON convention across this whole package."""
    return _dumps_canonical(results)
