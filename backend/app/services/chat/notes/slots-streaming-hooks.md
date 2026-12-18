# Chat: derived-message policy, concurrency slots, streaming, hooks

`chat_message_source` (v474) links each answer to every recording it drew on, cited or only
offered (`persistence._persist_reply`, same transaction; `citations.provenance_pairs`). The
written policy is `derived_message_policy.py`'s docstring: ordinary delete marks
`source_deleted` (text kept), GDPR erasure withdraws (text emptied, `purge_media_file(trigger=
ERASURE)`), takedown hides at read time only, a scope none of whose picks the caller can still
reach (destroyed or no longer shared, never distinguished: GH #514) answers 409
`chat_scope_unavailable`. It runs per file BEFORE the row delete (the FK NULLs the link), and
the daily sweep marks what bypassed it. Citations are still scrubbed separately.

## Concurrency slots leak if you release them in the wrong place

`limits.acquire_stream_slot` returns a **slot id** (or `None` when refused), and
slots live in a Redis sorted set pruned by age. It used to be a bare counter
whose TTL was refreshed on every acquire, so a slot leaked by a died-mid-stream
request never aged out for an active user: their concurrency degraded 2 → 1 → 0
with no recovery. An upgraded deployment still holds the old string key, and
every sorted-set command against it raises WRONGTYPE — swallowed by the
fail-open handler, silently disabling the cap — so `_drop_legacy_counter`
retires it on first contact. The prune-count-add and the hourly INCR-EXPIRE are each one
Lua script (as separate commands, simultaneous requests overshot the cap), and a live
stream re-stamps its slot (`refresh_stream_slot`, from the streaming response) so the
age prune never frees a reply that runs past `_ACTIVE_TTL_SECONDS`.

A second, deployment-wide cap (`CHAT_MAX_CONCURRENT_STREAMS_GLOBAL`, env, default 64) is held
in one Redis sorted set (`chat:active:global`) under the SAME slot id, acquired right after the
per-user slot; `release_stream_slot` frees both, so the release rules below cover it too.

**Release from `stream_reply`'s shielded `finally`, via the `on_teardown` hook —
not from the wrapping generator.** Starlette tears the wrapper down on client
disconnect (Stop, a closed tab) and its `finally` does not reliably run, so a
release placed there leaks on every Stop. The hook needs its own `finally` too:
finalisation can raise, and a release after it would never run.

## Streaming and threads

The provider's token stream is **asynchronous** (`httpx.AsyncClient.stream` + `aiter_lines`
in `LLMService._chat_completion_stream_untracked`), so a reply waiting on the model holds no
thread (audit H1). The blocking stages (OpenSearch, SQLAlchemy, masking, persistence, the
Stop-flag read, Bedrock's boto3 stream) run through `core.threadpool.run_in_chat_thread` /
`iterate_in_chat_thread`, on chat's own `anyio.CapacityLimiter` (`CHAT_THREADPOOL_SIZE`),
never the default limiter the rest of the API shares. A new blocking call in this package
goes through those helpers, not `run_in_threadpool`. The provider stream is consumed under
`contextlib.aclosing`: a `break` out of `async for` does not close an async generator.

The generator opens **its own** DB session via `session_scope()` rather than
borrowing the request's: it outlives the handler's dependency scope, and a stream
still writing when that session closes would fail exactly when it needs to
persist the partial answer.

## Where things fire

- `fire_before_message` — in the **endpoint**, before `StreamingResponse` is
  constructed, so a quota rejection is a clean HTTP 402 rather than a mid-stream
  error frame.
- `fire_message_complete` — in `persistence._finalize_turn` after usage is persisted; idempotency
  scope is `message_uuid`.
- Audit (`CHAT_MESSAGE_SEND`) — metadata only. **Never message content**, and
  logger lines carry ids and lengths only.
