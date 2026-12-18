# Chat: a turn holds no database session

`context_prep._prepare_context` **opens its own sessions and does not accept one.** The turn is
phased, and the phase boundaries are a correctness constraint rather than tidiness:

```text
1  rewrite + route                     LLM round trip        NO session
2  counted tier (answer_aggregation)   Postgres ↔ OpenSearch short sessions, opened inside
3  retrieve_context                    OpenSearch/engine     NO session
4  mask_chunks / mask_digests          Postgres + engine PII short sessions, opened inside
   scope_digest_hits / build_file_summaries   Postgres       one short session each
5  build_overview + diagnostics        pure                  NO session
   describe_context_languages          Postgres              ONE short session
```

A session held across phases 1–3 is this repo's most repeated defect: a plain `SELECT` holds
`ACCESS SHARE` for the life of its transaction, so the hold queues every `ALTER TABLE` — it
hangs an Alembic upgrade mid-release, and dev runs migrations on backend startup. Measured on
the shape this replaced (real Postgres, 600 ms rewrite + 150 ms aggregation + 400 ms retrieval):
one session held **1,504 ms**, **564 ms** of it `idle in transaction`. After the split: two
short sessions, 260 ms total, longest transaction **23 ms**.

Three rules that keep it fixed:

- **Phase 4 returns PLAIN DATA — never an ORM instance.** `MaskedChunk`, `ChunkHit` and
  `FileSummary` are dataclasses. Returning a `MediaFile` or a `TranscriptSegment` would
  re-open a session on the first attribute read after the block, silently undoing the split;
  that is how a "fixed" instance of this regressed elsewhere.
- **`aggregation_service` takes a `session_factory`, not a `Session`** (`answer_aggregation`,
  `_short_session`). Its date filter and occurrence count each get their own transaction,
  released before the `size: 0` search. Pass `db.session_utils.session_scope`; `None` means
  "no Postgres" and those shapes decline, exactly as the old `db=None` did.
- **`mask_chunks` / `mask_digests` take the factory too (issue #83), because MASKING IS NOT
  ALWAYS FAST.** The cached-span path is sub-millisecond, but a file whose scan cannot be
  trusted falls through to `_mask_inline`, which calls the engine's PII analyzer *here and now*
  (a network wait up to its deadline; until v0.8.0 a cold in-process `AnalyzerEngine` build of
  ~10 s). Measured through the real masker against real Postgres, one
  chunk, cold process: the session was open **14,262 ms** with **13,898 ms** of it
  `idle in transaction`; after the split, **266 ms** open and **0 ms** idle in transaction
  (0 of 540 samples), with byte-identical masked output. Warm, the same call went 15.2 ms open
  / 7 ms idle → 10.4 ms open / 0 ms idle. So both maskers are two-phase: **gather → close →
  mask**, and the gather returns `_SegmentSpans` (plain data), never a `TranscriptSegment`.
  the redaction warm-up makes the cold build rare, not impossible — its gate is evaluated
  **once** at API startup, so a deployment that enables redaction afterwards still pays it, and
  a request arriving mid-warm-up waits for the remainder. The fallback is also reached *more*
  often since `v392`: a scan that skipped the `pii` detector now takes it too.

Related, and found while splitting phase 4: the language read was handed the phase-4 `db`
**after** its `with` block had closed it. SQLAlchemy answers a query on a closed session by
beginning a new transaction on a newly checked-out connection — measured with
`pg_stat_activity`: `idle in transaction` inside the block, `idle` after it, and
`idle in transaction` again after one query on the closed session — which nothing then returns.
Every turn leaked one such backend until the GC reached the connection. It has its own short
session now.

`tests/unit/chat/test_chat_session_phases.py` drives the real `stream_reply` and asserts zero live
sessions at each slow stage — with a control asserting masking still OPENS one (from the factory
it is handed), because "zero sessions everywhere" is also satisfied by deleting the session and
failing closed on every chunk. The same pairing is in `test_chat_redactor.py`
(`test_the_inline_detector_runs_with_no_db_session_open` + the cached-span control +
"one session per turn, not per chunk") and in `test_chat_digest_masking.py`.
`test_chat_recorded_date_filter.py` pins the aggregation half.
