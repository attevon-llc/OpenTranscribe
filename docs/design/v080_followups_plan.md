# v0.8.0 follow-ups: design and scope for the combined December release

**Status (2026-12-09):** mostly merged into the December release (staging branch `integration/dec-next`); the plan
body below is unchanged and still describes the intent. Merged: FU-01 (reservations gone), FU-02 and FU-03 (light tier,
Parakeet 110M; `e29ea8e2c`), FU-04 (catalog profile refusal; `5b3bfca3e`), FU-05 (compat routes removed; `7d88663a9`),
FU-06 (shared CPU pool; `1d03afaed`), FU-07 (close code 4003; `d7b610298`), FU-09 to FU-13 (live backend and capacity;
A6000 measured, 3080 Ti streaming slots provisional), FU-15 (Holdings RPC), FU-16 (`2d01daeb7` and others), FU-17
(fleet registry; `40e7ab1ae`), FU-18 and FU-19, FU-22 (live AlignAtt built and now the live default; `61fe1850a`), FU-24
(docs; `407fcdf25`), FU-25 (speakrs patch; `c987224bb`), FU-27. Still open or unverified: FU-08 (provider label),
FU-14 (engine image legs declared, built only for sm_86), FU-20 (INT8 opt-in and one-pass alignment decided by the GPU
session), FU-21 (pytest collection, #778), FU-23 (import UX), FU-26 (upstream requests, held on purpose), and the
multi-GPU tests, which wait for the final wave.
**Base:** `integration/v0100` @ `b481a8c3f` (v0.7.0 + v0.8.0 + v0.10.0).
**Scope rule:** no known follow-up is deferred to a later release. Each item below is built in this
release. An item that exists to *decide* something (a conditional feature) is built now and ships
behind a setting whose default a measurement sets; an item is dropped only when it is measured
negative, and the result is written down.
**Out of scope:** this repository is the open-source, self-hosted application. Nothing here is
specific to a cloud provider's accounts, IAM roles or managed services; generic S3-compatible
storage is in scope.

Item ids are `FU-nn`. Each item lists what it is, why it matters, the verified state of the code
(file:line on the base tree), the documented pattern to use, the tests (red first), size (S/M/L),
risk and dependencies.

---

## 0. Summary

- 27 items are planned (§2.3). 9 follow-ups from the v0.8.0 work are already done and are listed
  with proof (§2.1); 5 are being built under other plans (§2.2).
- The large items are the NVIDIA streaming live backend (FU-09), engine image legs for CPU/arm64 and
  other CUDA generations (FU-14), multiple engines and one engine per card (FU-17), GPU VAD and
  Whisper decode-loop speed (FU-20), and AlignAtt for live Whisper (FU-22). §7 gives the minimum
  shippable scope of each.
- Live capacity cannot be measured on GPUs the project does not have. Those profile values ship
  marked *provisional*, the engine says so at start and in `/healthz`, and operators measure their own
  card with one command (FU-10).
- Published measurements use only datasets cleared by the licence audit in
  `docs/whitepaper/datasets.md` (AMI test split, ICSI s8). FU-27 removes the excluded recording from
  the paper driver's defaults.

---

## 1. Rules that apply to every item

- **Standards:** Rust fmt/clippy/tests as gates; Python ruff/mypy/bandit, SQL only in the repository
  layer with a query-plan test per new query; thin, non-blocking API handlers; Docker multi-stage, slim,
  non-root; Svelte with `$lib` aliases, light/dark parity, all 12 locales; conventional commits with one
  scope; pre-commit both tiers through `scripts/dev/safe-precommit.sh`; findings are fixed, never silenced.
- **Red first:** every new test is seen failing against the old code before the fix.
- **Documented patterns first:** each item names the official documentation or library feature it
  uses; custom code is justified against it.
- **Measurements:** run on real recordings already in the repository's benchmark sets, never synthetic
  media; results committed under `docs/results/benchmarks/v080/` use only licence-cleared datasets.
- **GPU identity and determinism gates** stay green after any engine change: batch-invariance probes,
  the solo-vs-concurrent identity test (`native_concurrency_gpu.rs`), and the parity rows in
  `parity_thresholds.json` via `scripts/bench/parity_gate.py`.

---

## 2. Inventory (verified against the code, tree `b481a8c3f`)

### 2.1 Already done

| Item | Proof |
|---|---|
| `engine.pipeline_backend` default flip (old L3-C step 1) | No `pipeline_backend` left in `backend/app`; the Python ML path is deleted; the engine is in every default stack. The rest of L3-C is FU-01. |
| speakrs VRAM lease (gender classifier counted beside it) | `3c9cc8d49`; `engine/config/profiles/rtx3080ti-12g.toml:59-80`. GPU confirmation is part of the release test run. |
| SpeakerTimeline accessibility ratchet red | `bb011bdb3`. |
| #779 test-audit BACKLOG allowlist | `backend/tests/parity/audit-allowlist.txt` has no `BACKLOG` entries. |
| #1232 search-ready latency metric | `backend/app/core/metrics.py:136` `search_ready_latency_seconds`. |
| #1213 404 concealment across the file API | `backend/tests/unit/files/test_file_route_conceal_guard.py`. |
| #1171 stage waterfall | `4a890e824`, `9ab744463`. |
| One LLM egress classifier | `c81555d33`. |
| `LLMApiKeyField` key toggle reachable by keyboard | fixed in the v0.10.0 UI fixes. |

### 2.2 Built under other plans (not repeated here)

| Item | Where |
|---|---|
| Password show/hide toggles with `tabindex="-1"` (`frontend/src/components/settings/UserProfileSettings.svelte:234,254,277`) | release-fix batch |
| Transcript-import error reason codes (today one fixed sentence, `backend/app/services/transcript_import/submit.py:75,78`) | release-fix batch |
| Release `85-smoke` capability probe for the engine. Note: the probe still runs `import torch` (`scripts/release/85-smoke.sh:132`) and no backend requirements file pins torch any more, so the backend/lite capability check must change too | release-fix batch |
| Release `40-build` baked-version check for the engine (`engine/Dockerfile.prod` bakes no `APP_VERSION`) | release-fix batch |
| Live-session archive: true WAV header at assembly (supersedes re-uploading the header part), segmented archive, store hygiene | the live archive design notes |

### 2.3 Planned

| ID | Item | Why | Verified state | Size | Risk |
|---|---|---|---|---|---|
| FU-01 | L3-C remainder: GPU reservations off Python services; `REDACTION_MODEL_VERSION` decision; unread GPU settings removed | Python runs no CUDA but still reserves cards; stale knobs mislead | `deploy/compose/docker-compose.gpu.yml:31-33,46-47`; `deploy/compose/docker-compose.gpu-scale.yml:86-88`; `backend/app/core/redaction_defaults.py:26` = `"v1"`; `.env.example:565,677,679` | M | M |
| FU-02 | Light Whisper tier served by the engine (tiny/base/small and `.en`, distil-large-v3 if it passes) and a 4 GB budget class (#511) | GPU-less, small-card and lite hosts have no local ASR (below 6 GB no ASR: `docs/results/benchmarks/v080/gpum/closing-511.md`) | Catalog lists them (`backend/app/core/local_asr_catalog.py:336-392`); only `large-v3-turbo` has a native set (`engine/models/manifest.toml:110`) | L | M |
| FU-03 | Parakeet TDT-CTC 110M (conditional) | Small English model for light cards | Not started; upstream patch ledger `engine/upstream/UPSTREAM_PRS.md` | M | M |
| FU-04 | Engine-side catalog profile refusal (`self_hosted`/`hosted`) | Only the API filters; a direct engine call can run a non-commercial model on a hosted deployment | `backend/app/services/local_models/catalog_profile.py:8`; engine descriptors carry `commercial_use` (`engine/crates/ot-engine-asr/src/descriptors.rs:92-94`), nothing refuses | M | L |
| FU-05 | Remove engine compat routes `/diarize`, `/embed_window` | No caller; dead attack surface | `engine/crates/ot-engine-server/src/http/compat.rs:57-58`, wired at `src/diar/mod.rs:202`; fuzz `engine/fuzz/fuzz_targets/compat_requests.rs` | S | L |
| FU-06 | One shared CPU compute pool; Whisper CPU weights packed once at load | Two rayon pools oversubscribe the `[cpu]` budget; per-call repack wastes CPU | `Compute::new` in `engine/crates/ot-whisper/src/cpu/mod.rs:60` and `ot-encoder/src/cpu/mod.rs:54`; budget `ot-engine-server/src/cpu.rs:29-76` | M | M |
| FU-07 | Live close code 4003 always delivered | Same drop-after-send defect fixed for 4004 (`801ee45e2`) | `engine/crates/ot-engine-live/src/ws.rs:93,150-157` | S | L |
| FU-08 | Pipeline provider label `ot-engine` in the UI | Backend emits `ot-engine` (`backend/app/services/transcription/pipeline_plan.py:275`); the UI keeps a dead `native` key and impossible fixtures | `frontend/src/lib/settings/pipelineKeys.ts:44`, `pipelineViewFixtures.ts:61,67,112`, `components/ProcessingProvenance.test.ts:41`, `lib/types/media.ts:246` | S | L |
| FU-09 | NVIDIA streaming live backend and its model set (`max_streams` > 0) | Lowest-latency live engine; the protocol already names it | `engine/config/defaults.toml:567` `max_streams = 0`; `LiveEngineKind::NvidiaStreaming` routed (`ot-engine-live/src/service.rs:159`) with no backend; scriptrs 0.5.1 ships `StreamingModel` | L | H |
| FU-10 | Live capacity per card: measuring command, provenance for every live value, honest provisional profiles | Re-decode slots are "PROVISIONAL, NOT MEASURED" (`defaults.toml:572-583`); the tuner does not sweep live caps (`ot-engine-bench/src/tune/space.rs:12-13`) | `profiles/a6000-48g.toml:2`, `t4-16g.toml:2` provisional | M | M |
| FU-11 | Live diarization consolidation and `speaker_relabel` (conditional) | Label stability in long sessions | Designed, not built (the live transcription prior-art notes) | M–L | M |
| FU-12 | Live AIMD control loop over batch sizes (conditional) | Live p95 under batch load | Static cap only (`engine/crates/ot-engine-gpu/src/sched.rs`) | M | M |
| FU-13 | Device-resident voiceprint index (conditional) | Live speaker ID at large profile counts | Host index only (prior-art plan §2.6) | M–L | M |
| FU-14 | Engine image legs: `cpu` (amd64 + arm64), CUDA `rtx40` (sm_89), `rtx50`, `sm90`, `sm75` | Lite and arm64 hosts have no engine image (#1231, #713); the CUDA image targets sm_86 only | `scripts/build/docker-build-push.sh list-platforms`: engine `cuda linux/amd64`; `engine/Dockerfile.prod:93` | L | H |
| FU-15 | Engine erasure evidence: read-only `Holdings` RPC; Forget counts in the erasure receipt | Forget's counts are discarded (`backend/app/services/files/file_cleanup_service.py:413`); no test can show the engine holds nothing after a purge | `engine/proto/ot_engine/v1/engine.proto:77-79,776-790`; `backend/tests/integration/test_deletion_residue_live.py` checks no engine state | M | L |
| FU-16 | Small backend/engine fixes: retry and recover paths release the pooled DB session before dispatch; k-NN stats in the load report (#1385); `content.export` audit carries `include_summary`; `openai.upload_dir` derives from `scratch.spool_dir` | Pool exhaustion seen in the release tests; last #1385 item; audit completeness; config that breaks when the spool moves | `backend/app/services/jobs/task_recovery_retry.py` and recover sweeps; no `_plugins/_knn/stats` reader; `engine/config/defaults.toml:485` | S–M | L |
| FU-17 | Multiple engines: registry, dispatcher, drain, fleet metrics; one engine per card | Multi-GPU hosts use one card; `--gpu-scale` still scales Python workers that touch no GPU | `backend/app/engine_client/location.py` single `OT_ENGINE_URL` | L | H |
| FU-18 | Forbidden-GPU policy from configuration everywhere in the tooling | Tools hard-code one host's rule | `scripts/bench/perf/load/sampler.py` `FORBIDDEN_GPUS = frozenset({0})` | S | L |
| FU-19 | Test harness: CI smoke of the FFmpeg.wasm core; PKI/mTLS leg ready to run; deterministic visual baselines | The wasm `INCOMING_MODULE_JS_API` regression returned once unseen; PKI e2e is always skipped; About-page visuals drift | CI only caches the core (`.github/workflows/pre-commit.yml:139-149`); `backend/tests/e2e/test_pki.py:30-33`; `scripts/ops/pki/run-pki-e2e-leg.sh` | M | L |
| FU-20 | Engine speed: (a) INT8 Whisper host overhead and `ot-engine models export-whisper --dtype`; (b) Whisper decode loop (decoder attention, beam search, decode GEMMs); (c) VAD: CPU hot path, then Silero on the GPU | CPU Silero VAD is 80–90 % of a job's wall under load (`docs/results/benchmarks/v080/gpum/README.md:90-108`); the INT8 encoder is 11 % slower whole-file though its kernels are 16 % faster (the quantization design notes:441-452`) | VAD CPU-only (`engine/crates/ot-engine-vad/src/lib.rs:8-17`); export only in `ot-whisper-bench`, not in `ot-engine models` (`models_cli.rs:28-42`) | L | H |
| FU-21 | #778 pytest collection time; mutation-test survivors of the six stale modules | Collection dominates short runs; the mutation phase reports NOT MEASURED | `scripts/notes/dev-test-gate.md:211-220` | M | L |
| FU-22 | AlignAtt commit policy for live Whisper (conditional) | Whisper live finalisation has no latency margin (prior-art plan `:391`) | LocalAgreement-2 ships; no hook in the decode loop | L | H |
| FU-23 | Import and connection-dialog UX: collection picker, "no voiceprint" text on imported speakers, duplicate-cue counts; connection stepper focuses its heading on open | Completes the transcript-import flow; WAI-ARIA dialog focus | `frontend/src/components/import/ImportTranscriptDialog.svelte`; `components/settings/llm/ConnectionStepper.svelte` | M | L |
| FU-24 | Documentation to the engine reality | README names WhisperX/PyAnnote; `BATCH_SIZE` still documented; no scale-out, light-tier or live-capacity pages | `README.md`, `README-OFFLINE.md`, `docs-site/docs/` | M | L |
| FU-25 | Short-recording voiceprint skew: zero padding of the last 10 s chunk skews centroids of speakers heard only there | Voiceprint quality on short clips | Observed in the v0.8.0 engine tests (30 s fixture fixes the test, not the behaviour) | M | H (changes the voiceprint space) |
| FU-26 | Upstream patch requests to scriptrs/speakrs/cudakit, held until the engine passes end to end | The ledger releases them after a green end-to-end run | `engine/upstream/UPSTREAM_PRS.md` | S | L |
| FU-27 | Paper benchmark driver uses only licence-cleared recordings | The dataset audit excludes the Karpathy recording; the driver still names it by default | `scripts/bench/paper_bench/systems.py:148-150,162,167`; `docs/results/benchmark-corpus/paper_timing_t8.json:12-19` | S | L |

Not planned, with reason: a Streaming Sortformer evaluation (its models cap the speaker count, which
conflicts with the requirement that diarization finds any number of speakers; §8 Q5).

---

## 3. Design per item

### FU-01 L3-C remainder
- Remove `deploy.resources.reservations.devices` from `celery-worker`, `celery-cpu-worker` and
  `celery-worker-gpu-scaled`; only `ot-engine` (and opt-in GPU test overlays such as the local LLM or
  TEI embeddings, each listed with its reason) reserve a device. Prove first that nothing under
  `backend/app` opens a device. Docs: https://docs.docker.com/compose/how-tos/gpu-support/.
- `REDACTION_MODEL_VERSION`: the detectors moved from Python to the engine's text roles. Bump to `"v2"`
  (library-wide re-detection, `backend/app/tasks/redaction/redaction_task.py:245-261`) unless every detector's
  parity row is exact (`engine/crates/ot-engine-text/tests/gliner_parity.rs`,
  `engine/crates/ot-pii/tests/golden_patterns.rs`, the spaCy parity tests). The evidence is written beside
  the constant either way.
- `GPU_CONCURRENT_REQUESTS`, `TORCH_DEVICE`, `COMPUTE_TYPE`, `BATCH_SIZE`: delete every one no code reads
  (compose, `.env.example`, docs).
- **Tests:** a compose test over every `docker-compose*.yml` asserting which services reserve devices
  (red today); a pin test for the version; `test_env_template_sync` stays green.
- **Depends on:** the live-archive store-hygiene change to `.env.example` (merge order only).

### FU-02 Light Whisper tier
- Native sets per size at pinned Hugging Face revisions with sha256 in `engine/models/manifest.toml`,
  produced by the engine's own exporter (FU-20a) — never hand-made weights. Catalog rows get
  `native_source` and `engine_served=True`; light batch classes in each GPU profile and `cpu.toml`;
  `recommended_for` from the measurement.
- The 4 GB tier is a VRAM-budget class (`OT_ENGINE__GPU__VRAM_BUDGET_MB` emulation, §5), not a new card
  profile.
- **Tests:** `test_engine_provision_manifest.py` asserts every `engine_served` row has a manifest set
  (red when the catalog flips first); profile provenance (FU-10).
- **Measurement (S9):** WER, timing, RTF, VRAM/RAM per candidate on GPU and CPU on the cleared sets.
- **Depends on:** FU-20a (exporter in `ot-engine models`), FU-10 (provenance test).

### FU-03 Parakeet TDT-CTC 110M
Ledgered scriptrs patch that generalises the model configuration (patch file, ledger row,
`cargo xtask upstream check`), manifest set, catalog row offered only if the S9 measurement passes;
otherwise a committed negative result and no catalog row. Brief: the v0.8.0 batch pipeline design notesA. **Depends on:** FU-02 (manifest edits), S9.

### FU-04 Engine-side catalog profile refusal
Engine floor `[catalog] profile = "self_hosted" | "hosted"` (env `OT_ENGINE__CATALOG__PROFILE`, set by
compose from the value the API uses) plus a per-job `catalog_profile` field. Under `hosted` the engine
refuses a model whose descriptor is not commercial-use with `FAILED_PRECONDITION`
`reason=model_not_offered`, on gRPC and on the OpenAI-compatible facade alike. Optional admin endpoint to
set the `SystemSettings` value (thin handler, audit row). Proto changes are additive
(https://protobuf.dev/programming-guides/proto3/#updating).
**Tests:** both surfaces refuse under `hosted` (red today); the API and engine agree on the profile.
**Depends on:** shares `engine.proto` with FU-15 (build them together).

### FU-05 Compat routes
Delete the router, handlers and request types, the fuzz target and its manifest entry, and the compat
tests; keep the pipeline code the job path uses (`crate::jobs::work`). **Test:** `POST /diarize` and
`/embed_window` answer 404 (red today).

### FU-06 One compute pool
Build one `Arc<Compute>` in `serve` from `CpuBudget` after niceness is applied; the Whisper and encoder
CPU backends take it in their constructors (no `Compute::new` outside the server and tests); pack Whisper
CPU weights once at load. Docs: https://docs.rs/rayon/latest/rayon/struct.ThreadPool.html.
**Tests:** both backends hold the same pool (`Arc::ptr_eq`) of the budget's size; decode output
bit-identical before and after pre-packing. **Measurement:** CPU RTF on a quiet host before/after.

### FU-07 4003 close
RFC 6455 §5.5.1 and §7.1.1: after sending Close, wait for the peer's Close (or a grace period) before
closing the connection. `close_now` reuses `await_peer_close` (`ws.rs:235`) with `close_grace`.
**Test:** N rounds of a refused token with a client that sends audio right after the upgrade; every round
receives 4003 (pattern of `tests/live/ws_revoke.rs:33-64`).

### FU-08 Provider label
Map `ot-engine` (and `ot-engine/<backend>` provenance strings) to real copy in 12 locales; delete the
`native` key and the impossible fixtures. **Test:** every engine id the backend can emit
(`pipeline_plan.py` literals) has a key (red today).

### FU-09 NVIDIA streaming live backend
The v0.8.0 live transcription design notes and the live transcription prior-art notes. scriptrs
`StreamingModel`/`Stream`/`StreamingConfig` (docs.rs `scriptrs/0.5.1`), Direct-style sequence slots (one
`Stream` per admitted session), a tick that coalesces every session's pending chunk into one `process`
call, partial/final events with words from token timestamps through the existing word assembly (no
second copy). VRAM lease = weights once + `stream_vram_mb` per stream through the governor; a full card
answers `busy`. Model set: Nemotron Speech Streaming EN 0.6B at a pinned revision with sha256 and
`licence {acceptance_required}` so `ot-engine models pull` refuses without a recorded acceptance; the
engine list offers `nvidia_streaming` only when the set is verified and accepted.
**Tests:** stub-model tests (coalescing, slot exhaustion → `busy`, monotonic final words, refusal without
acceptance); a GPU parity test against scriptrs' NeMo reference dump (`test_support.rs`), run in the
release test run. **Measurement:** residency (S7), G4 streaming rows
(`ot_engine_live_chunk_latency_seconds{engine="nvidia_streaming"}` p50 ≤ 60 ms, p95 ≤ 150 ms),
`max_streams` per FU-10.
**Depends on:** the live-archive engine change for shared config files (`live_schema.rs`,
`defaults.toml`), merge order only.

### FU-10 Live capacity
Every `[live]` capacity value in every profile carries provenance: *measured* (row, date, command — the
pattern `ot-engine-config` already enforces for the 3080 Ti batch rows) or *provisional* (its derivation
written beside it). An engine that loads a provisional value logs one WARN at start and reports
`live.capacity_source = "provisional"` in `/healthz`. `ot-engine-bench live-capacity --write-tune <file>`
steps sessions per live engine against a batch background until a G4 bound breaks and writes the measured
slots to the operator tune file (the same mechanism as the speakrs tune file); it reuses the existing load
generator and cell runner. Profiles for cards the project cannot run stay provisional in this
repository; the operator docs tell owners of those cards to run the command once.
**Tests:** the provenance test fails on today's profiles; the capacity search finds the knee on the fake
engine; the `/healthz` field exists.

### FU-11, FU-12, FU-13, FU-22 Conditional live features

| Item | Setting | Default unless the measurement asks | Deciding measurement |
|---|---|---|---|
| FU-11 consolidation + `speaker_relabel` | `[live.diar] consolidation = false` | off | T8/T9 online DER and label stability on AMI dev (never the test split) |
| FU-12 AIMD | `[live] control = "static"` (`"aimd"` opt-in) | static | T14/T15 live p95 under batch load |
| FU-13 device index | `[live.voiceprint] device_index_above_profiles` | host index | T10 host lookup p95 at 1k/10k/100k profiles |
| FU-22 AlignAtt | `[live.redecode.whisper] commit_policy = "local_agreement"` | local agreement | T6 Whisper finalisation latency |

Designs: prior-art plan §2.5 (two-flip relabel rule; the batch pass at session end still replaces live
labels), §2.8 (AIMD per RFC 5681's model, bounded `live_open_max_batch`), §2.6 (cudakit fp16 GEMM,
`LeaseKind::Index`, host `TopK` as the parity oracle), §2.4 and P8 (AlignAtt: Papi et al., Interspeech
2023; `ufal/SimulStreaming` reference; a per-step attention hook in the `ot-whisper` decode loop that costs
nothing when off). Tests: relabel rule units; AIMD simulation on the fake clock; device-vs-host index parity
(GPU); AlignAtt parity against the reference's computationally-unaware simulation.
**Depends on:** FU-22 after FU-20b (both edit the decode loop).

### FU-14 Engine image legs
`cpu` capability leg for `linux/amd64,linux/arm64` (arm64 on a native remote builder, never emulation);
CUDA legs per kernel family (`rtx40` sm_89, `rtx50`, `sm90` if the crates support it, `sm75` or the
portable PTX feature if it runs on sm_75). All legs come from one Dockerfile with a build argument per
tier and are listed by `scripts/build/docker-build-push.sh list-platforms` (`scripts/lib/component-platforms.sh`
is the single home). Lite compose and the installer run the `cpu` engine. Docs: Docker multi-platform builds
https://docs.docker.com/build/building/multi-platform/; CUDA compatibility (PTX JIT)
https://docs.nvidia.com/deploy/cuda-compatibility/; the speakrs and scriptrs feature tables.
**Tests:** `list-platforms` snapshot; build-argument table parses; lite starts an engine on the cpu image;
release scripts recognise every leg. Legs for GPUs the project does not have are "built, not run" in the
release notes.

### FU-15 Erasure evidence
`rpc Holdings(HoldingsRequest) returns (HoldingsResponse)` on `JobsService`: the `ForgetResponse` counters
plus Parakeet stage directories and OpenAI-facade upload files for the file; read-only and secret-gated like
`Forget`. The erasure receipt's `engine_job_cache` stage records Forget's counts;
`test_deletion_residue_live.py` asserts `Holdings == 0` after a purge.

### FU-16 Small fixes
SQLAlchemy session lifecycle (https://docs.sqlalchemy.org/en/20/orm/session_basics.html): release the
session before dispatching a retry (2-connection pool test, the pattern of `d4cd16dd3`). OpenSearch k-NN
stats API (https://docs.opensearch.org/latest/vector-search/api/knn/#stats) in the load report.
`include_summary` in the export audit details. `openai.upload_dir` unset → `<spool_dir>/uploads`.

### FU-17 Multiple engines
Vendor-neutral. Redis registry record v2 (address, family, profile, config sha256, capacity, live slots,
loaded models, `draining`, heartbeat TTL); dispatcher by capability and capacity, retry-next, never a
`draining` engine; fleet metrics on the API's `/metrics`; SIGTERM sets `draining` before the existing drain.
`--gpu-scale` becomes one `ot-engine` per listed card (each container sees one GPU, as
`deploy/compose/docker-compose.engine-gpu.yml` already assumes); Python worker scaling for GPUs is removed. Weight and
kernel-cache mirrors on any S3-compatible store. Brief: the v0.8.0 load and soak design notes §L6-A2.
**Tests:** fake registry (skips `draining` and mismatches, retry order, backlog arithmetic, drain order);
overlay isolation test. **Depends on:** FU-01 (gpu-scale file).

### FU-18 Forbidden-GPU policy
`OT_FORBIDDEN_GPUS` (default `0`) read by every tool that picks a GPU; tests assert the default refuses
GPU 0.

### FU-19 Test harness
- CI step loads the cached FFmpeg.wasm core in Playwright Chromium and extracts audio from a committed real
  fixture; red by linking a core without `mainScriptUrlOrBlob` in `INCOMING_MODULE_JS_API`
  (https://emscripten.org/docs/tools_reference/settings_reference.html#incoming-module-js-api). It proves
  what no CI step proves today and reuses the cached core.
- PKI: `scripts/ops/pki/run-pki-e2e-leg.sh` checked against the current prod overlay set (engine image, nginx
  `/engine` allow-list, live socket through PKI).
- Visual: the suite seeds its own data on a fresh stack and masks only truly dynamic regions (build
  identity already masked, `backend/tests/e2e/_visual_capture.py:553`); baselines are recaptured once, with
  a reason, after every UI change has landed.

### FU-20 Engine speed
- (a) Nsight Systems trace of the INT8 path (https://docs.nvidia.com/nsight-systems/UserGuide/); suspects:
  INT32 scratch allocated per product, I8 plan lookups, stream waits around the quantize pass.
  `ot-engine models export-whisper --dtype f16|i8` shares code with `ot-whisper-bench` (no duplicate).
  `weights = "i8"` becomes the default only if whole-file RTF beats f16 and the accuracy rows pass.
- (b) Per-step decode profile; candidates: fused decoder self-attention over the KV cache, GPU-side beam
  top-k (reuse `ot-engine-gpu/src/topk`), GEMV-shaped decode products; each change measured alone.
- (c) VAD step 1: run `ot-engine-vad` on the shared pool (FU-06) with SIMD and the profile's priority,
  measured under load. Step 2: Silero on the GPU, preferring scriptrs' own CUDA Silero (crate-private in
  0.5.1; exposed through a ledgered patch), batched across concurrent jobs. Parity: region comparison with
  `scripts/bench/vad_source/regions.py compare` plus the WER rows. Silero stays the detector (SX-2 decision,
  `docs/results/benchmarks/v080/sx2/README.md`).
- Before/after tables (wall, RTF, kernel time) under `docs/results/benchmarks/v080/f2/`, cleared datasets only.

### FU-21 Collection time and mutation survivors
`python -X importtime` and `pytest --collect-only -q` timings; move heavy imports into the functions that
use them (repo rule); before/after in the commit. Mutation: measure the six stale modules once on the
merged tree, then add tests for survivors (never loosen a test to kill a mutant).

### FU-23 Import and dialog UX
Collection picker (existing collections API, the import request gains an optional collection id),
"no voiceprint" text for imported speakers, duplicate-cue count in the preview; the connection stepper
focuses its step heading on open (WAI-ARIA APG modal dialog,
https://www.w3.org/WAI/ARIA/apg/patterns/dialog-modal/). 12 locales, light/dark/RTL.

### FU-24 Documentation
README and README-OFFLINE to the engine reality; docs-site pages for live capacity, the light tier,
multiple engines and the image legs; a vendor-neutral scale-out guide; CHANGELOG `[Unreleased]` with every
behaviour change; docs-site link check.

### FU-25 Short-recording voiceprints
Mask the zero padding of the last chunk when computing embeddings (speakrs, through a ledgered patch), so a
speaker heard only in a short final span is not skewed. This changes the voiceprint space, so stored
voiceprints are re-embedded through the existing upgrade path (voiceprints are derived data). Built only if
a measurement on cleared recordings plus short clips cut from them shows a match-quality gain (§8 Q4).

### FU-26 Upstream patches
After the end-to-end release test is green, open the ledgered patches upstream with the texts in
`docs/design/v080_upstream_proposals.md` and fill the URL column.

### FU-27 Licence-cleared paper driver
Replace the excluded recording in `ACCURACY_SETS` and the `A-Bfp16` default (`scripts/bench/paper_bench/systems.py`)
with the cleared accuracy sets (AMI test split 16 meetings + ICSI s8), and cut `paper_timing_t8.json` to its
seven cleared files (or a cleared replacement once one is chosen). Remove the `karpathy` set resolver if
nothing else needs it. **Tests:** the `test_paper_bench_systems.py`/`_plan.py`/`_programme.py` expectations
change first (red), and a new test asserts no default set or timing file names a dataset the audit marks
"DO NOT USE".

---

## 4. Dependencies between items

- FU-20a → FU-02 → FU-03 (exporter, then manifest sets).
- FU-06 → FU-20c step 1 (shared pool).
- FU-20b → FU-22 (both edit the decode loop).
- FU-01 → FU-17 (gpu-scale compose file).
- FU-04 + FU-15 together (one `engine.proto` change).
- FU-09 and FU-10 → the live capacity measurement; live-archive engine change → FU-09/FU-11 config and
  protocol edits (merge order).
- FU-24 last (documents every other item).

---

## 5. Measurements

| Rows | Hardware | Decides |
|---|---|---|
| T6, T8/T9, T10, T14/T15 (live latency, online DER/stability, voiceprint lookup, live under load) | the project's test GPU | defaults of FU-11/12/13/22 |
| S7 residency, G4 streaming rows, live capacity per engine | test GPU | FU-09 `max_streams`, profile values |
| S9 light candidates; 4 GB / 6 GB budget emulation (#511) | test GPU + CPU | FU-02/FU-03 adoption, budget class |
| Second-card rows: one engine per card, cross-card playback, A6000 live capacity, #532 hybrid summary | a second GPU when available | FU-17 proof, `a6000-48g` profile, #532 |
| Mutation phase (six modules) | CPU | FU-21 |

Rows that cannot be run (no such card, or no second GPU available in time) ship as provisional or NOT RUN
with the reason in the release notes. Nothing is claimed as measured that was not.

---

## 6. Verification on the merged tree

Both pre-commit tiers on all files; engine workspace gates (tests, clippy, doc, deny) and GPU legs
(diarization GPU tests, batch invariance incl. int8, the identity test, new GPU tests of FU-09/13/20);
`./scripts/test/run-integration-tests.sh` with coverage and a measured mutation phase; full e2e plus first-run,
visual recapture then the visual phase, the PKI leg; browser checks of every new UI item in light/dark/RTL,
live sessions on each engine; the lite shape with the CPU engine on one cleared recording; speed rows
before/after.

---

## 7. Large items: minimum shippable scope

| Item | Minimum shippable | Left out of the minimum |
|---|---|---|
| FU-09 | Nemotron Speech Streaming EN 0.6B, one lookahead, measured `max_streams` on the test GPU, other profiles provisional | multilingual streaming model, lookahead choice |
| FU-14 | `cpu` amd64 leg and lite wiring; `rtx40` and `sm75` legs built | arm64 if a crate or the builder fails (reported, not faked); `sm90`/`rtx50` if the crates lack the feature |
| FU-17 | registry v2, dispatcher, drain, one engine per card | weight and kernel-cache mirrors |
| FU-20 | (a) export command + trace + the fix it names; (c) step 1 | (b) beyond the first measured win; (c) step 2 if GPU Silero misses region parity |
| FU-22 | hook + policy behind the setting, reference parity | default flip unless T6 asks |
| FU-11/12/13 | built, default off, tested | default flip unless the measurement asks |

---

## 8. Open design questions (recommended answer in bold)

1. **Q1** Ship the full list before tagging, or the minimum column first? **Full list before tagging.**
2. **Q2** Build the conditional features now behind settings with measured defaults? **Yes.**
3. **Q3** Bump `REDACTION_MODEL_VERSION` unless every detector's parity is exact? **Yes.**
4. **Q4** Build FU-25 (changes the voiceprint space, re-embed on upgrade)? **Only if the measurement shows a
   gain.**
5. **Q5** Evaluate Streaming Sortformer? **No** (fixed speaker cap).
6. **Q6** Live-archive FLAC at assembly and ambient object-store credentials, listed as later in
   the live archive design notes: **FLAC in this release (generic, measured first);
   ambient credentials only if useful to self-hosters on generic S3.**
