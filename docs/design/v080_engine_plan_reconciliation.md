# v0.8.0 engine: reconciliation of the master plan and the clean-room design

- **Date:** 2026-12-04. Design only; nothing was run. The master plan is **not** edited by this
  document: §4 is an edit list for an editor to apply.
- **Status (2026-12-04, later):** §4's E1–E45 and the §6 owner rulings are **applied** in
  `v080_optimization_plan.md` revision 2 (see its revision log) and the Wave 0 plan. Where §5's S11
  row says a failed spike closes the native track, D14 overrides it: native Whisper stays the target
  and the track is re-planned from the spike report. The master plan, not this file, is the executable
  source from here on.
- **Compared:**
  - **MP** = `docs/design/v080_optimization_plan.md` (master plan), with its Wave 0 plan
    `v080_opt_wave0_baseline_and_gates_plan.md` (**W0**) and research note
    `v080_research_native_stt_stack.md` (**R**).
  - **CR** = `docs/design/v080_cleanroom_engine_design.md` (clean-room design, written without
    reading the three files above).
- **Binding owner rulings (MP §11, 2026-12-04)** are treated as settled here, including where CR
  recommended otherwise:
  - D1: engine at `engine/` in this repo (CR proposed a separate repo; withdrawn).
  - D2: avencera's pinned weight exports.
  - D3: NVIDIA streaming model for opt-in live, operator-downloaded.
  - D4: licence-aware model catalog; self-hosters may pick any compatible model, hosted cloud only
    commercially usable ones; a "Recommended" pick per task.
- **Evidence labels.** "Source" means read in the upstream code at the commits CR names
  (speakrs `f359ab1`, scriptrs `859cea0`, cudakit `ba44686`). Nothing below is a measurement.

---

## 1. Where the two designs agree (high-confidence decisions)

Two independent passes reached the same answer on each of these. Treat them as fixed.

| # | Decision | MP | CR |
|---|---|---|---|
| A1 | One Rust GPU-owner process **per card**, pinned by `CUDA_VISIBLE_DEVICES`, one CUDA primary context shared by every model | §3.3 | §4.1 |
| A2 | Built on cudakit + speakrs 0.8.x (diarization, embeddings) + scriptrs (Parakeet, streaming); exact version pins; thin adapter crates behind our own traits | §1.2, R1 | §2, §5.1 |
| A3 | Exactly one copy of each model's weights; speakrs `clone_shared` is not used because it loads a second copy | §3.3 | §2.2 X6 |
| A4 | Two user-selectable ASR families, **Parakeet and Whisper**, sharing one scheduler and one card; default `auto` routes by language and task | §3.6 | §3.2, §5.6 |
| A5 | **Language-ID routing is mandatory** whenever Parakeet could run, including when the user picks it; LID = Whisper's own head on the resident Whisper or a lazily loaded Whisper base; MMS-LID excluded on licence | §3.6, L2-K | §5.6 |
| A6 | Whisper reaches the Rust engine through **CTranslate2** with faster-whisper's algorithm ported (VAD windows, batched generate, alignment + DTW post-processing), because that reproduces v0.7.0's output | §3.6, L2-B | §5.7 (as the first Whisper backend) |
| A7 | Parakeet word timing = TDT token times + a measured per-model constant offset; the residual error is published, not hidden | §3.6, §3.7 | §5.8 |
| A8 | Lightweight tier = Whisper small/base through the same CTranslate2 path (GPU or CPU int8); Parakeet-110M conditional on a spike; Moonshine excluded until word timestamps exist; Desert Ant Who/Voz are comparison points only; the int8-community-1 idea is tested on speakrs' CPU backend | §3.7 | §3.3 |
| A9 | Decode stays an **ffmpeg subprocess** streaming PCM; Symphonia only as an optional fast path; no whole-file WAV; bounded host memory | §3.4, DR-4 | §3.6, §5.6 |
| A10 | Clustering (PLDA, AHC, VBx) stays on the CPU; only small results cross device → host | §3.4 | §4.3 |
| A11 | The seam is `RawInferenceResult`; Python keeps auth, tenancy, privacy, DB, OpenSearch; the engine never reads the user DB; privacy flags are per call | §1.7, §4 | §6 |
| A12 | Celery stays; the GPU task becomes a thin I/O-bound client; idempotent submit that **reattaches**; cancel within one poll; heartbeat keeps `task_liveness` unchanged; SIGTERM drain, never SIGKILL | §3.8 | §5.12, §6.3 |
| A13 | Bounded queues everywhere; refuse with a retry hint instead of waiting; live sessions are refused, never queued | §3.5 | §5.3, §5.12 |
| A14 | Live audio goes browser → engine directly over **WebSocket** with an API-minted short-lived token; AudioWorklet 16 kHz PCM16; WebRTC rejected for now | §6.2, D7, D10 | §7.1, §7.2 |
| A15 | Live diarization = diart's incremental clustering on speakrs' segmentation and embedding models; numbers assigned in order of first speech | §6.4 | §7.5 |
| A16 | Live identification = one GEMM against a **device-resident voiceprint index**; Python decides the visible profile set; raw cosine only; hysteresis and margin; nothing written to the DB from live; a batch pass after the session replaces the draft | §6.5, §6.6 | §7.6 |
| A17 | One embedding model and one index (`speakers_v5`); re-embed from stored timestamps through one engine call that decodes each file once; model identity stored with the vectors | §5 | §8 |
| A18 | CPU/lite build = speakrs `cpu` + CTranslate2 CPU int8 | L2-I, L3-C | §3.3 |
| A19 | Baseline first, on the 3080 Ti, with one scorer for both systems; per-family gates; targets re-set after spikes. Both documents independently landed on **≥ 250× single file and ≥ 300× aggregate** for English | §1.9, §8.2 | §9.3 |
| A20 | Kernels we write go through `cudakit-build` / cuda-oxide, compiled offline, artifacts committed; consumers need no CUDA toolkit | L1-G | §10.2 |
| A21 | AWS: one engine per GPU, g5/g6/g6e/g7e shortlist, scale on backlog, WebSocket-capable load balancer with sticky live sessions; AWS does not gate local GA | §3.10, D11 | §11 |

---

## 2. Where they differ

For each: both positions, the evidence, a recommendation, and whether the owner must decide.

### 2.1 Whisper: CTranslate2 only, or CTranslate2 now and a native runtime later

