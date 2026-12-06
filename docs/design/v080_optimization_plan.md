# v0.8.0 optimization plan: the `ot-engine` Rust media pipeline, live transcription, live speaker ID

- **Date:** 2026-12-04 (revision 2, same day: see the revision log below)
- **Status:** master plan. Approved scope from the owner; open owner decisions are listed in §11.
  Nothing in it is implemented yet.
- **Branch:** `release/v0.8.0` (cut from `release/v0.7.0`). Master changes only through a PR from
  `release/v0.8.0`.
- **Evidence base (read them, this plan does not repeat their research):**
  - `docs/design/v080_research_native_stt_stack.md`: avencera speakrs/scriptrs/cudakit, live,
    kernel blueprint, licences. Cited as **[R §n]**.
  - `docs/design/v080_backend_hot_path_audit.md`: the v0.7.0 pipeline, bottlenecks, the
    diar-native contract, the Rust↔Python seam. Cited as **[A §n]**.
  - `docs/design/v080_issue_triage.md`: every milestone issue. Cited as **[T]**. Its advice to
    defer #69/#860 is **overridden** by the owner.
  - `docs/design/v080_cleanroom_engine_design.md`: independent clean-room design. Cited as
    **[CR §n]**. Its differences from this plan are settled in
    `docs/design/v080_engine_plan_reconciliation.md` (**[RC §n]**), whose edit list E1–E45 is
    applied in this revision.
  - `docs/design/v080_rust_whisper_survey.md`: Rust Whisper options and the native `ot-whisper`
    plan. Cited as **[WS §n]**.
  - Triton Inference Server user guide (model configuration, dynamic batcher, sequence batcher
    and implicit state, ensembles, rate limiter, metrics) and DeepStream `Gst-nvinferaudio` /
    `Gst-nvstreammux New`: the reference designs for §3.11, cited there by page.

## Revision log

| Rev | Date | What changed | Why |
|---|---|---|---|
| 1 | 2026-12-04 | First master plan | — |
| 2 | 2026-12-04 | **Reconciliation applied.** E1–E45 of [RC §4] applied, each resolved by the binding owner rulings of [RC §6] where they differ from its table: E2/D14 (native Whisper is the committed target; the CT2 bridge is a stepping stone, removed from the GPU path at parity; new track **WN**), E3/E12/E30/D15 (live supports three user-chosen engines; NVIDIA licence accepted and recorded at setup), E22/D6a (one-patch scriptrs fork ruled yes), E18/D17 (ruled as recommended). D16 and D18 stay open | Two independent designs compared; owner ruled 2026-12-04 |
| 2 | 2026-12-04 | **Whisper survey applied.** `ot-whisper` on cudakit in the scriptrs pattern, porting mimizuku's kernels; ct2rs `Whisper::align` is public, so no custom C++ binding; one shared faster-whisper word-assembly module for both Whisper paths; S11 pass criteria from [WS §8]; CrisperWhisper/MMS aligner licence flags | [WS] landed 2026-12-04 |
| 2 | 2026-12-04 | **Efficiency design added (§3.11):** device-resident audio and features with measured H2D/D2H budgets; audio-only demux of video with range reads from object storage; Triton/DeepStream-class pipelined stage DAG with per-model dynamic batching, sequence batching for live, priorities, CUDA graphs and Triton-style metrics; engine TOML config with per-GPU profiles and a Wave 5 tuner. D16 recommendation revised to "pursue in v0.8.0". New spikes S12–S14 (plus S4b, S6b, S11 from the reconciliation); new lanes L0-H, L1-G2, L1-J, L1-K, L2-L, L2-M, LN-B..LN-E, L4-B1/B2, L4-I, L5-D; lane count 52 → **65** plus 3 measurement sessions; new decisions D19–D21 | Owner requirements 2026-12-04 (efficiency pass) |
| 2 | 2026-12-04 | **Cross-plan review.** Interfaces with the security, search, BYO-ASR, test-health and triage plans re-checked. Fixed here: engine auth by internal secret (not service tokens), live token spec owned by L4-A, #1196 phase 2 unified into §7 (security R3–R8 adopted), `asr.family = external` so cloud/BYO keep diarization, `Jobs.Forget` for erasure, `fairness_key`, facade = BYO contract, D21 replaces the undefined "triage decision 8", shared-file merge order (§14.1). Marked `[Cross-plan note …]` edits were made in the other plans | Consistency before Wave 1 briefs |
- **Wave 0 is detailed separately:** `docs/design/v080_opt_wave0_baseline_and_gates_plan.md`.
  Later waves are specified at lane level here (§9). Detailed briefs for each later wave are
  written from §9 by later planning passes, one file per wave:
  `docs/design/v080_opt_wave<N>_<slug>_plan.md`.

Facts I re-verified for this plan, beyond the inputs:

