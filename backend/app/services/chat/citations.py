"""Turn the excerpts offered to the model into citations the UI can link.

Citations are built from OUR structured chunk data, keyed by the excerpt ids we
assigned — never parsed out of model prose beyond the ``[n]`` marker itself. That
is what lets the frontend construct ``/files/{uuid}?t={seconds}`` links safely: the
model can influence *which* citation is shown, never *where* it points.
"""

from __future__ import annotations

import logging
import re
import uuid as uuid_pkg

from app.core.constants.search import DEFAULT_SEARCH_CHUNK_TARGET_WORDS
from app.services.chat.redactor import MaskedChunk
from app.services.ingest_artifacts.sizing import DIGEST_SECTION_MAX_WORDS

logger = logging.getLogger(__name__)

_CITATION_RE = re.compile(r"\[(\d{1,3})\]")

#: Ceiling for an ORDINARY (unexpanded, non-digest) chunk citation. A PREFIX
#: window, not centered or quote-aware — the first ``SNIPPET_CHARS`` characters
#: of the excerpt, cut on a word boundary, so a positional sample of the
#: excerpt is shown, not necessarily a quote-bearing one.
#:
#: **Derivation (issue #913).** 10 chars/word against
#: :data:`~app.core.constants.search.DEFAULT_SEARCH_CHUNK_TARGET_WORDS` — the same
#: per-chunk target :func:`~app.services.search.chunking_service` builds a
#: chunk against (``chunking_service.py``'s accumulate-until-target loop), and
#: the same 10-chars/word estimate :data:`DIGEST_SNIPPET_CHARS` and
#: :data:`OVERVIEW_SNIPPET_CHARS` below already use. This is that method's
#: THIRD ratified application, not a new one — #832 applied it twice
#: (digest, overview) and #526 once (``EXPANDED_SNIPPET_CHARS``); "cover the
#: whole chunk" replaces what used to be a flat, unexplained 240. Derived from the
#: coded default, not the admin's ``search.chunk_target_words``: a constant cannot follow a setting
#: edited at runtime, so a deployment that raises the target keeps this cap.
#:
#: **A TARGET, not a hard ceiling.** ``chunking_service.py`` finalises a chunk
#: when the NEXT sentence would exceed the target (a one-sentence overshoot is
#: normal) and separately merges short same-speaker turns below it — so a real
#: chunk can land on either side of this cap. ``…`` and ``content_chars``
#: remain the honest signal for whatever residue that leaves; this constant is
#: not a claim that truncation is now impossible.
#:
#: **What this does NOT change, corrected from an earlier (wrong) version of
#: this comment.** A citation's ``snippet`` reaches no LLM provider at all —
#: `chat/prompting.py` never reads it, and its only consumers are the SSE
#: ``sources`` frame, the persisted ``citations`` JSONB column,
#: ``chat/export.py``, ``chat/export_redaction.py`` and
#: ``citation_takedown.py``. On a REMOTE provider the snippet is masked
#: (``redactor.mask_chunks``), so widening this cap shows more MASKED text —
#: zero new PII reaches that reader. The real exposure this widens is on a
#: LOCAL provider with the admin masking floor off, where the snippet is raw
#: transcript text (see :func:`build_citation`'s docstring and
#: ``models/chat.py``'s ``ChatMessage`` docstring) — a per-citation volume
#: increase of the same *kind* #832 already shipped default-on, 2.9x for
#: :data:`DIGEST_SNIPPET_CHARS` and 8.75x for :data:`OVERVIEW_SNIPPET_CHARS`,
#: not a new category of exposure.
#:
#: **Re-tuning this later needs evidence, not another guess.** Filter offered
#: citations to ``kind == "chunk"``, take the ``content_chars`` distribution,
#: and pick the smallest cap where ``snippet_truncation_rate`` < 5% AND
#: ``quote_fidelity_truncated`` is no longer materially below
#: ``quote_fidelity_complete`` — with ``quote_fidelity_at_240`` (see
#: ``docs/results/rag/rag-evaluation-record.md``) as the paired control, since every historical
#: ``quote_fidelity`` number on record (0.527 pooled, 0.328/0.671
#: truncated/complete) was measured at the old 240 cap and is not comparable
#: to a number measured at this one without it.
SNIPPET_CHARS = 10 * DEFAULT_SEARCH_CHUNK_TARGET_WORDS