| | |
|---|---|
| **MP** | Whisper is ct2rs/CTranslate2 for v0.8.0. Own kernels are "not in v0.8.0. Revisit only if CT2's CUDA libs block a deployment target" (§3.6). |
| **CR** | CTranslate2 first (same reasons), then a native Whisper runtime on cudakit as a parallel track, with CTranslate2 kept for CPU and as the parity reference (§5.7, M7). |
| **Evidence for MP** | Delivery risk: a native runtime is the largest new code in the design and nobody has published one with batched beam search and DTW word timing. CT2 is the measured-best word timing today (40 ms median). |
| **Evidence for CR** | (a) A CTranslate2 `generate()` call is one opaque unit of GPU work lasting of the order of a second for a batch of 30 s windows; nothing can pre-empt it, so live latency under Whisper batch load depends on small batches (W8 in §3.1). (b) CT2 cannot refill finished decoder rows, which scriptrs measured as its main scheduler gain. (c) CT2 brings `libcudart` and cuDNN into **every** image (MP §3.10 says so), about 2 GB that the avencera stack exists to avoid. (d) Two allocators on one card. |
| **Recommendation** | Adopt **MP's scope for GA**: Whisper ships on CTranslate2. Add a **3-week go/no-go spike in Wave 0** (S11, §5) for a native vertical slice. If it passes, a native-Whisper track runs **outside** the release gates and can become the default in v0.8.x; if it fails, the question is closed with data. The spike's first deliverable (one kernel through cuda-oxide and `cudakit-build`) is needed by L1-G anyway. |
| **Owner decision** | **Yes (new D14):** fund the S11 spike and, on pass, a non-gating native track. |

### 2.2 Live ASR: streaming model only, or streaming model plus re-decode of the batch weights

