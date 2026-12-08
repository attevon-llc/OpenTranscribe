# app/internal_rpc: the engine's calls into the API (issue #69)

`LiveControlService` (`engine/proto/ot_engine/v1/engine.proto`) is the one gRPC service the API
*serves*; the engine is the client. Control plane only: no audio, no per-frame work, no model.
Run as its own compose service `internal-rpc` (the backend image, `python -m app.internal_rpc`,
port 8720, **no published port**).

| Concern | Home |
|---|---|
| Server wiring, bounds (`maximum_concurrent_rpcs`, message size, keepalive, grace stop), `serve()` | `server.py` |
| Internal-secret interceptor (constant-time compare), `require_session` (token check) | `auth.py` |
| `Heartbeat`, `Checkpoint`, `SessionEnded`, `GetProfileCentroids`, `ValidateIndexVersion` handlers: thin, one DB session per call, bounded thread pool, deadlines, status mapping | `servicer.py` |
| Request checks and wire messages of the two voiceprint RPCs | `profile_control.py` |
| What a voiceprint scope is, its version, the rows | `services/live/profile_scope.py` (+ `profile_scope_queries.py`, `bands.py`) |
| What `SessionEnded` and `Checkpoint` carry on the wire (proto to service types) | `live_control.py` |
| What a checkpoint is, its bounds, the rows | `services/live/checkpoints.py` (+ `checkpoint_queries.py`) |
| What a heartbeat does to the row | `services/live/heartbeat.py` |

## Rules

- **Two checks on every call, in this order**: the secret (`authorization: Bearer <secret>`, from
  `OT_ENGINE_INTERNAL_SECRET_FILE`; with no secret the server refuses to start) then the live token
  (`services/live/tokens.verify_live_token_for_control`: signature, `aud`, `typ`, `kid`, session
  state, and `eng` equals the calling engine, which every call names in its `ot-engine-name`
  metadata, the engine's `live.engine_name`). A call naming no engine is refused the same way.
  Every token failure is one status, `PERMISSION_DENIED` with one message; the engine ends the
  session `revoked`.
- **`SessionEnded` is idempotent**, so its token check also accepts a session already `ended`
  (`servicer.ENDED_OK_STATES`); a session the sweeper closed (`abandoned`, `recovered`) is refused.
  `Heartbeat` accepts only `minted`/`open` rows (a session `ending` is refused).
- **Heartbeat refusals persist.** A refused heartbeat moves the row to `ending` with its reason
  (`revoked`, `max_duration`) and commits, so a later heartbeat cannot revive it.
- **Handlers never block the loop.** Database work runs on a `ThreadPoolExecutor` smaller than the
  SQL pool, each call bounded by `asyncio.wait_for` (`DEADLINE_EXCEEDED`).
- **`Checkpoint` is idempotent on `(session, seq)`** (`ON CONFLICT DO NOTHING`; the first copy
  stands), counts as a sign of life (opens a `minted` row, touches `last_heartbeat_at`), keeps
  the archive the engine last reported (`live_session.archive`: `object_key`, `upload_id`,
  `parts`) and is accepted in `minted`/`open`/`ending`. `seq` outside `1..2^31-1`, more than
  2000 segments or more than 10 000 archive parts is `INVALID_ARGUMENT`. The draft of a
  finished session is its checkpoints' segments (read by `seq`, 100 rows a page) followed by
  the `SessionEnded` tail; finalising deletes the checkpoint rows. The engine checkpoints only
  finished (`eou`) utterances, in order; when a sent utterance changes later (a speaker relabel)
  or a checkpoint was never acknowledged, the tail re-sends every segment from the first such
  one, and `draft.merge_tail` drops the stored segments that start at or after the tail's first
  start (the relabel rule, `engine/crates/ot-engine-live/src/segments.rs`).
- **Voiceprint scope (contract for the engine's host index, L4-G1, and the checkpoint lane).**
  The scope is derived from the session row the token names; the request's `profile_uuids` can
  only narrow it (empty = the whole scope). `GetProfileCentroids` streams messages that all carry
  `scope_key`, `scope_version`, `embedding_model`, `model_revision`, `math`; `bands` is on the
  first only; rows are <= 1000 per message, L2-normalised 256 x f32 little-endian, `version` =
  microseconds of the profile's last voiceprint rebuild; the final message has `last = true`
  and `not_visible` (requested ids outside the scope or without a vector now: tombstone them).
  `ValidateIndexVersion` answers `current` (equality with the scope's version, which also covers
  the model revision) and `voiceprints_allowed`; `false` means drop the index.
  Statuses: `FAILED_PRECONDITION` = voiceprints are not allowed for this session (run without
  identity, do **not** end the session); `UNAVAILABLE` = the speaker index cannot be read
  (retry, do not treat as "no voiceprints"); `INVALID_ARGUMENT` = a profile id is not 16 bytes
  or more than 5000 are named; `PERMISSION_DENIED` as for every call.
- **Index identity and events (for L4-G1).** `scope_key` is `<owner>:<org>` with `-` for a
  personal scope; `owner` is the token's `fk` claim and `org` the HMAC of the organisation uuid,
  the same values `voiceprint_changes` events carry (`services/live/voiceprint_events.py`). An
  `upsert` for an index whose owner or org matches: call `GetProfileCentroids(token, [uuid])`.
  A `delete`: tombstone in every index, no call. A `scope_changed`: re-validate every loaded
  index (the event names who changed, not who is affected; both null = everyone). Re-validate
  every index at each session start and every 60 s regardless; pub/sub is at most once.
- The match bands are raw cosine and come from Python only (`services/live/bands.py`); the
  default display is `suggestion_only` until `live.identity_display` is raised (H-2).
- One API serves every engine of a deployment (one per card with `--gpu-scale`). All engines
  hold the same internal secret, so the engine name binds a token to the engine it was minted
  for; it does not authenticate one engine against another.