#: Snippet ceiling for an EXPANDED citation (issue #526). ``context_expansion``
#: already bounds a widened chunk to ``MAX_EXPANDED_WORDS`` (250) words before
#: masking ever sees it, so this is a generous char-per-word estimate on that
#: SAME bound, not a second independent cap — the point is "cover the whole
#: widened excerpt", not "pick a new limit". Masking can only shrink text
#: (placeholders replace spans, never lengthen them), so this is already an
#: overestimate of the true ceiling.
#:
#: ⚠️ Do not reuse this for an ordinary (unexpanded) chunk. The excerpt budget
#: (``prompt_blocks.format_excerpts``) is untouched by #526 — this only changes how
#: much of an ALREADY-SENT excerpt the citation shows the reader, never what
#: reaches the prompt.
EXPANDED_SNIPPET_CHARS = 10 * 250

#: Snippet ceiling for a DIGEST citation (issue #832). A digest section is
#: bounded at ingest to :data:`~app.services.ingest_artifacts.sizing.DIGEST_SECTION_MAX_WORDS`
#: words (``ingest_artifacts/sizing.py``) — and at the ordinary
#: :data:`SNIPPET_CHARS` cap, a measured probe run found **100% of digest
#: citations truncated (113/113, median snippet length 238 chars)**, by
#: construction: a digest section is always longer than 240 chars, so a
#: fixed-prefix window into it never covers the whole section. 10 chars/word
#: is a generous per-word estimate against that SAME bound — the point is
#: "cover the whole section", not "pick a new limit chosen by guesswork" — so
#: this is derived, not independent. Masking (redaction) can only ever SHRINK
#: text (placeholders replace spans, never lengthen them), so this is already
#: an overestimate of the true ceiling and safe with respect to the redaction
#: pipeline.
DIGEST_SNIPPET_CHARS = 10 * DIGEST_SECTION_MAX_WORDS

#: Snippet ceiling for an OVERVIEW citation (:func:`build_overview_citations`,
#: #532 arm (a)). A ``FileSummary.digest`` there is MULTIPLE digest sections
#: joined — up to ``mapreduce.overview.sections_budget()``'s ceiling of 3 per
#: file (verified against that function's own ``min(3, ...)`` cap, not
#: assumed) — so a citation covering the whole joined text needs three times
#: :data:`DIGEST_SNIPPET_CHARS`, not the single-section cap.
OVERVIEW_SNIPPET_CHARS = 3 * DIGEST_SNIPPET_CHARS


def _snippet(text: str, limit: int = SNIPPET_CHARS) -> str:
    """First ``limit`` chars of masked text, cut on a word boundary.

    ``limit`` defaults to :data:`SNIPPET_CHARS` for an ordinary chunk — the
    indexing-target-derived cap (issue #913), not the flat 240 it replaced.
    :func:`build_citation` passes :data:`EXPANDED_SNIPPET_CHARS` for a chunk
    ``context_expansion`` widened,
    so the snippet can show the reader everything the model actually read
    instead of silently truncating a widened excerpt back down to the size of
    an ordinary one — the #526 defect (a citation naming a shorter span than
    what the model was given).
    """
    clean = " ".join(text.split())
    if len(clean) <= limit:
        return clean
    cut = clean[:limit]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut + "…"


#: What a citation points at. ``chunk`` is somebody's words at a timestamp;
#: ``digest`` is derived (EXTRACTIVE) text summarising a span of the same
#: recording — TextRank over sentences someone actually said. ``summary``
#: (#464) is derived TOO, but ABSTRACTIVE — an LLM's own interpretation of
#: the recording (``MediaFile.summary_data``), never a sentence anyone said.
#: The frontend must render all three differently — a digest OR a summary
#: quoted as speech would attribute to a person words nobody said (addendum
#: **G7**), and a summary rendered as a digest misattributes interpretation
#: as an extracted quote (the #464/#532-arm(a) collision this constant
#: closes — see ``build_overview_citations``).
KIND_CHUNK = "chunk"
KIND_DIGEST = "digest"
KIND_SUMMARY = "summary"