| | |
|---|---|
| **MP** | Live ASR = scriptrs `StreamingModel` + Nemotron (D3). Languages it does not cover get "transcript after the session" (§6.3). Pseudo-streaming is listed only as the fallback if D3 were rejected. |
| **CR** | Default = windowed re-decode of the **batch** weights with a LocalAgreement commit rule; Nemotron as an opt-in profile (§3.4, §7.3). |
| **Evidence for MP** | Latency and capacity: 160 ms chunks, p99 9.1 ms per chunk at 64 streams on a 5090 [published]; about 15 MB of state per stream. Re-decoding costs a trailing window every hop and R §9.2 rates it "GPU-expensive". D3 is ruled. |
| **Evidence for CR** | (a) D3 says the streaming model is **operator-downloaded**; on a fresh install, live transcription would therefore not work until the operator fetches a restricted-licence model. Re-decoding Parakeet uses weights every install already has (CC-BY-4.0). (b) It gives live text for Whisper's languages instead of none. (c) It is the literal reading of "same weights". (d) It is the hedge MP's own R9 names. The cost side is real: CR estimates 3-6% of a 3080 Ti per talking Parakeet session, so about 8-10 talkers, against MP's 32 streams. |
| **Recommendation** | Keep **Nemotron as the primary live engine** (D3 stands, and MP's 32-stream target stays tied to it). **Add re-decode as the built-in fallback tier**: used when the streaming model is not installed, and for languages it does not cover (through Parakeet where the language is in its set, Whisper otherwise, with the higher latency stated in the UI). It needs request priority inside the batch scheduler, which is the same hook §2.3 discusses. Spike S6b measures it before any lane is committed. |
| **Owner decision** | **Yes (new D15):** should live transcription work out of the box without the operator download, at lower capacity? Recommended: yes. |

### 2.3 Scheduler: admission-level control loop, or a gate with bounded quanta

| | |
|---|---|
| **MP** | Two classes. Mechanism in escalation order: (1) an AIMD loop that shrinks batch concurrency when live p95 passes its budget; (2) CUDA stream priorities if cudakit exposes them; (3) upstream step/pause hooks **only if M5 misses** (§3.5, D6). |
| **CR** | Four classes (live, interactive, batch, backfill) through one gate that every launch group passes; a cost table bounds each quantum (40 ms while a live session is open); needs small hooks in scriptrs and speakrs from the start (§5.3, §5.13). |
| **Evidence** | Source: the scriptrs scheduler has no priority and serves "oldest request first"; a speakrs file runs to completion; cudakit's `Gpu` has one stream and no priority API. With Nemotron, live work runs in its **own** batcher and thread, so MP's loop is workable without hooks: the streaming tick and the batch scheduler interleave on separate streams of one context. With re-decode (2.2), live windows go **through** the batch scheduler and do need a priority field. CR's gate gives a provable bound; MP's loop gives a measured one and reacts only after latency has already slipped. |
| **Recommendation** | Keep MP's escalation order, with three changes. (a) Move the evidence **forward**: spike S6 measures live chunk latency under a saturated batch load with the unmodified crates in Wave 0, so the hook decision is taken at G0 and not discovered at M5. (b) Make "bounded slice" a number in the plan: a batch-class cap chosen so one launch group is ≤ 40 ms while any live session is open, applied by configuration, no hooks needed for scriptrs' `max_batch`/`frames_per_batch` and the Whisper batch class. (c) Use CR's four classes at **admission** (MP has `interactive`/`bulk` and a migration cap; add `backfill` explicitly so the migration and tuning have a guaranteed minimum share). Do not build the global gate unless S6 shows the loop cannot hold the budget. |
| **Owner decision** | No. It is covered by D6 as amended in 2.4. |

### 2.4 Upstream hooks and the fork: wait until M5, or carry a minimal patch now

| | |
|---|---|
| **MP** | D6: accept the floor; fork only if M5 shows live p95 misses. L1-I drafts proposals only. |
| **CR** | A pinned patch queue from the start for a short list of items, each offered upstream first (§5.13). |
| **Evidence** | Two source findings MP and R do not have. (1) **scriptrs sizes its workspace cache as half of the free VRAM at load** (`CACHE_SHARE_DIVISOR = 2`, `src/cuda/model.rs:35,235`, `batcher.rs:115-123`); `batch_size`/`decoder_rows` cap batch shapes but not the number of cached shapes. On an empty 12 GB card that budget is about 5 GB, which breaks MP §3.3's "Parakeet ~3.5 GB" unless load order or a patch bounds it. This is a **correctness** issue for keeping both families resident (MP §3.3), not a performance refinement. (2) **Both crates open device 0 unconditionally** (`scriptrs/src/cuda/model.rs:231`; `speakrs/src/inference/segmentation/cuda.rs:171`), which settles R's "open question" and confirms the per-process design; no patch needed. |
| **Recommendation** | Amend D6: the cache-budget parameter is submitted upstream **now** (it is a few lines and benefits any multi-model user) and, until merged, carried as the single patch of a pinned fork. Everything else in L1-I stays a draft and follows D6 as written. As a no-fork fallback, S7 tests a load order that bounds the cache indirectly (load scriptrs last, after the other models have reserved their memory). |
| **Owner decision** | **Yes (amend D6 → D6a):** permit a one-patch fork for the cache budget if upstream has not merged it by Wave 2. |

### 2.5 Contract: gRPC + protobuf, or HTTP + OpenAPI

| | |
|---|---|
| **MP** | One `.proto`; tonic and grpcio; server-streamed `JobEvent`; result inside the stream (§4). |
| **CR** | HTTP/JSON with OpenAPI generated from Rust types, SSE for events, results by presigned PUT (§6.1). |
| **Evidence** | Both satisfy "contract generated from code". gRPC gives typed streaming and one schema for both sides. CR's concerns are specific and fixable: (a) proto3 **silently ignores unknown fields**, which is exactly the documented diar-native trap (`transcription/CLAUDE.md`, the `device` field an old sidecar ignored while answering 200); (b) gRPC's default 4 MB message limit against a result that is 0.6-2.5 MB at 4.7 h and grows with duration; (c) a new `grpcio` dependency in every Python image. |
| **Recommendation** | **Keep gRPC.** Add: a `contract_version` and a feature list in `Admin.Capacity` that the thin client checks before dispatch and on reconnect (refuse on a major mismatch; never send a field the engine does not advertise); an explicit max message size with the result split across `result_chunk` events above a threshold; a contract test that an older engine build rejects a newer request rather than ignoring part of it. |
| **Owner decision** | No. |

### 2.6 Zero-copy: device waveform buffer and gather kernel first, or front-end kernels first

| | |
|---|---|
| **MP** | Per-job device waveform buffer with an upload event; the first kernel we write is gather/scatter batch assembly (L1-G), which "becomes live once the upstream device-input APIs exist" (§3.4). |
| **CR** | Device PCM arena (s16) plus our own log-mel/fbank kernels reading it; device-input entry points upstream (§5.4). |
| **Evidence** | Source: scriptrs computes log-mel **on CPU threads** (`src/frontend.rs`, `realfft`) and uploads features, not audio; CTranslate2 likewise takes features. So a device waveform buffer has **no ASR consumer at all** until a GPU mel front end exists and the ASR crates accept device features. Only speakrs reads raw audio on the GPU (segmentation input and its filterbank kernels). MP's gather/scatter kernel would therefore merge as code nothing calls, against the repo's no-dead-code rule; CR's mel kernels have the same dependency on upstream. Both designs put the real cost at about 20 ms per audio hour. |
| **Recommendation** | Be explicit that v0.8.0's floor is "host PCM once, in bounded windows; each crate uploads what it needs", and that the binding "audio on the device once" requirement is **conditional on upstream device-input APIs**. Re-scope L1-G so its first kernel is one that ships used: the voiceprint **top-k** kernel (needed by L4-G and by batch matching). Move gather/scatter and the device waveform ring to a conditional lane that starts only when an upstream device-input API is accepted or D6 allows a fork for it. Keep `ot_engine_h2d_bytes_total` so the cost is visible. |
| **Owner decision** | **Yes (new D16):** accept that full device-side zero-copy is a v0.8.x item gated on upstream, with the H2D metric as the interim proof. |

### 2.7 Live diarization: window length and how labels may change

| | |
|---|---|
| **MP** | 5 s rolling window every 0.5 s; every 60 s re-run the full pipeline on a trailing 10 min and remap by Hungarian assignment; a label may change after two consecutive flips (§6.4). |
| **CR** | 10 s window every 0.5 s; numbers never change except by an explicit merge event; a user-confirmed identity pins a centroid (§7.5). |
| **Evidence** | Source: speakrs' `SegmentationModel` has a fixed 10 s window (`window_samples()`), and its changelog says shorter audio is **padded into one window**. Segmentation-3.0 is a 10 s model; diart's 5 s default belongs to the older 5 s pyannote model. A 5 s rolling buffer would be half padding on every call, with unmeasured accuracy. MP's periodic consolidation is a real improvement CR lacks: it is the only mechanism in either design that repairs an early clustering mistake during a long session. |
| **Recommendation** | Use the **10 s** window with MP's 0.5 s tick, MP's **consolidation** and two-flip rule, and CR's **pin** (a confirmed identity is an anchor that consolidation may not relabel). |
| **Owner decision** | No. |

### 2.8 Voiceprint index: engine pulls from Python, or Python pushes to the engine

| | |
|---|---|
| **MP** | The engine calls an internal `GetProfileCentroids(tenant_scope)` on Python at session start, and subscribes to `voiceprint_changes` on Redis pub/sub; re-validates versions every 60 s (§6.5). |
| **CR** | Python pushes snapshots and versioned deltas to the engine; the engine initiates nothing (§7.6). |
| **Evidence** | Pull fits MP's engine registry and lazy per-session loading, and MP already gives the engine a Redis connection. Its exposure: an engine that can ask for **any** tenant scope can enumerate every tenant's voiceprints if it is compromised or buggy. Push keeps the engine free of outbound calls but makes Python track which engines hold which index. |
| **Recommendation** | Keep MP's pull, with two additions from CR: (a) the request carries the **live session token**, and Python derives the scope from the token, never from a parameter; (b) the reply and every delta carry the embedding-model revision, and the engine refuses a set whose revision differs from its own. |
| **Owner decision** | No (security-plan interface). |

### 2.9 What the user sees for a high-confidence live match

| | |
|---|---|
| **MP** | HIGH band: the live view shows the profile name marked "auto-identified, unconfirmed", mirroring the batch policy; MEDIUM: suggestion with a confirm button (§6.5). |
| **CR** | Every band is a suggestion the user accepts or rejects; the engine reports evidence only (§7.6). |
| **Evidence** | The requirement given to CR reads "suggestions need user confirmation". MP's argument is consistency: batch already auto-links at HIGH, and live writes nothing either way. |
| **Recommendation** | Default to MP's display **only where the deployment's batch policy already auto-links**, and make the label visibly provisional; otherwise suggestion-only. That is what MP's policy flag already allows; the edit is to state the default. |
| **Owner decision** | **Yes (new D17):** confirm the default (name shown as unconfirmed at HIGH, or suggestion chip only). |

### 2.10 Media access: engine holds storage credentials, or presigned URLs and a sandboxed decoder

| | |
|---|---|
| **MP** | `source` is `s3{bucket,key}`, a scratch path or a presigned URL; the engine also writes derivatives and live audio to the object store (§3.1, §4.2). Decoder isolation is not specified. |
| **CR** | Presigned URLs only; the engine holds no storage credentials; the ffmpeg child runs with no network, a seccomp allow-list and resource limits (§10.5). |
| **Evidence** | MP's redaction derivative and live multipart append need writes, so credential-free operation is not practical for every call. The decoder parses untrusted uploads in the same container as the GPU process; isolation is a standard control and costs little. |
| **Recommendation** | Keep MP's `source` oneof. Add: the engine's storage identity is **least-privilege** (read originals; write only the derivative and live prefixes), and L1-D gains decoder isolation (no network for the child, CPU-time and address-space limits scaled to duration, a seccomp profile, a size-capped spool for containers that need seeking). |
| **Owner decision** | No (security-plan interface). |

### 2.11 Smaller differences (recommendation only; none needs the owner)

| # | Topic | MP | CR | Recommendation |
|---|---|---|---|---|
| 1 | Centroids on the wire | un-normalised, Python normalises | L2-normalised, flagged | speakrs 0.8.1 `speaker_centroids()` returns the **L2-normalised** mean (changelog). Send that with `normalised = true`; Python's normalisation is idempotent. Avoids recomputing an un-normalised sum |
| 2 | Device PCM format | f32 (230 MB/h) | s16 (115 MB/h) | Moot until 2.6 is unblocked; choose s16 then |
| 3 | Result delivery | in the gRPC stream | presigned PUT | MP's, with chunking (2.5) |
| 4 | Engine ↔ Redis | registry heartbeat, pub/sub | none | MP's; it is needed for the registry |
| 5 | Live archive | MinIO multipart from the engine plus a local `MediaRecorder` backup in the browser | FLAC segments from the engine | MP's; the browser backup is a robustness gain CR lacks. Note S3's 5 MiB minimum part size: at 32 kB/s that is about 160 s per part, not "every ~5 s" |
| 6 | Images | CT2 CUDA libs in every image | separate `-ct2` flavour | Follows 2.1: MP's while CT2 is the only Whisper backend |
| 7 | Migration windows | today's rule: ≤ 5 segments, 10 s windows by repeat/tile | duration-weighted pooling over real spans, with a quality signal | Keep MP's rule for parity; add CR's `intra_cosine` quality signal to `EmbedReply` and S4b (§5) to check tile-to-10 s against native-length embedding |
| 8 | Repository | `engine/` (D1 ruled) | separate repo | D1. One consequence to settle: code we intend to offer to avencera (their crates are Apache-2.0) cannot be AGPL-only. See D18 in §4 |

---

## 3. Coverage gaps

### 3.1 In the master plan: missing or wrong, covered by the clean-room design

"Wrong" means contradicted by upstream source or docs as read; each is fixed by an edit in §4.

| # | Kind | Finding | Evidence | Edits |
|---|---|---|---|---|
| W1 | Wrong | §3.5 says a long file "cannot starve short ones (window-level interleave)". The scriptrs scheduler prepares windows "oldest request first" and has no per-request fairness, so a 4.7 h file submitted first is ahead of every later clip | `scriptrs/src/scheduler.rs` module doc; published mixed-load latencies show clips waiting behind calls | E8, E21, E23, E40, S2 |
| W2 | Missing | scriptrs' cache budget is half of free VRAM at load (2.4) | source | E1, E5, E21, E22, E23, S7 |
| W3 | Wrong | §3.4 treats the device waveform buffer as feeding ASR; scriptrs and CT2 take **features** computed on the CPU, so the buffer and the gather kernel have no ASR consumer (2.6) | `scriptrs/src/frontend.rs` | E6, E19, E20 |
| W4 | Wrong | §6.4's 5 s rolling window against a fixed 10 s segmentation model (2.7) | speakrs `SegmentationModel`, changelog | E13, E31 |
| W5 | Wrong | §4.4 and L1-E require un-normalised centroids; speakrs returns normalised ones (2.11 #1) | speakrs changelog 0.8.1 | E11, E36 |
| W6 | Missing | proto3 unknown-field behaviour and the 4 MB message limit (2.5) | protobuf and gRPC defaults; `transcription/CLAUDE.md` | E10, E16, E34 |
| W7 | Missing | CTranslate2 **in the same process** as cudakit is not a named spike. Risks: two allocators; cudakit's README warns that if another library has already loaded a different cuBLASLt, "a mismatched pair can fail its first GEMM" | cudakit README | E4, S5 |
| W8 | Missing | A CTranslate2 `generate()` call cannot be shortened once started, so MP's AIMD loop cannot protect a live tick from a large Whisper batch already in flight | CT2 API | E7, E32, S6 |
| W9 | Missing | Decoder isolation and least-privilege storage identity (2.10) | — | E15, E35 |
| W10 | Missing | scriptrs ships PTX only (no pinned cubins), so the driver JIT-compiles at every load unless its compute cache persists; this bears on G5's "cold start ≤ 30 s" | `scriptrs/src/cuda/kernels.rs:78-93`; R line 298 notes the JIT but not the consequence | E9, E42 |
| W11 | Missing | Out of the box, live transcription depends on an operator download (2.2) | D3 ruling | E3, E12, E30 |
| W12 | Missing | The D4 ruling's catalog lane is not yet in the lane table; CrisperWhisper as a Whisper weights variant is not in L2-B's scope or L3-D2's dependencies | MP §11 ruling text | E24, E27, E28 |
| W13 | Missing | No check that a **migrated** vector (windows from stored segments) is comparable to an **inline** centroid (masked chunk embeddings), which is what new uploads are matched with | G1/S4 compare engine vs the old sidecar on identical windows only | E29, S4b |
| W14 | Missing | `GetProfileCentroids` is not bound to the session's token (2.8) | — | E17, E33 |
| W15 | Missing | LID routing has a confidence floor but no post-decode safety net: if Parakeet's mean token confidence over the first minutes is low, re-probe and reroute once | — | E26 |
| W16 | Missing | No VRAM "governor" in the sense of one accounting for all three runtimes: MP reserves per model load, but workspace growth inside scriptrs (W2), CT2's caching allocator and speakrs activations are not leased. Evict order should be workspaces before weights | — | E5, E25 |
| W17 | Minor | §6.6 "multipart every ~5 s" conflicts with the 5 MiB minimum part size (2.11 #5) | S3 API | E14 |

### 3.2 In the clean-room design: missing or weaker, covered by the master plan

| # | Finding | Where in MP |
|---|---|---|
| V1 | The bench stack did not measure the shipped pipeline (it ran the PyAnnote fallback), and several phases target GPU 0. CR assumed the tooling was sound | header table, R11, L0-A |
| V2 | A measured 3080 Ti baseline already exists (63-73× end to end, VRAM floor 7,575 MiB, ORT diarization 89×). CR quoted only the audit's "33-36× quick run" | R §2, R §8 |
| V3 | AMI word-level references are already on the NAS (NXT `words.xml`); CR listed them as "to add" | header table |
| V4 | The whole Python side of the embedding cutover: detection, scope through `migration_scope.py`, ordering, review queue, never re-creating erased voiceprints, schema, UI, cleanup surface. CR specified only the engine call | §5 |
| V5 | #1196 phase 2 media redaction as an engine stage | §7 |
| V6 | OpenAI-compatible facade and diar-native-compatible routes (an early measurable win with unchanged contract tests) | §3.2, L1-E, L2-G, D5 |
| V7 | Engine registry in Redis and capacity-aware dispatch | §3.10 |
| V8 | 60 s live consolidation and the two-flip relabel rule; browser-side `MediaRecorder` backup; 30 s checkpoints | §6.2, §6.4, §6.6 |
| V9 | CrisperWhisper and the licence-aware catalog (D4); per-issue dispositions; the 4 GB tier (#511); #1171 stage records | §10, §11 |
| V10 | The gender model's identity (a wav2vec2 classifier on ORT) and a concrete option (ORT-CPU behind a feature). CR left it open | D9 |
| V11 | Lane-level execution detail, gates G0-G6, and the Wave 0 lanes | §8, §9, W0 |
| V12 | CR's capacity estimate for live (8-10 sessions) is for re-decode; MP's 32 streams with the streaming model is the better primary target | §6.1 |

---

## 4. Edit list for the master plan

Numbered so an editor can apply them mechanically. "Add" text is given in full where wording
matters. Edits marked **(owner)** apply only if the named decision is answered as recommended.

### 4.1 Body sections

| # | Section | Change |
|---|---|---|
| E1 | Header "Facts I re-verified" table | Add three rows. (1) "scriptrs workspace cache budget" · `scriptrs/src/cuda/model.rs:35,235`, `batcher.rs:115-123` · "Half of free VRAM at load (`CACHE_SHARE_DIVISOR = 2`); batch flags do not bound it". (2) "Device ordinal" · `scriptrs/src/cuda/model.rs:231`, `speakrs/src/inference/segmentation/cuda.rs:171` · "Both open device 0; one process per card is required, not optional". (3) "scriptrs scheduler order" · `scriptrs/src/scheduler.rs` · "Oldest request first; no priority, no per-request fairness" |
| E2 | §1 item 3, Whisper bullet | Append: "A native Whisper runtime on cudakit is evaluated by spike S11 and, on pass, built as a non-gating track (D14); it does not change v0.8.0's Whisper path." **(owner D14)** |
| E3 | §1 item 4, streaming bullet | Replace with: "streaming ASR: scriptrs `StreamingModel` + Nemotron when the operator has installed it (D3); otherwise, and for languages it does not cover, a **re-decode fallback** on the batch weights (LocalAgreement commit rule, §6.3) at lower capacity (D15)". **(owner D15)** |
| E4 | §3.3 first bullet | Extend the S5 sentence: "Whether scriptrs, speakrs **and CTranslate2** share the primary context in one process and run concurrently (including which cuBLAS/cuBLASLt files are mapped and whether CT2's allocator can be bounded) is spike S5." Keep the two-process fallback |
| E5 | §3.3 residency table and the paragraph under it | Add a row note on the Parakeet line: "requires the scriptrs cache budget to be set (L1-I item 1 / D6a); unpatched, the cache budget is half of free VRAM at load". Add a sentence: "Eviction order under pressure: idle cached workspaces first, then idle evictable weights; never live state or models with work in flight." Change "Spike S7 answers …" to name the load-order variants in §5 |
| E6 | §3.4 "Upload", "Consumers", "Cross-request batching" (4th sub-bullet) and "The zero-copy gap" | Rewrite to state: in v0.8.0 the host holds PCM once in bounded windows and each crate uploads what it consumes (speakrs: audio windows; scriptrs and CT2: features computed on CPU). The device waveform ring, upload event and gather/scatter kernel are **conditional** on an upstream device-input API (lane L1-G2) and on D16. Keep the `ot_engine_h2d_bytes_total` metric and the 230 MB/h figure. **(owner D16)** |
| E7 | §3.5 "Mechanism" item 1 | Add: "While any live session is open, batch classes are capped so one launch group is ≤ 40 ms (value from S6): scriptrs `max_batch`/`frames_per_batch`, the Whisper batch class, speakrs batch. A CTranslate2 `generate` call cannot be shortened once started, so the Whisper cap is applied **before** dispatch, not by the control loop." Change the trigger for item 3 from "in load test M5" to "in spike S6 (G0) or load test M5" |
| E8 | §3.5 "Fairness" | Replace the second sentence with: "The scriptrs scheduler serves the oldest request first, so the engine submits long files as bounded slices and rotates between jobs (L2-A), unless S2 shows short-job latency is acceptable or the upstream priority/fairness proposal (L1-I item 3) lands." Add the admission classes `interactive > bulk > backfill`, with a guaranteed minimum share for `backfill` |
| E9 | §3.10 "AWS" and §3.9 | Add: "The driver's kernel cache (`CUDA_CACHE_PATH`) is kept on the model volume and mirrored with the weights, because scriptrs ships PTX without pinned cubins and is otherwise JIT-compiled on every start." |
| E10 | §4.1 | Add after the proto block: "`Admin.Capacity` returns `contract_version` and a feature list. The thin client checks both before dispatch and on reconnect, refuses a major mismatch, and never sends a field the engine does not advertise (proto3 ignores unknown fields; see the `device`-field incident in `transcription/CLAUDE.md`). Max message size is set explicitly on both sides; a result above the threshold is sent as ordered `result_chunk` events." |
| E11 | §4.4 `native_speaker_embeddings` row | Change "**un-normalised**" to "L2-normalised (speakrs `speaker_centroids()`), with `normalised = true`"; keep "Python normalises, as today" (idempotent) |
| E12 | §6.3 | Add a second engine: "**Fallback: re-decode of the batch weights.** Every hop (Parakeet 320 ms, Whisper 1 s) the trailing window since the last committed word is re-decoded at live priority; words agreed by two consecutive hypotheses are committed (LocalAgreement-2, Macháček et al. 2023); 600 ms of VAD silence commits the rest. Used when the streaming model is not installed and for languages it lacks. Capacity and latency from S6b." Replace the last bullet ("transcript after the session") so it applies only when neither engine covers the language. **(owner D15)** |
| E13 | §6.4 step 1 and §6.1 "Generic speaker label" note | Change "last 5 s" / "5 s rolling window" to "last 10 s (the segmentation model's native window; speakrs pads shorter input)". Add to "Stable numbering": "A user-confirmed identity pins that speaker's centroid; consolidation may not relabel a pinned speaker." |
| E14 | §6.6 first bullet | Change "by multipart every ~5 s" to "by multipart in parts of at least 5 MiB (the S3 minimum; about 160 s of PCM16), with the browser-side recorder as the backup for the unflushed tail" |
| E15 | §3.4 "Decode is on the CPU" bullet | Append: "The ffmpeg child is isolated: no network (the engine fetches and pipes or spools), a seccomp profile, CPU-time and address-space limits scaled to the declared duration. The engine's object-store identity is least-privilege: read originals, write only the derivative and live prefixes." |
| E16 | §4.3 error-mapping table | Add a row: "`FAILED_PRECONDITION` (contract or model revision mismatch) → file ERROR is **not** set; the task retries on another engine and raises an operator alert" |
| E17 | §6.5 "What is stored" and "Load" | Add: "Every snapshot and delta carries the embedding-model revision; the engine refuses a set whose revision differs from its own." Change "requests `GetProfileCentroids(tenant_scope)`" to "requests `GetProfileCentroids` presenting the live session token; Python derives the scope from the token" |
| E18 | §6.5 "What the user sees", HIGH bullet | Add the default explicitly per D17. **(owner D17)** |

### 4.2 Lane table (§9)

| # | Lane | Change |
|---|---|---|
| E19 | **L1-G** (re-scoped) | Scope becomes: kernel toolchain as written, but **first kernel = `cosine_topk`** (batched `Q·Pᵀ` scores → top-k ids and scores) with a host reference and parity tests. Remove "gather/scatter batch assembly". Acceptance unchanged plus "the kernel is called by L4-G; no kernel merges without a caller". |
| E20 | **L1-G2** (new, conditional) | Scope: device waveform ring, upload event, gather/scatter kernel, device-input adapters. Depends on: an accepted upstream device-input API or D6 fork approval; D16. Files: `engine/kernels/`, `engine/crates/ot-engine-gpu/src/{pcm,gather}.rs`. Acceptance: `ot_engine_h2d_bytes_total` ÷ PCM bytes ≤ 1.05 on the ladder (pending wave). Agent: opus / high |
| E21 | **L1-I** | Reorder and extend the proposal list: (1) scriptrs explicit cache budget — **open the PR now** (D6a); (2) device ordinal / `Runtime` injection; (3) scheduler request priority, deadline and per-request fairness; (4) optional gate/step hook; (5) per-window result callback; (6) public Silero scan API; (7) pinned cubins for scriptrs; (8) device-input entry points; (9) speakrs 3080 Ti / A10G recipes from S1. Acceptance adds: each item states whether v0.8.0 works without it |
| E22 | **L1-J** (new, conditional on D6a) | Scope: pinned fork of scriptrs carrying only the cache-budget patch; `engine/upstream/UPSTREAM_PRS.md` listing patch ↔ upstream PR; a CI check that the pin equals an upstream tag plus exactly the listed patches. Depends on: L1-A, L1-I item 1 not merged upstream by Wave 2. Agent: sonnet / medium |
| E23 | **L2-A** | Add to scope: set the scriptrs cache budget from the residency policy (or the S7 load-order workaround); long files submitted as bounded slices rotated across jobs if S2 shows head-of-line blocking. Add to acceptance: unit test that a 4 h job and a 30 s job interleave (fake backend); pending wave: per-file RTF at concurrency 8 ≥ 40% of solo for the shortest ladder file |
| E24 | **L2-B** | Add to scope: **CrisperWhisper** as a Whisper weights variant (its CT2 conversion and its word-normalisation rule) per D4; CTranslate2 allocator bounded and reported to L2-C; batch class capped while live sessions are open (E7). Add to acceptance: golden word fixtures for CrisperWhisper from the v0.7.0 path; the S3 report names whether `ct2rs` exposes `align` or the lane binds it directly |
| E25 | **L2-C** | Rename "GPU executor and VRAM governor". Add to scope: one accounting across cudakit crates and CT2 (weights, workspaces, voiceprint indexes); eviction order workspaces → evictable weights; on allocation failure shrink the shape cap, evict, retry the unit once. Remove "device waveform buffers with one H2D per engine per job" (moved to L1-G2); keep the H2D metric. Add acceptance: unit tests for eviction order and the single retry; pending wave: mixed 30-minute run with no OOM and VRAM back at the floor |
| E26 | **L2-K** | Add to scope: Parakeet chosen only when the top language is in its set **and** LID probability ≥ `lid.min_confidence`; post-decode safety net (low mean token confidence over the first two minutes → re-probe → reroute once, reason `lid_recheck`); request field `on_unsupported = reroute|fail`. Add unit cases for each |
| E27 | **L2-L** (new; required by the D4 ruling) | Scope: licence-aware model catalog: licence, commercial-use flag, VRAM, languages, word-timestamp grid and "Recommended" per task as data in `services/asr/catalog.py`; deployment-profile filter (self-hosted: all compatible; hosted: commercially usable only); operator-side download flow for restricted models with the licence shown at selection; admin UI badge; 12 locales. Depends on: L2-H. Acceptance: a hosted-profile test fails if a non-commercial model is offered (red first); catalog drives API and UI; `npm run check:i18n`. Agent: sonnet / medium |
| E28 | **L3-D2** | Add dependency "L2-B CrisperWhisper variant green" and the acceptance line "CrisperWhisper still selectable on a self-hosted profile after deletion" |
| E29 | **LE-B** and gate **GE** | Add: `EmbedReply` carries a per-item quality value (mean pairwise cosine of the windows used); the migration routes low-quality items to review instead of averaging them in. GE adds: "migrated vector vs the inline centroid of the same speaker and file: cosine ≥ the value fixed by S4b" |
| E30 | **L4-B** → split | **L4-B1** = current L4-B (streaming model). **L4-B2** (new, **owner D15**) = re-decode fallback: trailing-window policy, LocalAgreement-2 commit, VAD endpointing, live priority into the batch scheduler (needs L1-I item 3 or the slice rotation of L2-A). Depends on: L4-A, L2-A, L2-B, S6b. Acceptance: unit — a committed word never changes (property test); pending wave — fallback latency rows of G4 |
| E31 | **L4-C** | Change "5 s" to "10 s" window; add the pin rule and its unit test (a pinned speaker is never relabelled) |
| E32 | **L4-D** | Add to scope: live-open batch-class caps (E7), including the Whisper cap before dispatch. Add simulation test: with a live session open, no dispatched batch unit exceeds the cap |
| E33 | **L4-H** | Add to acceptance: "`GetProfileCentroids` without a valid live session token, or with a token for another user, is refused (red first)" |
| E34 | **L1-B** | Add to scope and acceptance: `contract_version` + feature list; explicit max message size; `result_chunk`; a test that the client refuses a major mismatch |
| E35 | **L1-D** | Add to scope: decoder isolation and the streamed-or-spooled fetch (E15). Add to acceptance: the child cannot open a socket (test); a decode exceeding its CPU limit fails only its own job |
| E36 | **L1-E** | Change "centroids in `SPEAKER_XX` order un-normalised" to "… L2-normalised with `normalised = true`"; add "Embed compares tile-to-10 s with native-length input per S4b and uses the one that matches inline centroids" |
| E37 | **L0-D / L0-E** rows and **M0** | Add the amended and new spikes of §5 to their scopes (S4b, S5 with CT2, S6 contention, S6b, S7 load order and cycles, S2 fairness, S8 isolation, S11 if D14) |
| E38 | Lane-count line | Update: W1 9 → 11 (L1-G2 conditional, L1-J conditional), W2 11 → 12 (L2-L), W4 8 → 9 (L4-B split). Total **56 lanes** (4 conditional: L1-G2, L1-J, L2-J, L4-B2) and 2 measurement sessions; plus spike lane L0-H if D14, and the native-Whisper track if S11 passes |

### 4.3 Gates, decisions, risks

| # | Section | Change |
|---|---|---|
| E39 | §8.2 G0 | Add: "S6 states whether the live budget holds under saturated batch load with unmodified crates (decides L1-I items 3-4 now, not at M5). S7 states the scriptrs cache finding and the chosen bound. S11 has a go/no-go (if D14)." Change "Owner decisions D1–D3 are answered" to "D1–D4 are ruled; D6a and D14–D18 are answered" |
| E40 | §8.2 G2 | Add to "Both families": "per-file RTF of the shortest ladder file at concurrency 8 ≥ 40% of its solo value (fairness; v0.7.0 falls to about 13% on the A6000)". Add: "an older engine build rejects a request carrying a newer field (contract test)" |
| E41 | §8.2 G4 | Add rows for the fallback engine if D15: partial p50/p95 and finalisation p50/p95 at 1, 4 and 8 sessions, values fixed by S6b. Add: "no batch launch group exceeds the live-open cap" |
| E42 | §8.2 G5 | Add: "VRAM returns to the floor after 50 load/evict cycles of each evictable model" and "cold start measured with and without a warm kernel cache" |
| E43 | §11 table | Amend **D6** to **D6a** as in 2.4. Add **D14** (S11 spike and non-gating native-Whisper track), **D15** (re-decode fallback so live works without the operator download), **D16** (device-side zero-copy is v0.8.x, gated on upstream), **D17** (default display of a HIGH live match), **D18** (source licence of `engine/` code intended for upstream: recommend Apache-2.0 for `engine/kernels/` and any patch offered to avencera, AGPL-3.0 for the rest) |
| E44 | §12 | Add risks: "scriptrs cache budget takes half the card (R18; High without the patch / High; D6a, S7)"; "CTranslate2 and cudakit in one process (R19; Medium / High; S5; fallback two processes per card)"; "Whisper batch unit cannot be pre-empted (R20; Medium / Medium; live-open cap, S6)"; "head-of-line blocking in the scriptrs scheduler (R21; Medium / Medium; L2-A slices, S2)". Amend R6's trigger to "S6 red at G0, or G4/G5 live p95 red" |
| E45 | §13 "Docs before hand-rolling" row | Add the citations used here: scriptrs `scheduler.rs` and `cuda/model.rs`, cudakit README (library pairing), Macháček et al. 2023 |

**Edit count: 45** (E1–E45): 18 body, 20 lane-table, 7 gates/decisions/risks. Some are
conditional on owner answers (E2, E3, E6, E12, E18, E20, E22, E30) — eight in all.

---

## 5. Revised Wave 0 spike list

S1–S10 stay. Amendments and additions below; each names the decision it feeds. Nothing here
changes the lanes' rule that spikes are built without a GPU and run only by the coordinator in M0.

| Spike | Change | What it adds | Decides |
|---|---|---|---|
| **S1** | amend | Record 3080 Ti diarization RT and VRAM as the numbers that **replace** every figure scaled from the 4090/5090/A10 in MP §3.3, R §8 and CR §9.3; ship the tune file | G1 target; residency |
| **S2** | amend | (a) Before loading, record free VRAM; after a sweep over ≥ 6 window shapes, record VRAM: confirms the half-of-free cache and its growth. (b) **Fairness run:** submit the 4.7 h file, then 20 clips of 30 s; report clip latency p50/p95 against clips alone. (c) Timing variant: snap word boundaries to S1's segmentation speech edges within ± 80 ms; report whether the median improves. (d) 3080 Ti long-form and scheduler RT replace the scaled 5090 numbers | D6a; L2-A slices; G2 Parakeet timing bound |
| **S3** | amend | State whether `ct2rs` exposes CTranslate2's `align` (the C++ `WhisperReplica` has it) or the lane must bind it; load a CrisperWhisper CT2 model and report word output | L2-B scope; D4 follow-through |
| **S4** | amend → **S4b** | (a) Tile-to-10 s vs native-length embedding on the same windows. (b) For AMI test-16: vector from stored-segment windows (migration rule) vs the inline `speaker_centroids()` of the same speaker and file; report the cosine distribution | L1-E Embed rule; GE gate value |
| **S5** | amend | Add CTranslate2 to the same process: load order both ways; confirm one context; check which cuBLAS/cuBLASLt files are mapped (cudakit warns about mismatched pairs); bound CT2's allocator; 20-minute mixed run | One process or two; image libs |
| **S6** | amend | **Contention:** 32 streaming sessions while (i) the scriptrs batch scheduler is saturated at its default and at capped batch classes, (ii) a CTranslate2 `generate` runs at batch 4, 8, 16. Report live chunk p50/p95/p99 and the largest batch class that keeps p95 ≤ 150 ms | The live-open cap (E7); whether hooks are needed at all (D6); R6, R20 |
| **S6b** | **new** (if D15) | Re-decode prototype on unmodified scriptrs: 1, 4, 8 sessions replayed in real time, 320 ms hop, LocalAgreement-2; partial and final latency, GPU duty per session, WER against the offline result. Same for Whisper turbo through ct2rs at a 1 s hop, 1 and 4 sessions | D15; L4-B2 targets and capacity |
| **S7** | amend | Three load orders (Parakeet first, last, and with the cache patch); VRAM after each load, peak in a 30-minute mixed run, and after 50 load/evict cycles of the evictable family; with large-v3 instead of turbo | §3.3 residency; D6a; G5 cycle gate |
| **S8** | amend | Add the isolated child (no network, seccomp, limits) and compare with the plain child; piped stdin vs spooled file; an MP4 with its index at the end | L1-D design; CPU ceiling |
| **S9** | amend | LID: probe count (1 vs 3 windows) and the probability threshold that gives zero wrong routes to Parakeet on the non-European fixtures; int8 speakrs-CPU diarization speed as already planned | L2-K thresholds |
| **S10** | amend | Report FP16 vs FP32 index storage: maximum cosine difference and whether any band decision changes | L4-G storage format |
| **S11** | **new** (if D14), 3 weeks, opus / high, separate lane **L0-H** | Native Whisper vertical slice: turbo log-mel + encoder + greedy decoder in FP32 on cudakit, with at least one device kernel written in cuda-oxide and built through `cudakit-build`. Measures token agreement with `openai/whisper` on fixtures, encoder time per 30 s window against CTranslate2 on the 3080 Ti, and the effort spent | D14 go/no-go. **Pass** = token-exact greedy on the fixture set **and** encoder ≥ CTranslate2 speed **and** the kernel toolchain worked without a fork of cuda-oxide. **Fail** on any → the native track is closed for v0.8.x and L1-G falls back to CUDA C compiled offline if the toolchain was the cause |

**Go/no-go table additions for L0-G** (W0 §9):

| Question | Spike | Outcome | Consumed by |
|---|---|---|---|
| Is the scriptrs cache bounded without a patch (load order)? | S2, S7 | yes / needs D6a | L1-J, L2-A, §3.3 |
| Does a long file block short ones in the unmodified scheduler? | S2 | latency ratio | L2-A slices, L1-I item 3 |
| Do CTranslate2 and cudakit coexist in one process? | S5 | yes / two processes | L2-C, R19 |
| Largest batch class that holds the live budget, per engine | S6 | values | E7 cap, L4-D |
| Are upstream scheduler hooks needed for v0.8.0? | S6 | yes / no | D6, L1-I items 3-4 |
| Re-decode fallback capacity and latency | S6b | values | D15, L4-B2, G4 rows |
| Migrated vs inline vector comparability | S4b | cosine distribution | GE, L1-E |
| Native Whisper | S11 | go / no-go | D14 |

---

## 6. Owner decisions arising from this reconciliation

**Owner rulings 2026-12-04 (binding; the editor applies them in place of the table's recommendations):**
- **D14, Whisper:** the target is **native Rust only**. To get a working pipeline and a baseline to build on, start with the CTranslate2 (C++) bridge inside the engine. Native Rust Whisper is built afterwards on the speakrs/cudakit blueprint and **replaces the bridge once it reaches parity**. Treat native Whisper as a committed track, not an optional one. The S11 spike is its first milestone. The bridge is a stepping stone and must not become a permanent dependency.
- **D15, live engines:** live transcription supports **several engines, chosen by the user**:
  - Whisper / faster-whisper through windowed re-decode, using the batch weights.
  - Parakeet.
  - The NVIDIA streaming model, which is very good and is the recommended pick where installed.

  Live works out of the box with the open models.

  The NVIDIA licence is accepted during **initial setup, in the model download / setup step** (setup script, installer and the first-run model download flow), not only as an in-app click-through. Record the acceptance: who, when, licence version. The in-app catalog reflects it.
- **D6a, scriptrs fork:** yes. Send the cache-budget fix upstream now, and carry a one-patch pinned fork if it isn't merged by Wave 2.
- **D17, high-confidence live match:** follow the existing batch policy. Show the name, marked unconfirmed, only where the deployment already auto-links high-confidence voiceprint matches. Otherwise show a suggestion chip.
- **D16, D18:** not yet ruled. Keep the recommendations and leave them listed as open.

| # | Question | Recommendation |
|---|---|---|
| **D6a** | Carry a one-patch fork of scriptrs for the cache budget if upstream has not merged it by Wave 2? | Yes. Co-residency of both ASR families depends on it (or on the S7 load-order workaround) |
| **D14** | Run the 3-week native-Whisper spike (S11) and, on pass, a non-gating native track? | Yes to the spike; decide the track on its result |
| **D15** | Should live transcription work without the operator-downloaded streaming model, through re-decoding the batch weights, at lower capacity? | Yes, as the fallback tier; streaming stays primary |
| **D16** | Accept device-side zero-copy as a v0.8.x item gated on upstream APIs, with the H2D metric as the v0.8.0 evidence? | Yes |
| **D17** | Default display of a HIGH-confidence live match: name shown as "unconfirmed", or suggestion chip only? | Name shown only where the deployment's batch policy already auto-links; otherwise suggestion only |
| **D18** | Source licence for `engine/` code we intend to offer upstream | Apache-2.0 for `engine/kernels/` and upstream-bound patches; AGPL-3.0 for the rest |
