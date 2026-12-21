# app/services/engine_roles — work that waits for an engine role heals by itself

## Purpose

A task that needs an engine role (search embeddings, voiceprints, ...) must neither hang nor
retry forever when that role cannot serve (its model failed to load and the engine answers 503,
the engine is unreachable, it does not serve the model). The life of such a task:

1. **Bounded retries** (`backoff.RetryPolicy`): Celery's own `get_exponential_backoff_interval`
   with full jitter (the function behind `retry_backoff` / `retry_backoff_max` / `retry_jitter`),
   the engine's `Retry-After` as a floor (bounded at `ENGINE_ROLE_RETRY_AFTER_MAX_S`),
   `ENGINE_ROLE_MAX_RETRIES` retries. Worst case before parking: 6 x 600 s = 1 h.
   `autoretry_for` cannot honour `Retry-After`, so tasks call `self.retry(countdown=...)`.
2. **A visible, persisted wait** (`waiting`): the task's own `Task` row, status `waiting`, with a
   fixed sentence written ONLY by `waiting_message` and read ONLY by `parse_waiting`
   (`Waiting for search embeddings: the engine has not loaded it yet [text.embed/not_ready]`).
   No parallel status system. `waiting` is not an active status (the v448 index lets the
   re-driven run reopen the row) and is a settled one (`task_utils._ROW_SETTLED_STATUSES`).
   `GET /my-files/{uuid}/status` adds `waiting_for` / `waiting_reason` / `waiting_display`.
3. **Re-drive** (`redrive.redrive_waiting`, `system.health_check` step 7, every 10 min): one
   indexed query when nothing waits; per (task type, role) the readiness is asked once and only a
   ready role's rows are read, oldest first, `ENGINE_ROLE_REDRIVE_BATCH` per pass, dispatches
   `ENGINE_ROLE_REDRIVE_SPACING_S` apart; each row is claimed by one conditional UPDATE
   (`reopen_if_slot_free(only_from="waiting")`) and re-sent under its own task id; at most
   `ENGINE_ROLE_MAX_REDRIVES` re-drives per row (Redis counter), then the row is failed with a
   fixed sentence and only the user's retry runs it again.

`unavailable.role_unavailable(exc, role)` is the one decision "this failure means the role is not
serving"; anything else keeps its task's own failure path. `health` reads the engine's per-role
health from `/healthz` `roles` (`{"text.embed": {"state": "ready"|"degraded"|"unavailable",
"reason", "retryable", "models"}}`, `ot-engine-server/src/role_health.rs`), and for an engine
without it, `state` + `features`. Admin view: `status.role_status_report`, served as
`GET /admin/engine-roles` and shown on Settings > File status > Recovery.

## Inventory: every task and call that depends on an engine role

| Work | Role | Retry bound today | Terminal state | Re-driven |
|---|---|---|---|---|
| `index_transcript_search` | `text.embed` (also while the engine has not answered the search parity check: `parity_pending`, `search/neural_bootstrap_gate.py`) | this policy (OpenSearch failures keep their own 6 h horizon) | `waiting` | yes; the search sweep pauses while the embedder is not ready |
| `extract_speaker_embeddings` (voiceprint stage) | `embed.windows` | this policy | `waiting`, the run is closed completed | yes, `closes_pipeline=False` |
| `transcription.engine_job`, diarization post stage | `jobs.asr`, `jobs.diarize` | `engine_client.errors.Outcome` table: busy retries (cap 120), infra requeue budget, then the one retry policy | file `error` (`retries_exhausted`) | no: manual retry (follow-up) |
| `redaction.detect` | `text.pii`, `text.classify` | gRPC `retryPolicy` on the Text service, then this policy (the scan stays `pending`, `RedactionEngineWaitingError`) | not served: detector "unavailable" (coverage gap, masking fails closed); a transient engine error: `waiting`; any other failure: detector FAILED, `redaction_status=failed` | yes (`redaction_detection`) |
| `speaker_attributes.detect` (gender) | `embed.gender` | busy: 90 retries with Retry-After | task `failed` (`engine_busy`) | no |
| `speaker_embedding_reassignment` | `embed.windows` | 3 retries, `retry_after` or 30 s doubling | task `failed` | no |
| voiceprint upgrade (`services/voiceprint_upgrade`) | `embed.windows` | its own run/item tables | item state | its own run |
| search queries, chat retrieval embedding | `text.embed` | none: 1.5 s budget, falls back to BM25 | interactive, no task | n/a |
| chat rerank (`chat/reranker_probe`) | `text.rerank` | none, interactive | falls back to fusion order | n/a |

A new consumer: classify its failure with `role_unavailable`, retry on `DEFAULT_POLICY`, park
with `mark_waiting`, and add a `RedriveTarget` in `targets.py` (dispatch under the row's id).

## Tests

`tests/unit/engine_roles/test_engine_roles.py` (policy, classification, message round trip, health parse,
`Retry-After` from a real HTTP 503), `tests/unit/search/test_engine_role_self_healing.py` (a fake engine
that answers 503 then recovers, real task rows: bounded retries, waiting, one re-drive, the
re-drive ceiling, the sweep pause, the voiceprint stage), `tests/api/test_admin_engine_roles.py`.
Live-stack fixtures wait for indexing with `tests/fixtures/index_wait.py`, which fails at once on
a `waiting` / `failed` row and names it.
