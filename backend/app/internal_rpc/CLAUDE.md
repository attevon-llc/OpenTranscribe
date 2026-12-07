# app/internal_rpc: the engine's calls into the API (issue #69)

`LiveControlService` (`engine/proto/ot_engine/v1/engine.proto`) is the one gRPC service the API
*serves*; the engine is the client. Control plane only: no audio, no per-frame work, no model.
Run as its own compose service `internal-rpc` (the backend image, `python -m app.internal_rpc`,
port 8720, **no published port**).

| Concern | Home |
|---|---|
| Server wiring, bounds (`maximum_concurrent_rpcs`, message size, keepalive, grace stop), `serve()` | `server.py` |
| Internal-secret interceptor (constant-time compare), `require_session` (token check) | `auth.py` |
| `Heartbeat`, `SessionEnded` handlers: thin, one DB session per call, bounded thread pool, deadlines, status mapping | `servicer.py` |
| What `SessionEnded` does (draft, finalise, batch hand-off) | `live_control.py` |
| What a heartbeat does to the row | `services/live/heartbeat.py` |

## Rules

- **Two checks on every call, in this order**: the secret (`authorization: Bearer <secret>`, from
  `OT_ENGINE_INTERNAL_SECRET_FILE`; with no secret the server refuses to start) then the live token
  (`services/live/tokens.verify_live_token_for_control`: signature, `aud`, `typ`, `kid`, session
  state, and `eng` equals the engine this API serves, `engine_pick.engine_name()`). Every token
  failure is one status, `PERMISSION_DENIED` with one message; the engine ends the session `revoked`.
- **`SessionEnded` is idempotent**, so its token check also accepts a session already `ended`
  (`servicer.ENDED_OK_STATES`); a session the sweeper closed (`abandoned`, `recovered`) is refused.
  `Heartbeat` accepts only `minted`/`open` rows (a session `ending` is refused).
- **Heartbeat refusals persist.** A refused heartbeat moves the row to `ending` with its reason
  (`revoked`, `max_duration`) and commits, so a later heartbeat cannot revive it.
- **Handlers never block the loop.** Database work runs on a `ThreadPoolExecutor` smaller than the
  SQL pool, each call bounded by `asyncio.wait_for` (`DEADLINE_EXCEEDED`).
- Methods not served here (`GetProfileCentroids`, `ValidateIndexVersion`, `Checkpoint`) answer
  `UNIMPLEMENTED` from the generated base class until their lanes land.
- The engine is single per deployment today: the caller's identity is the configured engine name,
  not a per-call header. A second engine needs the engine to send its name as call metadata.
