# assert-inert, capabilities, environment-only settings

Detail moved out of `backend/app/core/CLAUDE.md`.

## assert-inert (#898): `inert.py`, `inert_reach.py`, `api/inert_routes.py`

Proves a visit cannot start background work (the public demo's acceptance test, #628, exit
criterion E1). `api/inert_routes.py` is the Starlette-aware half, kept in the HTTP layer by
`guard-api-boundary`. Verdict is `INERT` (exit 0), `NOT INERT` (1) or **`NOT MEASURED` (3)**.

1. **Publish counter.** The one `before_task_publish` receiver in `celery.py` calls
   `inert.record_task_published(sender)` before the queue-wait stamp, incrementing
   `celery_tasks_published_total{task}`. `PublishWindow` diffs it around a crawl, after a self-test
   publish (`opentranscribe.inert.probe`) through the same signal. If the count does not move the
   result is `NOT MEASURED`, never a zero: Celery's `Signal.send` swallows receiver exceptions. The
   counter is per process (the API process counts what requests published).
2. **Route model** (`api/inert_routes.model_routes`). Branches on the Starlette route type: `Route`,
   `WebSocketRoute` (`WEBSOCKET`, `bypasses_http_middleware=True`: `BaseHTTPMiddleware` passes
   non-`http` scopes through, so an HTTP-middleware demo guard cannot cover `/api/ws`), `Mount`
   (recursed), anything else fails closed as `unmodelled`. Per route it walks the endpoint and its
   dependency tree by AST to a `.delay`/`.apply_async`/`send_task` or `BackgroundTasks.add_task`
   (in-process, invisible to the counter) and prints the chain with `file:line`. It is
   flow-insensitive and a lower bound; the runtime counter is the proof.
3. **Beat plane.** `celery_beat.BEAT_ENTRY_EFFECT` classifies every entry as `read-only`, `mutating`
   or `ingest`. Adding a beat entry means classifying it there.

Gate: `tests/unit/core/test_inert_checker.py` + `test_beat_entry_effects.py`; `GET_ROUTES_THAT_ENQUEUE`
is a ratchet (a new safe-method route that reaches a publish fails; a route made inert leaves the
fixture in the same change). On a deployment: `python -m app.scripts.assert_inert [--json]` in the
backend container (`app.core` may not import `app.main`, so the entry point is `app/scripts/`).
NOT MEASURED also covers fewer than `MIN_ROUTES_MODELLED` routes and any unresolved import;
MUTATING/INGEST beat entries fail unless `probe_demo_publish_refusal()` proves `DEMO_MODE` refuses
publishes. `scripts/ops/demo/demo-reset.sh` gates on the exit code.

## Capabilities (`capabilities.py`)

- Server-driven feature gating: `require_capability()` dependency, `set_capability_resolver()` for
  the cloud edition, plus the audience taxonomy.
- ⚠️ A registered resolver's result **fails closed** (#868, `CLOUD_SEAM_VERSION` 6): only an explicit
  `True` grants. Omitted keys, non-bool values, `None` or a raising resolver all deny. Test doubles
  that override one key must spread `{**COMMUNITY_CAPABILITIES, key: value}`.
- Deployment-locked user settings (#1109) go through `locked_settings.py`
  (`effective_whisper_model`, `locked_transcription_fields`): enforce them wherever the value is USED
  (endpoint and task), no platform-admin bypass. Task-time reads pass no request, so those keys
  resolve per deployment, not per tier.
- **Viewer overlay (#1274, `CLOUD_SEAM_VERSION` 10).** `GET /system/capabilities` returns
  `get_capabilities_for_viewer(request, user)`: for platform staff (`is_platform_staff` = active
  `is_superuser`, also `require_capability`'s bypass) every key in `PLATFORM_OVERLAY_KEYS` (platform
  audience minus `NO_PLATFORM_BYPASS`) reads `True` whatever the resolver said. Tenants, plain admins
  and anonymous callers get the resolver's answer untouched. The overlay is core's; resolvers do not
  re-implement it. **Adding a `require_capability(key, platform_admin_bypass=False)` gate (or a
  deployment-locked key enforced elsewhere) means declaring the key in `NO_PLATFORM_BYPASS`**
  (`require_capability` raises `ValueError` at import otherwise). The response is `private, no-store`
  with `Vary: Cookie, Authorization`. A resolver must handle `request=None` and an anonymous request.

## Settings that stay environment-only (issue #566, D15/D15b)

Decided per setting; do not add UI fields or `SystemSettings` keys for these without a new decision:

- Search fusion knobs (`SEARCH_FUSION_STRATEGY`, RRF constants) and index topology
  (`OPENSEARCH_*_INDEX_SHARDS`/`REPLICAS`, index timeouts): need a reindex or are operator capacity.
- Whisper model and mode (`WHISPER_MODEL`, `WHISPER_HYBRID_MODE`, other `WHISPER_*`): tied to the
  model cache and the GPU image.
- YouTube transport (`YOUTUBE_DOWNLOAD_RATE_LIMIT`, `YOUTUBE_COOKIE_*`, `YOUTUBE_PLAYLIST_STAGGER_*`,
  `YOUTUBE_PRE_DOWNLOAD_JITTER_*`): host and network specific.
- Chunk sizing: deferred (D15b), no recorded provenance to justify a UI.
- GPU placement, FIPS mode and bootstrap values read before a database session exists.

What did move (DB-backed, seeded once from the old env value, never read again): the five
`youtube.*` policy keys (`core/youtube_defaults.py`) and the `transcription.default_vad_*` keys.
`tests/unit/media_sources/test_moved_env_settings_not_in_template.py` fails if any of those names returns as an
active line in `.env.example`.
