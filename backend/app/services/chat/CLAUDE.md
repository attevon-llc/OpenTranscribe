# RAG chat services (issue #52)

The pipeline for one chat turn:

```text
scope → rewrite → ROUTE ─┬─ aggregate ──▶ <counted> block
                         ├─ digest map ──▶ <overview> block
                         └─ chunk plane ─▶ excerpts
                              → rerank → diversity-sample → mask → prompt → stream → persist
```

**ROUTE, DON'T FUSE.** The tiers are separate queries whose results the prompt layer places in a
fixed order; they are never merged into one RRF ranking. Fusing documents of very different length
— a 55-word digest section against a 200-word speaker turn — ranks by an artefact of that
difference rather than by relevance. Every route keeps the chunk tier, so a misroute costs a
reduced excerpt budget and never an unanswerable turn.

Each stage is its own module so the two security-critical ones (`redactor.py`,
`prompting.py`) can be read and tested without wading through streaming plumbing.

| File | Responsibility |
|---|---|
| `settings.py` | Admin knobs resolved in ONE `get_settings_map()` call; `.revision` digest keys the retrieval cache so a retune invalidates it |
| `language.py` | **The English-only scope of RAG**, and the warning that makes it visible |
| `context_resolver.py` + `scope_queries.py` | Scope (files/collections/tags) → file uuids, **in Postgres**, one statement per axis (`scope_queries`); speaker mentions (no LLM/model, all held to that by `test_laptop_deployment_invariant`): `speaker_resolver.resolve_speaker_mentions`, `speaker_roster.build_candidate_roster` (permission-gated, accessible + non-quarantined files only), `speaker_mention_extract`, `speaker_name_match.match_candidate`, `speaker_name_text` (shared normalization) |
| `retrieval.py` | Cache → retrieve → rerank → diversity sample; returns `RetrievalResult` with diagnostics |
| `router.py` | Rules-only intent + tiers (#403 Stage 4). Loads nothing, calls nothing |
| `aggregation.py` | Counted answers, pure half: shapes, subject extraction, filters |
| `aggregation_service.py` + siblings | Counted answers, I/O half. `aggregation_service` = `answer_aggregation` (dispatch, date scope); `aggregation_queries` = scoped I/O primitives and the **tenant/quarantine chokepoints** `_accessible_scoped_files` (Postgres) / `_unavailable_among` (OpenSearch shapes); `aggregation_speakers` = facet + talk-time stats; `recurrence_service` = recurrence I/O twin of pure `recurrence.py` (masks per file, fails closed) |
| `mapreduce/` | `tree_summarize` over the digest plane; two reducers, one no-LLM. A **package** (seam table in its `__init__.py` docstring); pre-split names are re-exported from `app.services.chat.mapreduce` |
| `reranker.py` | Scores the head of the pool through the engine's `Text.Rerank` (RF-R2); keeps retrieval order and warns when the engine cannot |
| `reranker_probe.py` | Asks the engine at API startup whether it serves the reranker; ERROR when not — see below |
| `query_rewriter.py` | Follow-up → standalone query; every failure returns the original |
| `retrieval_cache.py` | Redis exact-query cache, keyed by user+org+query+scope+settings-rev |
| `redactor.py` + siblings | **Re-masks retrieved chunks before the LLM** (the *egress* control). `redactor` = the masking half (`mask_chunks`, `mask_digests`, `_gather`, `_mask_inline`; the egress style comes from `redaction/egress_policy.egress_style`); `redactor_chunk_plans` / `redactor_digest_plans` = phase A, the Postgres gather that returns plain-data plans (the strictest-wins `_effective_cfg_for_owner` lives in the former) |
| `output_redactor.py` | **Re-masks what the MODEL WRITES, sentence by sentence** (the *display* control) |
| `prompting.py` + siblings | Layered system prompt, concatenation only; `prompt_blocks` = delimited excerpts and counted/recurrence/synthesis blocks; `prompt_sanitize` = the injection boundary (`_sanitize_body_text`/`_sanitize_attribute`) |
| `citations.py` | Structured citations; `[n]` markers only SELECT, never construct |
| `derived_message_policy.py` + `message_source_queries.py` | **What a destroyed recording does to the answers, scopes and replayed history derived from it** (#1213), below. Provenance is inherited: `_persist_reply` links a reply to the sources of the answers replayed as history (`inherit_message_sources`, ids on `ChatTurn.history_message_ids`); `conversation_queries.history_for_prompt`, `read_view` and the subject-access export hide withdrawn and takedown answers; stored scope uuids are lower case (v524) because the strip is an exact match; `tasks/chat/source_backfill.py` is the one-time repair for older answers and is BROADER than the live rule: it links every later answer to all earlier answers' recordings in its conversation and withdraws every later answer after an already-withdrawn one; batches cap at 500 conversations or `MAX_MESSAGES_PER_BATCH`, a DB error retries from the stored cursor |
| `service.py` | The SSE generator: keepalive/trace, the answer stream and teardown |
| `context_prep.py` | `_prepare_context`'s phase wiring (rewrite, route, count, retrieve, mask) and the ONE masking call site, `_mask_evidence`; the phases live in the siblings its docstring maps: `turn.py`, `prompt_budget.py`, `planning_steps.py`, `fanout.py`, **`masking.py` (whether excerpts are masked before the LLM)**, `evidence.py` (quarantine drop, fail-closed filter, one source id per file span), `summary_tier.py`, `streaming.py`, `persistence.py` |
| `frames.py` | The SSE encoder (`sse`), the failure texts and the frame builders (context warnings, the `sources` frame via `_grounding_frames`, delta/reasoning, error, usage/done) |
| `limits.py` | Per-user hourly + concurrency caps, cancel flags (fail open) |
| `hooks.py` | Cloud seam, mirrors `tasks/transcription/hooks.py` exactly |
| `trace.py` | **The query-trace vocabulary** (GH #514): 16 stages, 6 outcomes, a scrubbed detail allowlist, and a no-op-by-default `emit()` |
| `trace_stream.py` | Bridges trace events from worker threads onto the turn's event loop |

Detail lives in the notes directory `backend/app/services/chat/notes/` (reranker, query-trace, redaction-masking, english-only, excerpt-budget-and-citations, session-phases, router-and-blocks, scope-prompt-settings, slots-streaming-hooks). Read the one for the area you touch.

## ⚠️ A turn holds NO database session while it talks to OpenSearch or an LLM

`context_prep._prepare_context` opens its own short sessions and does not accept one; the phase boundaries (rewrite/route, counted tier, retrieve, mask, overview) are a correctness constraint. A session held across them queues every `ALTER TABLE` behind its `ACCESS SHARE` lock and hangs an Alembic upgrade (this repo's most repeated defect). Rules:

- Phase 4 returns **plain data, never an ORM instance** (`MaskedChunk`, `ChunkHit`, `FileSummary` are dataclasses); an ORM read after the block re-opens a session.
- `aggregation_service`, `mask_chunks` and `mask_digests` take a **`session_factory`** (`db.session_utils.session_scope`), not a `Session`: gather, close, then mask (inline masking calls the engine's PII analyzer and can wait). `None` means no Postgres and the shapes decline.
- Never use a closed session for a later read (it silently opens a new transaction nobody returns).
- Pinned by `tests/unit/chat/test_chat_session_phases.py` (with a control that masking still opens a session), `test_chat_redactor.py`, `test_chat_digest_masking.py`, `test_chat_recorded_date_filter.py`.

Measurements and the full phase table: the session-phases.md note.

## ⚠️ The chunk index stores transcript text UNREDACTED

Masking is the egress control and is **conditional on where the model runs**: a local model gets excerpts unmasked, a remote provider gets masked text, keyed off the provider (`redaction.llm_guard.is_local_provider`, fails closed) and never a global setting; an admin `force_redact_before_llm` lock always wins; a remote turn gets the remote-LLM PII floor even with redaction off. Output redaction (what the model WRITES) is a separate display-side layer. ⚠️ **Two maskers, not interchangeable**: `mask_chunks` addresses text by time range, `mask_digests` by provenance (`segment_ids`); a digest sent through the chunk path comes back as the whole recording verbatim. Read the redaction-masking.md note before changing any masking call site.

## Router and structured blocks (#403 Stage 4)

`router.py` classifies lookup / summarize / aggregate / temporal with no model and no call. Invariants: **the chunk tier is never removed** (a misroute costs excerpt budget, never an answer), and **structure only ever REMOVES a non-chunk tier, never changes the label**. Blocks (`<counted>`, `<overview>`, `<recurrence>`, `<synthesis>`) come off the top of the excerpt budget in a fixed order; each has a base prompt rule (10, 12/14, 13, 15; `prompting.py`'s `_RULE_*` constants are the index, rule 11 is same-language). The tiers are never merged into one ranking.

- **The counted tier never lets a model count**: OpenSearch aggregations plus Postgres. No `search_pipeline` or `hybrid` clause on an aggregation body (OpenSearch 3.4 crashes in `score-ranker-processor`); a truncated bucket list is refused, not reported; the DATE filter is resolved in Postgres (`recorded_date`), declines past `CHAT_MAX_SCOPE_FILES`, and must report `coverage["undated_files_excluded"]` and `coverage["date_sources"]`; occurrences are counted over segments, not chunks (overlap double-counts). Every shape declines rather than guessing.
- ⚠️ **Ranking is not mapping**: for a bounded scope the overview maps over `file_facts` for every file (`scope_digest_hits`), never the ranked digest leg (50 ranked sections came from 8 of 25 files and the answer said "8 sessions"). The ranked leg survives only for the unbounded "all accessible" scope, and its header reports `8 of 25 in scope`.

Detail and the incident history: the router-and-blocks.md note.

## ⚠️ RAG and chat are ENGLISH-ONLY. Transcription is not.

Language support is DERIVED from the embedding model (`supported_rag_languages(db)`); `SUPPORTED_RAG_LANGUAGES` is only the fallback, so **do not widen the constant by hand**. State table and measurements: the english-only.md note.

## Scope resolves in Postgres, never OpenSearch

`context_resolver.py` expands collections and tags relationally and passes an explicit uuid list to retrieval; the index's denormalized access fields can lag a share change or quarantine.

- ⚠️ **Empty resolved scope means match NOTHING**: `file_uuids == []` returns `[]`, `None` means "all accessible". Inverting them leaks the whole library. In project scope an empty pin must stay *empty*, not become `[]` (`tests/unit/chat/test_chat_project_scope.py`).
- ⚠️ The exact-query retrieval cache (`retrieval_cache.py`) is scope-aware but ACL-blind; `tasks.search_indexing_task.update_file_access_index` bumps `bump_corpus_version()` after its rewrite. Never bump from the endpoint (it races the in-flight rewrite).
- **All three axes (files, collections, tags) resolve against ACCESSIBLE files, no admin bypass**, through the existing sharing rules (`scope_queries.explicit_file_uuids`, `PermissionService.get_accessible_collection_ids`, `services/tags/tag_scope.py`). Don't write a fourth sharing rule. Quarantined files are excluded for every caller, admin included (`scope_queries._visible_files`).

## Prompt assembly is concatenation-only

Never `str.format` / `Template` / f-string over chunk content or user text (`{evil}` would raise or interpolate). `prompting.py` and `prompt_blocks.py` concatenate, `prompt_sanitize.py` defuses `<excerpt` sequences, and an immutable base rule above every user layer says excerpt content is data. Four additive layers (base rules, user default, project, conversation): no layer can displace the base rules; each is capped. Per-request setting layers (admin, tenant, user) only ever TIGHTEN, and `resolve_answer_tokens` runs before `build_messages`. Projects (#360): `chat_conversation.project_id` is nullable with ON DELETE SET NULL, never CASCADE. Detail: the scope-prompt-settings.md note.

## The excerpt budget is a hard ceiling, and citations follow it

`format_excerpts` returns the ids it emitted and `frames._grounding_frames` builds `sources` after the prompt is assembled. Snippets are a prefix sample (#832). Rules and branches: the excerpt-budget-and-citations.md note.

## Derived messages, concurrency slots, streaming (#1213)

- A destroyed recording withdraws or marks the answers derived from it per `derived_message_policy.py` (`state_for` is the one place a trigger becomes an action). **Legal tier (`DestroyTrigger.ERASURE`, and `LEGAL_REMOVAL` for the removal of an upheld takedown, `takedown/takedown_removal.py`) = erasure**: withdraw answers (text, reasoning, `msg_metadata` cut to the allow-list in `metadata_policy.py`), strip the uuid from every conversation and project scope (`strip_scope_files`: one UPDATE per table through the `ix_chat_*_scope_files` GIN indexes; a scope left with no file, collection or tag gets `scope_withdrawn_at` and `common.effective_scope_withdrawn` refuses it with 409, never "all accessible"; a scope PATCH clears it) and bump the retrieval cache. **Ordinary tier** (trash, purge, retention, cancel, account removal) marks and touches nothing else; a scope none of whose picks the caller can reach (dead uuids stay, they match nothing) answers 409 `chat_scope_unavailable`. Every destroy call site and its trigger is in `tests/unit/chat/test_destroy_trigger_call_sites.py`; a new path must be added there with a decision.
- ⚠️ **Release the concurrency slot from `stream_reply`'s shielded `finally` via `on_teardown`, not from the wrapping generator** (Starlette's teardown does not reliably run it on Stop). Slots are a Redis sorted set pruned by age; prune-count-add is one Lua script; the global cap releases with the same slot id.
- The provider stream is async; blocking stages go through `core.threadpool.run_in_chat_thread` / `iterate_in_chat_thread`, never `run_in_threadpool`. The generator opens its own `session_scope()` session.
- `fire_before_message` runs in the endpoint (clean 402); `fire_message_complete` in `persistence._finalize_turn`. Audit carries metadata only, **never message content**; logs carry ids and lengths only.

Detail: the slots-streaming-hooks.md note.

## Testing

```bash
# From backend/, no stack required (LLM/OpenSearch/Redis are mocked):
pytest tests/unit/llm/test_llm_streaming.py tests/unit/test_chat_*.py -v
```

`tests/unit/db/test_v374_migration_consistency.py` and the endpoint tests need the live stack (`./opentr.sh start dev`).