| Claim | Check | Result |
|---|---|---|
| Bench tooling targets GPU 0 | `scripts/run_benchmark.py:92-112`, `phase_env` `:507-534` | Confirmed. Also found: `gpu_split` hard-codes `GPU_TRANSCRIBE_DEVICE_ID='0'`, and gpu-scale defaults the scaled worker to 0 |
| Bench stack measures the v0.7.0 default pipeline | `BASE_FILES` in `run_benchmark.py:43`, `BENCH_COMPOSE` in `opentr.sh:4179` | **No.** Neither includes `docker-compose.diar-native.yml` / `-gpu.yml`, so the bench stack runs diarization on the **PyAnnote fallback**, not the native sidecar that v0.7.0 ships as default. The bench redaction worker also inherits `REDACTION_GPU_DEVICE_ID` (default `0`, `docker-compose.gpu.yml:65`), which reserves GPU 0. Both are fixed in Wave 0 |
| `./opentr.sh start dev --fresh <n> --gpu-device 1` moves every device id | `opentr.sh:198-216`, `:745-792` | Yes: all six ids including `REDACTION_GPU_DEVICE_ID` and `DIAR_NATIVE_GPU`, and the diar-native overlay auto-loads under `--fresh`. `--no-bindmount` exists for measurement runs (#55) |
| `finalize` timer is on the wrong function | `backend/app/tasks/transcription/finalize.py:140` | Confirmed: `@stage_timing.stage("finalize")` decorates `_centroids_for_chain`, not `_process_and_save_critical` (`:163`) |
| AMI/ICSI licence | `/mnt/nas/datasets/speech/{ami,icsi}/README.md`, `../LICENSE-CCBY4.0.txt` | Both **CC BY 4.0**, with the required citation in `/mnt/nas/datasets/speech/README.md`. Word-time references for AMI are the NXT `words/*.words.xml` under `/mnt/nas/opentranscribe-benchmarks/ami/ami_public_manual_1.6.2/` |
| ct2rs has a Whisper API with word timing | docs.rs `ct2rs` 0.11.4 | `ct2rs::Whisper` (feature `whisper`) with `Segment` and `Word` ("detailed timing and probability"). Whether its word timing equals faster-whisper's DTW is measured in Wave 0 |
| Speaker embedding model behind speakrs / community-1 | speakrs README; diar-native `provision/files.rs:112-131`; `core/embedding_models.py` | WeSpeaker VoxCeleb ResNet34 family, **256-d** (diar-native centroids are 256-d). The community-1 HF config is gated (HTTP 401 without a token), so the exact checkpoint identity (ResNet34 vs ResNet34-LM) is confirmed in Wave 0 spike S4 with a token. Today's `v4` index is 256-d WeSpeaker; `v3` is 512-d `pyannote/embedding` |
| Project licence | `LICENSE` | **AGPL-3.0** (the research note's "Apache-2.0 product" wording is wrong; it matters for the model-licence questions) |
| scriptrs workspace cache budget | `scriptrs/src/cuda/model.rs:35,235`, `batcher.rs:115-123` (commit `859cea0`) | Half of free VRAM at load (`CACHE_SHARE_DIVISOR = 2`); batch flags do not bound it |
| Device ordinal | `scriptrs/src/cuda/model.rs:231`, `speakrs/src/inference/segmentation/cuda.rs:171` | Both open device 0; one process per card is required, not optional |
| scriptrs scheduler order | `scriptrs/src/scheduler.rs` | Oldest request first; no priority, no per-request fairness |
| scriptrs and CT2 front ends | `scriptrs/src/frontend.rs` (`realfft` on CPU threads); CT2 `Whisper::encode` takes features | Both ASR crates take **host-computed features**, not audio; only speakrs reads raw audio and computes its filterbank on the GPU |
| ct2rs exposes Whisper word alignment | `ct2rs-sys/src/sys/whisper.rs:442` at `5d42b01` [WS §3.3] | `Whisper::align(encoder_output, start_sequence, text_tokens, num_frames, median_filter_width)` is public; no custom C++ binding is needed. `generate_segments` is a partial port of faster-whisper's word logic (no punctuation merge), so the host port in L2-B stays |
| Thumbnails are the only frame decode | `backend/app/services/thumbnail.py:50-123` | One representative frame via the ffmpeg `thumbnail` filter, in the Python CPU worker. Nothing on the transcription path needs video frames (§3.11.2) |

---

## 1. Executive summary

1. **v0.8.0 replaces the Python media hot path with `ot-engine`**, one Rust GPU-owner process per
   card. It runs ingest → decode → ASR with word timestamps → diarization → post-processing as an
   async, pipelined service. It keeps **one copy of each model's weights** on the card,
   **batches across requests**, and keeps intermediates **on the device** between stages. The
   v0.7.0 Python pipeline is the benchmark baseline, and stays runnable behind a setting only
   until each engine path passes its parity gate. Then it is deleted (#572).
2. **Built on avencera's Apache-2.0 crates.** speakrs 0.8.x (own CUDA kernels) for diarization
   and speaker embeddings. scriptrs for Parakeet TDT batch ASR (with its cross-request scheduler)
   and Nemotron streaming ASR. cudakit is the shared CUDA host layer, and cudakit-build/cuda-oxide
   the kernel toolchain for our own kernels. We write kernels only where nothing exists. The
   first one is the voiceprint `cosine_topk` kernel (it has a caller from day one, L4-G); then
   the native Whisper kernels (track WN, ported from mimizuku [WS §3.1]) and, under D16, the
   device front end (log-mel, fbank, PCM gather) that lets audio cross PCIe once (§3.11.1).
3. **Two local ASR families, user-selectable per request (owner decision):**
   - **Parakeet** (scriptrs): fastest, 25 European languages, token timestamps on an 80 ms grid.
   - **Whisper** (100+ languages, translation). **The target is native Rust** (owner ruling
     D14): `ot-whisper`, written directly on cudakit in scriptrs' pattern, porting mimizuku's
     kernels, with a continuous-batching decode lane that CTranslate2 cannot provide [WS §0, §6].
     To get a working pipeline and a baseline first, Wave 2 ships Whisper through the
     **CTranslate2 bridge via `ct2rs`**, the same CT2 model files faster-whisper uses today, which
     keeps our measured best word timing. The bridge is a stepping stone: `ot-whisper` replaces
     it on the GPU once it passes the same gates (track WN, §9), and it must not become a
     permanent dependency. Spike S11 is the native track's first milestone. Both paths share one
     faster-whisper word-assembly module (§3.6).
   - Both run fully offline from the model cache and share the engine's scheduler, batching and
     weight sharing. **Default "Auto (speed)":** Parakeet when the language is in its set and the
     task is transcription, otherwise Whisper. Each family is gated separately against v0.7.0
     faster-whisper on WER and word timing.
   - A **lightweight tier** is selectable but never the default (§3.7): Whisper small/base and
     distil-large-v3 through the same ct2rs path (GPU or CPU int8). Parakeet TDT-CTC 110M is
     added if spike S9 clears it. Desert Ant Labs' Who/Voz is evaluated but not adopted (no
     AGPL-compatible licence; Voz is Parakeet v3, which we already run natively).
   - **Every engine produces word-level timestamps**, including the streaming one (§3.7 table).
4. **Live transcription (#69) and live speaker ID (#860, re-scoped to server-side)** are served by
   the **same engine on the same weights**:
   - browser mic capture → WebSocket → engine → incremental transcript back to the UI;
   - live ASR with **three engines the user chooses from** (owner ruling D15, §6.3): the NVIDIA
     streaming model through scriptrs `StreamingModel` (the **recommended** pick where the
     operator installed it, D3), and windowed **re-decode** of the batch weights for Parakeet and
     for Whisper. Live therefore works out of the box with the open models; the NVIDIA licence is
     accepted, and the acceptance recorded, in the setup / model-download step;
   - online diarization on speakrs' segmentation and embedding models, with stable generic
     labels (Speaker 1, 2, …);
   - **hyper-fast lookup against enrolled voiceprints** in a **GPU-resident per-tenant
     voiceprint index**: one GEMM over the tenant's profile centroids, ≤ 1 ms p95 at 100k
     profiles. It is kept in sync with the DB/OpenSearch by change events.

   Admission classes (live > interactive > bulk > backfill) give live work priority and let
   batch fill the rest of the GPU (§3.5, §3.11.3). Latency targets (p50/p95) for each piece are
   in §6.1.
5. **Speaker-embedding cutover (owner decision).** v0.8.0 is a deliberate upgrade break.
   - One embedding model (speakrs community-1 WeSpeaker ResNet34, 256-d), one speaker index.
   - The library is re-embedded from **existing segment timestamps** (no re-transcription), by a
     resumable, throttled, visible background migration.
   - User-assigned names survive, because they live in Postgres. Machine-assigned identities that
     re-match differently go to a review queue and are never silently relabelled.
   - v3/v4 code, indexes, settings, tasks and UI are then deleted. **No rollback**, so #659 is
     obsolete and #1315 is moot.
6. **#1196 phase 2 (owner decision):** an opt-in engine post-processing stage mutes or beeps
   redacted words in the audio of audio **and** video files, using the engine's word timestamps.
   It writes a redacted derivative object next to the untouched original.
7. **Python keeps** auth, dispatch, the Celery chain (as a thin gRPC client of the engine), DB
   writes, OpenSearch, LLM features, redaction detection and the UI. The seam is
   `RawInferenceResult` ([A §4, §6]); the engine returns that shape over a generated gRPC contract.
8. **Order:** Wave 0 measures the v0.7.0 baseline and builds the regression gates before any
   engine code. Then:
   - Wave 1: engine foundation and diarization;
   - Wave 2: batch ASR (Parakeet and Whisper lanes) and the full pipeline;
   - Wave 3: post-processing, parity and cutover;
   - Wave E: embedding cutover, parallel from Wave 1's embed route;
   - track WN: native Whisper (`ot-whisper`), from spike S11 in Wave 0 through parity and the
     removal of the CT2 bridge from the GPU path, parallel with Waves 2–5 (gate GN);
   - Wave 4: live;
   - Wave 5: local load and soak on the 3080 Ti;
   - Wave 6: AWS.
9. **Targets (provisional, re-set at Gate G0 from measured spikes):**
   - English batch on the 3080 Ti: **≥ 250× RT for one file and ≥ 300× aggregate**, against
     63–73× today ([R §2]);
   - **32 concurrent live streams** on the NVIDIA streaming engine with p95 partials ≤ 300 ms
     while batch keeps ≥ 50% of its solo throughput (re-decode engines: capacity fixed by S6b);
   - **no accuracy regression** beyond the per-engine tolerances in §8.2;
   - **efficiency** (§3.11, provisional until S12–S14): each audio sample crosses PCIe once
     (H2D ≤ 121 MB per audio hour on the device-resident path, D16) and D2H ≤ 80 MB per audio
     hour; one host materialisation of PCM per job; time to first audio block ≤ 2 s for a
     multi-GB video read from object storage; host RSS per job ≤ 300 MB at any duration.

---

## 2. What changes, in one table

| Concern | v0.7.0 (baseline) | v0.8.0 |
|---|---|---|
| Process that owns the GPU | Celery GPU worker (CT2 Whisper in-process) + diar-native sidecar (ORT) + redaction worker | `ot-engine`, one per card, the only hot-path process holding CUDA. Redaction models stay in their worker (not hot path) |
| ASR | faster-whisper 1.2.1 `BatchedInferencePipeline`, per-thread, no cross-file batching ([A §7.2]) | Parakeet (scriptrs scheduler) **or** Whisper (ct2rs bridge first, native `ot-whisper` at parity), both batched across requests by the engine scheduler |
| Diarization | diar-native 0.3.x (vendored ORT speakrs 0.5) or PyAnnote fallback | speakrs `=0.8.x` native CUDA in-process. No fallback: PyAnnote deleted |
| Decode | ffmpeg → WAV on scratch, then decoded again 3-4 times across processes ([A §7.3]); video files are fully read and transcoded to WAV first | One streaming, **audio-only** demux + decode per job in the engine's sandboxed decoder child, reading the object by range requests; video frames are never decoded (§3.11.2). Bounded RSS, PCM held once on the host |
| Host ↔ device traffic | each process decodes and uploads its own copy | Interim: each crate uploads what it consumes (PCM to speakrs, CPU features to scriptrs/CT2). Target (D16): PCM uploaded once as s16, features computed on the device by our kernels, only small results return (§3.11.1) |
| Scheduling | one file per thread; the sidecar has an unbounded queue | Pipelined stage DAG with bounded queues; per-model dynamic batching, sequence slots for live, priority classes and a VRAM governor, configured per GPU profile (§3.11.3–3.11.4) |
| Orchestration | Celery chain, GPU task holds GPU + RAM slot through DB writes ([A §7.6]) | Celery chain kept. The GPU task becomes a thin I/O-bound gRPC client. GPU admission lives in the engine |
| Speaker embeddings | v3 (512-d) or v4 (256-d) with alias swap, dual-index code, migration tasks | One model, one index (`speakers_v5` behind the `speakers` alias), produced only by the engine |
| Live | none ([A §11.1]) | WebSocket sessions to the engine: streaming ASR, online diarization, live suggestions, then a final batch pass |
| Media redaction | text only | opt-in mute/beep of the audio track (audio and video files), derivative object |

---

## 3. Target architecture

### 3.1 System view

```mermaid
flowchart LR
  subgraph Browser
    UI["SvelteKit SPA"]
    LIVEC["Live capture<br/>AudioWorklet PCM16 16 kHz"]
  end
  subgraph Python["Python app (stays)"]
    API["FastAPI<br/>auth, upload, settings,<br/>live session tokens"]
    CEL["Celery chain<br/>preprocess-lite -> engine_job (thin gRPC client)<br/>-> finalize (DB) -> postprocess -> enrich"]
    RED["redaction worker<br/>(span detection, text)"]
    MIG["speaker-embedding<br/>migration task (Wave E)"]
  end
  subgraph Data
    PG[("Postgres")]
    OS[("OpenSearch<br/>speakers alias -> speakers_v5")]
    S3[("MinIO / S3<br/>originals, derivatives")]
    RD[("Redis<br/>broker, cancel keys,<br/>engine registry")]
  end
  subgraph GPUhost["GPU host"]
    ENG1["ot-engine (GPU 1)<br/>gRPC :8711, HTTP/WS :8710"]
    ENG2["ot-engine (GPU 2, optional)"]
  end
  UI -->|REST| API
  LIVEC -->|"WSS /v1/live (session JWT)"| ENG1
  API --> PG
  API -->|"mint live token"| UI
  CEL -->|"SubmitJob / Cancel / Embed / RedactMedia (gRPC)"| ENG1
  CEL --> ENG2
  MIG -->|"Embed (gRPC, batched)"| ENG1
  ENG1 -->|"fetch originals, write derivatives, live audio"| S3
  CEL --> PG
  CEL --> OS
  CEL --> RD
  ENG1 -->|"registry heartbeat, capacity"| RD
  RED --> PG
```

### 3.2 Engine internals

```mermaid
flowchart TB
  subgraph Edge["Edge (tokio)"]
    GRPC["tonic gRPC: Jobs, Embed, Media, Admin"]
    HTTP["axum: /v1/audio/transcriptions (OpenAI-compatible)<br/>/diarize, /embed_window (diar-native compat)<br/>/v1/live (WebSocket), /healthz, /readyz, /metrics"]
  end
  ADM["Admission controller<br/>audio-seconds in flight, resident device bytes,<br/>live slots; bounded queues; RESOURCE_EXHAUSTED + retry hint"]
  subgraph CPU["CPU pools (bounded)"]
    ING["Ingest: object-store range GETs (presigned URL / S3 key) or scratch path"]
    DEC["Sandboxed decoder child: audio-only demux + decode<br/>-> 16 kHz s16 blocks into PcmSpool (video frames never decoded)"]
    VADN["Silero VAD (CPU) + window planner"]
    POST["Post: token->word assembly (one module for both Whisper paths),<br/>timing calibration, speaker assignment, boundary resolution,<br/>clustering (speakrs), media redaction encode"]
  end
  subgraph GPU["GPU executor (one CUDA primary context, VRAM governor)"]
    STAGE["Pinned WC staging -> DevicePcm arena (s16 pages, event E_audio)<br/>[D16; interim: per-crate host uploads]"]
    FE["ot-dsp front end (D16): log-mel / fbank / PCM gather"]
    SCHED["Per-model dynamic batchers + sequence slots (live)<br/>priority classes live > interactive > bulk > backfill"]
    PK["Parakeet TDT (scriptrs TranscriptionScheduler)<br/>1 weight copy"]
    WH["Whisper: ct2rs bridge, then native ot-whisper (WN)<br/>1 weight copy, evictable"]
    SP["speakrs: segmentation + WeSpeaker + fbank<br/>1 weight copy, shared by batch, live, Embed"]
    NM["NVIDIA streaming (scriptrs StreamingModel), optional<br/>1 weight copy, per-stream GPU caches"]
    GK["ot-cuda-kernels: cosine_topk (voiceprints)"]
  end
  LIVE["Live session manager<br/>ring buffers, online clustering,<br/>voiceprint matcher, relabel"]
  OBS["Metrics (Prometheus), tracing (JSON logs),<br/>per-job stage timings, NVML sampler"]
  GRPC --> ADM
  HTTP --> ADM
  HTTP --> LIVE
  ADM --> ING --> DEC --> VADN --> STAGE
  STAGE --> FE --> SCHED
  SCHED --> PK & WH & SP & NM
  GK -.-> LIVE
  PK & WH & SP --> POST
  NM --> LIVE
  SP --> LIVE
  POST --> GRPC
  OBS -.-> ADM & SCHED & POST
```

### 3.3 Process model and weight sharing

- **One engine process per GPU** (`CUDA_VISIBLE_DEVICES=N`, never GPU 0 on this host). Inside it,
  **one CUDA primary context** shared by every model through cudakit. Whether scriptrs, speakrs
  **and CTranslate2** share the primary context in one process and run concurrently (including
  which cuBLAS/cuBLASLt files are mapped, since cudakit's README warns that a mismatched pair
  "can fail its first GEMM", and whether CT2's allocator can be bounded) is **spike S5** in Wave 0
  ([R §10.4], [RC §3.1 W7]). If they cannot, the fallback is two engine processes per card, each
  still holding one copy of each model it owns. The CT2 question disappears when `ot-whisper`
  replaces the bridge (WN), which is one more reason the bridge is temporary.
- **Model registry.** Each model is loaded once and is `Send + Sync`. Concurrency comes from the
  schedulers, never from replicas. speakrs `clone_shared` (a second weight copy on its own
  stream) is **not used**: we feed one pipeline through its bounded queue. CT2 inter-op workers
  on one device share weights ([R §15 ref 20]).
- **Threads.**
  - tokio runs only network and timers.
  - Decode, S3, post-processing and clustering run on bounded `spawn_blocking`/rayon pools.
  - Each GPU model is driven by its own OS thread(s). The upstream APIs are blocking, so they are
    never called on async workers.
- **Residency policy on 12 GB** (planning numbers [R §8], replaced at G0 by measurements):

  | Set | Always resident | Lazy, evictable (LRU, idle timeout, VRAM pressure) |
  |---|---|---|
  | CUDA context | ~0.5 GB | |
  | speakrs (batch + live + Embed) | ≤ 1.5 GB | |
  | Default ASR family (per deployment setting) | Parakeet ~3.5 GB at capped batch (**requires the scriptrs cache budget to be set**: L1-I item 1 / D6a; unpatched, the cache takes half of free VRAM at load), or Whisper turbo int8_float16 ~2–3.2 GB with bs 8 workspace | |
  | Other ASR family | | the other one (~2–3.5 GB) |
  | NVIDIA streaming + 32 streams (only if installed, D3) | | ~1.7 GB, loaded when the first live session that selects it opens, evicted after `live.idle_evict_s` |
  | DevicePcm arena (D16) | ≤ 0.5 GB cap (115 MB per audio hour in flight) | |
  | Whisper large-v3 (translation) | | ~3 GB, only for `task=translate` (turbo is not trained for translation; today's `_resolve_task_and_language` downgrade rule is kept) |

  Admission counts a model load as a VRAM reservation. A request that needs an evicted model
  waits in its class queue while the loader evicts idle models (never ones with work in
  flight). It fails with `RESOURCE_EXHAUSTED` if the reservation cannot be met within
  `admission.load_wait_s`. **Eviction order under pressure:** idle cached workspaces first, then
  idle evictable weights; never live session state, an open session's voiceprint index, or a
  model with work in flight. **Spike S7 answers whether both ASR families plus speakrs can stay
  resident on 12 GB with live off**, under three load orders (Parakeet first, Parakeet last as the
  no-fork bound on its cache, and with the cache-budget patch), with large-v3 instead of turbo,
  and after 50 load/evict cycles. The expected answer is yes at capped batch classes
  (0.5 + 1.5 + 3.5 + 3.2 ≈ 8.7 GB; [CR §5.5] derives 8.75 GB with a 0.5 GB PCM arena); with live
  on, the non-default family is evicted. The numbers per GPU profile live in the engine config
  (§3.11.4), not in code.

### 3.4 Data path and device-buffer handoff

- **Decode is on the CPU.** NVDEC has no audio ([R §7]). Demux and codec work stay in the
  pinned, signature-checked FFmpeg build (`backend/docker/ffmpeg.sh`): universal format coverage
  (Symphonia has no Opus, HE-AAC or AC-3 [CR §3.6]), and LGPL-safe as a separate process. The
  choice is recorded in decision record DR-4. The decoder emits **s16 16 kHz mono** in 1 s blocks
  into a file-backed `PcmSpool` (one host materialisation per job), never the whole file in
  anonymous RAM. This closes #1073 step 2. Video and range-read details: §3.11.2.
- **The decoder child is isolated** ([RC §2.10], E15): no network (the engine fetches and pipes or
  serves reads), a seccomp allow-list, CPU-time and address-space limits scaled to the declared
  duration, a separate UID, and only a pipe/socketpair back to the engine. A crash or timeout
  fails only its own job. The engine's object-store identity is **least-privilege**: read
  originals; write only the derivative (`media/<uuid>/redacted/`) and live prefixes.
- **v0.8.0 floor (holds today with unmodified crates).** The host holds PCM once in bounded
  windows, and **each crate uploads what it consumes**: speakrs uploads audio windows and computes
  its filterbank on the GPU; scriptrs computes log-mel on CPU threads (`src/frontend.rs`,
  `realfft`) and uploads features; the CT2 bridge also takes CPU-computed features. A device
  waveform buffer therefore has **no ASR consumer** until a device front end exists and the ASR
  paths accept device features ([RC §2.6]). Interim traffic is roughly 0.4–0.65 GB H2D per audio
  hour (PCM f32 to speakrs + features to the ASR family) plus the CPU cost of two log-mel front
  ends. It is measured, not assumed: `ot_engine_h2d_bytes_total{kind}` (spike S12, §3.11.1).
- **Target: audio on the device once (D16, recommended for v0.8.0, §3.11.1).** A per-job
  **DevicePcm arena** (s16 pages) filled through pinned write-combined staging, event `E_audio`,
  and our `ot-dsp` front-end kernels (Whisper log-mel, Parakeet log-mel, Kaldi fbank, PCM gather)
  reading it. Its consumers are, in order of arrival: native `ot-whisper` (track WN, which needs a
  device log-mel anyway [WS §5 row 3]); speakrs through a device-PCM entry point (upstream P3);
  scriptrs through a device-features entry point (upstream S5). Each is offered upstream first;
  the fork fallback follows D6a as extended by D16 (§11). Lanes L1-G2 and L2-M.
- **Cross-request batching.**
  - Parakeet batching is scriptrs' scheduler: length buckets, continuous decoder rows,
    `try_submit` backpressure.
  - Whisper batching on the bridge is **ours**: a window queue across jobs feeding CT2 `generate`
    in batch classes. Native `ot-whisper` replaces it with a decode lane whose rows refill as they
    finish (the scriptrs `DecodeLane` pattern [WS §3.6]).
  - speakrs batches per file and overlaps files (`run_batch_stream`).
  - The policy over all of them (dynamic batching, priorities, CUDA graphs) is §3.11.3.
- **What returns to the host:**
  - token IDs with timestamps and confidences;
  - Whisper alignment-head matrices (tokens × frames, for DTW and word assembly);
  - 256-d embeddings;
  - segmentation activity frames;
  - voiceprint top-k ids and scores.

  All of it is small, through pinned async D2H, and counted by `ot_engine_d2h_bytes_total{kind}`.
  Clustering stays on the CPU on purpose: upstream overlaps it with the next file's GPU work.

### 3.5 Scheduler: live priority, batch fill, backpressure

- **Classes.** Execution has two: **live** (deadline) and **batch** (throughput). Admission has
  four, in priority order: `live > interactive > bulk > backfill` ([RC §2.3]). `backfill` (the
  voiceprint migration, model loads, the profile tuner) has a guaranteed minimum share
  (`admission.backfill_min_share`, default 5% of the audio-second budget) so it always advances.
  - **Live** tick: every chunk period (default 160 ms) for the NVIDIA streaming engine; every hop
    (Parakeet 320 ms, Whisper 1 s) for the re-decode engines (§6.3); plus the live
    segmentation/embedding batch every 0.5 s.
  - **Batch**: everything else.
- **Mechanism, in order of escalation.** Upstream crates run their own internal loops, so strict
  preemption needs hooks we do not have yet ([R §9.4]).
  1. **Admission-level control (ships in Wave 4).**
     - **Live-open cap.** While any live session is open, batch classes are capped so one launch
       group is ≤ 40 ms (value from S6): scriptrs `max_batch`/`frames_per_batch`, the Whisper
       batch class, speakrs batch. A CTranslate2 `generate` call cannot be shortened once
       started, so the Whisper cap is applied **before** dispatch, not by the control loop.
       Native `ot-whisper` checks the gate between decode step groups, which removes this limit.
     - **AIMD loop.** A control loop watches live p95 chunk latency
       (`ot_engine_live_chunk_latency_seconds`). When it passes the budget, it shrinks batch
       concurrency below the cap: scriptrs `decoder_rows`/batch class, the Whisper batch class,
       and speakrs in-flight files. When latency recovers, it grows them back.
  2. **CUDA stream priorities**, if cudakit exposes them (checked in spike S5).
  3. **Upstream step/pause hooks** (L1-I items 3–4), only if 1 and 2 cannot hold the budget in
     **spike S6 (decided at G0)** or load test M5. The global gate of [CR §5.3] is built only if
     S6 shows the loop cannot hold the budget.
- **Backpressure.** Every queue and channel is bounded (`rules/rust.md`).
  - Batch admission budget = audio-seconds in flight + resident device bytes. Live admission =
    `live.max_streams` (NVIDIA streaming) and `live.max_redecode_sessions` per re-decode engine,
    from the GPU profile.
  - Over budget, gRPC returns `RESOURCE_EXHAUSTED` with a `retry_after_ms` hint, and the WebSocket
    returns `busy`. The Celery thin task retries with jittered countdown and **does not hold a
    thread while waiting**.
  - This fixes the unbounded-wait defect of diar-native ([A §5.8, §7.7]).
- **Fairness.** Batch jobs are FIFO within priority (`interactive > bulk > backfill`). The scriptrs
  scheduler serves the oldest request first ([RC §3.1 W1]), so the engine submits long files as
  bounded slices and rotates between jobs (L2-A), unless S2 shows short-job latency is acceptable
  or the upstream priority/fairness proposal (L1-I item 3) lands. **Per-owner fairness** (security
  plan §6.1: service accounts must not starve people): Celery dispatch keeps its
  `transcription_fairness` ordering, and every job also carries an opaque `fairness_key` (an HMAC
  of the owner uuid, no user id crosses the boundary); inside a priority class the engine's
  batchers round-robin between fairness keys before jobs. Gate: per-file RTF of the shortest
  ladder file at concurrency 8 ≥ 40% of its solo value (G2).

### 3.6 ASR families: how each is built

| | Parakeet | Whisper: bridge (Wave 2) | Whisper: native `ot-whisper` (track WN, the target) |
|---|---|---|---|
| Library | scriptrs `=0.5.x` (pinned exactly; API "still moving") | `ct2rs =0.11.x` (`whisper`, `cuda` features) over CTranslate2 4.9.x | our crates `ot-whisper` + `ot-whisper-kernels` on cudakit, kernels ported from mimizuku (Apache-2.0 OR MIT, NOTICE kept) [WS §3.1, §5] |
| Models (offline, pre-provisioned) | `parakeet-tdt-0.6b-v2` (en), `-v3` (25 langs): avencera safetensors, pinned HF revision + sha256 | The CT2 model dirs already in the model cache (`large-v3-turbo` default, `large-v3` for translation, others in the catalog). Identical files to faster-whisper's, so no conversion | HF safetensors exported once by `xtask export-whisper` into our layout with a manifest (dims, mel bins, **alignment heads read from `generation_config.json`, never constants**, tokenizer, sha256) [WS §4] |
| Word timing | TDT token timestamps (80 ms grid) → words (dialogrs rule) → **per-engine constant bias calibration** measured in Wave 0 ([R §7]) | CT2 cross-attention alignment through the **public** `ct2rs::Whisper::align` (no custom C++ binding, [WS §3.3]), then our port of faster-whisper's `add_word_timestamps` (punctuation merge, median-duration clamp, sentence-boundary clipping, `hallucination_silence_threshold`; ~200 lines), because `generate_segments` is only a partial port | Alignment-head capture on the device (softmax, z-norm, median filter 7, mean over heads), the tokens × frames matrix to the host, DTW and **the same word-assembly module** as the bridge (`ot-engine-asr/src/whisper/words.rs`, written once in L2-B) |
| Batching | scriptrs `TranscriptionScheduler` | Our window scheduler feeding CT2 `generate` in batch classes (port of faster-whisper's batched pipeline: VAD windows → features → generate → align). A `generate` call is not pre-emptible | Encoder graphs per batch class (shape is always `[B,1500]`); a decode lane whose rows refill as they finish (scriptrs `DecodeLane`); the gate is checked between decode step groups |
| Front end | log-mel on CPU (scriptrs); device front end under D16 | log-mel on CPU | `logmel_whisper` device kernel (DFT as a cuBLASLt GEMM; no cuFFT in driver-only builds) [WS §5 row 3] |
| VAD | scriptrs Silero (CPU), per-request toggle | Silero (CPU) through the same engine VAD module, so both families take identical window lists | same |
| Features in scope | transcription, language from the v3 set | transcription, translation, language detection, hotwords/initial prompt, hallucination and repetition controls (today's options in `config_snapshot`) | the same set; beam search, temperature fallback and prompts land after the spike (rows 15–17 of [WS §5]) |
| Licence | Apache-2.0 / CC-BY-4.0 | MIT (CT2, ct2rs, Whisper weights) | ours (D18) + ported Apache/MIT kernels; weights per catalog entry |
| Runtime libs | driver + cuBLAS 12/13 | driver + cuBLAS + cuDNN + libcudart as CTranslate2 requires (exact set measured in S3/S5): ships as the `-ct2` image flavour | driver + cuBLAS/cuBLASLt only (driver-only image) |

**Why native Whisper is the target, and the bridge comes first** (owner ruling D14; the options
were evaluated in [WS §6]):

| Option | Word timestamps | Cross-request batching / weight sharing | Maturity | Verdict |
|---|---|---|---|---|
| **Native `ot-whisper` on cudakit** (scriptrs pattern, mimizuku kernels) | Alignment-head DTW + faster-whisper's word rules (shared module) | One context, allocator and graph story with speakrs/scriptrs; row-refill decode lane; zero-copy from the device front end; driver-only image | ~22 kernels; ~37 engineer-days of spike scope, ~60–70 to production [WS §5] | **Target** (track WN). Replaces the bridge on GPU once it passes GN |
| **ct2rs / CTranslate2 (bridge)** | Cross-attention alignment, the same engine as our measured best (40 ms median Δstart [R §2]) | CT2 batches natively, whole `generate` calls only, no row refill; workers on one device share weights | CT2 active (4.9.x); ct2rs 0.11.4 MIT, one maintainer | **Wave 2 stepping stone, parity reference, CPU int8 tier** until D19 is ruled. Removed from the GPU path when GN passes |
| candle base, swap hot kernels | timestamp tokens only, no DTW | batch 1 in the example; second CUDA stack (upstream cudarc) next to cudakit's fork | framework | Rejected [WS §3.2] |
| whisper-rs / whisper.cpp | DTW tokens, off with flash-attn, broken with VAD; one test 290 ms mean error | No serving batch | archived on GitHub, continues on Codeberg | Rejected |
| mimizuku as a dependency / fast-whisper-burn | DTW (mimizuku) / none (burn) | 1 commit each; own runtimes | not mature | Port and credit mimizuku's kernels; do not depend |

**Per-request selection.**

- `JobRequest.asr.family = auto | parakeet | whisper`.
- `auto` resolves like this:
  1. The language is the user's setting, or, when it is `auto`, the engine's **language-ID step**
     (below).
  2. If the language is in Parakeet v3's set, the task is `transcribe`, and the user preference is
     "speed", the family is Parakeet. Otherwise it is Whisper.
- **Language-ID step (lane L2-K).** Parakeet does **no** language detection. Given audio in an
  unsupported language, it confidently emits wrong text instead of an error. (Desert Ant pairs the
  same model with a separate LID model for this reason.) So the engine runs LID whenever Parakeet
  could be chosen, **including when the user explicitly picks Parakeet**:
  - **Model:** Whisper's LID head through ct2rs `detect_language` (MIT, same runtime, 99
    languages). It uses the resident Whisper encoder when one is loaded, else **Whisper base**
    (~150 MB, lazily loaded).
  - **Alternatives checked in spike S9:**
    - SpeechBrain VoxLingua107 ECAPA (Apache-2.0 code; licence of the weights to be confirmed;
      would need a Rust/ORT port).
    - **MMS-LID is excluded** (CC-BY-NC-4.0 weights).
  - **Sampling:** the first 30 s of speech (after VAD), plus 3 windows spread across the file for
    code-switch detection.
  - **Routing:** Parakeet is chosen only when the top language is in its set **and** the LID
    probability is ≥ `lid.min_confidence` (threshold from S9: zero wrong routes to Parakeet on
    the non-European fixtures). Otherwise the whole file goes to Whisper. A request field
    `asr.on_unsupported = reroute | fail` (default `reroute`) covers an explicit Parakeet pick.
  - **Post-decode safety net:** if Parakeet's mean token confidence over the first two minutes is
    below a threshold calibrated in S9, re-run LID on more probes and reroute once (reason
    `lid_recheck`).
  - **LID runtime:** on the ct2rs bridge until track WN lands; then `ot-whisper`'s encoder plus one
    decoder step [WS §5 row 18].
  - **Recorded:** `provenance.asr_routing_reason` (`user_choice`, `auto_speed`,
    `lid_unsupported_language`, `lid_low_confidence`, `lid_recheck`). The UI shows a notice such as
    "Transcribed with Whisper: detected language ja is not supported by Parakeet".
  - Per-window mixed-language routing is out of scope for v0.8.0.
- **The resolved family and model are recorded in provenance** (`asr_provider`, `asr_model`).
- User preference lives in transcription settings (DB-backed, the existing
  `user_settings_transcription` surface). The admin default lives in `SystemSettings`.
- **Cloud and BYO ASR keep their diarization.** Cloud providers and the #883 OpenAI-compatible
  BYO provider (`v080_byo_asr_and_fixes_plan.md`) transcribe outside the engine, but today they
  rely on the local diarization sidecar, which L3-D1/L3-E delete. So `asr.family` gains a fourth
  value, **`external`**: the request carries the provider's words (`external_transcript`, the
  `RawInferenceResult.raw_segments` shape), and the engine runs decode → diarization → speaker
  assignment over them, skipping ASR. L2-F routes cloud/BYO providers to it; G3 checks "cloud
  ASR + engine diarization" end to end.

### 3.7 Word timestamps for every engine, and the lightweight tier

**Word-level timestamps are mandatory for every engine the engine serves.** Any candidate
without them is excluded, or gets them from the engine's alignment step.

| Engine | Word timestamp source | Gate |
|---|---|---|
| Whisper (all sizes, incl. light), bridge | CT2 cross-attention alignment (`ct2rs::Whisper::align`) + the shared faster-whisper word-assembly port (L2-B) | G2 Whisper rows (light models: §8.2 "light" row) |
| Whisper, native `ot-whisper` | Alignment-head capture on the device + the same word-assembly module (LN-C) | GN (= the G2 Whisper rows + [WS §8] criteria) |
| CrisperWhisper (Whisper large-v3 fine-tune; weights CC-BY-NC-4.0 / Nyra NC, **self-hosted profile only**, operator download) | Same Whisper path as a weights variant; its retrained alignment heads come from its manifest [WS §4] | G2 Whisper word rows recorded, no parity bound (never a default) |
| Parakeet TDT 0.6B v2/v3 | TDT token timestamps → words, constant bias calibration (L2-A) | G2 Parakeet rows |
| NVIDIA streaming (live) | scriptrs streaming token timestamps → words, same calibration method (L4-B1) | G4 final-word timing row |
| Live re-decode (Parakeet / Whisper) | the batch engine's words, committed by LocalAgreement-2 (L4-B2) | G4 re-decode rows |
| Parakeet TDT-CTC 110M (if adopted) | TDT token timestamps (same decoder family) | G2 light row |

**Lightweight tier: candidates, evidence and status.** It is for small or cheap systems: 4 GB
cards, CPU-only hosts and very high throughput. It is selectable, never the default.

| Candidate | Licence (code / weights) | Languages | Word timestamps | Runtime in our engine | Evidence | Status |
|---|---|---|---|---|---|---|
| **Whisper small / base** (CT2 int8) | MIT / MIT | 99 | Yes (same CT2 path as large) | **ct2rs**, GPU and **CPU int8**; same code as L2-B | Today's hybrid mode already runs `small` int8 on CPU ([A §1]) | **Adopt** (L2-I). The CPU-only tier and the 4 GB tier fallback |
| **Distil-Whisper large-v3 / v3.5** (CT2) | MIT / MIT | en | Yes (CT2 alignment; quality measured in S9) | ct2rs | Systran CT2 conversions exist | **Adopt if S9 timing passes** (L2-I) |
| whisper-large-v3-turbo | MIT | 99 | Yes | ct2rs | Today's default | Already the main Whisper default, not "light" |
| **Parakeet TDT-CTC 110M** | — / CC-BY-4.0 | en | Token timestamps (TDT); not stated on the card, verified in S9 | **Not in scriptrs**: scriptrs targets "the exact file layout and model I/O shipped in `avencera/scriptrs-models`". Needs a model-config generalisation in scriptrs (our lane, upstream PR) | HF card: mean WER 7.49, AMI 15.89, RTFx ~5,300 on A100 | **Evaluate** (S9 on the NeMo reference). Adopt via L2-J only if S9 passes and the upstream change is accepted or small |
| sherpa-onnx streaming Zipformer | Apache-2.0 / per model | per model (en, zh, …) | Token timestamps | Official Rust crate, **ONNX Runtime CPU** | Mature, edge-oriented ([R §7]) | **Evaluate for a CPU-only live tier only.** Adds an ORT dependency. Not planned for v0.8.0 unless the owner asks for CPU live |
| Moonshine (Moonshine AI / Useful Sensors) | MIT / MIT (legacy non-English non-streaming models: Moonshine Community License) | en + 9 | **Not documented** (README and docs checked 2026-12-04) | Own library (Python/JS/C++); no Rust crate found | Leaderboard claim only | **Excluded until word timestamps are verified.** Re-check at each wave |
| **Desert Ant Labs "Voz"** (STT) | Base: NVIDIA Parakeet TDT 0.6B v3 (CC-BY-4.0), weights unchanged; the conversion, compression and runtime are the vendor's SDK ("free up to 100k monthly active devices"; not an open licence) | 25 (Parakeet v3) | Yes: 80 ms frame resolution; vendor-measured mean error against a forced aligner 80 ms (start) / 77 ms (end) | Core ML / LiteRT / ORT / WASM SDKs; no server GPU path | Vendor: WER 6.43% mean on six Open ASR Leaderboard sets (Whisper large-v3-turbo 7.00%); ~8–11% on meetings, earnings and podcasts; 337 MB on disk (turbo fp16 1.6 GB); 15 s windows split at pauses; peak memory flat with length | **Not adopted (same verdict as Who).** We use the **CC-BY-4.0 base Parakeet TDT 0.6B v3** through scriptrs and do our own low-precision modes: scriptrs' INT8/FP8 GPU modes for the 4 GB tier; CPU int8 Parakeet only through sherpa-onnx if S9 justifies an ORT dependency. Voz's numbers are **reference targets** for our Parakeet word timing (G2: median Δstart ≤ 80 ms) and memory profile |
| **Desert Ant Labs "Who"** (diarization, beta, weights v0.3.4) | **"Desert Ant Labs Source-Available License"**: free for most apps, a **commercial licence is required at scale** (terms at license.desertant.com; HF `desert-ant-labs/who`, verified by the coordinator 2026-12-04). SDK-first (Swift/Kotlin/npm) | English-only evaluation | n/a (speaker turns only: no embeddings, no names, no transcription) | Core ML; LiteRT 8-bit (32 MB); ONNX 8-bit (99 MB); 16 kHz mono; max 4 speakers per 5-min window. **Built on pyannote community-1**, the same model speakrs implements | Vendor DER: AMI 0.126, VoxConverse (≤ 4 spk) 0.084, NOTSOFAR 0.162, Earnings-21 0.277, CHiME-6 0.399, DiPCo 0.411 | **Not adopted; external comparison point only.** It cannot be bundled in an AGPL project that serves many users at scale (source-available with an at-scale commercial clause). It adds nothing speakrs does not give us (Apache-2.0, same community-1 model, GPU kernels, embeddings for voiceprints). Kept as a row in the benchmark comparison table, quoting the vendor's numbers. **Idea taken:** a quantised (int8) community-1 for our CPU/light tier, built in our own engine (S9 measures speakrs `cpu` feature speed first) |
| Cactus Compute | — | — | — | — | Owner clarified the reference was Desert Ant Labs | Not evaluated |

**Decision criteria (all must hold to adopt):**

1. Licence compatible with AGPL-3.0 distribution, or operator-downloaded weights under terms an
   AGPL deployment may accept.
2. Runs fully offline from the model cache.
3. Word timestamps, native or through the engine's alignment.
4. Measured on our AMI test-16 + ICSI subset with the L0-B scorer (WER, word timing, speed,
   VRAM/RAM) in spike S9.
5. Runnable inside the Rust engine: an existing crate, or a bounded extension we own.

### 3.8 Cancellation, recovery, shutdown

- **Job identity.**
  - `job_id` = the Celery `task_id` (UUID). Submitting the same `job_id` again **reattaches** to
    the in-flight job instead of duplicating it. This covers a Celery redelivery after a worker
    restart.
  - Results are kept for `result_ttl_s` (default 600 s) after completion, for reattach.
- **Cancel.**
  - The thin task keeps today's ≤ 2 s poll of `transcription_cancel:{task_id}`
    (`core/task_cancellation.py`) and forwards `CancelJob`.
  - The engine checks the job's cancellation token at every window boundary and stage boundary,
    releases admission, and ends the stream with `CANCELLED`.
  - User cancel → ack, no requeue. Worker shutdown → requeue, as today
    (`tasks/transcription/CLAUDE.md`).
- **Liveness.**
  - The thin task keeps `transcription_heartbeat:{task_id}` alive while the gRPC stream is open,
    so recovery (`core/task_liveness.py`) keeps working unchanged.
  - An engine crash breaks the stream with `UNAVAILABLE`. The thin task classifies that as
    infrastructure loss and counts it against `transcription_infra_requeues`.
- **CUDA faults.** A sticky CUDA error poisons the context.
  1. The engine marks itself not-ready, stops admission, and fails in-flight jobs with a
     retryable status.
  2. It exits with a documented exit code, and the container restart policy restarts it.
  3. **The engine never signals itself or others with SIGKILL.** SIGTERM drains up to
     `shutdown.drain_s`, which must be below compose `stop_grace_period`. This honours the root
     `CLAUDE.md` GPU-wedge rule.
- **Visibility timeout.** The Celery `visibility_timeout` is 6 h. At engine speeds even a 24 h
  file completes well inside it. The thin task also refuses durations above the existing
  duration ceiling.

### 3.9 Observability

- **Prometheus `/metrics`**, with label sets fixed in code (the same discipline as
  `core/stage_timing.py`):
  - `ot_engine_jobs_total{outcome}`;
  - `ot_engine_stage_seconds{stage}` (stages: `queue, fetch, decode, vad, asr, diarization,
    embed, assemble, redact`);
  - `ot_engine_job_rtf`;
  - `ot_engine_queue_depth{class}`;
  - `ot_engine_admission_rejections_total{reason}`;
  - `ot_engine_inflight_audio_seconds`;
  - `ot_engine_vram_bytes{kind}` (NVML used, reserved, model);
  - `ot_engine_model_loaded{model}`;
  - `ot_engine_h2d_bytes_total{kind}` and `ot_engine_d2h_bytes_total{kind}` (kind = `pcm`,
    `features`, `tokens`, `alignment`, `embeddings`, `posteriors`, `other`), and
    `ot_engine_pcie_copies_total{direction,stage}` (§3.11.1);
  - `ot_engine_decode_first_audio_seconds`, `ot_engine_decode_bytes_read_total` (§3.11.2);
  - `ot_engine_live_sessions{engine}`;
  - `ot_engine_live_chunk_latency_seconds{engine}`;
  - `ot_engine_batch_slice_seconds`;
  - `ot_engine_gpu_busy_ratio`;
  - the Triton-style per-model set of §3.11.3 (queue time, compute time, batch-size histogram,
    inference and execution counts, pending requests, GPU utilisation and memory).
- **Logs.** `tracing` with JSON output and `job_id`/`session_id` spans. The diar-native logging
  policy (`RUST_LOG` default and format knob) is kept.
- **Per-job `stage_timings`** in every result. They feed #1171's persisted stage records (lane
  L1-H), so the waterfall covers the engine with no extra probes.
- **Version oracle.** `/healthz` JSON carries the engine version, crate versions (speakrs,
  scriptrs, ct2rs, cudakit), model revisions, math modes and kernel tier. It is always 200 while
  serving. `/readyz` is 503 until models are verified. This is the diar-native contract
  ([A §5.1]). It also carries the active GPU profile name and the sha256 of the effective engine
  config (§3.11.4).
- **Kernel cache.** The driver's kernel cache (`CUDA_CACHE_PATH`) is kept on the model volume and
  mirrored with the weights, because scriptrs ships PTX without pinned cubins and is otherwise
  JIT-compiled on every start ([RC §3.1 W10]). G5 measures cold start with and without it.

### 3.10 Horizontal scale (designed in v0.8.0, exercised in Wave 6)

- **Units.** The engine is stateless apart from in-flight jobs. One container per GPU, with
  driver-only images per kernel family (`cuda-rtx30` for A10G/3080 Ti, `cuda-rtx40` for L4,
  `cuda-sm90`, `cuda-rtx50` for Blackwell). While the CT2 bridge is the GPU Whisper path, the
  CT2 CUDA libs (libcudart, cuDNN, ~1.2 GB) ship in a separate **`-ct2` image flavour**; the
  driver-only image becomes the only GPU image once `ot-whisper` passes GN and the bridge leaves
  the GPU path (D14). The engine-lite CPU image keeps CT2 int8 until D19 is ruled.
- **Engine registry.** Each engine writes `engine:{id}` to Redis with a TTL heartbeat. The record
  holds its GPU model, free audio-second budget, free live slots and loaded models.
  - The Python dispatcher picks the engine with capacity and the model already loaded. On
    `RESOURCE_EXHAUSTED` it retries the next engine.
  - **Pull mode** (engines take jobs from Redis Streams or SQS when they have budget) is designed
    behind the same contract and built when a single dispatcher becomes the limit. That is
    decision D8.
- **AWS.**
  - Autoscale on **backlog per instance**, the AWS-documented SQS pattern ([R §15 ref 52]).
  - An ALB with WebSocket listeners for live. The live token names the engine with a free slot,
    so sessions are sticky.
  - Weights and the driver kernel cache (`CUDA_CACHE_PATH`) come from an S3 mirror at boot
    (offline-from-internet still holds). Cold start is a tracked metric.
  - Each instance type runs its own engine profile (§3.11.4: `l4-24g`, `a10g-24g`, `t4-16g`),
    tuned in Wave 6 by the same tuner as Wave 5.
  - Instance shortlist: g5 (A10G), g6 (L4), g4dn (T4), g6e (L40S), g7e (Blackwell) ([R §10.1]).

### 3.11 Efficiency design: zero-copy, fast video, Triton-class throughput, configuration

Owner requirement (2026-12-04): the processing must be as efficient as possible. Four parts,
each with metrics, budgets, the spike that measures it first, the lanes that build it and the
gate that holds it. All budgets are provisional until S12–S14 (Wave 0) and are finalised by L0-G
in `docs/benchmark-corpus/parity_thresholds.json` (key prefix `eff.`), the single home of gate
values.

#### 3.11.1 Audio and features cross PCIe once (device residency)

**Data path, interim and target** (per audio hour; 16 kHz mono):

| Step | Interim (unmodified crates) | Target (D16) | PCIe bytes per audio hour (target) |
|---|---|---|---|
| Decode → host PCM | sandboxed decoder → `PcmSpool` (file-backed s16), the **only** host materialisation | same | 0 |
| VAD | Silero on CPU over `PcmSpool` blocks (GPU launches cost more than the step [CR §5.4]) | same | 0 |
| PCM → device | speakrs uploads f32 windows itself (~230 MB/h, more with window overlap) | **one** async H2D of s16 pages into the DevicePcm arena through pinned write-combined staging, event `E_audio` | 115 MB |
| ASR front end | log-mel on CPU threads (scriptrs `frontend.rs`; the CT2 bridge's feature step), features uploaded (~0.18–0.25 GB/h) | `logmel_parakeet`, `logmel_whisper` kernels read DevicePcm (`ot-dsp`) | 0 |
| ASR encoder input | host features | device features: native `ot-whisper` (ours); scriptrs via upstream **S5** | 0 |
| Diarization segmentation input | host f32 windows | `pcm_gather_f32` → `[B,160000]` on device; speakrs via upstream **P3** | 0 |
| Embedding input | speakrs fbank on device from its own upload | `kaldi_fbank80` (speakrs' kernels, reused) from DevicePcm; segmentation masks stay on device | 0 |
| Live audio | per-session host ring → each engine's upload | browser frames appended to the session's DevicePcm pages once | 115 MB per live hour |
| Voiceprint vectors | — | centroids stay on device; `cosine_topk` against the device-resident tenant index; only top-k returns | 0 |
| Results → host | tokens, alignment matrices, posteriors, 256-d embeddings, top-k | same | D2H budget below |

**The CTranslate2 bridge gets no device-input work.** CT2's C++ `StorageView` can wrap device
memory, but `ct2rs` takes host arrays and the bridge leaves the GPU path at GN (D14). That work
would be thrown away; the native path is where Whisper reaches zero-copy.

**Upstream PRs, and the fork fallback (consistent with D6a, extended by D16 if the owner
agrees).** Each is drafted by L1-I with the upstream code paths it changes and our measured need
(S12), and offered upstream first:

| # | Crate | Change | Needed for |
|---|---|---|---|
| S4 | scriptrs, speakrs | accept an existing `cudakit::Runtime`/stream (device ordinal or runtime injection) | buffers from our arena in the same context, ordered by our events |
| S5 | scriptrs | submit **device-resident features** (a `DeviceTensor` view + an event to wait on) to `TranscriptionScheduler` and the long-form pipeline | Parakeet zero-copy |
| P3 | speakrs | segmentation and fbank entry points that read **device-resident PCM** (page list or `DeviceTensor` view + event) | diarization zero-copy |

If a PR is not merged by the **start of Wave 3**, it is carried in the pinned fork of L1-J
(scriptrs) or a matching speakrs fork, under the same rule: the pin equals an upstream tag plus
exactly the listed patches, checked in CI, each patch linked to its upstream PR in
`engine/upstream/UPSTREAM_PRS.md`. The owner ruled D6a for one patch (the cache budget); carrying
S4/S5/P3 as well is the revised D16 (§11). If D16 is answered "defer", the device path covers
`ot-whisper` only in v0.8.0 and the H2D metric is the interim proof.

**Metrics** (exported per job in `stage_timings.transfer` and as Prometheus counters):

| Metric | Definition | Budget (provisional) | Checked by |
|---|---|---|---|
| H2D bytes per audio hour | `ot_engine_h2d_bytes_total` ÷ audio hours processed, per family | **≤ 121 MB** (s16 PCM × 1.05) on every path whose device input has landed; the interim value is recorded per path at G2 | wave run on the ladder; GN (native Whisper), G3 (every landed path), G5 |
| PCM crossings per sample | `h2d_bytes{kind="pcm"}` ÷ PCM bytes of the job | **= 1.0** (≤ 1.05 allowing page tails) | unit test on the arena accounting (fake device); wave run |
| Feature uploads | `h2d_bytes{kind="features"}` | **0** on device paths | same |
| D2H bytes per audio hour | `ot_engine_d2h_bytes_total` ÷ audio hours | **≤ 80 MB** with Whisper (alignment matrices dominate: about tokens × num_frames × 4 B per window); **≤ 10 MB** Parakeet + diarization | wave run; S12 sets the final values |
| Pageable transfers | `ot_engine_pcie_copies_total{pinned="false"}` | **0** (every transfer goes through pinned staging) | debug assertion in the staging allocator; metric checked in G5 |
| Host PCM materialisations per job | full-length PCM buffers in host memory | **1** (`PcmSpool`) | unit test: the decode → VAD → upload path never builds a whole-file `Vec` |
| CPU front-end seconds per audio hour | `ot_engine_frontend_cpu_seconds_total` ÷ audio hours | interim measured in S12; **0** on device paths | G5 report |

The "230 MB/h ≈ 20 ms of PCIe" figure [R §11.4] says the transfer itself is cheap. The larger
gains are the CPU front ends removed from the critical path ([A §7] bottleneck 1) and the device
memory not spent on duplicate staging. S12 measures all three on the 3080 Ti before any lane
commits to them.

#### 3.11.2 Video is processed as audio only, streamed from object storage

- **No video frame is ever decoded for transcription.** The decoder selects
  `0:a:<audio_stream_index>` (#1263) and discards every other stream at the demuxer
  (`AVDISCARD_ALL`; with the CLI, `-map 0:a:N -vn -sn -dn`). No NVDEC and no GPU decode: nothing
  on the transcription, diarization, embedding, live or media-redaction path needs frames
  (redaction remuxes the video with `-c:v copy`, §7). The product's one consumer of frames,
  thumbnails, decodes one representative frame; since the owner's decision that Python only
  orchestrates (2026-12-06) it runs in the engine's media child too, never in a Python worker.
- **Streaming from object storage, never whole-file in RAM or on disk (#1073).** The engine reads
  the original by **HTTP range requests** (presigned URL, or S3 key through the least-privilege
  identity). L1-D picks `object_store` (`get_range`/`get_opts`) or `aws-sdk-s3` (`GetObject` with
  `Range`) after reading both crates' docs.
  - **Front-to-back containers** (WAV, MP3, FLAC, Ogg, WebM/Matroska, fragmented MP4, MP4 with
    `moov` first): bytes stream into the decoder as they download, so decoding starts with the
    first bytes.
  - **Containers that need seeking** (MP4/MOV with `moov` at the end, the common phone-camera
    case): two designs, chosen by spike S13 at G0 and recorded in DR-4.
    - **(a) `ot-demux` child** (preferred if S13 confirms). A small Rust binary linking the same
      pinned FFmpeg libraries (`ffmpeg-next` 9.x, maintained, FFmpeg 3.4–8.0; or `rsmpeg`), with a
      custom `AVIOContext` whose read and seek callbacks ask the parent over a socketpair. The
      parent answers with ranged GETs through a bounded read-ahead cache (default 8 MiB window,
      4 MiB reads). This is libavformat's documented custom-I/O pattern (`avio_alloc_context`), so
      seeking works without spooling and the child still has no network. Interleaved video
      chunks are skipped without fetching when the gap exceeds the read-ahead window. The only
      custom code is the read/seek relay (about 150 lines), because no library offers "sandboxed
      libav with parent-served seekable I/O".
    - **(b) ffmpeg CLI child on a size-capped scratch spool** ([CR §5.6]). Simpler, but the whole
      compressed object is written to scratch first, which for a multi-GB video adds seconds of
      latency and GBs of disk per job.
    - **DR-4 (decided 2026-12-06 by the coordinator; S13 never ran): design (b).** The ffmpeg
      CLI is already in the engine image (the pinned build of `backend/docker/ffmpeg.sh`), so (b)
      is buildable and testable now with no libav linking; (a) needs a new FFI crate and a relay
      before a single file decodes. Front-to-back containers stream through a pipe, so only a
      `moov`-after-`mdat` MP4/MOV pays the spool (capped by `decode.input_spool_max_mib`). The
      sandbox is entered between fork and exec (`ot-engine-audio/src/sandbox.rs`): a seccomp
      deny-list (no socket, no fork, no signal or trace of another process) plus Landlock
      (execute/read only the runtime, read only the input copy, write only the one output file),
      because a filter installed before `execve` must let the loader map libraries executable.
      The child is one reusable runner (`ot-engine-audio/src/ffmpeg/`) for decode, thumbnails,
      renditions and the playback lanes. `ot-demux` was deleted.
  - **Bounded:** decode concurrency (default cores / 2), pipe backpressure from `PcmSpool` and the
    DevicePcm arena, a per-job read-ahead cap, host RSS per job ≤ 300 MB at any duration (G2).
- **Waveform from the same decode.** The engine computes waveform peaks from `PcmSpool` while it
  decodes and returns them in the result, in the format `tasks/waveform.py` stores. So
  `generate_waveform_task` no longer re-decodes engine-processed files ([A §7] bottleneck 3).
  L1-D produces the peaks; L2-F stores them through the existing `_save_waveform_data`.
- **Metrics and targets** (S13 fixes the numbers on the dev host, MinIO local):

  | Metric | Definition | Target (provisional) |
  |---|---|---|
  | Time to first audio | `ot_engine_decode_first_audio_seconds`: job accepted → first PCM block in `PcmSpool` | ≤ 2 s for a 5 GB `moov`-at-end MP4; ≤ 0.5 s for faststart and audio-only files |
  | Decode throughput | audio seconds per wall second per decoder | recorded per container and codec; it must exceed the GPU path's per-job RT, so decode is never the bottleneck at the configured concurrency |
  | Bytes fetched | `ot_engine_decode_bytes_read_total` ÷ object size | recorded; design (a) is chosen if it fetches materially less **or** reaches first audio sooner |
  | Peak RSS per job | decoder child + engine-side buffers | ≤ 300 MB |

#### 3.11.3 Triton/DeepStream-class async throughput, for audio

**Reference designs, read and cited.** Triton Inference Server user guide
(`docs/user_guide/*.md` in `triton-inference-server/server` at `main`, read 2026-12-04),
`protobuf/model_config.proto` in `triton-inference-server/common`, and the DeepStream developer
guide pages `Gst-nvinferaudio` and `Gst-nvstreammux New`. We adopt their patterns inside the
Rust engine; we do not run their servers (see below).

| Triton / DeepStream feature (page) | What it does there | Our equivalent | Lane |
|---|---|---|---|
| Ensemble models, "Limit Memory Growth in Ensemble Models" (`ensemble_models.md`, `max_inflight_requests`) | a pipeline of models with backpressure between steps | **Pipelined stage DAG**: fetch → demux/decode → VAD/planner → front end → per-model batchers → post → result. Each edge is a bounded channel (capacity in config); a full edge blocks its producer, back to the decoder's pipe. Requests overlap: job N decodes while job N−1 runs ASR | L1-C, L2-E |
| Dynamic batcher (`batcher.md`: `preferred_batch_size`, `max_queue_delay_microseconds`, `priority_levels`, `default_queue_policy` / `priority_queue_policy` with `max_queue_size`, `timeout_action`, `default_timeout_microseconds`; `preserve_ordering`) | forms batches across requests up to a delay, with priorities and bounded queues | **Per-model batcher** with `preferred_batch_sizes` (equal to the CUDA-graph sizes), `max_batch`, `max_queue_delay_us`, four priority levels (live, interactive, bulk, backfill), `max_queue_size`, and `timeout_action = reject` (→ `RESOURCE_EXHAUSTED` with `retry_after_ms`). Results are put back in order per job by window index. For scriptrs the batcher drives its scheduler's knobs; for speakrs, `ot-whisper` and the CT2 bridge it forms the batches itself | L2-C, L2-E |
| Sequence batcher (`implicit_state_management.md`: **Direct** = a dedicated batch slot per sequence; **Oldest** = dynamic batch with at most one request per sequence; controls `CONTROL_SEQUENCE_START/END/READY/CORRID`; `max_sequence_idle_microseconds`; implicit state) | stateful streaming models | **NVIDIA streaming engine: Direct-style slots.** Each session owns a slot with its device-resident encoder cache (the implicit state); `start`/`stop` = START/END, a ready chunk = READY, `session_id` = CORRID; a slot is freed after `live.max_session_idle_ms`. **Re-decode engines: Oldest-style.** Trailing windows from many sessions are batched with at most one window per session per batch, `max_queue_delay_us = 0` | L4-B1, L4-B2 |
| Instance groups (`model_configuration.md` "Instance Groups") | N instances of a model per GPU | **One instance per model per GPU, deliberately** (one weight copy). Concurrency comes from batching and from one CUDA stream per model runner, not from instances | L2-C |
| Rate limiter (`rate_limiter.md`: per-device and global resources, priority, `--rate-limit`) | runs an instance only when its resources are free, by priority | **VRAM governor leases** (workspace bytes are the resource) plus a GPU-token count per device; priority by class | L2-C, L4-D |
| CUDA graphs (`model_config.proto`: `ModelOptimizationPolicy.Cuda.graphs`, `graph_spec`) | captures fixed-shape execution | cudakit `Gpu::capture`: one graph per preferred batch size for fixed shapes (Whisper encoder `[B,1500]`, decode step, segmentation `[B,160000]`, embedding batches); scriptrs already captures per length bucket. Captured at load (backfill class) and listed per model in config | L2-C, LN-B, LN-C |
| Metrics (`metrics.md`) | per-model counters and durations | the table below | L1-C |
| DeepStream `Gst-nvstreammux` (new) audio batching (`NvBufAudio`) and `Gst-nvinferaudio` (`audio-framesize`, `audio-hopsize`, `audio-transform` mel features, `batch-size`) | muxes many audio streams into fixed-duration frames, computes features in the inference element, batches across streams | the live tick: fixed-duration frames per engine (`chunk_ms` / `hop_ms`), one batched call across sessions per tick, features computed next to inference on the device. GStreamer itself is not adopted: `Gst-nvinferaudio` serves classification networks, with no ASR decoding or word timing | L4-B1, L4-B2 |

**CUDA streams and events.** One stream per model runner. Cross-stage ordering uses events
(`cuStreamWaitEvent`), never a host sync between stages. D2H runs on the producing stream into
pinned buffers. Graph captures never overlap launches from other threads on the same stream
(cudakit's documented constraint [R §11.4]).

**Per-model metrics (Triton-style; label sets fixed in code):**

| Ours | Triton equivalent |
|---|---|
| `ot_engine_model_queue_seconds{model,class}` (histogram) | `nv_inference_queue_duration_us` |
| `ot_engine_model_compute_seconds{model,op,phase}` (histogram; `phase` = input, infer, output) | `nv_inference_compute_input/infer/output_duration_us` |
| `ot_engine_model_batch_size{model,op}` (histogram) | derived in Triton as `nv_inference_count` ÷ `nv_inference_exec_count` |
| `ot_engine_model_inference_count_total`, `ot_engine_model_exec_count_total` | `nv_inference_count`, `nv_inference_exec_count` |
| `ot_engine_model_pending{model,class}` | `nv_inference_pending_request_count` |
| `ot_engine_model_request_total{model,outcome}` | `nv_inference_request_success` / `_failure` |
| `ot_engine_gpu_utilization`, `ot_engine_gpu_memory_used_bytes` (NVML) | `nv_gpu_utilization`, `nv_gpu_memory_used_bytes` |

Triton makes its histograms opt-in (`--metrics-config histogram_latencies=true`). Ours are always
on, because the bucket sets are small and fixed. The Grafana panels ship with L5-C.

**Should we run Triton itself for any model? No, not in v0.8.0.** The earlier findings stand
([R §10.2, §10.4], [A §8 R3]):

1. TRT-LLM Whisper runs `<|notimestamps|>` and returns no alignment, so it has no word
   timestamps.
2. Parakeet in Triton needs an ONNX/TRT export plus a Python BLS TDT loop, which gives back
   scriptrs' native decode gain.
3. Diarization is mostly CPU clustering around two small nets. Our own Triton spike measured TRT
   embeddings at ~1.9× eager, while speakrs' native kernels are ~30× its ORT path.
4. A Triton process next to the engine is a second CUDA owner on the card. It breaks the one
   context, the one VRAM governor and cross-model live priority, which is the two-owner failure
   v0.7.0 has ([CR §1.4] principle 1).
5. ORT and Python backends duplicate weights per instance, and the images are multi-GB.

Revisit only (a) if TRT-LLM Whisper gains word timestamps (a watch item recorded at each wave
exit), or (b) for auxiliary non-hot-path models, which is the search plan's text-embedding
question, not this plan's. GPU 0's `tritonserver` on this host is unrelated and never touched.

**Throughput gates.** S14 measures the dynamic-batching gain per model on the 3080 Ti (§3.11.5).
Then:

- G2: aggregate throughput at the best stable concurrency ≥ 2× baseline (Whisper, already
  listed), and the fairness row (§3.5).
- G5: during the saturated-batch phase of M5, mean `ot_engine_gpu_utilization` ≥ 0.85; the mean
  batch size of each GPU model ≥ its S14 knee value; and no CPU stage edge sits at capacity for
  more than 5% of the run (the GPU batchers are the only intended queues).

#### 3.11.4 Configuration: engine TOML and per-GPU profiles

- **Files.**
  - `engine/config/defaults.toml`, compiled in.
  - `engine/config/profiles/<profile>.toml`, one per GPU class.
  - Operator override: `<models volume>/engine/engine.toml`.
  - Environment: `OT_ENGINE__<SECTION>__<KEY>`.
  - Precedence, lowest first: defaults < profile < operator file < environment < per-request
    fields the contract allows, clamped by the config maxima.
- **Library, from the docs.** L1-K reads the `figment` docs (layered TOML and env providers over
  serde) and the `config` crate docs, picks one and cites the pages. Structs use
  `#[serde(deny_unknown_fields)]`, so a misspelt key fails at start instead of being silently
  ignored. A validation pass checks the budget: Σ pinned weights + workspaces + arena + headroom ≤
  `gpu.vram_budget_mb`. `ot-engine config check <file>` and `ot-engine config print --effective`
  ship with it. `/healthz` and `Admin.Capacity` report the profile name and the config sha256.
- **Not DB-backed, on purpose.** These are operator and infrastructure knobs on the engine host.
  User-facing choices (ASR family and model, live engine, redaction mode, voiceprint policy)
  stay DB-backed `SystemSettings` and user settings in Python (root `CLAUDE.md`), sent per
  request. The admin UI shows the engine's profile and config hash read-only.
- **Profile selection.** `gpu.profile = "auto"` matches the NVML device name and total memory to
  a profile; an explicit name overrides it.
- **Shape of a profile** (provisional 3080 Ti values; L5-D replaces them with measured ones):

  ```toml
  # engine/config/profiles/rtx3080ti-12g.toml
  [gpu]
  vram_budget_mb = 11200          # card minus what other processes hold
  headroom_mb = 1000              # fragmentation and spikes (about 8%)
  pcm_arena_mb = 512              # DevicePcm (D16)
  reserved_external_mb = 0        # e.g. a GPU TEI or redaction model sharing this card
  kernel_tier = "sm86"

  [admission]
  max_audio_seconds_in_flight = 72000
  max_queue_size = 256
  backfill_min_share = 0.05
  load_wait_s = 30

  [live]
  max_streams = 32                # NVIDIA streaming engine
  max_redecode_sessions = { parakeet = 8, whisper = 4 }   # from S6b
  open_cap_launch_ms = 40         # live-open cap (§3.5), from S6
  max_session_idle_ms = 30000

  [models.parakeet-tdt-0_6b-v3]
  residency = "pinned"            # pinned | lazy
  precision = "fp16"
  cache_budget_mb = 1650          # needs the scriptrs patch (D6a) or the S7 load order
  [models.parakeet-tdt-0_6b-v3.batching]
  preferred_batch_sizes = [4, 8]
  max_batch = 8
  max_queue_delay_us = 5000
  live_open_max_batch = 4

  [models.whisper-large-v3-turbo]
  residency = "pinned"
  backend = "ct2"                 # ct2 | native  (native after GN)
  [models.whisper-large-v3-turbo.batching]
  preferred_batch_sizes = [1, 2, 4, 8]
  max_batch = 8
  max_queue_delay_us = 5000
  live_open_max_batch = 2         # a CT2 generate call is not pre-emptible
  graphs = [1, 2, 4, 8]           # native backend only

  [models.speakrs-community1.batching]
  segmentation = { preferred_batch_sizes = [16, 32], max_queue_delay_us = 2000 }
  embedding    = { preferred_batch_sizes = [16, 32], max_queue_delay_us = 2000 }

  [decode]
  concurrency = 6
  read_ahead_mib = 8
  first_audio_timeout_s = 30
  ```

- **Profiles shipped in v0.8.0:**

  | Profile | Card | Default residency | Notes |
  |---|---|---|---|
  | `rtx3080ti-12g` (**default**) | RTX 3080 Ti 12 GB, sm_86 | speakrs + Parakeet v3 + Whisper turbo pinned; large-v3 and NVIDIA streaming lazy | the gate card |
  | `a6000-48g` | RTX A6000 48 GB, sm_86 | everything pinned, including large-v3 and NVIDIA streaming | GPU 2 rows, only when idle |
  | `l4-24g` | AWS g6 L4 24 GB, sm_89 | both families + streaming pinned; large-v3 lazy | Wave 6 |
  | `a10g-24g` | AWS g5 A10G 24 GB, sm_86 | as L4 | Wave 6; same cubins as the 3080 Ti |
  | `t4-16g` | AWS g4dn T4 16 GB, sm_75 | Parakeet + speakrs pinned; Whisper on the **CT2 bridge** (the native sm_75 tier needs a non-flash attention fallback, outside the spike [WS §7]) | Wave 6; #511 and D12 |
  | `cpu` | no GPU | speakrs CPU + CT2 CPU int8 (D19) | lite |

- **Tuning from measurements (Wave 5, lane L5-D).** `ot-engine tune` drives the L5-A load
  generator's mix against one card and sweeps, per model: preferred batch sizes, `max_batch`,
  `max_queue_delay_us`, graph sizes and the live-open caps. The objective is maximum aggregate
  batch throughput, subject to every live p95 budget of §6.1 and VRAM headroom ≥ 8%. Output: a
  proposed `profiles/<name>.toml` plus `docs/benchmark-results/v080/tuning/<profile>.md` with the
  curves. The coordinator runs it in M5 (3080 Ti; the A6000 if GPU 2 is idle), reviews the diff
  and commits it. Wave 6 runs it on g5, g6 and g4dn.

#### 3.11.5 What Wave 0 measures first

| Spike | Question | Feeds |
|---|---|---|
| **S12** H2D/D2H and front-end cost | Pinned vs pageable H2D throughput on the 3080 Ti; bytes per audio hour of PCM (s16, f32) and of each crate's features as uploaded today; CPU seconds per audio hour of the scriptrs and CT2 front ends; D2H per audio hour of tokens, alignment matrices, posteriors and embeddings | §3.11.1 budgets; D16; the go-ahead for L1-G2 and L2-M |
| **S13** video demux | Time to first audio, decode throughput, bytes fetched and peak RSS on multi-GB, long videos read from MinIO by presigned URL, for designs (a) and (b) and front-to-back streaming | §3.11.2 targets; DR-4; L1-D |
| **S14** dynamic batching | Throughput and p95 latency per model (speakrs segmentation, speakrs embedding, the scriptrs scheduler, CT2 `generate`) at batch 1–32 and `max_queue_delay` 0/2/5/10 ms, under Poisson arrivals at 25/50/90% load, on the 3080 Ti | `preferred_batch_sizes` and delays in `rtx3080ti-12g.toml`; the G5 knee values |

The procedures are in the Wave 0 plan (§6 and §8.4).

---

## 4. The Rust ↔ Python contract

### 4.1 Shape

- **One protobuf file is the contract:** `engine/proto/ot_engine/v1/engine.proto`.
  - Rust uses `tonic-build`. Python uses `grpcio-tools`, with stubs generated into
    `backend/app/engine_client/_gen/`.
  - Generated code is committed, and a pre-commit hook fails on drift. This follows the API rule
    "contract generated from code, frontend types from the contract".
- **The OpenAI-compatible HTTP facade and the diar-native-compatible routes** are thin adapters
  over the same service functions.

```protobuf
service Jobs {
  rpc Submit(JobRequest) returns (stream JobEvent);   // idempotent on job_id: re-submit reattaches
  rpc Cancel(CancelRequest) returns (CancelReply);
  rpc Get(GetRequest) returns (JobEvent);              // last terminal event within result_ttl_s
  rpc Forget(ForgetRequest) returns (ForgetReply);     // erasure: drop cached results, journal, spool for file_ref
}
service Embed   { rpc Embed(EmbedRequest) returns (EmbedReply); }          // batched windows
service Media   { rpc Redact(RedactRequest) returns (stream JobEvent); }   // #1196 phase 2
service Admin   { rpc Capacity(Empty) returns (CapacityReply); }           // registry + dispatcher
```

- **Versioning ([RC §2.5], E10).** `Admin.Capacity` returns `contract_version` and a feature
  list. The thin client checks both before dispatch and on reconnect, refuses a major mismatch,
  and never sends a field the engine does not advertise: proto3 silently ignores unknown fields,
  which is the `device`-field incident in `backend/app/transcription/CLAUDE.md`. The max message
  size is set explicitly on both sides (default 16 MiB); a result above `result_chunk_bytes`
  (default 4 MiB) is sent as ordered `result_chunk` events and reassembled by the client.
- **Auth (security plan §1.2 T4, §6.1).** Python ↔ engine gRPC, in both directions (including
  the Python internal servicer of §6.5), and the OpenAI-compatible facade use a
  **deployment-generated internal secret** on the internal compose network only (mTLS under the
  PKI overlay). The secret is generated at setup with the other deployment secrets and mounted
  into both containers; neither port is published on the host. `otst_` service tokens (#1393)
  are verified **only by Python**; the engine never sees or verifies them. External callers of
  the facade reach it through the Python API, which checks the token and forwards with the
  internal secret (BYO plan, "Interfaces with the Rust pipeline").
- **Erasure.** `purge_media_file` calls `Jobs.Forget(file_ref)` on every registered engine; a
  failure is reported as PARTIAL in the erasure receipt (security plan §6.2). Live multipart
  objects are listed in the erasure receipt's stores.

### 4.2 Job submission (`JobRequest`)

| Field | Meaning | Source in today's code |
|---|---|---|
| `job_id` | Celery task UUID; the idempotency key | `ctx.task_id` |
| `file_ref` | opaque file UUID, for logs only (no DB ids cross the boundary) | `media_file.uuid` |
| `source` | `oneof { s3{bucket,key,version?} , scratch_path , presigned_url }` | `storage_path`; scratch WAV during transition |
| `audio_stream_index` | track choice (#1263) | preprocess |
| `asr` | `family` (`auto`, `parakeet`, `whisper`, `external`), `model`, `on_unsupported` (`reroute`/`fail`), `language` or `auto`, `task` (transcribe/translate), `beam`, `batch_class_cap`, `vad{enabled, onset, offset, min_silence_ms, ...}`, `hotwords[]`, `initial_prompt`, `hallucination_silence_threshold`, `repetition_penalty`, `word_timestamps=true` | `config_snapshot` (`pipelines.py`, `user_settings._get_user_transcription_settings`) |
| `diarization` | `enabled`, `return_centroids`, `request_gender`, `min/max/num_speakers` (logged and ignored, as on the native path today; [A §5.6]) | `config_snapshot`, `job_privacy_overrides` |
| `external_transcript` | words and segments from a cloud/BYO provider when `asr.family = external` (§3.6); the engine skips ASR and diarizes and assigns over them | cloud/BYO provider result |
| `assembly` | `mode = raw | assigned` (Wave 3 switches to `assigned`), boundary-resolution settings (`engine.*` DB keys) | `EngineConfig` |
| `priority` | `interactive`, `bulk` or `backfill` (the voiceprint migration, re-embeds); `live` is never a job priority | pipeline plan |
| `fairness_key` | opaque HMAC of the owner uuid; round-robin key inside a priority class (§3.5) | `transcription_fairness` owner |
| `deadline_s` | hard stop (default from duration ceiling) | constants |

Privacy flags are **per call**, because one shared engine serves many users ([A §6.2]).

### 4.3 Progress and cancel (`JobEvent`)

- **Event stream:**
  - `accepted{queue_position}`;
  - `progress{stage, fraction}`, where `stage` is one of `fetch, decode, transcribe, diarize,
    assemble`;
  - `result{...}`;
  - `error{code, retryable, message}`;
  - `cancelled`.
- **The thin task maps stages to `TranscriptionStage`** (`prepare` for fetch/decode, `transcribe`,
  `diarize`, `finalize` for assemble). It emits `transcription_status` frames at the existing
  0.22→0.6 progress band, rate-limited to 1 per second, with no DB session per emit (fixing
  [A §7.6]). `tests/unit/test_transcription_stage_wire.py` stays the pin.
- **Error mapping:**

  | Engine status | Celery outcome |
  |---|---|
  | `RESOURCE_EXHAUSTED` | `self.retry(countdown=retry_after + jitter)`, not counted as a stage failure |
  | `UNAVAILABLE` | infrastructure requeue |
  | `INVALID_ARGUMENT` / decode failure | file ERROR with the existing user-facing messages (`audio_processor` error texts, pinned by `test_audio_processor_error_messages.py`) |
  | `INTERNAL` | `retry_count` budget |
  | `DEADLINE_EXCEEDED` | retryable once |
  | `FAILED_PRECONDITION` (contract or model revision mismatch) | file ERROR is **not** set; the task retries on another engine and raises an operator alert |

### 4.4 Result schema (matches `RawInferenceResult`, `engine/job.py:126-152`)

| `RawInferenceResult` field | Engine `JobResult` field | Notes |
|---|---|---|
| `language` | `language` | resolved language |
| `raw_segments[{text,start,end,words[{word,start,end,probability}]}]` | `segments[]` | Words carry **calibrated** times. `probability` = Whisper word prob, or the Parakeet token-confidence aggregate |
| `diarize_records[{start,end,speaker}]` | `diarize_records[]` | exclusive segments, `SPEAKER_XX` labels |
| `overlap_info{count,duration,regions}` | `overlap{...}` | from speakrs overlapping segments |
| `native_speaker_embeddings{SPEAKER_XX:[256]}` | `centroids[]` (row i = `SPEAKER_{i:02d}`), **L2-normalised** as speakrs 0.8.1 `speaker_centroids()` returns them, with `normalised = true` | Python still normalises, as today ([A §5.1]); it is idempotent. Empty when `return_centroids=false` |
| `speaker_gender` | `speaker_gender{}` | present only if requested and the gender model is enabled (decision D9) |
| `diarization_provider` / `diarization_model` | `provenance.diarization_*` | `ot-engine/speakrs`, model revision |
| *(new)* | `provenance.asr_provider` / `asr_model` / `engine_version` / `kernel_tier` / `math` | recorded by `record_transcription_run` |
| `stage_timings` | `stage_timings{}` | engine stage names (§3.9), plus `transfer{h2d_bytes, d2h_bytes, pcie_copies}` and `decode{first_audio_s, bytes_read}` (§3.11) |
| *(new)* | `waveform{peaks, samples_per_peak}` | computed during decode (§3.11.2); stored by L2-F in the format `tasks/waveform.py` writes |
| `word_speaker_overrides` | not produced | gpu-split is retired (L3-D) |
| `audio_path` | `null` | the engine owns audio; `Engine.run_cpu_finalize` must not re-load it |
| *(Wave 3)* | `assigned_segments[]` with `speaker` per segment and word | Replaces Python `run_cpu_finalize` once L2-D passes its golden-oracle tests. Then `JobResult.segments` comes straight from the engine |

- **DB writes stay Python.** `finalize._process_and_save_critical` runs **after** the thin task
  returns, so it no longer holds any GPU slot ([A §7.6]).
- Voiceprint matching (OpenSearch), postprocess and enrich are unchanged, except that their
  input comes from the engine.

### 4.5 Other RPCs

- **`Embed`** replaces `/embed_window`'s base64 JSON one-window-per-POST ([A §7.5]).
  - Request: `source` (S3 key or path) + `windows[{start_s,end_s}]`, or raw f32 samples for small
    payloads, + `math`.
  - Reply: L2-normalised 256-d vectors, in order, each with a **quality** value (mean pairwise
    cosine of the windows used, `intra_cosine` [RC §2.11 #7]). The migration routes low-quality
    items to review instead of averaging them in.
  - The embedding window rule (fit to 10 s by repeat/tile, #571) moves into the engine. It is
    pinned by a port of `test_diarizer_native_embed_window.py`. Spike S4b compares tile-to-10 s
    with native-length input, and with the inline `speaker_centroids()` of the same speaker and
    file; L1-E uses the rule that matches inline centroids.
- **`Redact`** (#1196 phase 2):
  - Request: `source`, `audio_stream_index`, `intervals[{start_s,end_s}]` (already padded and
    merged by Python, §7), `style = mute|tone`, `fade_ms`, `container_hint`,
    `output{bucket,key}` (a `derived/` key).
  - Event: `result{object_key, bytes, duration_s, sha256}`.
- **Live:** WebSocket only, no gRPC. See §6.

---

## 5. Speaker-embedding cutover (owner decision; Wave E)

### 5.1 Target state

- **Exactly one speaker embedding model:** the engine's speakrs WeSpeaker ResNet34 (community-1),
  256-d.
  - The math mode (FP32 or TF32) is fixed by spike S4. FP32 is preferred unless TF32's measured
    drift is below the 0.999 cosine floor on the AMI window set.
  - The exact checkpoint name is recorded in the index `_meta`, which is #845's fingerprint idea.
- **Exactly one concrete index**, `{OPENSEARCH_SPEAKER_INDEX}_v5`, behind the alias
  `{OPENSEARCH_SPEAKER_INDEX}`.
  - The alias stays because it is OpenSearch's documented zero-downtime pattern for a future
    reindex. All **dual-index logic, mode detection and alias-swap code are deleted**.
  - Mapping: `knn_vector` dim 256, `space_type: cosinesimil`, with the existing tenancy and
    privacy fields minus v3/v4-specific ones.
  - `_meta = {embedding_model, model_revision, math, engine_version, created_at}`.
  - The `(1+cos)/2` conversion rule and `utils/cosine_space.py` stay the only conversion path
    (root `CLAUDE.md` trap).
- **No v3/v4 after upgrade.** The `speakers_v3`, `speakers_v4` and `speakers_v3_backup` indexes are
  deleted by the migration's last step. The code paths go in lane LE-E. **There is no rollback.**
  The upgrade guide tells admins to take the normal pre-upgrade backup (`./opentr.sh backup`
  plus the existing OpenSearch snapshot service), and the product offers no downgrade path.

### 5.2 What the migration does

The migration is a resumable, throttled, progress-reporting background job. It preserves user
data "within reason".

1. **Detect** (startup, lane LE-D).
   - If any legacy speaker index exists, or `media_file.embedding_mode` is non-null anywhere, the
     install enters `voiceprint_upgrade = required`.
   - Fresh installs create `speakers_v5` directly and never enter this state.
2. **Scope** (reuse `services/privacy/migration_scope.py`, which exists for exactly this). A
   speaker is in scope only if **all** of these hold:
   - it currently has a vector in the active legacy index;
   - `voiceprints_allowed(file)` holds;
   - per-file `voiceprint_consent != 'declined'`.

   Speakers whose voiceprints were erased (`gdpr_voiceprint_erasure`, `privacy/purge_voiceprints.py`)
   are **never re-created**. The migration reads only what exists now. A privacy reviewer checks
   this in LE-B.
3. **Order: profiles first**, so matching comes back early.
   1. Speakers linked to a profile by a human (`identity_source = 'human'`).
   2. Speakers linked by voiceprint (`'voiceprint'`, `'voiceprint_link'`).
   3. Unlinked speakers, newest files first.
4. **Re-embed from stored timestamps, without re-transcription.**
   - For each speaker, select windows with today's rule: merged same-speaker segments, minimum
     duration `SPEAKER_SHORT_SEGMENT_MIN_DURATION`, up to 5 segments, 10 s windows
     (`speaker_embedding_service.py:455`).
   - Call engine `Embed` with the **original object key** and the window list, batched across
     speakers of one file. The file is decoded once in the engine.
   - Write the vector to `speakers_v5`.
5. **Rebuild profiles.** A profile's centroid is recomputed from its migrated member speakers.
   `embedding_count` and `last_embedding_update` are recomputed (`speaker_profile` columns).
6. **Re-match machine identities only.**
   - For speakers whose current identity is machine-assigned (`'voiceprint'`/`'voiceprint_link'`),
     run the normal matcher against the rebuilt profiles.
   - If it agrees (same profile, confidence ≥ the configured threshold), there is no change.
   - If it disagrees, or confidence falls below threshold, a **review item** is created. The
     existing label is **left as is**. Nothing is silently relabelled (root `CLAUDE.md`: never
     auto-apply suggestions).
   - **Human-assigned names are never touched.** If a human-labelled speaker's new vector is an
     outlier from its profile (cosine below `outlier_threshold`), a review item `outlier` is
     created. The label still stays.
7. **Missing media.** If the object is gone (deleted, purged, or on unreachable NAS storage):
   - mark the item `skipped_media_missing`;
   - keep every DB row, name and profile link;
   - the speaker simply has no vector, so it is not used for future matching.

   A profile left with zero vectors enters `needs_sample` and shows "add a recording to
   re-enable voice matching" in the UI.
8. **Throttle and resume.**
   - The migration runs on a **dedicated low-priority queue** (`voiceprint-upgrade`,
     concurrency 1).
   - It sends `Embed` calls at `priority=backfill` (guaranteed minimum share, §3.5) with an admission cap (default ≤ 25% of the
     engine's audio-seconds budget, an admin setting), so live and interactive uploads always win.
   - Progress is checkpointed per speaker in Postgres. The keyset cursor is
     `(phase, media_file_id, speaker_id)`, never `OFFSET`, per `rules/database.md`. Pause, resume
     and stop are admin actions. A crash resumes from the cursor.
9. **Finish.**
   - Verify: count vectors in `speakers_v5` against `done` items, and assert every profile has
     either a centroid or `needs_sample`.
   - Delete the legacy indexes.
   - Set `voiceprint_upgrade = complete`.
   - Emit an admin notification with a summary (done, skipped by reason, review items).

### 5.3 What works during the migration (UI text, lane LE-C)

- **Works normally:** upload, transcription, diarization, transcripts, editing, search, chat,
  summaries, playback, exports, speaker names already shown.
- **New uploads** are embedded by the engine straight into `speakers_v5`. They are matched only
  against **profiles already migrated**, which is why profiles go first.
- **Paused until a profile is migrated:** automatic voice-match suggestions against that profile.
  - Spike S4 may show the v4 vectors are the **same space** (cosine ≥ 0.999 against the engine on
    the AMI window set). In that case v4 installs may keep matching against the old index until
    their profile is migrated. This is an optimisation flag decided at G0, not a dual-mode code
    path: it is deleted in LE-E.
  - v3 (512-d) installs pause matching until migration.
- **Banner** (all users, dismissible per session): "Speaker voice matching is being upgraded: 42%
  done. Transcripts, search and playback work as usual. Automatic speaker suggestions resume as
  each voice profile finishes. N speakers need your review." It links to the review queue.
- **Admin page "Voiceprint upgrade":**
  - state, progress per phase, rate, ETA;
  - pause/resume/stop and the throttle setting;
  - counts by skip reason;
  - a CSV export of skipped and review items;
  - the engine fingerprint.
- **Review queue** (per user; org admins see their org):
  - each item shows the speaker, file, old identity, new candidate with confidence, and a short
    audio snippet;
  - actions are **Keep current**, **Accept candidate** and **Unlink**;
  - every decision goes through the existing identity-history writers
    (`utils/speaker_identity_history.py`).
- All copy is in **12 locales**, with light/dark parity.

### 5.4 Schema and index plan

- **Alembic** (next free revisions after `v472`; numbers are assigned by the lane at merge time,
  and each revision follows `backend/alembic/CLAUDE.md`).
  - **E1 (LE-A, additive):**
    - `voiceprint_upgrade_run`: `id` int PK, `uuid` public; `state`, `phase`, `cursor` JSONB,
      `throttle_pct`, `started_at`, `finished_at`, `totals` JSONB, `engine_fingerprint`.
    - `voiceprint_upgrade_item`: `id`, `run_id`, `speaker_id`, `media_file_id`, `status` enum
      (`pending`, `done`, `skipped_media_missing`, `skipped_privacy`, `failed`, `review`),
      `reason`, `attempts`, `updated_at`; index `(run_id, status, media_file_id, speaker_id)`.
    - `speaker_identity_review`: `id`, `uuid`; `speaker_id`, `reason` enum (`rematch_disagrees`,
      `low_confidence`, `outlier`, `media_missing`); `current_profile_id`, `candidate_profile_id`,
      `confidence`, `created_at`, `resolved_at`, `resolved_by_user_id`, `resolution`; partial
      index on unresolved items by owner.
    - LE-A first checks whether an existing suggestion or review surface already fits
      (`speaker.suggested_name`/`suggestion_source`, identity history). It reuses one if so and
      records why if not.
    - Each new query gets an index and a query-plan test (`rules/database.md`).
    - `speaker_profile.voice_state` enum (`ok`, `needs_sample`).
  - **E2 (LE-E, destructive, after the cleanup code merges):**
    - drop `media_file.embedding_mode`;
    - delete the v3/v4 `SystemSettings` keys and migration-lock keys (data migration, listed
      explicitly);
    - drop the upgrade tables only in a **later** release (v0.9.0), so support can read the
      v0.8.0 run history. The tables are kept read-only.
- **OpenSearch:**
  - `speakers_v5` is created by the single bootstrap path in
    `services/opensearch_service/indices.py`, extended rather than duplicated.
  - Alias moves are an atomic `_aliases` action at the end of phase 1 (profiles), so new uploads
    and matching read v5 from then on.
  - Legacy indexes are deleted in phase 9.
  - Integrity and repair tasks (`opensearch_integrity_task.py`, `opensearch_service/repair.py`)
    keep only their single-index logic.

### 5.5 Cleanup surface (LE-E; verified by a dead-code audit, not by this list)

- **Backend:**
  - tasks `embedding_migration_v4*.py`, `speaker_embedding_migration.py`, the
    `embedding_consistency_*` v3 paths, and `speaker_embedding_consistency.py` if it is v3/v4-only;
  - services `embedding_mode_service.py`, the alias-swap half of
    `opensearch_service/aliases.py`, the in-process embedding backend of
    `speaker_embedding_service.py` (its job moves to engine `Embed`), and `migration_lock_service.py`
    / `migration_progress_service.py` if they serve only the old migration;
  - endpoints `embedding_migration.py`, `combined_speaker_migration.py`, `migration_stop.py` (if
    v4-only);
  - beat entries and routes in `core/celery*.py`;
  - constants `PYANNOTE_EMBEDDING_DIMENSION_V3/_V4`, `get_speaker_index_v3/_v4/_v3_backup`;
  - `scripts/model_download/pyannote.py`.
- **Frontend:** `EmbeddingMigrationSettings.svelte` (+ tests), `EmbeddingConsistencySettings.svelte`
  if it is v3/v4-only, the settings-tab and notification-type entries
  (`lib/settings/*`, `lib/notifications/*`), and the i18n keys in all 12 locales.
- **Tests:** about 109 unit files mention the surface. Many are false positives. Each deletion
  commit removes its tests **and** their `audit-allowlist.txt` lines
  (`docs/design/v080_test_suite_health_plan.md` §2).
- **Docs:** docs-site operations and developer pages on v3/v4 and rollback, the nested
  `CLAUDE.md` notes (`services/speaker_matching/CLAUDE.md`, `services/search/CLAUDE.md`,
  `tasks/CLAUDE.md`), and the upgrade guide.

---

## 6. Live transcription and live speaker identification (Wave 4)

```mermaid
sequenceDiagram
  participant B as Browser
  participant A as FastAPI
  participant E as ot-engine
  participant S as MinIO
  participant C as Celery
  B->>A: POST /api/live/sessions {language, engine?, consent}
  A->>A: auth, legal + privacy gates, per-user cap, engine with free slot (registry)
  A->>A: create MediaFile(status=PROCESSING, live=true)
  A-->>B: {session_uuid, engine_ws_url, engine, token (EdDSA JWT, aud=ot-engine-live, exp ≤ 60 s, jti single use)}
  B->>E: WSS /v1/live?token=... then start{language, engine, lookahead_ms}
  E->>E: verify JWT (Ed25519 public key), burn jti, reserve slot
  E->>A: (internal gRPC, internal secret) GetProfileCentroids presenting the session token (if voiceprints allowed)
  loop every 20-100 ms
    B->>E: binary PCM16 LE mono 16 kHz
    E->>S: append to multipart object (parts ≥ 5 MiB)
    E-->>B: partial{text,words}, final{words[{w,start,end,conf}], speaker}
    E-->>B: speaker{label}, speaker_relabel{from,to}, speaker_suggestion{profile_uuid,confidence}
  end
  B->>E: stop
  E->>S: complete multipart
  E->>A: session_ended{session_uuid, object_key, draft segments}
  A->>A: save draft transcript (same save path)
  A->>C: dispatch_transcription_pipeline (final batch pass replaces draft)
```

### 6.1 Latency targets (server-side unless stated; 3080 Ti, 32 concurrent streams on the NVIDIA streaming engine, batch running)

Measured by the L5-A load generator and engine metrics. "Speech" means the moment the audio
sample arrives at the engine. End-to-end targets add the browser→engine network leg (LAN
assumed; the WAN budget is the operator's).

| Piece | Metric | p50 | p95 | Notes |
|---|---|---|---|---|
| (b) Transport | browser frame send → engine ring buffer | ≤ 20 ms | ≤ 50 ms (LAN) | 20–100 ms PCM16 frames; `ot_engine_live_ingress_seconds` |
| (b) Streaming ASR | chunk ready → `partial` emitted | ≤ 60 ms | ≤ 150 ms | One batched `process` over all ready streams per 160 ms tick |
| (b) Incremental transcript | speech → `partial` on screen (LAN, 160 ms chunks, lookahead 1) | ≤ 400 ms | ≤ 700 ms | Includes chunk accumulation (160 ms) + lookahead |
| (b) Final words | end of utterance → `final{words}` | ≤ 600 ms | ≤ 1.2 s | Words carry calibrated start/end (a) |
| (c) Generic speaker label | new speaker starts → `speaker{label}` | ≤ 1.0 s | ≤ 2.0 s | Segmentation tick every 0.5 s on a 10 s rolling window (the segmentation model's native window; speakrs pads shorter input) |
| (c) Label stability | relabels per speaker after the first 60 s | ≤ 1 per 10 min | — | `speaker_relabel` count / speaker / minute |
| (d) Voiceprint match compute | embedding batch → top-k over the tenant index (GPU) | ≤ 0.2 ms | ≤ 1 ms | Up to 100k profiles per tenant (§6.5) |
| (d) "Who is talking" | speaker starts → `speaker_identity` / `speaker_suggestion` | ≤ 1.5 s | ≤ 3.0 s | Dominated by accumulating ≥ 1.5 s of clean speech for a stable embedding, not by lookup |
| (d) Profile sync | profile change or erasure in Python → reflected in every engine index | ≤ 1 s | ≤ 2 s | Erasure must purge, never lag (§6.5) |
| Session start | token verify + slot reserve + tenant index ready (warm) | ≤ 50 ms | ≤ 200 ms | Cold tenant load ≤ 500 ms p95 at 100k profiles |
| (b) Re-decode engines (Parakeet, Whisper) | partial and final latency at 1, 4 and 8 sessions | from S6b | from S6b | Hop 320 ms (Parakeet) / 1 s (Whisper); capacity per card set in the GPU profile (`live.max_redecode_sessions`) |

The ASR rows above are for the NVIDIA streaming engine. The re-decode engines have their own
rows, fixed by S6b at G0 and gated in G4; the UI states the higher latency when one is chosen.

### 6.2 (b) Browser capture → transport → engine → incremental transcript

- **Capture (frontend, L4-F).**
  - `getUserMedia` → `AudioWorklet` → downmix to mono → resample to 16 kHz (worklet, linear
    phase) → PCM16 LE frames of 40 ms.
  - This replaces the no-timeslice `MediaRecorder` ([A §11.1]). A level meter and mic-permission
    states are kept.
  - **The same pipeline also feeds a local `MediaRecorder` backup**, so the browser can upload the
    recording if the socket dies.
- **Transport.** WSS to the engine (`/v1/live`).
  1. The first message is JSON `start{language, engine, lookahead_ms, sample_rate:16000}`, where
     `engine` is `auto | nvidia_streaming | parakeet | whisper` (§6.3).
  2. Binary frames follow.
  3. Server events are JSON: `partial`, `final`, `speaker`, `speaker_relabel`,
     `speaker_identity`, `speaker_suggestion`, `busy`, `error`, `ended`.

  Ping/pong runs every 10 s. The client keeps a bounded send buffer (≤ 2 s). If it overflows, the
  client drops to "recording only" and tells the user.
- **Engine.**
  - Per-session bounded ring (N seconds).
  - The live tick batches one chunk from every ready stream into one `StreamingModel::process`
    call (NVIDIA streaming, Direct-style slots), or one trailing window per re-decode session into
    one batch per engine (Oldest-style, §3.11.3).
  - A lagging session is coalesced (all pending audio in one call); one slow session never
    blocks others.
- **UI.**
  - Partial text is shown greyed and replaced by finals.
  - Words carry timestamps, so the draft transcript is clickable for playback once the object
    exists.
  - Speaker chips are shown per segment.
  - All copy is in 12 locales with light/dark parity, checked in a real browser before it is
    reported done.

### 6.3 Live ASR: three engines, chosen by the user (owner ruling D15)

Live transcription supports several engines, and the user picks one per session (the live view's
engine selector; the default comes from the user's settings, then the admin default). Live works
**out of the box with the open models**; the NVIDIA model is the recommended pick where the
operator installed it.

| Engine | How it works | Languages | Weights and licence | Capacity on the 3080 Ti | Lane |
|---|---|---|---|---|---|
| **NVIDIA streaming** (recommended where installed) | scriptrs `StreamingModel` with **Nemotron Speech Streaming EN 0.6B** (or Nemotron 3.5 for European languages); chunks of 160–560 ms, ~15 MB of device cache per stream, token timestamps ([R §9.1]); Direct-style sequence slots | per model card | NVIDIA Open Model License; **operator-downloaded, never redistributed** (D3) | 32 streams (S6) | L4-B1 |
| **Parakeet re-decode** | every 320 ms hop, the trailing window since the last committed word is re-decoded on the **batch** Parakeet weights at live priority; words agreed by two consecutive hypotheses are committed (LocalAgreement-2, Macháček et al. 2023); 600 ms of VAD silence commits the rest | Parakeet v3's 25 | CC-BY-4.0, installed by default | from S6b (estimate 8–10 talkers [CR §7.4]) | L4-B2 |
| **Whisper re-decode** | the same policy at a 1 s hop on the resident Whisper (bridge, then `ot-whisper`); higher latency, stated in the UI | 99 | MIT, installed by default | from S6b | L4-B2 |

- **`auto`** resolves to NVIDIA streaming when it is installed and covers the session language,
  else Parakeet re-decode when the language is in its set, else Whisper re-decode.
- Tokens become words with the same assembly code and a per-model bias calibration as batch
  (requirement (a)).
- **The NVIDIA licence is accepted at setup, and the acceptance is recorded.** The licence text
  is shown and accepted in the **setup / model-download step**: the setup script and installer
  (`scripts/download-models.sh` with its `scripts/model_download/` package, and `setup-opentranscribe.sh`) and the first-run model download
  flow, not only as an in-app click-through. The record holds who accepted (user id, or the OS
  user and host for the installer), when, the model id and the **licence version** (text sha256).
  The installer writes it to `<models volume>/licences/acceptances.jsonl` (it runs before the
  database exists); the backend imports that file at startup into `model_licence_acceptance`
  (int PK, public uuid), which the catalog reads. Without an acceptance record for the current
  licence version, the model is not offered and the engine refuses to load it. Lane L4-I.
- The re-decode engines need request priority inside the batch scheduler: L1-I item 3 upstream,
  or the slice rotation of L2-A.
- If no installed engine covers the session language, live diarization and speaker ID still run
  and the transcript arrives **after the session** (the batch pass). The UI says so up front;
  nothing is silent.

### 6.4 (c) Online diarization with stable generic labels

- **Rolling local diarization** (diart's published algorithm, MIT reference; our code, [R §9.3]).
  1. Every 0.5 s, run speakrs segmentation over the last **10 s** of every live session (the
     segmentation model's native window; speakrs pads shorter input into one window), **batched
     across sessions into one GPU call**.
  2. For each locally active speaker, compute a masked WeSpeaker embedding (`EmbeddingModel`,
     batched).
  3. Run incremental clustering against the session's centroids, with τ_active, ρ_update,
     δ_new and cannot-link between simultaneous local speakers.
- **Stable numbering.**
  - Labels are `Speaker 1, 2, …` in order of first appearance.
  - A new global speaker is created only after ≥ 1.0 s of speech with no centroid within δ_new.
  - Centroids update with ρ_update decay so a label does not drift.
  - **Pins.** A user-confirmed identity pins that speaker's centroid; consolidation may not
    relabel a pinned speaker ([RC §2.7]).
- **Periodic consolidation.** Every 60 s, re-run the full speakrs batch pipeline on a trailing
  window (default 10 min) and map new clusters to existing labels by Hungarian assignment on
  centroid cosine.
  - A label changes (`speaker_relabel{from,to}`) only when the assignment flips with margin
    ≥ 0.1 for two consecutive consolidations. That is the stability rule behind the ≤ 1 relabel
    per 10 min target.
- **Accuracy target.** Online DER on AMI test-16 ≤ 35% at 1 s latency (diart reports ~27.5–34%
  over 0.5–5 s, [R §9.3]). The batch final pass replaces it at the end of the session.

### 6.5 (d) Hyper-fast live voiceprint lookup: the GPU voiceprint index

- **What is stored.** For each tenant scope:
  - one device matrix `P[M × 256]` of L2-normalised profile centroids (fp16, fp32 accumulate);
  - a parallel host table `row → (profile_uuid, version, owner scope)`.

  Every snapshot and delta carries the **embedding-model revision**; the engine refuses a set
  whose revision differs from its own.

  100k profiles × 256 × 2 bytes = **51 MB**. The default cap is 200 MB of device memory across
  all loaded tenants, LRU-evicted by last session use. It counts against admission like a model.
- **Scope = what the session owner may see.** The Python internal API computes the profile set
  with the **existing** visibility rules: own profiles, plus collections shared to the user or
  org (`speaker_collections`), plus org tenancy. The engine never decides visibility.
  - Profiles from files with declined consent, or with voiceprints disallowed, are never sent.
  - The session itself must pass `voiceprints_allowed` for the owner, or the index is not
    loaded and only generic labels are shown.
- **Load.** At session start the engine requests `GetProfileCentroids` **presenting the live
  session token**; Python derives the scope from the token, never from a parameter, so a
  compromised engine cannot enumerate other tenants (internal
  gRPC to Python; Python reads `speakers_v5` profile vectors, cursor-paged) unless that tenant's
  index is already resident and current (version check).
- **Lookup.**
  - Each consolidated live speaker centroid (and every new embedding batch) is matched with **one
    batched GEMM** `Q[k × 256] · Pᵀ`, through cudakit `MatmulPlan` (cuBLAS), plus a small top-2
    kernel (our kernel crate, L1-G toolchain). Only k × 2 scores return to the host.
  - This is sub-frame: ≪ one 10 ms segmentation frame. Running it on the GPU with the session's
    embeddings already there avoids a host round trip per tick.
  - Below ~5k profiles a CPU fallback (same code path, host BLAS-free dot products) is allowed if
    measurement shows it is faster; the decision is made by measurement in L4-H, not assumed.
- **Decision rule.**
  - Raw cosine (the engine never sees OpenSearch's `(1+cos)/2` score; conversions happen only in
    Python's `utils/cosine_space.py`).
  - Accept a candidate when `s1 ≥ τ`, `s1 − s2 ≥ margin`, and it held for N = 3 consecutive
    ticks (hysteresis). Drop it when `s1 < τ − h` for 3 ticks.
  - τ is taken from the **existing** confidence bands (`SPEAKER_CONFIDENCE_HIGH/MEDIUM/LOW`,
    `speaker_matching/thresholds.py`).
  - Spike S10 **calibrates** those bands for live centroids (short-window embeddings are noisier)
    on AMI, whose participant ids are global across meetings: same-speaker cross-meeting pairs
    versus different-speaker pairs give the EER and the τ per band.
- **What the user sees (policy mirrors batch, never stronger).**
  - **HIGH** (the band batch already auto-links at, `max(threshold, 0.75)`): the live view shows
    the profile name marked "auto-identified, unconfirmed" (`speaker_identity`). Only the
    existing batch policy allows that. If the org/user policy disables voiceprint auto-linking,
    it is downgraded to a suggestion. **Ruled default (D17, 2026-12-04):** follow the existing
    batch policy. The name, marked unconfirmed, is shown only where the deployment already
    auto-links high-confidence voiceprint matches; everywhere else a HIGH match is a suggestion
    chip.
  - **MEDIUM:** `speaker_suggestion{profile_uuid, confidence}` with a confirm button.
  - **LOW:** the generic label only.
  - **Nothing is written to the DB as a final label from live.** The final batch pass runs the
    normal matcher with its normal rules. A user confirmation in the live view is recorded through
    the normal speaker-update endpoint after the draft is saved. LLM suggestions are never
    involved.
- **Keeping in sync.**
  - Python publishes `voiceprint_changes` events on Redis pub/sub at every profile write:
    `{tenant_scope, profile_uuid, version, op: upsert|delete}`. The writers are profile create
    and update, centroid rebuild, delete, GDPR erasure and the Wave E migration.
  - Each engine applies upserts in place (row reuse) and deletes by tombstone plus compaction.
  - **Erasure is a delete with a ≤ 1 s target**, and a test asserts a deleted profile can no
    longer be matched.
  - On a missed-event gap (pub/sub has no persistence), the engine re-validates the tenant
    version on every session start and every 60 s.

### 6.6 Persistence, recovery, end of session

- Audio is appended to MinIO by multipart in parts of at least 5 MiB (the S3 minimum part size;
  about 160 s of PCM16), with the browser-side `MediaRecorder` as the backup for the unflushed
  tail, so a dropped session is recoverable as a normal file.
- The engine checkpoints final segments to Python every 30 s.
- An abandoned-session sweeper (Celery beat) finalises sessions with no heartbeat for
  `live.abandon_after_s`. Live sessions are not covered by `task_liveness` recovery; the sweeper
  is their recovery.
- **End of session.** The draft is saved through the same save path, then a normal batch job
  runs on the recorded object. The batch result replaces the draft. Whisper is used when the live
  language is not covered.

---

## 7. #1196 phase 2: media redaction in the engine (Wave 3, opt-in)

> **This section is the single design for #1196 phase 2.** The security plan's §3.2 decisions
> R3–R8 and its §3.4 design are adopted here (names, padding, reveal rules, cache, delivery
> surfaces); its L1196-P2 lanes are superseded by L3-A. What changes from that design is only
> **where the render runs**: the engine's `Media.Redact` (owner decision: an engine
> post-processing stage in v0.8.0), using the engine's word timestamps.
>
> Phase 1 is merged into `release/v0.8.0`. Its copy says the audio and video "are not changed":
> `settings.contentRedaction.scopeNote`, `player.redaction.audioNotRedacted`, and the "What
> redaction does not cover" section of `docs-site/.../content-redaction.md`. L3-A updates those
> three strings in all 12 locales so they become conditional ("…unless audio masking is
> enabled"), replaces the player notice with "Audio redacted" when `playback == "redacted"`, and
> updates the docs section. Its tests cover both states.

- **Who decides, and with what (Python).**
  - Spans are cached on `transcript_segment.redactions` with `word_start`/`word_end` indices
    (`services/redaction/spans.py`); toxicity is segment-level and maps to the segment's range.
  - The reader's `EffectiveRedactionConfig` selects which spans apply, exactly as
    `apply_redactions` does (one rule, imported, not copied): `enabled_categories − revealed`.
    Locked categories are never revealed.
  - New pure module `backend/app/services/redaction/audio_mask.py`:
    `intervals_for(segments, cfg, *, revealed) -> list[tuple[float, float]]`. Padding is
    **150 ms before and after, merged when gaps are under 300 ms** (security R6), a constant in
    `core/redaction_defaults.py`, not a setting. The constant is re-checked against the measured
    G2 word-timing p90 of the family in use; if p90 exceeds 150 ms the constant is raised in the
    same commit as the G2 results.
- **Engine work: `Media.Redact`** (CPU pool, no GPU):
  1. decode the selected audio track (`audio_stream_index`) through the same sandboxed decoder as
     transcription (§3.11.2);
  2. apply `mute` (default) or `tone` (1 kHz at −20 dBFS) inside the intervals, with 10 ms fades;
  3. re-encode AAC to M4A, the playback-rendition settings;
  4. for **video**, remux with the original video stream **copied** (`-c:v copy`), so frames are
     never decoded or changed. Burned-in text and faces are out of scope (security R7).

  Other audio tracks are **dropped** from the derivative. They were not transcribed, so they
  cannot be masked, and keeping them would leak the audio.
- **Storage: reuse the existing derived-media cache, no new table, no migration** (security
  §3.1: a policy-keyed derived artifact already exists for burned-in subtitle videos).
  - Key `derived/{file_id}_{base}_amask_{fingerprint}.m4a|.mp4`. The fingerprint extends
    `export_policy.export_policy_fingerprint` with the revealed set, the style,
    `REDACTION_MODEL_VERSION` and a hash of the file's span set, so a segment edit or re-detect
    invalidates it.
  - `_masked_video_cache_keys` is widened so delete, quarantine and GDPR erasure remove these
    objects with the original; the MinIO lifecycle rule expires them like other derived objects.
    `test_cache_management.py` is extended.
  - The engine writes to the `derived/` prefix only (its least-privilege write scope, §3.4).
- **Dispatch.** Celery task `redaction.render_masked_media` on the existing `redaction` queue is a
  thin client: it computes the intervals and calls `Media.Redact` with them and the output key. It
  is dispatched on first request; the request answers **202 with `Retry-After`** while it
  renders.
- **Who gets the derivative** (security R3, R5, R8):
  - Exactly the readers whose **text** is masked for categories that have spans in this file.
    Opt-in: user preference `redaction.mask_audio` and style `redaction.audio_mask_style`
    (`mute|tone`), admin floor `redaction.force_mask_audio`; coded defaults in
    `core/redaction_defaults.py`, unioned in `config._apply_tenant_floor` like the other floors.
    Default off. DB-backed settings, no env var.
  - The owner may reveal non-locked categories, audited through
    `reveal_audit.audit_unredacted_reveal`; `export_locked` forces the masked rendition for every
    download, owner included.
  - **Surfaces:** `GET /files/{uuid}/stream-url`, `GET /files/{uuid}/download-stream`, the
    burned-in video export, the bulk export ZIP and playback renditions serve the masked object
    (`playback` gains the value `"redacted"`). Speaker `media-preview` clips use the same intervals
    and are rendered inline per request, not cached (R8). Re-derive the list with
    `rg -n '@router.get\(".*(stream|download|preview|clip|audio)' backend/app/api/endpoints`
    before starting.
  - **Pending:** while the span scan is incomplete, withhold with 409
    (`export_masking_is_pending`, as text exports do). If masking is *forced* and the derivative is
    still rendering, playback is blocked with "Preparing redacted media" (fail closed); if it is
    only the user's opt-in, the UI offers the original with a notice.
- **Coordination.** Phase 1 (text-only labelling) stays under the security plan (L1196-P1). L3-A
  consumes its labels and changes nothing in the text masking.
- **Word tokenisation changes invalidate cached spans** (security plan §6.3). Spans address
  `segment.words` by index, and Parakeet and the engine's Whisper assembly may tokenise words
  differently from v0.7.0. The release that flips `engine.pipeline_backend` to `engine` (L3-C)
  bumps `REDACTION_MODEL_VERSION` in the same commit, so cached spans are re-detected; L3-C's
  acceptance checks it.

---

## 8. Phases, gates and measurable targets

### 8.1 Phase and wave map

```mermaid
flowchart LR
  W0["Wave 0<br/>baseline + gates + spikes<br/>Gate G0"] --> W1["Wave 1<br/>engine foundation +<br/>diarization + Embed<br/>Gate G1"]
  W1 --> W2["Wave 2<br/>batch ASR: Parakeet, Whisper,<br/>full pipeline, thin client<br/>Gate G2"]
  W1 --> WE["Wave E<br/>speaker-embedding cutover<br/>Gate GE"]
  W2 --> W3["Wave 3<br/>post-processing (#1196 p2),<br/>parity, cutover, Python deletion<br/>Gate G3"]
  W3 --> W4["Wave 4<br/>live ASR + live speaker ID<br/>Gate G4"]
  WE --> W3
  W4 --> W5["Wave 5<br/>local load + soak on 3080 Ti,<br/>4 GB tier, profile tuning, matrix<br/>Gate G5 = v0.8.0 release gate"]
  W0 --> WN["Track WN<br/>native Whisper: S11 spike,<br/>ot-whisper, parity, bridge removal<br/>Gate GN"]
  W2 --> WN
  WN -.->|"at parity: native replaces the bridge on GPU"| W5
  W5 --> W6["Wave 6<br/>AWS scale-out<br/>Gate G6"]
```

Overlap rule (global standards): while one wave's test sweep runs, the next wave's lanes are
already coding. Wave E runs alongside Waves 2–3. Wave 4's protocol and frontend lanes may start
during Wave 3. Track WN starts with spike S11 (lane L0-H) in Wave 0 and runs alongside Waves 2–5;
its merged lanes are tested in whichever wave sweep is current, never in a sweep of their own.
**GN does not gate GA (G5)** unless the owner rules otherwise (D20): if GN passes before G5,
v0.8.0 ships `ot-whisper` as the GPU Whisper; if not, v0.8.0 ships the bridge on GPU and GN lands
in v0.8.x. Either way the bridge leaves the GPU path at GN (D14).

### 8.2 Gates (each is a coordinator wave run on the merged `release/v0.8.0`)

All numbers are on **GPU 1 (RTX 3080 Ti 12 GB)** on an isolated
`./opentr.sh start dev --fresh v080 --gpu-device 1 --no-bindmount` stack, against the **Wave 0
baseline** recorded in `docs/benchmark-results/v080/baseline/`. Provisional targets are re-set
at G0 by lane L0-G from measured spikes, and are written to
`docs/benchmark-corpus/parity_thresholds.json` (the single home; this table is the intent).

| Gate | Exit criteria |
|---|---|
| **G0** (Wave 0) | The baseline is recorded for: ladder RTF, conc 1–4 throughput, stage split, VRAM floor and peak, host RSS, cold start, image size, WER/cpWER/WSER, word timing, DER/JER (AMI test-16 + ICSI subset), and the full AMI+ICSI accuracy pass. Spikes S1–S10, S4b, S6b and S12–S14 have a go/no-go table (S11 reports separately when its 3 weeks end and gates track WN, not G0). S6 states whether the live budget holds under saturated batch load with unmodified crates, which decides L1-I items 3–4 now, not at M5. S7 states the scriptrs cache finding and the chosen bound. S12–S14 set the §3.11 budgets (`eff.*` keys). The parity scorer and gate run in CI on fixtures, and their red test was watched failing. Every bench phase is off GPU 0, enforced by a test. #1180 is written up. D1–D4, D6a, D14, D15 and D17 are ruled; D16 and D18–D21 are answered, or the default the Wave 1 briefs use is recorded |
| **G1** (Wave 1) | Engine diarization served through the diar-native-compatible routes passes the existing `test_diar_native_*` contract tests unchanged (retargeted URL only). **DER/JER** on AMI test-16 + ICSI subset is within **+0.5 pp absolute** of baseline (collar 0.25, overlap included). Engine `Embed` cosine is **≥ 0.999** against the S4 reference on 134 AMI windows. Diarization alone is **≥ 4×** the baseline sidecar speed on the ladder. VRAM floor of the engine with speakrs only is ≤ measured S1 + 10%. Engine config: `ot-engine config check` rejects an unknown key and an over-budget profile (unit), and `/healthz` reports the profile and config hash. Rust gates (fmt, clippy `-D warnings`, doc, test, deny) are green in CI |
| **G2** (Wave 2) | **Whisper family:** WER ≤ baseline + 0.3 pp; median word Δstart ≤ baseline + 10 ms; % words within 200 ms ≥ baseline − 1 pp; solo RTF ≥ baseline; aggregate throughput at the best stable concurrency **≥ 2×** baseline (cross-request batching). **Parakeet family:** WER ≤ baseline on English sets, ≤ baseline + 1 pp on other covered languages; median Δstart after calibration ≤ 80 ms; % within 200 ms ≥ 90%; WSER ≤ baseline + 1.0 pp; solo RTF ≥ 250×. **Light tier** (each adopted light model, §3.7): word timestamps present for 100% of words; WER and timing recorded against baseline and published in the catalog notes (no parity bound, because it is never the default); CPU int8 Whisper small completes the ladder's 0.5 h file on CPU. **LID routing:** every clip of the non-European fixture set (and a recorded multi-language set) is routed to Whisper when Parakeet is requested, with the routing reason recorded. Both families: golden `RawInferenceResult` contract test green; cancel reaches CANCELLED within 2 s; reattach works; host RSS per in-flight job ≤ 300 MB regardless of duration (#1073); per-file RTF of the shortest ladder file at concurrency 8 ≥ 40% of its solo value (fairness; v0.7.0 falls to about 13% on the A6000); an older engine build rejects a request carrying a newer field (contract test). **Efficiency:** H2D and D2H bytes per audio hour recorded per family against the §3.11.1 budgets; video fixtures of S13 meet the time-to-first-audio target; zero pageable transfers |
| **GE** (Wave E) | Upgrade rehearsal on a fresh stack seeded from a **copy** of a v0.7.0 dataset with v4 and, separately, v3 indexes: 100% of human-named speakers keep their names; migrated vector vs the inline centroid of the same speaker and file: cosine ≥ the value fixed by S4b; no machine identity changes without a review item; skipped reasons are counted and exported; resume after a forced worker stop loses no work; live and interactive jobs are not slowed by more than 10% while the migration runs at its default throttle; after LE-E, `rg` finds no v3/v4 symbols and only `speakers_v5` exists |
| **G3** (Wave 3) | The full AMI + ICSI accuracy pass meets G2 per family at scale. The engine is the default in every deployment shape (dev, prod, lite-CPU, multi-GPU). No PyAnnote, whisperx or in-process diarizer is reachable (#572 exit criterion). Cloud ASR and the BYO OpenAI-compatible provider still get diarization through `asr.family = external` (e2e on one fixture). H2D ≤ 121 MB per audio hour on every path whose device input has landed (§3.11.1). The search `local` embedding adapter tests stay green after L3-D2. Media redaction: a test asserts silence/beep energy inside every redacted range and the original energy outside, for one audio and one video fixture; the derivative's video stream hash equals the original's |
| **G4** (Wave 4) | 32 concurrent live streams replayed from AMI audio in real time while batch runs: **every p50/p95 row of §6.1 met** (transport, partials, finals, generic label, label stability, voiceprint match compute ≤ 1 ms p95 at 100k synthetic profiles, who-is-talking, profile sync, erasure ≤ 1 s); final WER within +2 pp of the batch Parakeet reference; final word timing within the Parakeet G2 bound; online DER on AMI test-16 ≤ 35% at 1 s latency; live identification precision ≥ 0.95 at the HIGH band on AMI cross-meeting enrolment (S10 protocol); nothing written as a final label from live (e2e test); final pass = batch result. **Re-decode engines (D15):** partial p50/p95 and finalisation p50/p95 at 1, 4 and 8 sessions for Parakeet and Whisper re-decode meet the S6b values; a committed word never changes. No batch launch group exceeds the live-open cap while a session is open. Without an acceptance record for the current NVIDIA licence version the streaming model is neither offered nor loadable (test). Browser check (capture → engine choice → transcript → speaker chips → confirm) in a real browser on `DISPLAY=:11` |
| **G5** (Wave 5, **release gate**) | Mixed load on the 3080 Ti, 32 live streams plus saturating batch: live p95 holds and batch ≥ 50% of solo throughput. 1,000-job soak: no VRAM growth > 2%, no host RSS growth > 5%, zero lost jobs, zero duplicate results. English batch ≥ 250× solo / ≥ 300× aggregate (Parakeet). 4 GB tier (#511): a full run completes under a 4 GB engine budget cap (Parakeet small batch class + speakrs). Cold start ≤ 30 s with a warm model cache, measured with and without a warm kernel cache (`CUDA_CACHE_PATH`). VRAM returns to the floor after 50 load/evict cycles of each evictable model. Image size recorded against baseline. **Efficiency (§3.11):** mean GPU utilisation ≥ 0.85 in the saturated-batch phase; each GPU model's mean batch size ≥ its S14 knee; no CPU stage edge at capacity > 5% of the run; zero pageable transfers; H2D/D2H per audio hour within the `eff.*` budgets. The `rtx3080ti-12g` profile is the one L5-D tuned and the coordinator committed. #713 runnable rows verified, arm64/Blackwell restated |
| **GN** (track WN) | `ot-whisper` on turbo and large-v3 meets every G2 Whisper row against the same baseline **and** the [WS §8] criteria at production scope (beam 5, temperature fallback, prompts): WER ≤ faster-whisper + 0.3 pp on AMI test-16 and Karpathy; median \|Δstart\| ≤ faster-whisper + 10 ms and p90 ≤ + 20 ms on the Karpathy 10-minute clip; median \|Δend\| ≤ + 10 ms; throughput ≥ 1.0× faster-whisper batched on turbo (≥ 0.9× on large-v3); tokens identical at B = 1 and B = 8 on ≥ 99% of windows; VRAM inside the profile budget; H2D ≤ 121 MB per audio hour (device log-mel). Then the `-ct2` GPU image flavour and the GPU CT2 code path are deleted (LN-E) |
| **G6** (Wave 6) | g5 (A10G) and g6 (L4) measured, each on its tuned profile (`a10g-24g`, `l4-24g`). Cost per audio hour recorded. Backlog autoscaling demonstrated from 1 to N to 1 instances without lost jobs. Live sticky sessions survive a scale-in of another node |

The tolerances are deliberately per-family. Whisper runs the **same model** as the baseline, so
it must match. Parakeet is the speed option the owner chose, accepting slightly worse word timing.
Its bound is therefore on what users see (WSER/cpWER), not on parity with Whisper's timing.

---

## 9. Lane table

**Conventions for every lane:**

- **Location.**
  - Worktree: `.claude/worktrees/<lane-id>`.
  - Branch: `v080/<lane-id>-<slug>` off `release/v0.8.0`.
  - Rust target dir: `CARGO_TARGET_DIR=<repo>/.claude/tmp/cargo-target/<lane-id>`. This is
    git-ignored and inside the repo folder, which reconciles `rules/rust.md` ("outside the
    repository" tree) with the where-files-live rule. It is deleted when the lane merges.
- **Checks.** Light checks only: unit and contract tests (red then green), and hooks on touched
  files via `scripts/safe-precommit.sh run --files <paths>`. No stack, GPU, integration or e2e
  runs in a lane. Those are listed as "pending wave run".
- **Commits.** One commit per concern, with conventional commits and ONE scope. Each brief
  starts with "find the documented pattern/library, cite the pages read".
- **Model and effort** follow the global token guidance: Opus for design-heavy or risky work,
  Sonnet for implementation, Haiku for mechanical edits.
- **Repo/branch** is `transcribe-app` (D1 ruled: `engine/` in this repo). Lane IDs in this plan
  are `L<wave>-<letter>`, `LE-*` and `LN-*`. The other v0.8.0 plans use prefixed IDs (`SE-` search,
  `BYO-`, `TS-` test-suite health, `L1393-*`/`L1213-*`/`L1196-*` security); §14.1 sequences the
  lanes that share files across plans.
- **Docs before code.** Every brief names the official pages for the packages it touches (pinned
  versions: user guide, configuration, changelog) and the lane cites them in a `Docs:` commit
  trailer. Custom code is justified against the library it does not use.

### Wave 0: baseline and gates (detailed in `v080_opt_wave0_baseline_and_gates_plan.md`)

| Lane | Scope | Depends on | Files / crates | Acceptance | Agent |
|---|---|---|---|---|---|
| L0-A | Bench tooling: phases off GPU 0, `--gpu` override, GPU-0 refusal guard, diar-native overlays in bench stacks, provenance assertion, finalize timer moved to `_process_and_save_critical` | none | `scripts/run_benchmark.py`, `opentr.sh` (bench), `backend/app/tasks/transcription/finalize.py`, new tests | Red/green unit tests: no phase resolves to GPU 0; bench compose includes diar-native; `finalize` observed exactly once around the save | sonnet / medium |
| L0-B | #880 parity scorers: ASR (WER, cpWER, WSER, word Δstart p50/p90, % ≤ 100/200 ms, bias estimate) and diarization (DER/JER, collar 0 and 0.25), deterministic JSON | none | `scripts/score_asr_parity.py`, `scripts/score_diar_parity.py`, `scripts/parity/` package | Shifted-word-list test watched failing; determinism test; crop-trap test; runs on CPU in the venv | sonnet / high |
| L0-C | Gate runner: hypothesis exporter (DB → hyp JSON), corpus manifests, thresholds file (including the `eff.*` keys of §3.11), `parity_gate.py` exit codes, CI fixture test, gpu-marked DER parity test (pending wave) | L0-B interface (schema fixed in brief) | `scripts/parity_gate.py`, `scripts/export_hypotheses.py`, `docs/benchmark-corpus/parity_*.json`, tests | Gate fails on a planted regression fixture and passes on the baseline fixture | sonnet / medium |
| L0-D | Spike harness, diarization side: S1 speakrs diarize + `cuda tune`; S4/S4b embed drift, tile-vs-native and migrated-vs-inline; S5 co-residency **including CTranslate2** (load order both ways, mapped cuBLAS/cuBLASLt files, CT2 allocator bound); S10 live-threshold calibration + FP16 vs FP32 index; S14 dynamic-batching sweep for speakrs segmentation and embedding | none | `tools/engine-spikes/` (standalone cargo workspace) | Builds without a GPU; `--help`; JSON outputs documented | sonnet / high |
| L0-E | Spike harness, ASR side: S2 scriptrs long-form + scheduler + cache growth + fairness run + timing-snap variant; S3 ct2rs Whisper word timing (`align` usage) + CrisperWhisper load; S6 streaming capacity **and contention** (32 streams vs saturated scriptrs and CT2 `generate` at batch 4/8/16); S6b re-decode prototype (LocalAgreement-2, Parakeet 320 ms hop, Whisper 1 s hop); S7 residency (three load orders, large-v3, 50 load/evict cycles); S8 decode CPU ceiling + isolated child; S9 light candidates + LID thresholds; S12 H2D/D2H and CPU front-end cost; S13 video demux (`spike-demux`, designs (a) and (b)); S14 sweep for scriptrs and CT2 | none | `tools/engine-spikes/` (same workspace, separate bins) | Same | sonnet / high |
| L0-F | #274 stale dependabot ignore fix | none | `.github/dependabot.yml` | hook-clean | haiku / low |
| L0-H | **S11 native Whisper spike** (D14, first milestone of track WN), 3 weeks: turbo and large-v3 FP16 encoder + batched greedy decode with graph replay + alignment-head capture + the shared word-assembly port, on faster-whisper's own VAD windows; kernels ported from mimizuku, built offline to PTX (cuda-oxide through `cudakit-build`, or nvcc as [WS §6] allows; the choice recorded) | none (runs alongside L0-A..F; measured in its own coordinator leg M0-N) | `tools/engine-spikes/whisper-native/` (workspace member + `kernels/`), report `docs/benchmark-results/v080/spikes/S11.md` | Host crates build without a GPU; per-stage parity harness against `transformers` (mimizuku's `hf_reference.py` pattern) runs on CPU fixtures; [WS §8] go criteria evaluated in M0-N | opus / high |
| M0 | **Coordinator measurement session** (not a lane): baseline + spikes S1–S10, S4b, S6b, S12–S14 + #1180 + #713 runnable rows | L0-A..E merged | — | Results committed under `docs/benchmark-results/v080/` | coordinator |
| M0-N | **Coordinator measurement leg for S11** when L0-H reports done (one GPU-1 window) | L0-H merged | — | `spikes/S11.md` with go/no-go | coordinator |
| L0-G | Results write-up, go/no-go table, final thresholds (including `eff.*`), the provisional `rtx3080ti-12g` profile values | M0 | `docs/benchmark-results/v080/*.md`, `parity_thresholds.json` | G0 checklist complete | opus / high |

### Wave 1: engine foundation, diarization, Embed

| Lane | Scope | Depends on | Files / crates | Acceptance tests | Agent |
|---|---|---|---|---|---|
| L1-A | Engine workspace and gates: `engine/` Cargo workspace, pinned stable toolchain, `clippy.toml`/`deny.toml`/`rustfmt.toml` (start from diar-native's), pre-commit Rust hooks scoped to `engine/**`, CI job, multi-stage non-root Dockerfile (driver-only and `-ct2` flavours), Trivy step, `cargo-about` third-party licence output and NOTICE entries for the CC-BY models (security plan §6.4) | D1 | `engine/{Cargo.toml,rust-toolchain.toml,deny.toml,clippy.toml,about.toml}`, `.pre-commit-config.yaml`, `.github/workflows/engine.yml`, `engine/docker/Dockerfile` | Gates fail on a planted clippy warning and a planted banned licence (watched), then pass; `test_precommit_stage_ci_parity.py` still green; `test_notice_attribution.py` extended to the engine's models | sonnet / medium |
| L1-B | Contract v1: `engine.proto` (§4), tonic codegen, Python stub generation, drift hook, golden `RawInferenceResult` mapping (proto → dataclass), `contract_version` + feature list in `Admin.Capacity`, explicit max message size, `result_chunk` events, `Jobs.Forget`, `asr.family = external`, `fairness_key` | L1-A | `engine/proto/`, `engine/crates/ot-engine-proto/`, `backend/app/engine_client/{_gen,mapping.py}`, `backend/tests/unit/test_engine_contract_mapping.py` | Round-trip golden fixtures (from a v0.7.0 result) map field-for-field; drift hook fails when the proto changes without regen; the client refuses a major contract mismatch (red first) | opus / high |
| L1-C | Engine core: job model, idempotent submit/reattach, cancellation tokens, admission (audio-seconds, device bytes, live slots; classes `live > interactive > bulk > backfill` with the backfill minimum share), the **pipelined stage DAG** with bounded channels (§3.11.3), `RESOURCE_EXHAUSTED` with retry hint, metrics registry with fixed labels including the Triton-style per-model set and the transfer counters, `/healthz` and `/readyz`, graceful SIGTERM drain, internal-secret auth on gRPC | L1-A, L1-B | `engine/crates/ot-engine-core/`, `ot-engine-server/` | Unit tests: queue bound rejects at capacity; a full DAG edge blocks its producer (no unbounded growth); cancel releases admission; reattach returns the same stream; shutdown drains within `drain_s` (tokio test); a call without the internal secret is refused | sonnet / high |
| L1-D | Ingest, demux and decode (§3.4, §3.11.2): object-store range reads (choose `object_store` or `aws-sdk-s3` from the docs; MinIO endpoint), path input, the **sandboxed decoder child** (no network, seccomp, CPU/address-space limits, separate UID) in the design S13 chose (`ot-demux` with parent-served range I/O, or the ffmpeg CLI on a capped spool), audio-only stream selection with every other stream discarded, s16 `PcmSpool`, bounded RSS, waveform peaks, error taxonomy matching `audio_processor` messages | L1-C, S8, S13 | `engine/crates/ot-engine-audio/`, `engine/crates/ot-demux/` (if (a)) | Fixture media matrix (the `test_preprocess_broken_inputs.py` cases ported, plus a `moov`-at-end MP4, an MKV with two audio tracks and a video-only file); RSS bound test on a synthetic 4 h stream; the child cannot open a socket (test); a decode exceeding its CPU limit fails only its own job; no video decoder is ever opened (test on the decoder's stream list); timeouts on every network call; `decode_first_audio_seconds` emitted | sonnet / high |
| L1-E | Diarization and Embed on `speakrs =0.8.1` (`cuda-rtx30` + `cuda` portable + `cpu` features): exclusive and overlapping segments, centroids in `SPEAKER_XX` order **L2-normalised with `normalised = true`**, `Embed` batched with the window rule S4b chose (tile-to-10 s or native length, whichever matches inline centroids) and a per-item quality value, math mode from S4, gender per D9, **diar-native-compatible routes** `/diarize`, `/embed_window`, `/healthz`, `/readyz`, per-model batchers for segmentation and embedding (§3.11.3) | L1-C, L1-D, S1/S4/S4b results | `engine/crates/ot-engine-diar/` | Unit tests on CPU feature with fixture audio (labels, order, window fit #571); contract tests against diar-native's `docs/API.md` examples. Pending wave: `test_diar_native_*` retargeted, DER parity (G1) | sonnet / high |
| L1-F | Backend switch to the engine for diarization: compose overlay `docker-compose.engine.yml` (+ `-gpu`), `opentr.sh --with-engine` (auto like diar-native), the engine joins the `--gpu-device` remap and the L0-A GPU-0 guard, model provisioning (D2: pinned HF revisions + sha256, offline cache, no runtime downloads), internal secret generated at setup, retarget `DIAR_NATIVE_URL`, remove the diar-native stage from `backend/Dockerfile*` when flipped | L1-E | compose files, `opentr.sh`, `backend/app/transcription/native_provision.py` (replace), `scripts/lib/` | `test_opentr_fresh_aux_isolation.py` covers `--with-engine`; provisioning unit tests (marker, sha256 mismatch, offline). Pending wave: `test_diar_native_is_actually_used.py` adapted to provenance `ot-engine/speakrs` | sonnet / medium |
| L1-G | Kernel toolchain: `engine/kernels/` standalone workspace (pinned nightly for cuda-oxide), `cudakit-build` xtask, artifact crates `ot-ptx-sm{75,80,120}` (+ exact sm_86 cubins), CI `check` with no GPU; **first kernel = `cosine_topk`** (batched `Q·Pᵀ` scores → top-k ids and scores) with a host reference and parity tests. Uses the toolchain lessons of S11 | L1-A | `engine/kernels/`, `engine/crates/ot-engine-gpu/src/topk.rs` | `check` verifies hashes and entry points in CI; parity test against the host reference (pending wave on GPU); docs on rebuilding PTX; **no kernel merges without a caller** (`cosine_topk` is called by L4-G) | opus / high |
| L1-G2 | **DevicePcm arena (D16)**: pinned write-combined staging, s16 pages, upload event `E_audio`, per-consumer low watermarks, arena cap with decode backpressure, transfer accounting (`h2d/d2h_bytes{kind}`, `pcie_copies{pinned}`); first consumer is `ot-whisper` (LN-C), so it merges with or after LN-C's first use | L1-G, L1-C, D16 | `engine/crates/ot-engine-gpu/src/pcm.rs`, `transfer.rs` | Unit (fake device): each page uploaded once; ratio PCM-uploaded ÷ PCM ≤ 1.05; a full arena stops the decoder; no pageable transfer path exists. Pending wave: ratio on the ladder | opus / high |
| L1-H | #1171 trimmed: persisted stage records (Alembic table, int PK, uuid public), RTF and device labels, fed from Python stages and engine `stage_timings` (including `transfer` and `decode`), `./opentr.sh bench parity` wires `parity_gate.py` | L1-B | `backend/app/models/`, `backend/alembic/versions/`, `backend/app/core/stage_timing.py`, `opentr.sh` | Unit: records written once per stage; query-plan test for the waterfall query; migration up/down test | sonnet / medium |
| L1-I | Upstream proposals, in order: (1) scriptrs explicit cache budget — **open the PR now** (D6a ruled); (2) device ordinal / `Runtime` injection (S4); (3) scheduler request priority, deadline and per-request fairness; (4) optional gate/step hook; (5) per-window result callback; (6) public Silero scan API; (7) pinned cubins for scriptrs; (8) device-input entry points: scriptrs device features (S5), speakrs device PCM (P3) — opened in Wave 1 if D16 is answered as recommended; (9) speakrs 3080 Ti / A10G recipes from S1 | S5, S12 results | `docs/design/v080_upstream_proposals.md`, `engine/upstream/UPSTREAM_PRS.md` (+ branches in `attevon-llc` forks) | Each proposal cites upstream code paths and our measured need, and states whether v0.8.0 works without it | opus / high |
| L1-J | Pinned fork of scriptrs carrying the cache-budget patch (D6a), and, under D16, S4/S5 and a speakrs fork with P3 if not merged upstream by the start of Wave 3; `engine/upstream/UPSTREAM_PRS.md` lists patch ↔ upstream PR; a CI check that each pin equals an upstream tag plus exactly the listed patches | L1-A; L1-I item 1 not merged upstream by Wave 2 | `engine/upstream/`, `engine/Cargo.toml` `[patch]` | CI check fails on an unlisted patch (watched) | sonnet / medium |
| L1-K | **Engine configuration** (§3.11.4): TOML schema with `deny_unknown_fields`, layered loading (library chosen from `figment`/`config` docs), env overrides, budget validation, profile auto-selection from NVML, `ot-engine config check/print`, the six shipped profiles with provisional values from L0-G | L1-C | `engine/crates/ot-engine-config/`, `engine/config/{defaults.toml,profiles/*.toml}` | Unit: unknown key rejected; over-budget profile rejected; precedence order (defaults < profile < file < env < request clamp); auto-selection table; every shipped profile validates | sonnet / medium |

### Wave 2: batch ASR and the full pipeline

| Lane | Scope | Depends on | Files / crates | Acceptance tests | Agent |
|---|---|---|---|---|---|
| L2-A | **Parakeet path**: scriptrs `=0.5.x` `TranscriptionScheduler` adapter, v2/v3 routing, VAD policy, token→word assembly (dialogrs rule), per-engine timing bias calibration constants from S2, confidence → `probability`, batch-class caps from S7; the scriptrs cache budget set from the residency policy (or the S7 load-order workaround); long files submitted as bounded slices rotated across jobs if S2 shows head-of-line blocking | L1-C, L1-D, L1-K | `engine/crates/ot-engine-asr/src/parakeet/` | Unit: token→word assembly fixtures (punctuation, seams fixed in scriptrs 0.5.1); calibration applied once; a 4 h job and a 30 s job interleave (fake backend). Pending wave: G2 Parakeet rows; per-file RTF at concurrency 8 ≥ 40% of solo for the shortest ladder file | sonnet / high |
| L2-B | **Whisper path, CT2 bridge**: `ct2rs` Whisper with our cross-request window scheduler (port of faster-whisper's batched pipeline), language detection, translate, hotwords/initial prompt, hallucination and repetition controls, word timing through the public `ct2rs::Whisper::align` plus **the shared word-assembly module** (`ot-engine-asr/src/whisper/words.rs`, faster-whisper `add_word_timestamps` port, written once and reused by `ot-whisper`), lazy load and evict, offline model dirs; **CrisperWhisper** as a weights variant (its CT2 conversion and word-normalisation rule, D4; self-hosted profile only); CT2 allocator bounded and reported to L2-C; batch class capped while live sessions are open | L1-C, L1-D, S3 | `engine/crates/ot-engine-asr/src/whisper/` | Unit: window scheduler ordering and batching; word-merge golden fixtures generated from faster-whisper 1.2.1; golden word fixtures for CrisperWhisper from the v0.7.0 path. Pending wave: G2 Whisper rows | opus / high |
| L2-C | **GPU executor and VRAM governor**: one primary context, model registry (one weight copy each), residency and evict policy (§3.3) with one accounting across cudakit crates and CT2 (weights, workspaces, arena, voiceprint indexes), eviction order workspaces → evictable weights, on allocation failure shrink the shape cap, evict and retry the unit once; per-model streams and events; **per-model dynamic batchers** (preferred sizes, max queue delay, priority levels, queue policy) and CUDA-graph registry from the config; rate-limiter-style leases; NVML VRAM and utilisation sampling | L1-C, L1-G, L1-K, S5, S7, S14 | `engine/crates/ot-engine-gpu/` | Unit (CPU-mockable traits): evict never targets in-flight models; eviction order; the single retry; reservation accounting; a batcher sends at a preferred size immediately and a partial batch at `max_queue_delay` (virtual clock); priority levels bypass lower ones. Pending wave: mixed 30-minute run with no OOM and VRAM back at the floor | opus / high |
| L2-D | Post-processing port: dedup, speaker assignment (`speaker_assigner.py`), boundary resolution (`boundary_resolver.py`) in Rust; **Python tests and fixtures as golden oracles** (fixtures generated from the Python implementation, compared with tolerances) | L1-B | `engine/crates/ot-engine-assemble/`, `backend/tests/fixtures/engine_assembly/` | Golden fixtures equal within 1 frame; property tests on random turn/word sets | sonnet / high |
| L2-E | Job service: `Jobs.Submit` orchestration over the stage DAG (fetch → demux/decode → VAD → ASR ∥ diarization → assemble), `asr.family = external` (skip ASR, diarize and assign over the passed transcript), progress events, cancel at window boundaries, reattach, `Jobs.Forget`, `auto` family resolution through L2-K, provenance | L2-A or L2-B, L2-C, L2-D, L1-E, L2-K | `engine/crates/ot-engine-server/src/jobs/` | Integration tests with a fake GPU backend (trait) on CPU; cancel latency test; idempotency test; `external` job never calls an ASR backend; Forget removes cached results; two fairness keys with 10 and 1 queued jobs alternate within a class | sonnet / high |
| L2-F | Python thin client: `backend/app/engine_client/`, Celery `engine_job` task (threads pool, no GPU reservation), progress → frames, heartbeat, cancel forwarding, error mapping (§4.3), contract-version check, DB setting `engine.pipeline_backend = python|engine` (default `python` until G3), routing to Python for any family not yet gated, **cloud/BYO providers routed to `external`**, waveform peaks stored through `_save_waveform_data`, `Jobs.Forget` from `purge_media_file` | L1-B, L2-E (contract only) | `backend/app/engine_client/`, `backend/app/tasks/transcription/engine_task.py`, `dispatch.py`, `core/celery_routing.py`, `services/privacy/` (purge hook) | Unit: each gRPC status maps to the right Celery outcome; stage wire test; cancel forwarded within one poll; `test_task_routes_complete.py` updated; a cloud-provider job carries `external`; Forget failure yields PARTIAL in the receipt | sonnet / high |
| L2-G | OpenAI-compatible facade `/v1/audio/transcriptions` implementing the BYO plan's contract verbatim ("Interfaces with the Rust pipeline": `GET /v1/models`, the OpenAI error object, 429 with `Retry-After` from `retry_after_ms`, 413, `diarize=true`, `x_diarization`), with `json`, `verbose_json`, `diarized_json` and srt/vtt as extras; **internal-secret auth** (external callers come through Python, §4.1) | L2-E, BYO-A | `engine/crates/ot-engine-server/src/openai/` | Contract tests consume the shared golden fixture `backend/tests/fixtures/asr/openai_verbose_json_words.json`; size and duration limits; a call without the internal secret is refused | sonnet / medium |
| L2-K | **Language-ID routing** (§3.6): LID via ct2rs `detect_language` on the resident Whisper encoder or a lazily loaded Whisper base; sampling (first 30 s of speech + 3 spread windows); Parakeet only when the top language is in its set **and** LID probability ≥ `lid.min_confidence`; post-decode safety net (`lid_recheck`); `on_unsupported = reroute|fail`; `asr_routing_reason` provenance; UI notice string (12 locales, delivered with L2-H) | L2-B, S9 | `engine/crates/ot-engine-asr/src/lid.rs`, `services/asr/catalog.py` (Parakeet language set as data) | Unit: routing table (user Parakeet + ja → Whisper; auto + de → Parakeet; low confidence → Whisper; low token confidence → recheck → reroute once; `fail` mode errors). **Fixture test with non-European audio** (Japanese, Mandarin, Arabic clips from Mozilla Common Voice, CC0, committed small) watched failing before routing exists. Pending wave: LID accuracy on FLEURS-style multi-language set recorded | sonnet / high |
| L2-H | #366 P1–P4 re-scoped: model catalog single source of truth listing engine families and models (Parakeet v2/v3, Whisper variants), per-file model override fix, picker UI "ASR engine: Auto (speed) / Parakeet / Whisper" in 12 locales. **Owns the catalog schema** after BYO-B/BYO-C merge (they add `openai_compatible` entries); every entry gets the L2-L fields | L1-B, BYO-B, BYO-C | `services/asr/catalog.py`, `transcription/config.py`, frontend settings and upload | Unit: catalog drives both API and UI lists; per-file override honoured; `npm run check:i18n` | sonnet / medium |
| L2-I | **Lightweight Whisper tier** (§3.7): Whisper small/base + distil-large-v3 (if S9 passes) in the catalog through the L2-B code path; **CPU int8 engine build** (`ct2rs` CPU) for GPU-less and lite hosts (D19); light-model batch classes for the 4 GB budget | L2-B, S9 | `engine/crates/ot-engine-asr/src/whisper/`, `services/asr/catalog.py` | Unit: catalog entries and CPU/GPU device selection; word timestamps present for every light model (fixture). Pending wave: G2 light row | sonnet / medium |
| L2-J | **Conditional: Parakeet TDT-CTC 110M** through a scriptrs model-config generalisation (upstream PR first, pinned fork only per D6a/L1-J) | S9 pass, L2-A | `engine/crates/ot-engine-asr/src/parakeet/`, upstream draft | Unit: config loads both 0.6B and 110M layouts; token→word assembly unchanged. Pending wave: G2 light row | sonnet / high |
| L2-L | **Licence-aware model catalog** (D4 ruled): licence, commercial-use flag, VRAM, languages, word-timestamp grid and "Recommended" per task as data in `services/asr/catalog.py`; deployment-profile filter (self-hosted: every compatible model; hosted: commercially usable only); operator-side download flow for restricted models with the licence shown at selection; reads `model_licence_acceptance` (L4-I) for models that need one; admin UI badge; 12 locales | L2-H | `services/asr/catalog.py`, `api/endpoints/` (catalog), frontend settings | A hosted-profile test fails if a non-commercial model (CrisperWhisper) is offered (red first); catalog drives API and UI; `npm run check:i18n` | sonnet / medium |
| L2-M | **Device front end (D16)**: `ot-dsp` kernels `logmel_parakeet`, `kaldi_fbank80` (speakrs kernels reused), `pcm_gather_f32`, wired into scriptrs (S5) and speakrs (P3) through the upstream APIs or the L1-J forks; `logmel_whisper` lives in LN-B | L1-G2, L1-I item 8 accepted or L1-J, S12 | `engine/kernels/` (dsp area), `engine/crates/ot-engine-gpu/src/frontend.rs` | Parity: device features vs the CPU front end within the tolerance S12 records (max abs diff, and WER/DER unchanged on the fixtures); no kernel merges before its consumer path exists. Pending wave: H2D ≤ 121 MB per audio hour on the paths it enables | opus / high |

### Track WN: native Whisper (`ot-whisper`; owner ruling D14; parallel with Waves 2–5)

Starts after S11 (L0-H, M0-N). On an S11 **no-go** the track is **not closed** (D14 makes native
the target): LN-B..LN-D are re-planned from the S11 report by an opus planning pass, written to
`docs/design/v080_opt_wn_native_whisper_plan.md`, and the bridge stays the GPU Whisper until GN.

| Lane | Scope | Depends on | Files / crates | Acceptance tests | Agent |
|---|---|---|---|---|---|
| LN-B | `ot-whisper-kernels`: the production kernel set ([WS §5] rows 3–14, 18–19 device parts): `logmel_whisper` (DFT as cuBLASLt GEMM), conv stem, layer norms, exact-erf GELU, flash-style encoder attention (hdim 64), cross-attention K/V and split-K cross-attention with alignment-head capture, decoder self-attention with slot-indexed KV cache, logit rules, top-k; tier crates sm_80 PTX + sm_86 cubins (sm_75 fallback deferred, `t4-16g` stays on the bridge) | L0-H go (or the re-plan), L1-G | `engine/kernels/` (whisper area), `engine/crates/ot-ptx-*` | Each kernel against a host reference on CPU fixtures; `check` in CI; mimizuku NOTICE kept | opus / high |
| LN-C | `ot-whisper` runtime: weight export and loader (`xtask export-whisper`, alignment heads from `generation_config.json`), encoder graphs per batch class, **continuous-batching decode lane** with row refill (scriptrs `DecodeLane` pattern) and the gate checked between step groups, beam search (5), temperature fallback and compression/log-prob rules, prompts and hotwords, LID, alignment pass feeding the shared word module, reads DevicePcm (L1-G2) | LN-B, L2-B (word module), L1-G2 | `engine/crates/ot-whisper/` | Per-stage parity vs `transformers` on fixtures (CPU oracle, committed small); determinism across B = 1/8 on fixtures; word lists equal faster-whisper's when fed CT2 tokens (shared module). Pending wave: GN | opus / high |
| LN-D | Integration: `AsrBackend` impl behind `models.<id>.backend = native`, catalog variants (turbo, large-v3, small/base, distil, CrisperWhisper with its own heads), per-profile defaults | LN-C, L2-C, L2-L | `engine/crates/ot-engine-asr/src/whisper/native.rs`, `engine/config/profiles/` | Unit: backend selection by config; the same job routes to native or ct2 by config only | sonnet / high |
| LN-E | **Bridge removal from the GPU path** after GN: native becomes the default backend on every GPU profile except `t4-16g`; the `-ct2` GPU image flavour, the CT2 GPU code path and the CT2 allocator accounting are deleted; CT2 stays only in the CPU/lite build per D19 | GN | `engine/`, `engine/docker/`, `scripts/docker-build-push.sh` | `rg` finds no CT2 GPU path; image list in `docker-build-push.sh list-platforms` updated; tests deleted with code | sonnet / medium |

### Wave E: speaker-embedding cutover (parallel with Waves 2–3)

| Lane | Scope | Depends on | Files | Acceptance tests | Agent |
|---|---|---|---|---|---|
| LE-A | Schema and index: Alembic E1 (§5.4), `speakers_v5` mapping + `_meta` fingerprint through the single bootstrap path, alias moves through the search plan's `opensearch_service/alias_swap.py` (no second helper), snapshot pattern extended to `speakers_v*` | L1-E (Embed exists), **SE-A merged first** (§14.1) | `backend/alembic/versions/`, `backend/app/models/`, `services/opensearch_service/indices.py`, `core/embedding_models.py` (LE-A owns any split; `OPENSEARCH_EMBEDDING_MODELS` unchanged) | Migration up/down; query-plan tests for cursor and review queries; mapping unit test (dim 256, cosinesimil, `_meta`) | sonnet / high |
| LE-B | Migration worker: dedicated `voiceprint-upgrade` queue, scope through `privacy/migration_scope.py`, ordered phases, batched engine `Embed` at `priority=backfill`, profile rebuild, machine-identity re-match → review items, low-quality `Embed` items → review, missing-media handling, throttle, pause/resume/stop, checkpointing, admin notification | LE-A, L1-F, L2-F (client) | `backend/app/tasks/voiceprint_upgrade/`, `backend/app/services/voiceprint_upgrade/` | Unit: never re-creates an erased voiceprint (red first); never changes a human label; disagreement creates a review item; low quality creates a review item; resume from cursor; cursor paging (no OFFSET). Pending wave: GE rehearsal | opus / high |
| LE-C | UI: admin "Voiceprint upgrade" page, user banner, review queue with snippet playback and actions, `needs_sample` profile state | LE-A (API), LE-B (events) | `backend/app/api/endpoints/voiceprint_upgrade.py`, `frontend/src/...` | Unit/vitest; i18n parity in 12 locales; light/dark; browser check in the wave | sonnet / medium |
| LE-D | Upgrade wiring: startup detection of `voiceprint_upgrade = required`, matching gate for unmigrated profiles, fresh-install path straight to v5, upgrade guide page, release-notes text | LE-A | `backend/app/startup/`, `services/speaker_matching/`, `docs-site/docs/operations/` | Unit: fresh install never enters required; required pauses matching only for unmigrated profiles | sonnet / medium |
| LE-E | Cleanup: delete v3/v4 code, tasks, endpoints, settings, beat entries, UI, tests (+ allowlist lines; named: `test_embedding_migration_integration.py`), docs; Alembic E2; dead-code audit report attached to the PR description. #779 closes after LE-E, the last deletion lane | LE-B, LE-C, LE-D, L3-D1 | §5.5 list (verified by `dead-code-audit`) | `rg` finds no v3/v4 symbols; full unit suite in the wave; `audit-tests` clean | sonnet / high |

### Wave 3: post-processing, parity, cutover, Python deletion

| Lane | Scope | Depends on | Files | Acceptance tests | Agent |
|---|---|---|---|---|---|
| L3-A | **#1196 phase 2** (§7, the single design; supersedes security L1196-P2-*): `redaction/audio_mask.py` (intervals, 150 ms pad, merge < 300 ms), engine `Media.Redact` (mute/tone, fades, AAC, video stream copy, drop untranscribed tracks), the `derived/…_amask_…` cache with widened `_masked_video_cache_keys`, `redaction.render_masked_media` thin task, delivery on every surface of §7, owner reveal and `export_locked`, settings `redaction.mask_audio` / `audio_mask_style` / `force_mask_audio`, phase-1 strings made conditional, UI toggles in 12 locales | L2-E, phase-1 labels (L1196-P1) | `backend/app/services/redaction/`, `engine/crates/ot-engine-media/`, `api/endpoints/files/`, `services/video_processing_service.py`, frontend | Unit: `test_audio_mask_intervals.py` (pad and merge; toxicity → segment range; revealed excluded; locked never excluded); fail closed when forced and pending; invalidation on edit; delete removes cached objects (`test_cache_management.py`). Pending wave: `astats` RMS below −60 dB inside intervals and unchanged outside, for one audio and one video fixture; the derivative's video stream hash equals the original's; `test_media_delivery_redacted.py` (G3); OpenAPI and frontend types regenerated for the `playback` enum value (`generate-openapi.py --check`) | sonnet / high |
| L3-B | Assembly cutover: `assembly.mode = assigned`, engine returns `assigned_segments`, Python `run_cpu_finalize` deleted for the engine path | L2-D, G2 | `engine/...`, `backend/app/transcription/engine/` | Pending wave: golden contract test plus full AMI pass | sonnet / medium |
| L3-C | Engine as default in every shape: dev, prod, lite (engine CPU build, #1231), gpu-scale → one engine per card, gpu-split retired, `engine.pipeline_backend` default `engine`, `--with-engine` default-on, docs | G2 | compose files, `opentr.sh`, `scripts/docker-build-push.sh` (new `opentranscribe-engine` repository, capability tags per #680, `-ct2` flavour until LN-E) | `docker-build-push.sh list-platforms` lists the engine; overlay isolation test; `REDACTION_MODEL_VERSION` bumped in the flip commit (unit test pins the new value) | sonnet / medium |
| L3-D1 | #572 diarization deletion: PyAnnote fork, in-process diarizer, `ModelManager` diarizer path, the diar-native client fallback logic, `pyannote.audio` from both requirement files (`pyannote.metrics` moves to `requirements-dev.txt`), the in-process embedding backend; named test deletions with their allowlist lines: `test_diarizer_lifecycle.py`, `test_diarization_perf_gates.py`, `test_speaker_embedding_cpu.py`, `test_native_embedding_equivalence.py` | L3-C, G3 accuracy, `external` family green (cloud/BYO diarization) | `backend/app/transcription/`, `services/diarization/`, requirements | The "no PyAnnote reachable" test for gpu-scale, lite and prod; tests deleted with code | sonnet / high |
| L3-D2 | ASR deletion: faster-whisper/whisperx in-process path, `Transcriber`, `vram_budget`/host admission for the GPU path, hybrid mode, `engine/backends` registry, gpu-split stages, torch slimming **per ruling D21** (non-hot-path torch users stay); CrisperWhisper support is not deleted without the L2-B engine variant in place | L3-C, G2 Whisper rows, L2-B CrisperWhisper variant green, D21 | `backend/app/transcription/`, requirements, Dockerfiles | Image size measured before/after; tests deleted with code; CrisperWhisper still selectable on a self-hosted profile; the search `local` adapter tests stay green | sonnet / high |
| L3-E | diar-native retirement: move `validation/` corpora and baselines into `engine/validation/`, remove sidecar overlays, archive notice in the diar-native repo (owner approval) | L3-D1 | `engine/validation/`, compose files | Nothing references `diar-native` except the changelog | sonnet / low |

### Wave 4: live

| Lane | Scope | Depends on | Files | Acceptance tests | Agent |
|---|---|---|---|---|---|
| L4-A | Live protocol and auth: engine `/v1/live` WebSocket; **the live token spec is owned here**: an Ed25519 key pair generated at setup (private half in the API container, public half mounted into the engine, rotation by key id), claims `aud=ot-engine-live, sub, sid, jti, exp ≤ 60 s`, `jti` single use in Redis; `otst_` service tokens are refused on `POST /api/live/sessions` in v0.8.0 (`media:stream` stays reserved); event schema with `engine` choice, bounded per-session ring, `busy`; FastAPI `POST /api/live/sessions` (gates, caps, registry pick, `MediaFile` row with `live = true` and its Alembic revision), nginx route | L1-C, D7, D10 | `engine/crates/ot-engine-live/src/{ws,auth}.rs`, `backend/app/api/endpoints/live.py`, `backend/alembic/versions/`, nginx config, setup key generation | Unit: expired, replayed or wrong-key token rejected; a service token is refused (red first); backpressure coalesces; schema snapshot tests | sonnet / high |
| L4-B1 | Live ASR, NVIDIA streaming engine: scriptrs `StreamingModel` (per D3) in Direct-style sequence slots, live tick, chunk coalescing, partial/final events with words; refuses to load without a current licence acceptance (L4-I) | L4-A, L2-C, L4-I | `engine/crates/ot-engine-live/src/asr/streaming.rs` | Unit with recorded chunk fixtures; slot freed after idle; load refused without acceptance; pending wave: G4 latency | sonnet / high |
| L4-B2 | Live ASR, **re-decode engines** (D15 ruled): trailing-window policy for Parakeet (320 ms hop) and Whisper (1 s hop), LocalAgreement-2 commit, VAD endpointing (600 ms), Oldest-style cross-session batching at live priority into the batch scheduler (needs L1-I item 3 or the slice rotation of L2-A), `auto` engine resolution | L4-A, L2-A, L2-B, S6b | `engine/crates/ot-engine-live/src/asr/redecode.rs` | Unit: a committed word never changes (property test); `auto` resolution table; pending wave: G4 re-decode rows | sonnet / high |
| L4-C | **Online diarization with stable generic labels** (§6.4): cross-session batched segmentation (**10 s** window) + Embed every 0.5 s, incremental clustering (diart algorithm, cited), first-appearance numbering, 60 s consolidation with Hungarian mapping and the two-consolidation relabel rule, pins for user-confirmed identities | L4-A, L1-E | `engine/crates/ot-engine-live/src/diar/` | Unit: numbering stable under replayed AMI fixtures; relabel only after two consecutive flips; a pinned speaker is never relabelled; cannot-link respected. Pending wave: online DER and relabel rate (G4) | opus / high |
| L4-G | **GPU voiceprint index and matcher** (§6.5): per-tenant device matrix (fp16 or fp32 per S10), upsert/tombstone/compaction, batched GEMM via cudakit `MatmulPlan` + `cosine_topk` (L1-G), hysteresis and margin rule, HIGH/MEDIUM/LOW mapping per D17, revision check on every snapshot and delta, LRU across tenants with device-memory cap | L4-C, L1-G, S10 | `engine/crates/ot-engine-live/src/voiceprint/` | Unit: CPU reference equals GPU results (pending wave for GPU); deleted row never matches; hysteresis; band mapping honours the policy flag; a set with another model revision is refused. Pending wave: ≤ 1 ms p95 at 100k profiles | opus / high |
| L4-H | **Profile sync, Python side**: internal servicer `GetProfileCentroids` (authenticated by the internal secret **and** the live session token; scope derived from the token; visibility from existing collection/tenancy rules, consent and `voiceprints_allowed` filters, cursor-paged), `voiceprint_changes` publisher at every profile writer (create, update, centroid rebuild, delete, GDPR erasure, Wave E migration), policy flag for live auto-identification, session checkpoints and `session_ended` on the same servicer | L4-A, LE-A | `backend/app/services/speaker_matching/`, `backend/app/services/privacy/`, internal gRPC servicer | Unit: every writer publishes (enumerated by a test that fails when a new writer is added without it); erased profile → delete event; scope excludes declined consent; a call without a valid session token, or with another user's token, is refused (red first) | sonnet / high |
| L4-D | Priority scheduler control loop (§3.5 step 1): live-open batch caps (including the Whisper cap before dispatch), AIMD loop, metrics, optional CUDA stream priority | L4-B1, L4-B2, L2-C | `engine/crates/ot-engine-gpu/src/sched.rs` | Simulation tests: injected live latency shrinks batch slices (AIMD); with a live session open, no dispatched batch unit exceeds the cap. Pending wave: G4/G5 mixed load | opus / high |
| L4-E | Session persistence and handoff: MinIO multipart append in parts ≥ 5 MiB, 30 s checkpoints, abandoned-session sweeper (beat), end-of-session draft save + batch dispatch, live objects listed in the erasure receipt | L4-A, L2-F | `engine/crates/ot-engine-live/src/persist.rs`, `backend/app/tasks/live_sweeper.py` | Unit: sweeper finalises without heartbeat; draft replaced by batch result; no part below 5 MiB except the last | sonnet / medium |
| L4-F | Frontend live view (§6.2): AudioWorklet capture → 16 kHz PCM16 40 ms frames, local `MediaRecorder` backup, WS client with bounded send buffer and "recording only" degrade, **engine selector** (auto / NVIDIA streaming / Parakeet / Whisper, with latency and licence notes), live transcript (partials/finals), speaker chips, identity/suggestion confirm, 12 locales, light/dark | L4-A (schema) | `frontend/src/...` | vitest; `npm run check`, `npm run build`; browser check in the wave | sonnet / high |
| L4-I | **Model licence acceptance at setup** (D15 ruling): the licence text and version shown and accepted in `scripts/download-models.sh` / `scripts/model_download/` and `setup-opentranscribe.sh` (and the first-run model download flow), written to `<models volume>/licences/acceptances.jsonl` (who, when, model, licence version = text sha256); startup import into `model_licence_acceptance` (int PK, public uuid, Alembic revision) with an audit event; catalog and engine read it | L2-L | `scripts/download-models.sh`, `scripts/model_download/`, `setup-opentranscribe.sh`, `backend/app/models/`, `backend/alembic/versions/`, `backend/app/startup/` | Unit: no acceptance → model not offered and engine load refused; a new licence version invalidates an old acceptance; import is idempotent; shellcheck on the scripts | sonnet / medium |

### Wave 5: local load, soak and exit criteria (3080 Ti)

| Lane | Scope | Depends on | Files | Acceptance | Agent |
|---|---|---|---|---|---|
| L5-A | Load generator: batch mixes from the corpus (audio and the S13 video fixtures) plus live stream simulators for each live engine replaying AMI at real time, latency histograms, JSON report | L4-B1, L4-B2 | `engine/crates/ot-engine-bench/` | `--help`; deterministic schedule from a seed | sonnet / medium |
| L5-D | **Profile tuner** (§3.11.4): `ot-engine tune` sweeps per-model batch sizes, queue delays, graph sizes and live-open caps with the L5-A mix; objective and constraints as §3.11.4; writes a proposed profile and a tuning report | L5-A, L1-K | `engine/crates/ot-engine-bench/src/tune.rs` | Unit: the search respects constraints on a synthetic cost model; output validates with `config check` | sonnet / high |
| M5 | **Coordinator measurement session**: mixed load, 1,000-job soak, 4 GB budget cap (#511), cold start (warm and cold kernel cache), image size, #713 rows (GPU 1 + GPU 2 when idle), **L5-D tuning on the 3080 Ti (and the A6000 if idle)** | L5-A, L5-D, all merged | — | G5 | coordinator |
| L5-B | Fix lanes for M5 reds (one lane per red cluster) | M5 | as found | Re-run of the failing checks only | sonnet / high |
| L5-C | Docs: engine operations (config and profiles, metrics with Grafana panels for the §3.11.3 set, sizing, 12 GB and 4 GB profiles, licence acceptance), architecture diagram, docs-site drift checks | G4 | `docs-site/docs/...`, `engine/README.md` | docs-site build + drift checks | sonnet / medium |

### Wave 6: AWS (owner decision D11 on whether it gates v0.8.0 GA)

| Lane | Scope | Depends on | Acceptance | Agent |
|---|---|---|---|---|
| L6-A | Image matrix per kernel family (`cuda-rtx30`, `-rtx40`, `-sm90`, `-rtx50`), engine registry + dispatcher picks, weights and kernel cache from an S3 mirror | G5 | Images built through `docker-build-push.sh`; Trivy clean | sonnet / medium |
| L6-B | AWS deployment (IaC per owner choice), ALB WebSocket, backlog-per-instance autoscaling | L6-A | Scale 1→N→1 without lost jobs | opus / high |
| L6-C | Scale measurement on g5/g6 (and g4dn for #511): throughput, cost per audio hour, live capacity; `ot-engine tune` produces the `a10g-24g`, `l4-24g` and `t4-16g` profiles | L6-B | G6 | coordinator + sonnet / medium |

**Lane count per wave:** W0 8 lanes + M0 + M0-N · W1 12 · W2 13 · WN 4 · WE 5 · W3 6 · W4 10 ·
W5 4 + M5 · W6 3. That is **65 lanes and 3 measurement sessions** in total. Conditional lanes: L2-J
(on S9), L1-G2 and L2-M (on D16), and the fork part of L1-J beyond the D6a patch (on D16).

---

## 10. Per-issue disposition

| # | Title (short) | Disposition | Reasoning | Where |
|---|---|---|---|---|
| 776 | native Rust transcription sidecar | **ABSORBED** into `ot-engine` | Its P0 measurement is Wave 0. Its "asr-native" second sidecar is replaced by one engine holding both ASR families + diarization ([R §10]). Its crate-boundary criterion (#882) is answered by §9 L1-A/§4: post-processing (`words`, `segments`, `assign`, `smooth`) lives in `ot-engine-assemble`, `match` stays Python | W0, W1–W3 |
| 572 | remove PyTorch/PyAnnote diarization | **STILL NEEDED, executed by the cutover** | The engine replaces diarization; L3-D1 deletes PyAnnote; L3-D2 removes the in-process ASR torch consumers. Non-hot-path torch users (redaction, GLiNER, sentence-transformers) stay on `torch+cpu` per D21 (triage open question 8) | W3 |
| 1231 | Rust voiceprint extractor for lite | **ABSORBED** | Engine `Embed` on speakrs' `cpu` feature is the lite extractor (no ORT, no torch) | W1 (L1-E), W3 (L3-C lite) |
| 659 | v3→v4 speaker-index rollback | **OBSOLETE** | Owner decision: v0.8.0 removes v3 and v4 entirely with no rollback. The roadmap's "rollback demonstrated" exit criterion must be struck. Fingerprint (§5) moves to the v5 index `_meta` | close |
| 845 | embedding-model fingerprint | **CLOSED (stays closed)**, idea absorbed | v5 index `_meta` carries model, revision, math and engine version | LE-A |
| 1315 | repair task downloads a pyannote model at runtime | **MOOT** | The v3 repair path and the in-process embedding backend are deleted (LE-E, L3-D1). The quick fix planned in `v080_byo_asr_and_fixes_plan.md` should be dropped from v0.8.0, or shipped only in a v0.7.x patch if one is cut | close at LE-E |
| 1180 | diarization 4–5× ASR under concurrency | **MEASURE in Wave 0, then close** | The fix belongs to the engine. The measurement still explains how often the fallback served and the sidecar's queueing, which shapes engine admission | M0 |
| 1171 | stage timing part 2 | **STILL NEEDED (trimmed)** | Persisted records + RTF + bench CLI (L1-H), fed by engine `stage_timings`. Waterfall UI and Grafana may slip | W1 |
| 1073 | host-RAM concurrency step 2 | **ABSORBED** | Engine streaming decode with bounded window RSS; acceptance in G2 (≤ 300 MB per job) | W1–W2 |
| 511 | 4 GB tier | **STILL NEEDED, re-scoped to the engine** | A Parakeet small batch class + speakrs under an engine VRAM budget cap; hybrid mode retires | M5 / G5 |
| 369 | eviction/concurrency calibration | **ABSORBED** | Its constants belong to the Python `ModelManager`/`vram_budget`, which are deleted. The engine's admission budgets and residency policy are set from Wave 0/M5 measurements | W2, M5 |
| 366 | NeMo/Parakeet first-class local engine | **SPLIT** | P1–P4 plumbing (catalog, per-file override, picker) are still needed (L2-H). P5 in-process NeMo is **obsolete** (no PyTorch; Parakeet runs in Rust). P7 default decision = G2/G3 | W2 |
| 880 | parity scorer | **STILL NEEDED, first** | Every gate depends on it | L0-B |
| 881 | choose ONE streaming ASR runtime | **DECIDED by the owner (D3, D15)** | One runtime host, the engine, with three user-chosen live engines: NVIDIA streaming through scriptrs `StreamingModel` (recommended where installed) and re-decode of the batch Parakeet and Whisper weights, all sharing the engine's scheduler and weights | close now |
| 69 | live transcription + real-time speaker ID | **IN SCOPE** | Wave 4 | W4 |
| 860 | browser-side segmentation + embedding | **RE-SCOPED to server-side** | Live diarization and speaker ID run in the engine on the same embedding space as stored voiceprints, with a GPU-resident per-tenant voiceprint index; ORT-web WebGPU lacks LSTM. Desert Ant "Who" (LiteRT.js) was evaluated as a browser candidate and rejected on licence and because it exposes no embeddings (§3.7). A client-side path can come back later for offline/edge | W4 (L4-C, L4-G, L4-H) |
| 1196 | redaction on audio/video | **Phase 2 IN SCOPE (opt-in engine stage)**; phase 1 under the security plan | §7 | W3 (L3-A) |
| 713 | hardware matrix | **STILL NEEDED, re-stated for the engine** | Runnable rows (3080 Ti, A6000, multi-GPU one engine per card) in M0/M5; arm64 = engine CPU build; Blackwell = `cuda-rtx50` tier on AWS g7e in W6 | M0, M5, W6 |
| 274 | Blackwell validation | **STILL NEEDED; blocked on hardware** | Fix the stale dependabot ignore now (L0-F). Validation moves to the engine image on g7e (W6), or is restated | L0-F, W6 |

---

## 11. Owner decisions (ruled and open)

Resolved by the owner and no longer listed: Whisper-vs-Parakeet (§3.6: both, user-selectable),
the lightweight tier as optional (§3.7), the embedding cutover with no rollback (§5), #1196
phase 2 (§7), and live diarization plus live voiceprint lookup inside the engine (§6).

**Owner rulings 2026-12-04 (binding; they supersede the D1–D4 rows below):**
- **D1:** accepted as recommended. The engine lives at `engine/` in this repo, and diar-native is archived after L3-E.
- **D2:** accepted as recommended. Use avencera's pre-exported weights, pinned by revision and sha256 into the offline model cache.
- **D3:** accepted as recommended. NVIDIA's streaming model is used only for the opt-in live feature. The operator downloads it; we don't redistribute it. A written licence review happens before GA.
- **D4:** ruled differently from the recommendation. Each model in the **model catalog** carries licence metadata, and the deployment profile decides which models are offered:
  - **Self-hosted / local installs:** users may pick **any model that works with our pipeline**. That includes non-commercial or restricted ones, such as CrisperWhisper (CC-BY-NC) and NVIDIA Open Model License models. The UI and docs show each model's licence when it is chosen.
  - **The hosted cloud service:** only commercially usable models with word timestamps are offered (Parakeet CC-BY-4.0, Whisper / faster-whisper MIT, and their quantised variants).

  So CrisperWhisper stays. It is a Whisper-large-v3 fine-tune, so the engine's Whisper path (§3.6) loads it as a weights variant, not a separate engine. L3-D2 must not delete CrisperWhisper support without that engine variant in place. The catalog and profile filter need a lane in Wave 2 (model catalog with a licence column, a profile setting, an admin UI badge, and 12 locales).
- D3/D4 follow-up: homelab and self-hosted users **choose, set up and download** their own models from the catalog.
  We offer the full compatible set and mark a **"Recommended" pick per task**: the models that work best with
  our pipeline for word timestamps, diarization and speaker ID. The catalog lane shows the recommendation, the
  licence, the VRAM need and the languages, and the model-download flow handles the operator-side
  download for restricted-licence models.
- **Reconciliation rulings, 2026-12-04 (binding; recorded in [RC §6]):**
  - **D14, Whisper:** the target is **native Rust only**. Start with the CTranslate2 (C++) bridge
    inside the engine to get a working pipeline and a baseline; build native Whisper afterwards on
    the speakrs/cudakit blueprint; it **replaces the bridge once it reaches parity**. Native
    Whisper is a committed track, not an optional one; S11 is its first milestone; the bridge is a
    stepping stone and must not become a permanent dependency. Applied as track WN, gate GN, lane
    LN-E (bridge removal). Two sub-questions remain open as D19 (CPU tier) and D20 (does GN gate
    GA).
  - **D15, live engines:** several engines, chosen by the user: Whisper / faster-whisper through
    windowed re-decode on the batch weights; Parakeet; the NVIDIA streaming model (very good,
    recommended where installed). Live works out of the box with the open models. The NVIDIA
    licence is accepted during initial setup, in the model download / setup step (setup script,
    installer and first-run model download flow), not only in-app; the acceptance is recorded
    (who, when, licence version) and the catalog reflects it. Applied in §6.3, L4-B1, L4-B2, L4-I.
  - **D6a, scriptrs fork:** yes. Send the cache-budget fix upstream now; carry a one-patch pinned
    fork if it is not merged by Wave 2 (L1-I item 1, L1-J).
  - **D17, HIGH live match:** follow the existing batch policy. Show the name, marked
    unconfirmed, only where the deployment already auto-links high-confidence voiceprint matches;
    otherwise a suggestion chip (§6.5).
  - **D16, device-side zero-copy:** pursue it in v0.8.0, as recommended. The upstream PRs open
    in Wave 1, and the patches move into the pinned forks if they are not merged by Wave 3. This extends D6a.
    Gate: H2D ≤ 121 MB per audio hour on every landed path.
  - **D19/D20, native Whisper:** the owner wants native Rust Whisper **built for v0.8.0**, using the
    GitHub tooling and blueprints (mimizuku kernels, the scriptrs scheduler pattern, the
    speakrs/cudakit structure), and expects it to take well under 3 months.
    - Staff it as a **priority track that starts at once**: L0-H's spike starts in Wave 0, in parallel, not after it.
    - Aim for GN before G5, so v0.8.0 GA ships native Whisper on GPU.
    - The CTranslate2 bridge is only the fallback if GN slips. Do not block G5 on GN unless the owner says so later.
    - CPU/lite tier: keep CT2 int8 through v0.8.x, as recommended (not separately ruled), and revisit in v0.9.0.
  - **D18, licence:** code we give back to avencera is **Apache-2.0**, so they can integrate it:
    `engine/kernels/` and every patch offered upstream. We patch their Apache-2.0 work and use it
    in our backend. The ported mimizuku kernels keep their Apache-2.0 OR MIT notice. The rest of
    `engine/` is AGPL-3.0, like the repo.
  - **D21, other torch users:** **port them to Rust/ONNX too, so torch leaves the image entirely.**
    - Search text embeddings (sentence-transformers): served by TEI, which is Rust (search lane C, merged), and/or `ot-engine`. The search plan's torch-based `local` adapter is replaced.
    - GLiNER PII and the toxicity classifier: ONNX exports run through ONNX Runtime. Prefer `ort` inside `ot-engine` behind CPU features, or Python `onnxruntime` where the redaction worker must stay in Python. Cite the export docs and verify output parity on fixtures.
    - The gender classifier is already ORT in the engine (D9).
    - Add these lanes to Wave 3, with an image-size gate: no `torch` in any image, checked by a test.
  - **D8, the split of responsibilities (owner, 2026-12-05):** Python keeps the APIs and routing
    (FastAPI), the Svelte frontend stays, and **Celery stays the job management and queueing
    layer**. Its existing recovery, cancel, progress and retry rules stay as well. Celery tasks become thin
    I/O-bound clients of `ot-engine`. Rust is the speed layer for all ML and media processing.
    Pull mode or a Rust-native queue is not built in v0.8.0.
- **Still open:** D5, D7, D9–D13 (recommendations stand unless overridden).

| # | Question | Recommendation | Trade-offs |
|---|---|---|---|
| **D1** | Where does the engine code live: a new repo (like diar-native) or a crate workspace inside OpenTranscribe? | **Inside OpenTranscribe at `engine/`**, with the kernel crate as its own standalone workspace (`engine/kernels/`, nightly). The diar-native repo is archived after its validation assets move (L3-E) | In-repo: the contract (proto) and its Python consumer change in one PR, one release and one gate; lanes use the same worktree flow; no digest-repoint drift (diar-native's live sidecar stayed on 0.2.0 after 0.3.1 shipped). Separate repo: independent Rust CI and release cadence, smaller Python repo, but cross-repo contract drift and two release processes. Cost of in-repo: the pre-commit/CI must grow Rust gates (L1-A) and builds get heavier |
| **D2** | Speaker-embedding provisioning: download avencera's pre-exported community-1 weights (`avencera/speakrs-models`, CC-BY-4.0, ungated) pinned by revision + sha256, or keep self-export from the gated pyannote repo? | **Pinned download** into the model cache (offline after provisioning), with NOTICE attribution. Keep upstream's export script documented as the air-gapped alternative | Download: no HF token, simple, reproducible. Self-export: no dependency on a third party's redistribution, but needs a token and the export toolchain (torch) in an image we are trying to slim |
| **D3** | Licence ruling: the NVIDIA Open Model License for Nemotron streaming models as the **live** model of an AGPL-3.0 project | **Accept for opt-in live**, downloaded by the operator (not redistributed by us), with the licence text and notice shown in the admin UI at enablement; batch stays CC-BY Parakeet / MIT Whisper. Get a written licence review before GA | Accept: best latency, in-process weight sharing. Reject: live uses Kyutai stt (CC-BY-4.0) in a **separate** `moshi-server` process (no shared weights or scheduler), or chunked Parakeet pseudo-streaming (CC-BY, ~1–2 s latency, more GPU) |
| **D4** | CrisperWhisper (CC-BY-NC-4.0 / non-commercial) in the model catalog | **Ruled 2026-12-04, differently from the original recommendation:** licence-aware catalog; self-hosted installs may pick any compatible model including CrisperWhisper (operator download, licence shown; its 2.0 weights are under the Nyra Non-Commercial Research License [WS §4]); the hosted service offers only commercially usable models. L2-B carries it as a Whisper weights variant; L2-L filters by profile | — |
| **D5** | Sequencing: a diar-native 0.4 thin speakrs wrapper first, or straight to the engine? | **Engine skeleton first, serving the diar-native-compatible routes** (L1-E/L1-F). Same early win and no throwaway wrapper | Thin wrapper: fastest, smallest, but throwaway work in another repo. Straight to the full engine: no early measurable win, and a bigger first merge |
| **D6 → D6a** | Fork policy for the avencera crates | **Ruled (D6a):** the scriptrs cache-budget patch goes upstream now and is carried as a one-patch pinned fork if not merged by Wave 2. Scheduler hooks follow S6 (decided at G0) and M5 as before. Device-input patches are governed by D16 | A fork adds rebase cost on a fast-moving single-maintainer crate (diar-native's lesson) |
| **D7** | Live transport: WebSocket or WebRTC | **WebSocket** (axum), PCM16 frames | WebRTC (str0m/webrtc-rs) brings Opus, jitter buffering and NAT traversal, at much higher complexity. Revisit for lossy mobile networks |
| **D8** | Job queue for engine dispatch: keep Celery, or a Rust-native queue (apalis, Redis Streams, SQS pull)? | **Keep Celery** with a thin I/O-bound client task in v0.8.0. Design pull mode now, build it in Wave 6 if a single dispatcher limits AWS scale | Celery keeps every tested recovery, cancel, progress and retry rule. A Rust queue removes a hop and gives direct capacity-aware pulls, but re-implements those rules ([A §6.3]) |
| **D9** | Gender model (wav2vec2 classifier, ORT): keep it in the engine as ORT-CPU behind a feature, move it to Python, or drop it? | **Keep ORT-CPU in the engine behind a `gender` feature**, off for lite; revisit porting | It keeps one ORT dependency (CPU only). Dropping it removes a shipped feature |
| **D10** | Live audio path: browser → engine directly with an API-minted token, or proxied through FastAPI? | **Direct** to the engine | Proxying keeps one public origin but puts the Python event loop in the audio path ([A §11.2]) |
| **D11** | Does AWS scale-out (Wave 6) gate v0.8.0 GA, or ship as v0.8.x? | **G5 (local) is the GA gate; Wave 6 ships as v0.8.x** | Gating GA on AWS delays every local user's gain behind cloud work and spend |
| **D12** | #511 acceptance: is a 4 GB engine budget cap on GPU 1 (plus a ballast allocation) enough proof, or is a real 4 GB card required? | **Cap simulation** plus a T4 (g4dn) run in Wave 6 | A cap cannot reproduce a smaller card's bandwidth and SM count, only its memory |
| **D13** | Roadmap edits: strike "rollback of the speaker-index migration demonstrated", and replace it with "voiceprint upgrade rehearsal (GE)" | **Yes** | Required by the cutover decision |
| **D16** (revised 2026-12-04) | Device-side zero-copy: v0.8.0 or v0.8.x? | **Pursue in v0.8.0** (owner requirement of 2026-12-04). DevicePcm arena (L1-G2), our front-end kernels (L2-M, LN-B), and upstream PRs S4/S5/P3 opened in Wave 1; if not merged by the start of Wave 3, carry them in the pinned forks under L1-J's CI rule, which **extends D6a beyond one patch**. Gates: H2D ≤ 121 MB per audio hour on each landed path (G3, GN, G5) | Extending the fork raises rebase cost (three more small patches on two crates). Declining keeps D6a's one patch: then only `ot-whisper` is device-resident in v0.8.0 and Parakeet/diarization stay on host features, with H2D measured as the interim proof |
| **D18** | Source licence of `engine/` code intended for upstream | **Apache-2.0** for `engine/kernels/` and any patch offered to avencera; **AGPL-3.0** for the rest. The ported mimizuku kernels keep their Apache-2.0 OR MIT notice | AGPL-only kernels could not be offered upstream |
| **D19** (new) | CPU/lite Whisper after the bridge leaves the GPU: keep CT2 int8 on CPU, or build a native CPU path? | **Keep CT2 int8 for the CPU/lite tier through v0.8.x** as the single recorded exception to D14's "no permanent bridge", with a v0.9.0 decision on a native CPU Whisper. The GPU bridge is removed at GN regardless | A native CPU Whisper is a separate runtime (no cudakit on CPU); doing it now delays GN |
| **D20** (new) | Does GN gate v0.8.0 GA (G5)? | **No.** If GN passes before G5, v0.8.0 ships native Whisper on GPU; otherwise the bridge ships and native lands in v0.8.x. The bridge still leaves the GPU path at GN | Gating GA on GN ties every local user's gains to a ~3-month native track [WS §5] |
| **D21** (new) | Which non-hot-path torch/ONNX users stay after L3-D2 (L3-D2 cited "triage decision 8", which is an open question in the triage, not a ruling) | **Keep `torch+cpu`** for sentence-transformers (the search plan's `local` adapter), GLiNER and the toxicity classifier, and keep the Python `onnxruntime`; L3-D2 removes only the GPU ASR/diarization torch consumers | A full purge breaks the search `local` adapter and redaction detection, which are not in this plan's scope |

---

## 12. Risk register

| # | Risk | Likelihood / impact | Mitigation | Trigger to act |
|---|---|---|---|---|
| R1 | Single-maintainer upstream crates with moving APIs (speakrs broke its API in 0.6 and 0.8; scriptrs is "still moving") | High / High | Exact pins; mirror tags in `attevon-llc`; every bump gated on the parity suite; adapters isolate each crate behind our traits (`ot-engine-asr`, `-diar`) | Any upstream breaking release |
| R2 | scriptrs and speakrs cannot share one context or run concurrently (S5) | Medium / Medium | Fallback: two engine processes per card, still one weight copy per model | S5 red |
| R3 | Parakeet word timing fails its WSER bound | Medium / Medium | Bias calibration; Whisper remains the default for that language (owner model: user-selectable) | G2 Parakeet red |
| R4 | ct2rs Whisper word timing differs from faster-whisper | Medium / High | The shared faster-whisper word-assembly port over the public `ct2rs::Whisper::align` (L2-B); golden fixtures from faster-whisper | S3 shows > 5 ms median gap |
| R5 | VRAM: both ASR families + speakrs + live do not fit 12 GB | Medium / Medium | Residency policy (§3.3), batch-class caps, evict the non-default family under live load | S7, M5 |
| R6 | Live priority cannot be held without upstream hooks | Medium / High | Live-open cap and AIMD admission control first; stream priorities; upstream hooks (L1-I items 3–4, fork per D6a/L1-J) | S6 red at G0, or G4/G5 live p95 red |
| R7 | Voiceprint cutover loses user identity data or resurrects erased voiceprints | Low / **Critical** | Human labels are never written by the migration; scope from `migration_scope.py`; red-first tests for erasure; rehearsal on a **copy** of real data (GE); privacy review of LE-B | Any GE failure blocks release |
| R8 | Engine crash or CUDA fault wedges the GPU | Low / High | Graceful SIGTERM only, never SIGKILL; not-ready on sticky errors; container restart; root `CLAUDE.md` rules | Any CUDA sticky error in soak |
| R9 | NVIDIA streaming licence review fails before GA | Medium / Low (D15) | Live already works on the Parakeet and Whisper re-decode engines; the NVIDIA engine is simply not offered | written licence review negative |
| R10 | Build and image complexity: cuda-oxide nightly, CT2 CUDA libs, multiple kernel tiers | Medium / Medium | PTX/cubin artifact crates checked in (consumers need no toolkit); the Whisper image layer is explicit; Trivy; image size tracked in G5 | Image > 2× baseline |
| R11 | Baseline is not the shipped pipeline (bench stacks skipped the sidecar) | Found / High | L0-A fix plus a provenance assertion in every baseline row | — |
| R12 | Wave overload: many lanes touching `backend/app/transcription/` and `tasks/transcription/` | Medium / Medium | Deletion lanes (L3-D*) run after cutover only; the thin client (L2-F) and the LE lanes touch disjoint files; the coordinator checks file ownership per wave | Merge conflicts across two lanes |
| R13 | Media redaction leaks audio via untranscribed tracks or misaligned words | Low / High | Drop untranscribed tracks; padding; energy test; fail closed when forced | G3 test red |
| R15 | Live voiceprint index serves a stale or erased profile | Low / **Critical** (privacy) | Delete events at every writer (enumerated test), tombstones, 60 s version re-validation, erasure ≤ 1 s gate in G4 | Any G4 erasure failure blocks release |
| R17 | Parakeet chosen for an unsupported language emits confident wrong text | High without LID / High | Mandatory LID step with routing to Whisper (L2-K), notice in UI, provenance reason | L2-K tests |
| R16 | Lightweight models lack reliable word timestamps | Medium / Low | Adopt only what passes criterion 3; Moonshine excluded until verified | S9 |
| R14 | Reloader disruption: `.py` edits under `backend/app/` restart the dev backend mid-measurement | Medium / Medium | Measurement sessions run on `--fresh … --no-bindmount` stacks only | — |
| R18 | scriptrs cache budget takes half the card | High without the patch / High | D6a patch upstream and one-patch fork (L1-J); S7 load-order workaround | S2/S7 confirm the half-of-free cache |
| R19 | CTranslate2 and cudakit in one process (two allocators, mismatched cuBLASLt pair) | Medium / High | S5; fallback two processes per card; gone when LN-E removes the GPU bridge | S5 red |
| R20 | A Whisper batch unit on the bridge cannot be pre-empted | Medium / Medium | Live-open cap applied before dispatch (S6); native decode lane checks the gate between step groups | S6 shows the cap insufficient |
| R21 | Head-of-line blocking in the scriptrs scheduler | Medium / Medium | L2-A slices with rotation; upstream fairness proposal (L1-I item 3) | S2 fairness ratio red |
| R22 | Native Whisper misses parity or takes longer than ~60–70 engineer-days [WS §5] | Medium / Medium | Bridge ships on GPU meanwhile (D20); S11 go criteria; mimizuku kernels and parity harness as oracle; shared word module | S11 no-go or GN slipping past G5 |
| R23 | Device-input PRs (S4/S5/P3) declined or slow upstream | Medium / Medium | D16 fork extension under L1-J's CI rule; otherwise only `ot-whisper` is device-resident and the interim H2D is measured | Not merged by Wave 3 |
| R24 | Parsing untrusted media (libav in `ot-demux`, or the ffmpeg CLI) is exploited | Low / High | Separate UID, no network, seccomp allow-list, CPU and address-space limits, socketpair-only I/O; the same pinned, signature-checked FFmpeg build; Trivy | Any decoder CVE in the pinned FFmpeg |

---

## 13. Standards: which apply and how each is checked

| Standard | Applies to | How checked |
|---|---|---|
| `rules/rust.md` gates (fmt, clippy `-D warnings`, doc with `missing_docs`, `cargo test --locked`, `cargo deny`), no `unwrap` outside tests, `forbid(unsafe_code)` except GPU/FFI crates with `// SAFETY:` | every `engine/` crate, `tools/engine-spikes/` | pre-commit hooks scoped to `engine/**` and `tools/engine-spikes/**` + CI job (L1-A, L0-D); planted-failure test watched red |
| Kernels: compiled offline, artifacts committed, consumers need no toolkit; no kernel merges without a caller; each kernel has a host reference and a parity test | `engine/kernels/`, LN-B, L2-M, L1-G | `xtask kernels check` in CI (hashes, entry points, PTX ISA); review question "who calls this kernel?" |
| `rules/api.md`: thin handlers, no blocking in async, bounded queues, timeouts, contract generated from code | engine edge, live endpoint, thin client, OpenAI facade | proto codegen + drift hook (L1-B); contract-version refusal test; review question "does any handler block?"; tokio tests with timeouts; the bounded-DAG test (L1-C) |
| `rules/database.md`: int keys inside, UUIDs outside; SQL only in repositories; no query per row; cursor paging; an index and a query-plan test per query; bounded pool | stage records (L1-H), upgrade tables (LE-A/B), `MediaFile.live` (L4-A), `model_licence_acceptance` (L4-I) | query-plan tests; migration up/down tests; `scripts/audit-session-lifetime.py`; no `OFFSET` (review) |
| `rules/python.md`: ruff, mypy, bandit; split by concern | thin client, migration, audio-mask intervals, servicer, licence import | `scripts/safe-precommit.sh` (both tiers) |
| `rules/svelte.md`, i18n in 12 locales, light/dark | LE-C, L2-H, L2-L, L3-A, L4-F | `npm run check`, `npm run build`, `npm run check:i18n`; browser check on `DISPLAY=:11` in the wave |
| `rules/shell.md` | `opentr.sh` (L0-A, L1-F, L3-C), `scripts/download-models.sh` and `setup-opentranscribe.sh` (L4-I) | shellcheck hook; `--help` on new scripts; `test_opentr_*` static tests |
| `rules/docker.md`: multi-stage, `-slim`/runtime bases, non-root, read-only root, Trivy | engine images (driver-only, `-ct2`, lite) | L1-A Dockerfile; Trivy in CI and in `release.sh scan` |
| Configuration: typed, validated, unknown keys rejected, one source per setting kind (engine TOML for infrastructure, DB `SystemSettings` for user-facing choices) | L1-K, every lane adding a knob | `ot-engine config check`; unit test that every shipped profile validates; review question "is this knob user-facing (DB) or infrastructure (TOML)?" |
| Efficiency budgets (§3.11): H2D/D2H per audio hour, zero pageable transfers, one host PCM materialisation, time to first audio, GPU utilisation and batch-size knees | L1-D, L1-G2, L2-C, L2-M, LN-C, M5 | `eff.*` keys in `parity_thresholds.json` read by `parity_gate.py`; unit tests on transfer accounting; G2/G3/G5/GN rows |
| Docs before hand-rolling | every lane | each brief opens with cited docs (speakrs/scriptrs/cudakit READMEs and guides, ct2rs docs.rs, mimizuku source, tonic/axum/tokio docs, `figment`/`config`, `object_store`/`aws-sdk-s3`, `ffmpeg-next`/libavformat custom I/O, the Triton pages of §3.11.3, OpenSearch alias/kNN docs, AWS autoscaling docs); citations used by the reconciliation: scriptrs `scheduler.rs` and `cuda/model.rs`, the cudakit README (library pairing), Macháček et al. 2023 |
| Tests that can fail | every lane | red-then-green; `scripts/audit-tests.py`; Python tests as golden oracles for ports; `transformers` and faster-whisper as oracles for `ot-whisper` |
| Multi-agent lanes, one test wave per batch | all waves | coordinator-only GPU and stack runs (M0, M0-N, M5, wave sweeps) |
| Where files live | all | worktrees in `.claude/worktrees/`, cargo targets in `.claude/tmp/cargo-target/`, scratch in `.claude/tmp/`; cleanup pass per lane |
| Root `CLAUDE.md`: never kill GPU processes, GPU 0 untouched, `./opentr.sh` only | all runs | L0-A guard test; engine never uses SIGKILL; measurement runbooks |

---

## 14. Interfaces with the other v0.8.0 plans

| Plan | Interface |
|---|---|
| `docs/design/v080_security_governance_plan.md` (#1393, #1213, #1196 phase 1, #468) | **Auth (fixed in this revision):** Python ↔ engine gRPC (both directions) and the OpenAI facade use a deployment-generated **internal secret** (mTLS under PKI) on the internal network only; `otst_` service tokens are verified only by Python (security §1.2 T4, §6.1). The **live token spec is owned by L4-A** (Ed25519 key generated at setup; `aud=ot-engine-live`, `exp ≤ 60 s`, single-use `jti`; service tokens refused on the live route in v0.8.0). **#1196 phase 2:** §7 here is the single design and adopts security R3–R8; the security plan's L1196-P2 lanes are superseded by L3-A. Phase 1 (L1196-P1) stays there and is L3-A's input. **Erasure:** `Jobs.Forget` and live multipart objects join the erasure receipt (§4.1). **Fairness:** `transcription_fairness` stays in Celery dispatch and each job carries an opaque `fairness_key` the engine round-robins on (§3.5, §4.2). The engine never reads the user DB |
| `docs/design/v080_search_embeddings_plan.md` (#1076, #978, #1232) | Text embeddings run in a **sibling TEI service**, not in the engine, for v0.8.0 (the search plan's failure-isolation, cadence and "TEI already exists" reasons). Note: while the CT2 bridge is the GPU Whisper, the engine's `-ct2` image does carry cuBLAS and cuDNN; the driver-only argument holds for the default image after LN-E. A GPU TEI on the same card as an engine must be declared in the engine profile (`gpu.reserved_external_mb`); the governor also subtracts what other processes hold. Shared OpenSearch files and the alias helper are sequenced in §14.1 |
| `docs/design/v080_byo_asr_and_fixes_plan.md` (#883, #1315) | #883's OpenAI-compatible provider can target the engine facade (L2-G), which implements the BYO contract verbatim and uses the internal secret (external callers come through Python). Cloud and BYO transcripts get diarization through `asr.family = external` (§3.6), which replaces the "local sidecar" the BYO plan's Q7 relied on. **#1315 is moot** (§10): its lane is dropped from v0.8.0 and runs only on `release/v0.7.0` if a v0.7.x patch is cut. BYO-B/BYO-C merge before L2-H, which then owns the catalog schema |
| `docs/design/v080_cleanroom_engine_design.md` and `v080_engine_plan_reconciliation.md` | Compared; every divergence is resolved in this revision (E1–E45, rulings D6a, D14, D15, D17). This plan stays the single executable plan |
| `docs/design/v080_rust_whisper_survey.md` | Basis of track WN, S11's pass criteria and GN; corrects [CR §5.7] (`ct2rs::Whisper::align` is public) |
| `docs/design/v080_test_suite_health_plan.md` (#779, #778) | Every deletion lane (L3-D1, L3-D2, LE-E) deletes doomed tests **and** their allowlist lines in the same commit; the named files are listed in those lanes. #779 closes after LE-E, the last deletion. #778 is measured after those deletions merge. TS- timing runs never overlap M0, M0-N or M5 |
| `docs/design/v080_issue_triage.md` | Superseded where the owner ruled since: #69/#860 in scope, #659 obsolete, #1315 moot, #1196 phase 2 in scope in the engine, #881 decided, the roadmap rollback criterion struck (D13). Its open question 8 is decision D21 here |

### 14.1 Files shared across plans: owner and merge order

The coordinator merges in this order and re-derives the Alembic head at each migration merge
(one migration lane merged at a time, `backend/alembic/CLAUDE.md`).

| Files | Lanes (this plan) | Lanes (other plans) | Rule |
|---|---|---|---|
| `opensearch_service/{indices,repair,client}.py`, `tasks/opensearch_integrity_task.py`, `opensearch_snapshot.py`, `erasure_receipt/stores_external.py`, `startup/warmups.py` | LE-A, LE-E | SE-A (search Lane A) | **SE-A merges first**; LE-A rebases. LE-A adopts SE-A's `opensearch_service/alias_swap.py`; no second alias helper |
| `core/embedding_models.py` | LE-A, LE-E | SE-A, SE-B (read only) | LE-A owns any split; `OPENSEARCH_EMBEDDING_MODELS` unchanged |
| `opentr.sh`, compose overlays, `test_opentr_fresh_aux_isolation.py` | L0-A, L1-F, L1-H, L3-C | SE-C (`--with-embeddings`) | L0-A first (Wave 0), then SE-C, then L1-F. `EMBEDDINGS_GPU_DEVICE_ID` joins the `--gpu-device` remap and the L0-A GPU-0 guard (SE-C's acceptance) |
| `scripts/download-models.sh`, `scripts/model_download/` | L1-F, L4-I | SE-C | SE-C first; L4-I rebases (it adds the licence step) |
| `services/asr/catalog.py`, frontend `asrSettings.ts`, `ASRConfigModal.svelte` | L2-H, L2-I, L2-K, L2-L | BYO-B, BYO-C | BYO-B/C first; L2-H owns the schema after; L2-L adds licence and "Recommended" to every entry, `openai_compatible` included |
| `backend/tests/audit-allowlist.txt` | LE-E, L3-D1, L3-D2 | TS-A1, TS-A2 | TS-A1/A2 first (they shrink it); deletion lanes rebase and remove their own lines |
| `frontend/src/lib/i18n/locales/*.json` (12 files) | every UI lane | every UI lane | one UI lane merges at a time; `npm run check:i18n` after each |
| Alembic revisions | L1-H, LE-A, LE-E, L4-A (`MediaFile.live`), L4-I | L1393-API, L1213-API, SE-A (rebuild-run table, search D7) | serial merges; each lane renumbers `down_revision` at merge time |
| `backend/app/services/redaction/`, `api/endpoints/files/` | L3-A | L1196-P1 | L1196-P1 first; L3-A builds on its strings |

## 15. Per-issue comment summaries (ready to post)

**#776.** Absorbed into the v0.8.0 `ot-engine` plan (`docs/design/v080_optimization_plan.md`).
Instead of a second `asr-native` sidecar, one Rust GPU-owner engine per card holds both ASR
families and diarization:

- Parakeet via scriptrs and Whisper, user-selectable. Whisper starts on the CTranslate2 bridge
  (ct2rs) and moves to a native Rust runtime (`ot-whisper` on cudakit) once that reaches parity;
- diarization via speakrs 0.8.

They share weights, scheduler and cross-request batching. P0 (measurement) is Wave 0. The #882
boundary decision: words, segments, speaker assignment and boundary smoothing live in the
engine's `ot-engine-assemble` crate; voiceprint matching stays in Python. Gates: per-family
WER/timing against v0.7.0 (§8.2).

**#572.** Executed by the v0.8.0 engine cutover. Diarization moves to speakrs 0.8 in the engine
(Wave 1). PyAnnote, the in-process diarizer and `pyannote.audio` are deleted in Wave 3 (L3-D1)
after DER parity (G1/G3). In-process ASR torch consumers go in L3-D2. Non-hot-path torch users
(sentence-transformers, GLiNER, toxicity) stay on `torch+cpu` (decision D21).

**#1231.** Absorbed. The engine's `Embed` RPC on speakrs' native `cpu` feature (no ORT, no torch)
is the lite voiceprint extractor. It is delivered in Wave 1 (L1-E) and becomes the lite default
in Wave 3 (L3-C).

**#659.** Obsolete. Owner decision for v0.8.0: v3 and v4 speaker embeddings are removed entirely,
with one model and one index (`speakers_v5`), and no rollback. Existing libraries are re-embedded
from stored segment timestamps by a resumable background upgrade that keeps all names (plan §5).
Closing. The roadmap exit criterion "rollback demonstrated" is replaced by the upgrade rehearsal
gate GE.

**#845.** Stays closed. Its fingerprint idea lives on as the `_meta` block of the single v5
speaker index (model, revision, math mode, engine version).

**#1315.** Moot in v0.8.0. The v3 repair path and the in-process embedding backend are deleted by
the speaker-embedding cutover (LE-E, L3-D1). Fix it only in a v0.7.x patch if one is cut.

**#1180.** Measured once more in Wave 0 on the v0.7.0 baseline (GPU 1, concurrency 1/2/4,
`diarization_runs_total{backend,reason}`, sidecar sub-stage timings), then closed with a write-up.
The structural fix is the engine's single scheduler and bounded admission.

**#1171.** Trimmed scope in Wave 1 (L1-H): persisted stage records, RTF, device labels and the
`bench parity` CLI, fed by both Python stages and the engine's per-job `stage_timings`. The
waterfall UI and Grafana may slip.

**#1073.** Absorbed. The engine decodes in a stream into a bounded window ring, so host RSS per
in-flight job is ≤ 300 MB regardless of duration (gate G2).

**#511.** Re-scoped to the engine. The 4 GB tier is the engine with a small Parakeet batch class
plus speakrs under a 4 GB budget cap. It is proved by cap simulation on GPU 1 in Wave 5, and on a
T4 in Wave 6 (decision D12).

**#369.** Absorbed. The Python eviction and concurrency constants are deleted with the in-process
path. Engine admission budgets and residency policy are set from the Wave 0 and Wave 5
measurements.

**#366.** Split. P1–P4 (catalog single source of truth, per-file override, picker UI) are in
Wave 2 (L2-H), now listing the engine's families. P5 (in-process NeMo) is obsolete: Parakeet runs
natively in Rust. The P7 default is decided by gates G2/G3.

**#880.** First lane of Wave 0 (L0-B): `scripts/score_asr_parity.py` and
`scripts/score_diar_parity.py`, CPU-only, deterministic JSON, with the shifted-list and crop-trap
tests watched failing.

**#881.** Decided by the owner (D3, D15): live ASR runs inside the engine with three user-chosen
engines that share its scheduler and weights: the NVIDIA streaming model through scriptrs
`StreamingModel` (recommended where the operator installed it; its licence is accepted and
recorded at setup), and windowed re-decode of the batch Parakeet and Whisper weights, so live
works out of the box with the open models. Closing.

**#69.** In scope for v0.8.0 (Wave 4): WebSocket sessions straight to the engine, streaming ASR,
online diarization, live voiceprint suggestions (never auto-applied), and a batch final pass that
replaces the draft.

**#860.** Re-scoped to server-side live speaker identification in the engine (Wave 4):
- online diarization with stable Speaker 1, 2, … labels (L4-C);
- a GPU-resident per-tenant voiceprint index matched by one GEMM per tick, ≤ 1 ms p95 at 100k
  profiles (L4-G), kept in sync with profile writes and erasures within 1 s (L4-H).

It runs on the same embedding space as stored voiceprints. Matches surface as suggestions;
only the band batch already auto-links at is shown as "auto-identified, unconfirmed", and live
never writes final labels. Desert Ant "Who" was evaluated for the browser and rejected
(source-available licence with an at-scale commercial clause; no embeddings).

**#1196.** Phase 2 is in v0.8.0 as an opt-in engine post-processing stage (Wave 3, L3-A):
- mute or beep the redacted words' time ranges in the audio of audio and video files;
- copy the video stream untouched and drop untranscribed audio tracks;
- store a derivative next to the original, keyed by policy fingerprint;
- fail closed when redaction is forced and the derivative is still pending.

Phase 1 (text labelling) is coded separately.

**#713.** Re-stated for the engine. The 3080 Ti, A6000 and multi-GPU rows run in M0 and M5. The
arm64 row = engine CPU build. The Blackwell row = `cuda-rtx50` image on AWS g7e (Wave 6), or
restated.

**#274.** The stale dependabot ignore is fixed now (L0-F). Blackwell validation moves to the
engine image on g7e (Wave 6), or is restated if no hardware is available.