def build_citation(index: int, chunk: MaskedChunk) -> dict:
    """Serialize one retrieved document as a citation payload.

    ``snippet`` is masked only insofar as the **egress** policy masked the
    chunk it was sliced from (:func:`~app.services.chat.redactor.mask_chunks`)
    — and on a deployment running a genuinely local provider with the admin
    masking floor off, that policy deliberately masks nothing. So a snippet
    here can be raw transcript text. Any surface that hands this payload to a
    user must mask it for itself; ``chat/export_redaction.py`` is the one that
    does, and ``api/endpoints/chat/citation_takedown.py`` re-checks quarantine
    against it at read time. See ``models/chat.py``'s ``ChatMessage``
    docstring, which states this same rule for the persisted column.

    A digest citation differs in three ways, each of which is a wrong answer if
    omitted (addendum **G7**):

    * ``kind`` is ``digest``, so the UI can label it as a summary rather than
      render it as a quote;
    * ``speaker`` is ``None`` — a digest section spans several speakers and
      naming one of them merges people, which base rule 5 forbids;
    * ``start_time`` is the section's **real** start, carried through from the
      extractive builder's provenance. A digest indexed at ``start_time=0``
      would deep-link every summary citation to ``0:00``, which looks like a
      working link and is not.

    **``expanded`` (issue #526).** True only for a transcript-chunk citation
    whose ``start_time``/``end_time`` were widened by
    ``chat/context_expansion.py`` to the chunk's surrounding exchange before
    masking — never for a digest citation, which that module never touches
    (:func:`~app.services.chat.context_expansion.needs_expansion` excludes it
    by construction). It exists so the UI, and any reader
    inspecting the raw payload, can tell "this span is wider than its own
    indexed chunk" apart from an ordinary citation — a fabricated distinction
    would be dishonest given ``chunk_index`` still names the ORIGINAL,
    unexpanded chunk in the index (a reindex-free read-time widening has
    nothing else to name it by). When ``expanded`` is True the snippet is also
    NOT capped to the ordinary :data:`SNIPPET_CHARS` — see :func:`_snippet` —
    so what the reader sees is everything the model was actually given for
    this citation, not a truncated prefix of it.
    """
    is_digest = getattr(chunk.source, "is_digest", False)
    kind = KIND_DIGEST if is_digest else KIND_CHUNK
    expanded = bool(getattr(chunk, "expanded", False)) if kind == KIND_CHUNK else False
    if expanded:
        snippet_limit = EXPANDED_SNIPPET_CHARS
    elif is_digest:
        snippet_limit = DIGEST_SNIPPET_CHARS
    else:
        snippet_limit = SNIPPET_CHARS
    return {
        "id": index,
        "kind": kind,
        "file_uuid": chunk.file_uuid,
        "title": chunk.title,
        "chunk_index": chunk.chunk_index,
        "digest_section": getattr(chunk.source, "digest_section", None),
        "start_time": chunk.start_time,
        "end_time": chunk.end_time,
        "speaker": None if is_digest else chunk.speaker,
        "snippet": _snippet(chunk.content, snippet_limit),
        "expanded": expanded,
        # A plain integer count, NEVER prose (never the excerpt text itself) — see
        # module docstring's SNIPPET_CHARS/DIGEST_SNIPPET_CHARS comments. Exists so
        # a future measurement of "what cap actually covers what this deployment
        # produces" is a real number instead of a guess, and so the eval harness
        # can report a truncation rate without ever touching source text (#832).
        "content_chars": len(" ".join(chunk.content.split())),
    }


def build_overview_citations(
    cited_entries: tuple[tuple[int, str], ...],
    summaries: list,
) -> list[dict]:
    """Citation payloads for the overview's listed recordings (#532 arm (a)).

    EXPERIMENT support — delete with the arm. ``kind`` is ``digest`` for an
    entry composed from extractive digest sections, or ``summary`` (#464) for
    one composed from a fresh LLM summary (``FileSummary.is_llm_summary`` —
    set by ``mapreduce.file_summaries``/``speaker_map`` from
    ``ChunkHit.is_llm_summary``, which is only ever True for a map-tier hit
    ``scope_digest_hits``/``scope_speaker_digest_hits`` built under the
    ``chat.rag.map_tier_summaries``/``map_tier_speaker_summaries`` flags).
    Picking the wrong kind here is the exact #464/#532-arm(a) collision this
    function used to leave open: an LLM's own interpretation, rendered with
    the extractive-digest badge, reads to the UI as a derived quote rather
    than as labelled interpretation. ``chunk_index``/``digest_section`` are
    ``None``: an overview entry cites the recording's digest or summary as a
    whole, not one indexed section — the snippet carries exactly the text the
    model saw, which is the #384 property that matters.

    Redaction and staleness are **already resolved by the time this runs** —
    not re-checked here. ``summaries`` is masked by the caller (``mask_digests``,
    called before ``build_file_summaries`` in ``summary_tier.py``) via the same
    provenance-fallback path a digest hit takes (``scope_digest_hits``'s own
    docstring: an out-of-range ``digest_section`` cannot match a real section,
    so masking falls through to its fail-closed inline path for a summary hit
    exactly as it does for an unresolvable digest). And a summary only ever
    reaches this function's input as a fresh one — ``_summary_is_fresh``
    (``file_summaries.py``) gates the map step itself on a
    ``source_fingerprint`` match, so a summary predating a re-transcribe,
    re-diarize, or speaker rename never produces an ``is_llm_summary`` hit in
    the first place; it silently falls back to the digest tier instead.

    Args:
        cited_entries: ``Overview.cited_entries`` — ``(citation_id, file_uuid)``
            in listing order.
        summaries: The ``FileSummary`` list the overview was composed from
            (already masked by the map stage).

    Returns:
        One payload per cited entry, in id order. Entries whose file_uuid no
        longer matches a summary are skipped rather than cited empty.
    """
    by_uuid = {s.file_uuid: s for s in summaries}
    payloads: list[dict] = []
    for citation_id, file_uuid in cited_entries:
        summary = by_uuid.get(file_uuid)
        if summary is None:
            continue
        digest_text = summary.digest or ""
        kind = KIND_SUMMARY if getattr(summary, "is_llm_summary", False) else KIND_DIGEST
        payloads.append(
            {
                "id": citation_id,
                "kind": kind,
                "file_uuid": file_uuid,
                "title": summary.title,
                "chunk_index": None,
                "digest_section": None,
                "start_time": None,
                "end_time": None,
                "speaker": None,
                "snippet": _snippet(digest_text, OVERVIEW_SNIPPET_CHARS),
                "expanded": False,
                "page": None,
                "section_path": None,
                "char_start": None,
                "char_end": None,
                # See build_citation's content_chars comment — same rule, same reason.
                "content_chars": len(" ".join(digest_text.split())),
            }
        )
    return payloads


