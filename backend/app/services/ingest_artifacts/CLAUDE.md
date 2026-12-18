# app/services/ingest_artifacts — the deterministic, no-LLM summary tier

## Purpose

Turns a finished transcript into three artifacts stored in Postgres (`file_facts`):

| Artifact | What it is | Who reads it |
|---|---|---|
| `facts` | exact statistics: duration, roster, talk-time split, turn count, longest monologue | aggregation path; the no-LLM collection overview |
| `digest` | a sectioned **extractive** summary; every sentence is verbatim source text with provenance | indexed as `doc_type: digest`; chat cites it |
| `keyphrases` | top-20 stopword-bounded phrases, degree/frequency scored | facets, the no-LLM overview |

Also here: **`recorded_date`**, when the recording actually happened, resolved from three
deterministic sources with no LLM (`recorded_date.py`, `date_sources.py`, `recorded_date_service.py`).

**Nothing here calls an LLM, loads a model, or touches OpenSearch.** That is what gives the
`LLM_PROVIDER`-empty deployment a summary tier (#403 D6). Reaching for a provider here means
you misread the stage.

## Key files

- `service.py`: orchestrator. `generate_file_artifacts(db, file_id, force=False)` reads
  segments, builds all three, upserts `file_facts`. **It commits once, between the reads and
  the build**, so no transaction is open during the CPU-bound build; that commit also ends any
  write the caller made first. The final write is flushed, not committed. Give it its own
  `session_scope` per file; never call it inside a larger atomic unit of work.
- `digest.py` (extraction, sectioning, selection), `textrank.py` (TF-IDF + PageRank, numpy
  only; owns `tokenize` / `stopwords_for`), `keyphrases.py` (RAKE-shaped), `facts.py`,
  `provenance.py` (tagged union + validator), `sizing.py` (the measured embedding window).
- `index_mapping.py`: OpenSearch mapping, id scheme and document builder for the digest plane
  and the summary plane (`build_summary_documents`, reads `summary_data` via
  `services/search/summary_search`). It builds dicts only: no I/O, no LLM. Applied by the
  indexer (`_INDEX_VERSION = 6`), which imports every name from here.
- Task: `app/tasks/ingest_artifacts/ingest_artifacts_task.py` (`artifacts.generate_file_facts`,
  nlp queue), dispatched from `transcription/enrich.enrich_and_dispatch`. Model:
  `app/models/file_facts.py`.

## Rules

- **Determinism is a correctness property.** Output feeds the index, so run-to-run variance is
  retrieval noise. Vocabularies are `sorted()` lists, never set order (`PYTHONHASHSEED` is
  unpinned); power iteration has a fixed cap and uniform start; ties break on source position;
  every `set` to `list` is sorted.
- **Segments arrive in a total order** `(start_time, end_time, id)`; `start_time` alone is not
  one. `load_ordered_segments` is the only reader; pure functions take plain dicts and do not
  sort, so a partial-order caller fails visibly (#433).
- The pure builders (`build_facts`, `build_digest`, `extract_keyphrases`) touch no ORM or I/O.
- Provenance is validated at the producer: a malformed one surfaces later as a citation that
  points nowhere.
- `generator_version` is `"{facts}.{digest}.{keyphrases}"`. Bump the relevant one when an
  algorithm changes, or the corpus becomes mixed-vintage.
- **An empty digest is valid** (ten-second clip, all backchannels). Callers must not treat
  `sections == []` or a `None` return (no segments) as an error.
- `file_facts` is a **sidecar table**, not columns on `media_file` (that table is ~70 columns
  loaded whole by every gallery page; the sidecar is also the document analog, #403).
- Keyphrases are not corpus-relative TF-IDF: that would couple artifact generation to
  OpenSearch availability and make output depend on when it ran.
- ⚠️ **One stopword set feeds two consumers with opposite tolerances for empty, so there is no
  fallback.** Digest TF-IDF without stopwords is worse; RAKE keyphrases without them is zero
  phrases with no error and no log. So `stopwords_for` asks the engine (`Text.Stopwords`) and
  raises `TextUnavailableError` when it cannot; stems come from `Text.Stem`, cached per process.
  A partial coded list would change the digest with no version bump.
- **Embedding window (measured):** `all-MiniLM-L6-v2` as ML Commons deploys it truncates at
  **128 wordpieces**, not the assumed 256. A truncated embedding is a valid embedding of the
  wrong text, hence sectioned digests (~55 target / 70 hard-cap words) derived in `sizing.py`.
  Re-measured by `tests/integration/test_embedding_window_truncation.py`. Detail:
  notes/embedding-window.md (next to this file).

## How it connects

- Dispatch is fire-and-forget, **not gated on an LLM provider**. Backfills
  (`search_maintenance_task._dispatch_facts_backfill`, up to 200 per hourly tick, and
  `speaker_label_backfill`) use `priority=NLPPriority.BACKGROUND` so they never sit ahead of a
  fresh upload; Redis priorities need `queue_order_strategy="priority"` and prefetch 1 in
  `core/celery.py` (a Celery `rate_limit` is per worker instance and does not help).
- **Indexing** calls `generate_file_artifacts` from `search/indexing_service._index_digest_plane`
  on the per-file index path, inside `reindex_transcript` and on first ingest, so a file is
  never chunked without its digest. `delete_transcript_chunks` is an unqualified per-file
  delete: anything not regenerated there is destroyed. The `source_fingerprint` short-circuit
  makes this cheap (a SHA-256, not a TextRank); the call opens its **own** session.
- **Speaker rename** needs no trigger: the fingerprint covers the resolved display name. A
  SPEAKER rename reaches the indexed digest by **regeneration**, not rewrite:
  `propagate_speaker_rename` rewrites the chunk plane only, and `dispatch_speaker_rename`
  queues `regenerate_rename_digests` (cpu queue, batches of 20); until it runs, a digest's
  `speakers` array and `embedding_text` header name the old speaker. A digest carries no
  single-valued `speaker` field (`build_digest_documents` pops it).
- ⚠️ A **TITLE** rename is rewritten in place over the **whole file plane**
  (`propagate_title_rename`): "digests are excluded from retrieval" is no longer true
  (`chat/retrieval.py` calls `retrieve_digests`), and a chunk-only rewrite let one answer cite
  one recording under two names.
- **Redaction:** digest sentences are verbatim segment text with segment ids, so
  `redactor_chunk_plans._gather_chunk_segments` can re-mask them. Artifacts are stored
  **unredacted** (like `transcript_segment.text`); any path sending digest text to an LLM must mask.
- `tests/unit/ingest_artifacts/test_digest_index_mapping.py` asserts the live mapping contains every pinned
  field: the invariant is that mapping and index version never disagree (a field without a bump
  reaches fresh installs only; a bump without the field costs every deployment a reindex).

## The recorded date (#403 R7)

Date-scoped questions used to filter `upload_time`, so an old meeting imported today counted as
today. Sources, in `date_sources.py`: `container` (`media_file.creation_date`), `filename`,
`transcript` (opening turns), and `llm` (enum value reserved, unused). Full reasoning:
notes/recorded-date.md (next to this file).

- **Every extractor declines rather than guesses.** Ambiguous `03/04/2024` returns `None`; a
  spoken date needs a deictic anchor ("today is", "recorded on") in the opening turns; "It's
  Tuesday the fifteenth" is refused outright.
- **A date never travels without its source.** `ck_media_file_recorded_date_provenance` makes a
  bare date unrepresentable, `Resolution.source` has no `None`, and the validator on
  `schemas.media.MediaFile` assembles provenance on **every** serialisation path (there are
  three; `PUT /files/{uuid}` once shipped an unattributed date).
- **Precedence is policy, confidence is a hint, and they are separate.** `PRECEDENCE`
  (`core/enums.py`) decides between sources; confidence orders forms within one and is never
  blended with the conflict flag.
- Losing candidates are kept in `recorded_date_candidates`; conflicts are surfaced, not settled
  by whichever branch ran first.
- **`recorded_date_locked` makes a user's correction permanent.** `resolve_for_file` returns
  early on a locked row; only an explicit `force=True` overrides it and no automatic path passes
  it. Clearing the date unlocks it.
- It has **no fingerprint short-circuit** and runs on every per-file index, so the first reindex
  dates the whole back-catalogue with no re-ingest.

⚠️ **`media_file.creation_date` used to lie, so there is no backfill from it.** The old chain
(container, filesystem mtime, `upload_time`) recorded no provenance; the chain is deleted
(`tasks/transcription/metadata_extractor`) and `creation_date` now means only "what the
container said". Seeding `recorded_date` from it would launder `upload_time`.

⚠️ **Nothing in the product may read `metadata_important['rag_eval']['date']`.** That block is
the evaluation harness's answer key; the injector writes `recorded_date` exactly as ingest would.
