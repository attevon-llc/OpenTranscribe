# backend/app/utils — shared helpers

## Purpose

Low-dependency helpers shared by endpoints, services and Celery tasks. Anything with real domain
logic belongs in `app/services`. These modules load in **all three worker flavors** (API, GPU,
CPU/redaction), so keep heavy imports lazy. `README.md` here is the short public version.

## Key files — single-home rules

- `time_format.py` — **the only home for backend timestamp formatting** (`format_timestamp_simple`,
  `format_srt_timestamp`). Display formatting of durations/status/sizes is
  `services/files/formatting_service.py`.
- `websocket_notify.py` — `send_ws_event(user_id, type, data)` is the raw, **quarantine-blind**
  primitive (Redis publish; `api/websockets/` fans out). **Anything that identifies a
  `MediaFile`** (filename, title, thumbnail, a speaker tied to a recording) goes through
  `services/notifications/file_ws_event.py::send_ws_event_for_file(user_id, type, data, *,
  file_id=… | file_uuid=… | file_uuids=…)` (#908), which consults
  `services/files/file_availability.py` (`is_notification_suppressed`,
  `is_notification_suppressed_for_uuid`, `filter_suppressed_file_uuids`) first. Exactly one
  selector is required (zero or several raises `TypeError`). Both return bool and never raise at
  runtime. `tests/unit/tooling/test_ws_event_quarantine_discipline.py` AST-scans `app/` for a direct
  `send_ws_event` call off its reasoned allowlist and for any raw
  `.publish("websocket_notifications", …)`.
- `content_disposition.py` — `attachment_header(name, disposition=...)` is **the only place a
  `Content-Disposition` value is built** (#1283): Starlette encodes headers latin-1, so a raw
  non-ASCII filename is an HTTP 500 and a quote or CR/LF breaks out of the header. It emits an
  ASCII fallback plus `filename*=UTF-8''...` and strips control/bidi characters and path
  separators. `tests/unit/tooling/test_content_disposition_convention.py` fails on any other value;
  the presign path (`services/storage/presigned.py`) uses it too.
- `speaker_labels.py` — **the only home for a speaker's canonical display label**
  (`canonical_speaker_label`; the row form is in `services/privacy/redact_view.py`). Priority:
  `display_name` (a human) > a `suggested_name` a **voiceprint** produced (`suggestion_source` in
  `EMBEDDING_SUGGESTION_SOURCES`) at `confidence >= 0.75` > the diarizer `name` >
  `UNKNOWN_SPEAKER_LABEL`. An LLM suggestion, or one of unknown provenance, **never** becomes the
  label (owner decision 2026-10-12; #605). Select `Speaker.suggestion_source` wherever you query
  columns. Detail: `app/services/CLAUDE.md`.
- `media_types.py` — `normalize_media_content_type()` is **the only place media MIME aliases are
  folded** (`audio/vnd.wave`/`audio/x-wav` -> `audio/wav`, ...; #1044). Never store a browser- or
  `mimetypes`-supplied type raw (Firefox on Linux and Python 3.14 say `audio/vnd.wave`, which
  browsers won't play). Frontend twin: `$lib/utils/mediaType.ts`; keep the alias tables in sync.
  `file_extension()` is the one filename/object-key extension helper;
  `audio_processor.get_audio_file_extension` deliberately keeps `os.path.splitext`.
- `speaker_stats.py` — **the one talk-time tally** (`tally_by_speaker(segments, label)`): sums per
  `speaker_id`, labels once per speaker at the edge. `services/files/analytics_service.py` uses the
  raw `SPEAKER_##`, `services/transcripts/transcript_builders.compute_speaker_stats` the display
  label. A missing time is zero seconds.
- `db_helpers.py` — tenant-stamp predicates (`org_stamp_is`, `owned_in_tenant`) over
  `core/tenancy`; the query-level scope is `services/access/tenant_scope.py`.
- `services/access/uuid_helpers.py` (not here: it queries models and services) is the hybrid-ID +
  permission chokepoint; order: load the row, platform bypass asked about the LOADED row's tenant,
  takedown 404, public, tenant gate, owner, shares.
- `services/system/stats_helpers.py::get_queue_depths()` is a thin caller of
  `app.core.celery_metrics.queue_snapshot`, the single source of Celery queue measurement (#892).
  Never add a local `LLEN`/pipeline.
- **No authorization decorators here; do not reintroduce one.** the old authorization-decorator module was deleted
  (#450): zero call sites, kwargs-only gates (a positional call skipped the check) and a
  `require_verified_user` that gated on `is_active`. Authorization is a FastAPI `Depends`
  (`api/endpoints/auth/dependencies.py` for privilege, `uuid_helpers` for resource access).
- Paging is `app/db/keyset.py` (see `app/db/CLAUDE.md`). The offset/limit `paginate()` and
  `PageParams` are gone: `OFFSET` repeats or skips rows under concurrent writes, and
  `scripts/guards/check_sql_layer.py` refuses it.
- `encryption.py`, `task_secret_handoff.py` and the dedup fingerprints: **every stored secret goes
  through `encryption.py` (AES-GCM, `v4:`; never call `_derive_key_v3` on a read path; changing
  `HKDF_INFO_V4`/`SALT_SIZE`/`PBKDF2_ITERATIONS_V3` orphans ciphertext); a credential is never a
  Celery task argument (`task_secret_handoff.py`); `decrypt_*` returns `None` only for empty input
  and otherwise raises `SecretDecryptionError`.** Detail: `backend/app/utils/notes/secrets-and-dedup.md`.
- `uuid7.py` — RFC 9562 UUIDv7, the `default=` for every model `uuid` column.
- `scratch_volume.py` — cross-worker WAV handoff at `/scratch/opentranscribe`. **Presence of the
  mount is the feature flag**; there is no enable/disable env var.
- `task_lock.py` — Redis lock preventing overlapping periodic tasks: a lease the holder renews
  (`redis_lease.py`, `TASK_LOCK_LEASE_SECONDS`); never delete another process's lock to "recover"
  it. Fails CLOSED when Redis is down unless the key is in `FAIL_OPEN_LOCKS` with a reason.
  `task_utils.py` has task records and status transitions; `error_classification.py` separates
  permanent from retriable failures.
- `services/jobs/task_cancel.py::cancel_active_task` is **phase one of a two-phase stop** (#823),
  not a termination: it arms `core/task_cancellation.request_cancel`, writes
  `FileStatus.CANCELLING` (we asked; the worker writes `CANCELLED` once it has stood down),
  **retains** `active_task_id` and queues `transcription.reconcile_cancellation` as a bounded
  backstop. It no longer calls `celery_app.control.revoke` (dead on every pool type); see
  `app/tasks/CLAUDE.md`. Stuck-file recovery and the retry reset are
  `services/jobs/stuck_file_recovery.py` and `services/jobs/file_retry.py`.
- `services/summaries/text_preprocessing.py` — **topics/collections extraction ONLY**; never for
  summarization or speaker ID (it strips the grammar those need).
- Pipeline math is in services now (`services/diarization/segment_dedup.py`,
  `segment_postprocess.py`, `services/transcription/rttm.py`); see
  `backend/app/services/diarization/CLAUDE.md`. Speaker turns reach text through ONE merge,
  `services/diarization/speaker_assigner.assign_speakers`; the cloud-only midpoint merge was
  deleted (#1226).
- `benchmark_timing.py` — instrumentation gated on `ENABLE_BENCHMARK_TIMING`; production pays zero.
- `audio_stream.py` — the one audio-track rule (#1263): **no Python code starts ffmpeg** (the
  engine decodes; `tests/unit/tooling/test_audio_stream_choice.py` fails on any Python ffmpeg call).
  Every engine request that decodes audio carries `audio_stream_index` (None = first stream);
  `effective_audio_index` resolves the ordinal. A non-first track also needs a playback rendition
  built from it; `api/endpoints/files/audio_track.py` drops the old rendition, cached audio and
  waveform when the choice changes. `language_mismatch` compares through
  `utils/language.normalize_language`, so `pt`/`por` agree.
- `lite_mode.py` — `refuse_on_lite`, `plan_refusal` (the 409 for local options on the lite image).

## Conventions / patterns

- No `app.api` imports from here. Import-linter also forbids `cloud` and managed-edition vendor
  imports; see `backend/app/core/CLAUDE.md`.
- Optional heavy deps (pyannote.metrics, meeteval, torch) are imported **inside** the function that
  needs them so these modules stay importable on CPU-only workers and in fast unit tests.
- Best-effort side paths (cache invalidation, WS publish, metrics) log and swallow; they must never
  break the write they accompany.

## Traps

- ⚠️ **GPU device selection: do NOT set `CUDA_VISIBLE_DEVICES=$GPU_DEVICE_ID` next to a compose
  `device_ids` reservation.** Docker already exposes the reserved card as ordinal 0; adding it
  gives `cuInit` -> 100 and a worker that silently runs on CPU while reporting healthy. Use
  `scripts/engine/gpu-device-order-probe.py` to check which card you got. Detail:
  `backend/app/utils/notes/gpu-device-selection.md`.
- **NLTK is gone from Python.** Sentence splitting, stopwords, Snowball stems and word tokens are
  the engine's Rust ports (`engine_client.text`), held equal to NLTK 3.10.4 by the goldens under
  `backend/tests/fixtures/engine_*`. There is no Python fallback: with no engine the call raises
  `engine_client.text.TextUnavailableError`, so a result never depends on which process ran it.
  Only `punkt_tab` remains on disk, as data the engine reads (`scripts/ops/model_download/nltk.py`,
  pinned by sha256).
- **Dedup fingerprints (`imohash`, `file_hash`) are not collision-resistant**: never use either for
  security-sensitive equality; `check_duplicate_by_fingerprint` matches both columns on purpose.