def build_offered_citations(
    chunks: list[MaskedChunk], excerpt_ids: list[int] | None = None
) -> list[dict]:
    """Citations for the excerpts that actually reached the prompt.

    Sent as the ``sources`` SSE frame so the UI can show what is being consulted
    while the answer streams.

    ``excerpt_ids`` are the 1-based ids :func:`prompt_blocks.format_excerpts`
    emitted. Passing them is what keeps the citation list and the prompt in
    agreement: the excerpt budget can drop retrieved chunks, and citing a chunk
    the model never saw presents an answer as sourced when it is not
    (issue #384). ``None`` cites every chunk and is kept only for callers that
    do no budgeting at all.

    Args:
        chunks: The masked chunks retrieval produced, in rank order.
        excerpt_ids: 1-based ids of the chunks rendered into the prompt.

    Returns:
        One citation payload per rendered excerpt, in excerpt-id order.
    """
    if excerpt_ids is None:
        return [build_citation(i, chunk) for i, chunk in enumerate(chunks, start=1)]
    return [build_citation(i, chunks[i - 1]) for i in excerpt_ids if 1 <= i <= len(chunks)]


def extract_used_citations(answer: str, offered: list[dict]) -> list[dict]:
    """Filter the offered citations down to those the answer actually references.

    Args:
        answer: The model's completed text.
        offered: Citations produced by :func:`build_offered_citations`.

    Returns:
        Referenced citations in first-mention order. Out-of-range markers (the
        model inventing ``[9]`` when 4 excerpts were offered) are dropped.
    """
    if not answer or not offered:
        return []

    by_id = {citation["id"]: citation for citation in offered}
    seen: set[int] = set()
    used: list[dict] = []
    for match in _CITATION_RE.finditer(answer):
        cid = int(match.group(1))
        if cid in seen:
            continue
        citation = by_id.get(cid)
        if citation is None:
            logger.debug("Answer referenced unknown citation [%d]; ignoring", cid)
            continue
        seen.add(cid)
        used.append(citation)
    return used


def provenance_pairs(
    offered: list[dict],
    used: list[dict],
    extra_file_uuids: tuple[str, ...] = (),
) -> list[tuple[str, bool]]:
    """One ``(file_uuid, cited)`` pair per recording the answer drew on (issue #1213).

    Every offered citation's file counts, cited or not: an excerpt the model saw shaped the
    prose whether or not it was cited. ``extra_file_uuids`` are recordings that reached the
    prompt without a citation id of their own (a non-citable collection overview). A malformed
    or missing ``file_uuid`` is left out. Sorted, so the write is deterministic.
    """
    cited = {str(c.get("file_uuid")) for c in used if c.get("file_uuid")}
    files = [str(c.get("file_uuid")) for c in offered if c.get("file_uuid")]
    files.extend(str(u) for u in extra_file_uuids if u)
    pairs: dict[str, bool] = {}
    for file_uuid in files:
        try:
            uuid_pkg.UUID(file_uuid)
        except ValueError:
            continue
        pairs[file_uuid] = pairs.get(file_uuid, False) or file_uuid in cited
    return sorted(pairs.items())
