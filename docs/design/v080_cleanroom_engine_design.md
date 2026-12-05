# v0.8.0 clean-room design: Rust-native GPU media engine

Status: design only, 2026-12-04. Nothing was built, run, benchmarked or committed for this
document. It is an independent ("clean-room") design: it was written without reading the
parallel `v080_research_*` / `v080_opt_*` documents, so the two can be compared.

Inputs read:

- This repo: root `CLAUDE.md`, `backend/app/transcription/CLAUDE.md`, `backend/app/tasks/CLAUDE.md`,
  `docs/design/v080_backend_hot_path_audit.md` (the factual audit of v0.7.0),
  `backend/app/transcription/engine/job.py`, `backend/app/core/embedding_models.py`.
- `/mnt/nvm/repos/diar-native` (the current Rust sidecar), including `docs/ASR_TRITON_NOTES.md`.
- avencera source, cloned and read at these commits: `speakrs` `f359ab1` (0.8.1), `scriptrs`
  `859cea0` (0.5.1), `dialogrs` `973829f` (0.1.1), `cudakit` `ba44686` (0.3.0), `hf-fetch` `28819e2`.
- Official docs and model cards listed in §16.

Every number in this document carries one of three labels:

- **[M]** measured in this repo or diar-native (source file named);
- **[P]** published by an upstream project or vendor (URL in §16), not reproduced here;
- **[E]** an estimate derived in this document, with the derivation shown. Every [E] has an
  experiment in §13 that replaces it with a measurement.

---

## 0. Summary

**Recommendation.** Build one Rust service, the *OpenTranscribe Media Engine* (`ot-engine`), that
runs as **one process per GPU** and owns everything from "media object exists" to "final
speaker-attributed words plus voiceprint centroids". It is built on avencera's `cudakit`
(driver-only CUDA host stack), `speakrs` (pyannote community-1 diarization and WeSpeaker
embeddings on its own GPU kernels) and `scriptrs` (Parakeet TDT on its own GPU kernels). We add
what they do not have: a native **Whisper** runtime on the same kernel toolchain, GPU front-end
kernels that read audio already on the device, one **priority GPU scheduler** and one **VRAM
governor** shared by every model, a **live** path (browser audio, online diarization, GPU-resident
voiceprint index), and the job API the Python app talks to.

The five design choices that matter most:

1. **One process per GPU, one CUDA context, one scheduler.** All models share the device's
   primary context; every GPU launch passes through one gate with four priority classes
   (live, interactive, batch, backfill) and a bounded work quantum, so live latency is bounded by
   one batch quantum.
2. **Two first-class ASR families behind one trait, routed by language.** Parakeet TDT v3
   (25 European languages, fastest) and Whisper (100+ languages, translation). The user picks a
   family per request or `auto`; a language-ID step never lets Parakeet run on a language it does
   not know. Both stay resident on a 12 GB card (Whisper turbo); large-v3 uses a load/evict policy.
3. **Whisper is written natively on cudakit, with CTranslate2 as the stepping stone.** No Rust
   GPU Whisper with cross-request batching and word timestamps exists. A CTranslate2 bridge gives
   v0.7.0-identical Whisper output early and stays as the CPU tier and the parity reference; the
   native runtime replaces it on GPU once it passes the same gates.
4. **The engine is stateless about users.** Tenancy, privacy gates, consent, DB writes and
   OpenSearch stay in Python. The engine receives presigned URLs, option snapshots and
   pre-filtered voiceprint sets, and returns a superset of today's `RawInferenceResult`.
5. **Live reuses the batch weights.** Live transcription is windowed re-decoding of the same
   Parakeet/Whisper weights at live priority (LocalAgreement commit policy); live diarization is
   the same segmentation and embedding models run online; identification is one GEMM against a
   device-resident index. A cache-aware streaming model is an optional extra, not the default.

An optional **lightweight tier** (Whisper small/base on the same runtimes, CPU through the
CTranslate2 bridge, speakrs' CPU backend for diarization) covers small GPUs and CPU-only hosts
without a third runtime (§3.3).

Riskiest unknowns (ranked in §13): native Whisper parity and effort; Parakeet word-timing
accuracy on our data; whether the upstream crates accept the scheduler/memory hooks we need (or we
carry a fork); real 12 GB memory behaviour with three models resident; live latency under batch
load on the 3080 Ti.

---

## 1. Problem framing

### 1.1 What is being replaced

The audit (`v080_backend_hot_path_audit.md`) describes v0.7.0. The facts this design is built on:

| Fact | Source |
|---|---|
| Per-file latency is max(ASR, diarization); ASR is CPU-serialised around the GPU (Silero VAD and log-mel in numpy, a Python dict per word) | audit §0, §7.1 [M] |
| No cross-file batching: aggregate RTF stays ~39-46x from concurrency 1 to 16 on an A6000, per-file RTF falls from 39x to 5x | audit §2 [M] |
| On the 12 GB card automatic concurrency is 1; a quick run measured ~33-36x aggregate | audit §2 caveats [M] |
| Each file is decoded whole into RAM several times in several processes (worker, sidecar, embedding stage, waveform) | audit §7.3 [M] |
| Two CUDA processes share the card: the worker (CTranslate2, 1090 MB resident + 1198 MB decode at batch 8) and the sidecar (2248 MiB ORT arena) | `vram_budget.py`, `transcription/CLAUDE.md` [M] |
| Word timestamps come from faster-whisper's cross-attention DTW; measured 40 ms median start error (10 ms after removing a constant +40 ms bias) on a hand-labelled clip | diar-native `docs/ASR_TRITON_NOTES.md` [M] |
| Nothing streams: browser recording is record-then-upload; `/ws` carries notifications only | audit §11 [M] |
| Voiceprints exist in two generations: `speakers_v3` (512-d, pyannote/embedding) and `speakers_v4` (256-d, WeSpeaker) | `core/embedding_models.py` [M] |
| The sidecar has no queue bound, no timings in the response, no cancellation, no device index | audit §5.8 [M] |

### 1.2 Goals (owner-set, binding)

G1. Rust end to end for the media hot path: ingest, decode/resample, VAD, ASR with word-level
timestamps, diarization, speaker embeddings, matching against enrolled voiceprints,
post-processing. Python keeps API, auth, DB, search, LLM.

G2. Fully async and pipelined; many concurrent requests; one copy of each model's weights per
GPU; cross-request dynamic batching; audio on the device once and features/embeddings kept in
device memory between stages; backpressure; cancellation; crash recovery; metrics, traces and
per-stage timing.

G3. Live transcription, live diarization with stable generic speaker numbers, and live
identification against enrolled profiles, from the same engine and the same weights, with
priority scheduling so batch work only fills spare capacity.

G4. Both local ASR families selectable per request: Whisper (100+ languages, translation) and
Parakeet (faster). Plus an optional lightweight tier for small systems. All offline, all with
word-level timestamps.

G5. Reuse avencera's Apache-2.0 crates; write our own kernels where they have none, using
theirs as the blueprint.

G6. Only the pyannote community-1 embedding model; v3 and v4 voiceprints are re-embedded by an
upgrade migration.

G7. Excellent on an RTX 3080 Ti 12 GB (sm_86), then horizontal scale on AWS.

G8. Production quality: Rust practice, supply chain, containers, API security, SLOs, and proof
against v0.7.0 on AMI/ICSI and the 0.5-4.7 h ladder.

### 1.3 Non-goals for v0.8.0

- The engine does not write Postgres or OpenSearch and does not evaluate tenancy, legal or
  privacy rules (audit §6.1; those rules are tested in Python today).
- No training or fine-tuning. No LLM features. No text embeddings for search.
- No Apple/CoreML or AMD backend in the server engine (upstream has them; our containers are Linux).
- No browser-side inference (the model runs in the engine; §7.9 records why).

### 1.4 Design principles

1. **One owner per resource.** One process owns a GPU; one scheduler orders its work; one
   governor accounts its memory. v0.7.0's failures (unbounded sidecar queue, co-resident models
   by accident, duplicated decodes) all come from two owners of one resource.
2. **Policy in Python, mechanism in Rust.** Anything that needs a user, an organisation or a
   consent record stays in the app and reaches the engine as plain data.
3. **Bounded everything.** Every queue has a capacity and a refusal (`429`/`503` with
   `Retry-After`); every wait has a deadline; every GPU work unit has a maximum duration.
4. **Compare by tolerance, never by bytes.** CUDA is not bit-stable with itself
   (`transcription/CLAUDE.md`, 2.86e-04 between two identical CUDA runs [M]). Tests use cosine,
   one-frame tolerance and task metrics.
5. **Upstream first.** Every change to an avencera crate is offered upstream; a fork is a
   pinned, documented patch queue with a target size of zero.

---

## 2. What the avencera stack provides (studied at the commits above)

### 2.1 What exists

| Crate | What it is | Evidence |
|---|---|---|
| `cudakit` 0.3 | CUDA host stack that loads only `libcuda` at run time (no toolkit to build, no `libcudart`); `Gpu` = primary context + one stream; `Runtime<K>` = `Gpu` + kernel-module cache; `DeviceTensor`; cuBLAS `Sgemm`, cuBLASLt `MatmulPlan` (FP32/TF32/FP16/BF16, fused bias/ReLU/GELU, tunable algorithm); CUDA graph capture; deterministic cuDNN conv planner; per-consumer library policy (`DriverOnly` or `Allowed`) | `cudakit/README.md`, `docs/design.md` |
| `cudakit-build` | Offline kernel toolchain: builds Rust device kernels written with NVlabs **cuda-oxide** to PTX, pins exact-architecture cubins with `ptxas`, generates per-tier artifact crates, checks committed artifacts | same |
| `speakrs` 0.8.1 | Full pyannote community-1 pipeline: segmentation-3.0, powerset decode, overlap-add, WeSpeaker ResNet34 embeddings, PLDA, AHC + VBx, exclusive segments, speaker centroids. Native CUDA kernels for filterbank, SincNet, tiled LSTM, ResNet trunk (TF32, FP16, Winograd variants) per tier `sm75/sm80/sm120`; **exact `sm_86` cubins are shipped** (`crates/speakrs-ptx-sm80/ptx/*.sm_86.cubin`). Native CPU backend. Public low-level models: `inference::{SegmentationModel, EmbeddingModel}` with `embed`, `embed_masked`, `embed_batch`; `run_inference_only` + `finish_post_inference` split GPU inference from CPU clustering | `speakrs/README.md`, `docs/cuda.md`, `src/pipeline.rs`, `src/inference/embedding.rs` |
| `scriptrs` 0.5.1 | Parakeet TDT 0.6B v2 (English) and v3 (25 European languages) on native CUDA kernels (FastConformer encoder, TDT decoder), FP16 GEMMs by default; long-form with 30 s windows / 8 s overlap; native Silero VAD v5+v6 fusion on CPU; **`TranscriptionScheduler`**: cross-request batching with length buckets, a decoder lane whose rows refill between steps, bounded admission (`try_submit` → `SchedulerFull`), drop-to-cancel; **`StreamingModel`**: cache-aware Nemotron streaming models batched across live streams, per-stream state on the GPU; token-level timestamps and confidences | `scriptrs/README.md`, `src/scheduler.rs`, `src/cuda/batcher.rs`, `src/streaming.rs`, `src/types.rs` |
| `dialogrs` 0.1.1 | 1.3 k lines gluing the two: words from SentencePiece tokens (`src/words.rs`), word↔turn attribution with a jitter rule (`src/attribution.rs`), speaker centroids | `dialogrs/src` |
| `hf-fetch` | Small blocking Hugging Face downloader, rustls, pinned revisions, Python-compatible cache | `hf-fetch/README.md` |

Published performance [P]:

- speakrs `cuda`: 7.0% DER on VoxConverse dev at 1912x real time on an RTX 4090 (pyannote
  community-1 on the same class of GPU: 7.2% at 32x); AMI IHM 17.0%, ICSI 33.3% (collar 0, overlap
  scored). On a 10-file subset including start-up: T4 294x, **A10 432x**, L4 310x, RTX 4090 1453x.
- scriptrs Parakeet v3, RTX 5090: 1534x single utterance, 5451x through the scheduler on
  LibriSpeech; long-form Earnings-21 at 4011x with 8.24% WER (WhisperX large-v3: 9.7% at 186x);
  AMI headset mix 21.5% vs 23.8%; scheduler p50/p95 latency 25/38 ms at 8 concurrent clients.
- scriptrs streaming (Nemotron EN, 160 ms chunks, RTX 5090): 64 streams at 1573x total, p99 9.1 ms
  per chunk; each stream holds about 15 MB of device cache.
- dialogrs end to end (ASR + diarization, six English sets, RTX 5090): 1355x at 20.7% WER /
  28.0% cpWER / 21.9% DER, against WhisperX large-v3 + community-1 at 77x and 23.1% / 30.5% / 21.8%.

None of these was measured on a 3080 Ti. §9 makes that the first experiment.

### 2.2 What is missing or does not fit (gap list)

Each gap is a fact read in the source, and each has an owner in §5.

| # | Gap | Evidence | Consequence |
|---|---|---|---|
| X1 | **No Whisper.** scriptrs is Parakeet/Nemotron only; no CPU backend for ASR either | `scriptrs/src/lib.rs`, README "What it does not do yet" | We write the Whisper runtime (§5.7) |
| X2 | **Device ordinal is hard-coded to 0** in both crates | `scriptrs/src/cuda/model.rs:231`, `streaming.rs:146`; `speakrs/src/inference/segmentation/cuda.rs:171`, `embedding/cuda.rs:649` | One process per GPU, pinned by `CUDA_VISIBLE_DEVICES` (§4.1). This is also the right isolation boundary |
| X3 | **scriptrs sizes its workspace cache as half of the free VRAM at load** (`CACHE_SHARE_DIVISOR = 2`); the "about 7 GB peak" on a 5090 is this cache | `scriptrs/src/cuda/model.rs:35,235`, `batcher.rs:115-123` | Must become an explicit budget before a second model can share the card (patch S1) |
| X4 | **No priority and no external gate** in the scriptrs scheduler (oldest request first) or in the speakrs pipeline (a file runs to completion) | `scriptrs/src/scheduler.rs`, `speakrs/src/pipeline/concurrent.rs` | Live cannot pre-empt batch without patches S2/S3/P1 |
| X5 | **Audio enters as host `&[f32]`; features are computed per crate.** scriptrs computes log-mel on CPU threads (`realfft`) and uploads; speakrs uploads each window and computes the filterbank on the GPU | `scriptrs/src/frontend.rs`, `speakrs/src/inference/embedding.rs` | "Audio on the device once" needs device-input entry points and our own mel kernel (§5.4) |
| X6 | **`clone_shared` in CUDA mode loads a second copy of the weights** | speakrs `CHANGELOG.md` 0.6.0 | We hold exactly one pipeline per GPU and batch into it |
| X7 | **speakrs has no cancellation, no speaker-count hints, no online mode** | `src/pipeline/*.rs` (no cancel/deadline symbols; no `num_speakers` config) | Cancellation via gate (P1); hints stay unsupported as today; online diarizer is ours on their public models (§7.5) |
| X8 | **scriptrs ships PTX only, no pinned cubins** (`cubins: &[]`), so the driver JIT-compiles at load | `scriptrs/src/cuda/kernels.rs:78-93`, `src/cuda/ptx/` | Cold start pays a JIT unless the driver's compute cache is on a persistent volume (§10.4) |
| X9 | **Parakeet has no vocabulary boosting, no translation, no out-of-set language detection** | scriptrs API; model card | Capability flags in the catalogue; language-ID routing (§5.6) |
| X10 | **scriptrs needs cuBLAS/cuBLASLt** (`cudakit/libraries`); speakrs GPU-specific builds are driver-only | `scriptrs/Cargo.toml`, speakrs `docs/cuda.md` | Runtime image carries cuBLAS (about 0.8 GB [P]) but not cuDNN or the CUDA runtime |
| X11 | **No 3080 Ti recipe.** Built-in tuned recipes exist for T4, A100, RTX 4060 Ti, 4090, 5060 Ti, 5090; other devices get class defaults or a user tune file | speakrs `docs/cuda.md` | Run the tuner on the 3080 Ti, ship the tune file, offer the recipe upstream |
| X12 | **Kernel toolchain is young.** cuda-oxide describes itself as "an early-stage research project. Expect bugs, incomplete features, and API breakage" | NVlabs/cuda-oxide README | Kernels are compiled offline and committed as PTX/cubin artifacts, so the toolchain is a build-time risk only (§10.2) |
| X13 | **APIs are moving.** scriptrs: "the public API is still moving"; dialogrs: "Work in progress"; single maintainer | READMEs | Pin exact versions; keep the adapter crates thin; fork policy in §10.3 |

---

## 3. Options considered

### 3.1 Whole-stack options

Scores are 1 (poor) to 5 (excellent). Weights reflect the owner's requirements.

| Criterion (weight) | A. Keep Python, apply quick wins | B. Triton + TensorRT/ONNX | C. Rust shell over CTranslate2 + ORT (grow diar-native) | **D. Rust engine on cudakit/speakrs/scriptrs + own Whisper kernels** | E. whisper.cpp / sherpa-onnx core, Rust shell | F. candle / burn |
|---|---|---|---|---|---|---|
| Throughput and cross-request batching (5) | 1 | 4 | 3 | **5** | 2 | 2 |
| Word-timestamp quality (5) | 4 | 2 | 4 | **4** | 3 | 2 |
| Live on the same weights, priority scheduling (4) | 1 | 3 | 2 | **5** | 2 | 2 |
| Fit on 12 GB with everything resident (4) | 2 | 3 | 3 | **5** | 3 | 3 |
| Rust-native, one toolchain, small image (4) | 1 | 1 | 3 | **5** | 2 | 4 |
| Licence fit for an AGPL project (3) | 5 | 2 | 5 | **5** | 5 | 5 |
| 100+ languages and translation (3) | 5 | 3 | 5 | **4** | 4 | 3 |
| Delivery risk (4) | 5 | 2 | 4 | **2** | 3 | 2 |
| Operational footprint, cold start (2) | 2 | 1 | 3 | **5** | 4 | 4 |
| **Weighted total (max 170)** | 95 | 83 | 119 | **150** | 100 | 96 |

Why each scores as it does:

- **A. Quick wins only.** The audit's Q1-Q8 are worth doing for the baseline, but they do not
  change the structure: no batching across files, Python on the critical path, two CUDA processes.
  The owner has ruled this out as the destination.
- **B. Triton + TensorRT.** Triton's dynamic batcher has exactly the right vocabulary (priority
  levels, queue policy, max queue delay; sequence batcher for stateful models) and is the model
  for our scheduler. But: TensorRT is proprietary (NVIDIA SLA), which sits badly in an AGPL
  distribution; engines are built per GPU and per TensorRT version, a multi-minute step on a
  homelab; an autoregressive decoder with a KV cache is awkward outside TensorRT-LLM; none of the
  Triton/TRT Whisper recipes produce faster-whisper-grade word timestamps (diar-native
  `ASR_TRITON_NOTES.md` reached the same finding and kept CTranslate2); orchestration would be
  C++/Python; the image is multi-GB.
- **C. Rust shell over CTranslate2 + ONNX Runtime.** Lowest risk and it reproduces v0.7.0's
  output exactly. But the diarization half would stay on the ORT path speakrs has already
  abandoned (ORT arena 2.2 GB [M], 184x on an A6000 [M] against 1900x-class native kernels on a
  4090 [P]); CTranslate2's unit of GPU work is a whole `generate()` call for a batch of 30 s
  windows (seconds, not milliseconds), so live cannot pre-empt it; there is no continuous decoder
  batching; two runtimes with two allocators share the card. C is kept as a **component** of D
  (the Whisper stepping stone and CPU tier), not as the architecture.
- **D. Recommended.** The kernels for diarization, embeddings, Parakeet and streaming already
  exist, are Apache-2.0, and publish accuracy parity with their reference implementations. One
  host stack means one context, one allocator story, driver-only images. The cost is the Whisper
  runtime and the scheduler/memory hooks, and dependence on a young single-maintainer ecosystem.
- **E. whisper.cpp / sherpa-onnx.** whisper.cpp (MIT) has no cross-request batching and its
  DTW token timestamps are an optional, less-proven path; sherpa-onnx (Apache-2.0) is ORT-based
  with the same arena and batching limits as C. Both remain candidates for the lightweight tier
  (§3.3), not the core.
- **F. candle / burn / ort.** Pure-Rust frameworks with generic CUDA backends. candle ships a
  Whisper example but with no batching scheduler and well below CTranslate2 speed; a generic
  tensor framework cannot do what speakrs measured its own kernels doing (1.4-2.0x over
  cuDNN/cuBLAS on the layers that matter [P]). Choosing F means writing the scheduler anyway and
  giving up the existing kernels.

**Decision: D, with C's CTranslate2 bridge as a bounded component.**

### 3.2 ASR family options

| | Whisper large-v3-turbo | Whisper large-v3 | Parakeet TDT 0.6B v3 |
|---|---|---|---|
| Licence | MIT | MIT | CC-BY-4.0 |
| Languages | 99, no translation | 99 + translate to English | 25 European, auto-select inside the set |
| Parameters | 809 M | 1550 M | 600 M |
| Word timing | cross-attention DTW, 20 ms grid; 40 ms median start error, 10 ms bias-corrected [M] | same method | TDT frame grid, 80 ms; 110 ms median raw, 50 ms bias-corrected (v2 through NeMo) [M]; 80/77 ms mean vs a forced aligner [P, Desert Ant Voz] |
| Accuracy | 7.00% on six Open ASR sets as reported by a third party [P, Desert Ant] | 9.7% WER Earnings-21, 23.8% AMI headset (through WhisperX) [P] | 8.2% Earnings-21, 21.5% AMI headset [P]; 6.34% Open ASR average [P] |
| Speed | ~105x on an A6000 through faster-whisper batched [M] | slower | 4011x long-form on an RTX 5090 [P] |
| Vocabulary boost | prompt / hotwords | prompt / hotwords | none yet (X9) |
| Runtime in this design | native (§5.7), CTranslate2 bridge until then | same | scriptrs |

Both are required (G4). Neither dominates: Parakeet wins speed and English/European WER;
Whisper wins language coverage, translation, vocabulary prompts and raw word timing.

### 3.3 Lightweight tier candidates (optional, non-default)

Admission checklist for any model in this tier: (1) a licence that lets an AGPL project ship or
download it; (2) word-level timestamps; (3) runs offline in a Linux container, CPU-capable or
under 2 GB of VRAM; (4) an integration path that does not add a second GPU runtime to the engine;
(5) measured on our evaluation set before it is offered.

| Candidate | Licence | Size | Languages | Word timestamps | Integration path | Verdict |
|---|---|---|---|---|---|---|
| **Whisper small / base / tiny** | MIT | 244 M / 74 M / 39 M | 99 | Yes, same DTW | **Zero new runtime**: same native Whisper runtime on GPU, same CTranslate2 bridge on CPU (int8), which is what v0.7.0's CPU and hybrid paths already run | **Adopt** as the lightweight default (GPU and CPU) |
| Distil-Whisper large-v3.5 | MIT | 756 M, 2 decoder layers | English | Yes (same runtime) | Same runtime; little gain over turbo | Offer in the catalogue, not a default |
| **Parakeet TDT-CTC 110M** | CC-BY-4.0 | 114 M | English | TDT frames (80 ms) | Same FastConformer-TDT family as scriptrs runs; needs a new deployment layout and weight export (verify) | **Adopt if** the scriptrs layout work is small (E12); GPU-only |
| sherpa-onnx Zipformer transducers | Apache-2.0 | 20-70 M | many, incl. zh/ja/ko | token times | Needs ONNX Runtime, which this design removes | Evaluate for CPU-only non-European hosts; not in v0.8.0 |
| Moonshine v2 (tiny/small/medium) | MIT for current models per its README; older non-English non-streaming models are non-commercial | 34 M / 123 M / 245 M; 12.0 / 7.8 / 6.7% Open ASR average [P] | English + a few | **Not documented** | Own runtime | Evaluate, not adopt: fails checklist item 2 until word timestamps exist |
| Cactus Compute "Whistle" | Repo and prebuilt runtime Apache-2.0; weight licence not stated on the page read | 16.9 MB | 7 European | Yes (80 ms) [P] | Prebuilt binary engine; Linux x86 server support not documented | Evaluate, not adopt: opaque runtime, unclear server support |
| Desert Ant Labs "Voz" | SDK is free up to a usage cap, not open; the underlying model is Parakeet TDT 0.6B v3 (CC-BY-4.0) recompiled | 337 MB | Parakeet's 25 | 80 ms frames; mean error 80/77 ms vs forced aligner [P] | Core ML / LiteRT SDKs | **Comparison point only.** It confirms two design points: Parakeet v3 quantises to ~340 MB with usable timing, and it **must be paired with language ID** because it hallucinates on unsupported languages |
| Desert Ant Labs "Who" (diarization) | Source-available; commercial licence at scale | 32-99 MB int8 | English-evaluated | turns only | Core ML / LiteRT / ONNX int8, built on community-1; ≤ 4 speakers per 5-minute window | **Comparison point only.** Self-reported 12.6% on AMI vs 13.1% for pyannote but 27.7% vs 7.3% on Earnings-21 [P]: strong on small meetings, collapses with many speakers. The useful idea is **int8 community-1 on CPU**, which we can test on speakrs' own CPU backend (E13) |

Lightweight tier in this design:

- **Small GPU (4-8 GB, Turing or newer):** Whisper small/base on the native runtime, or
  Parakeet-110M; diarization with speakrs `cuda-fast` (2 s step).
- **CPU only:** Whisper small/base/tiny through the CTranslate2 bridge (int8); diarization and
  embeddings through speakrs' native CPU backend. This keeps the capability v0.7.0's
  `cpu-transcribe` path has, inside the Rust engine.

### 3.4 Live ASR approach

| | L1. Windowed re-decode of the batch weights + LocalAgreement | L2. Cache-aware streaming model (Nemotron via scriptrs `StreamingModel`) |
|---|---|---|
| Weights | **The same** Parakeet / Whisper weights as batch | Extra 0.6 B model (about 1.3 GB FP16) |
| Latency | Hop-bound: partial ≈ hop + compute; commit after two agreeing hops | 80-1120 ms chunks; 3 ms per chunk for one stream, p99 9.1 ms at 64 streams (RTX 5090) [P] |
| Cost per stream | A re-decode of the trailing window each hop (grows with window length) | One small chunk per step; about 15 MB of device state per stream [P] |
| Languages | Whatever the batch model supports (Whisper: 99) | EN model: English; 3.5 model: 40 locales in three quality tiers |
| Licence | MIT / CC-BY-4.0 | NVIDIA Open Model License (EN), OpenMDW-1.1 (3.5) |
| Scheduler impact | Live windows are ordinary windows in the shared batcher at live priority | A second batcher (streaming chunks) under the same gate |

**Decision: L1 is the default and satisfies "same weights". L2 is an opt-in profile**
(`live.asr = "streaming"`) for deployments that want sub-300 ms partials or hundreds of streams
per GPU and accept the extra model and licence. The scheduler treats both the same way.

### 3.5 Integration shape with the Python app

| | I1. Thin Celery task calls the engine over HTTP and relays events | I2. Engine consumes the queue itself |
|---|---|---|
| Recovery, cancel, progress semantics | Stay in tested Python (`task_liveness`, `task_cancellation`, `transcription_retry`) | Re-implemented in Rust |
| Concurrency limit | Engine admission, not Celery threads (the task only waits on I/O) | Engine |
| Horizontal scale | One engine URL per task; a router picks a GPU | Natural pull model, natural backpressure |

**Decision: I1 for self-hosted v0.8.0; the engine also ships queue intakes (Redis Streams, SQS)
for the AWS topology (§11).** Both drive the same internal job API, so I2 is an adapter, not a
second architecture.

### 3.6 Decode

Symphonia (MPL-2.0, "100% safe Rust") covers WAV, FLAC, MP3, Vorbis/Ogg well, AAC-LC in MP4
"great", MKV/WebM "good", and has **no status** for Opus, HE-AAC and HE-AACv2 and no AC-3, WMA or
AMR [P]. Browser recordings here are WebM/Opus and uploaded video is commonly HE-AAC or AC-3.

**Decision:** demux and codec work stays in the existing pinned, signature-checked FFmpeg build
(`backend/docker/ffmpeg.sh`), run as a **sandboxed child process that streams PCM through a
pipe**. Rust owns fetch, process supervision, resampled-PCM handling and everything after.
Symphonia + `rubato` becomes an in-process fast path for WAV/FLAC/MP3 behind a flag once its
output is shown equivalent (E11). This is the one place where "Rust end to end" is deliberately
not literal, and the reason is format coverage, not effort.

---

## 4. Recommended architecture

### 4.1 Process model

```mermaid
flowchart TB
  subgraph APP["Python app (unchanged ownership)"]
    API["FastAPI: auth, tenancy, legal + privacy gates"]
    CEL["Celery: dispatch, engine-client task, finalize/save, postprocess, enrich"]
    PG[("Postgres")]
    OS[("OpenSearch")]
    RD[("Redis")]
  end
  MINIO[("MinIO / S3")]
  BR["Browser"]

  subgraph HOST["GPU host"]
    RT["ot-engine router (only when more than one GPU)"]
    subgraph W1["ot-engine worker, GPU 1 (one process, one CUDA context)"]
      IO1["tokio runtime: HTTP/SSE/WS, fetch"]
      CPU1["CPU pool: VAD, DTW, clustering, post"]
      GX1["GPU executor: gate + model runners"]
      DEC1["ffmpeg child (sandboxed), one per decoding job"]
    end
    subgraph W2["ot-engine worker, GPU 2"]
      X2["same"]
    end
  end

  API -->|"job spec + presigned URLs"| CEL
  CEL -->|"POST /v1/jobs, SSE events, DELETE"| RT
  RT --> W1
  RT --> W2
  W1 -->|"GET media (presigned)"| MINIO
  W1 -->|"PUT result (presigned)"| MINIO
  BR -->|"wss /live/v1 (session token)"| RT
  API -->|"live session create, voiceprint index push"| RT
  CEL --> PG
  CEL --> OS
  CEL --> RD
```

- **One worker process per GPU**, pinned with `CUDA_VISIBLE_DEVICES`. Reasons: both upstream
  crates open device 0 (X2); a CUDA fault takes down one card's work only; it is the unit
  Kubernetes schedules (one pod, one GPU). GPU 0 on the owner's host is simply never given to a
  worker.
- Inside a worker: a **tokio** runtime for I/O only; a fixed **CPU pool** (rayon) for
  sample-level and numeric CPU work; a small set of dedicated **GPU threads** (one per model
  runner) that only launch work after the gate grants a quantum. Nothing blocks the tokio
  runtime; nothing on a GPU thread does I/O.
- The **router** is the same binary (`ot-engine router`). It holds no models. It forwards a job
  to the worker that has the needed model resident and the shortest predicted wait, and pins a
  live session to one worker. With one GPU it is not started.

### 4.2 GPU scheduler

```mermaid
flowchart LR
  subgraph PROD["Producers (per job / per live session)"]
    LW["live windows, live seg/embed steps"]
    IW["interactive: short clips, re-embeds, re-checks"]
    BW["batch: file windows, seg/embed batches"]
    FW["backfill: voiceprint migration, tuning"]
  end
  subgraph BATCH["Per-model batchers (shape buckets)"]
    PB["Parakeet: encoder buckets + TDT decode lane"]
    WB["Whisper: encoder batch + decoder lane (rows refill)"]
    SB["Segmentation batches"]
    EB["Embedding batches"]
    MB["Mel / fbank / match kernels"]
  end
  GATE{"GPU gate: strict priority for live,<br/>deficit round-robin below,<br/>quantum at most max_quantum"}
  GOV["VRAM governor: leases, eviction"]
  DEV[["GPU (one context, one stream per runner)"]]
  COST["Cost table: measured ms per (op, shape, batch)"]

  LW --> PB
  LW --> WB
  LW --> SB
  IW --> EB
  BW --> PB
  BW --> WB
  BW --> SB
  BW --> EB
  FW --> EB
  PB --> GATE
  WB --> GATE
  SB --> GATE
  EB --> GATE
  MB --> GATE
  GATE --> DEV
  GOV -. "may this shape allocate?" .-> BATCH
  DEV -. "event timings" .-> COST
  COST -. "largest batch that fits the quantum" .-> BATCH
```

### 4.3 Memory and buffer flow

```mermaid
flowchart LR
  SRC[("object store / scratch path")] -->|"streamed bytes"| FF["ffmpeg child"]
  FF -->|"pipe: s16le 16 kHz mono"| SP["PcmSpool (mmap file, host page cache)"]
  SP -->|"1 s blocks"| VAD["Silero VAD (CPU)"]
  SP -->|"pinned staging, async memcpy, once"| DP["DevicePcm arena (s16 pages on GPU)"]
  DP --> MELP["log-mel 128 (Parakeet front end)"]
  DP --> MELW["log-mel 80/128 (Whisper front end)"]
  DP --> WIN["window gather to f32 (segmentation input)"]
  DP --> FB["Kaldi fbank 80 (embedding input)"]
  MELP --> ENCP["Parakeet encoder"] --> DECP["TDT decode lane"]
  MELW --> ENCW["Whisper encoder"] --> DECW["Whisper decode lane"] --> ALN["alignment heads to attention matrix"]
  WIN --> SEG["segmentation (powerset posteriors)"]
  SEG -->|"speaker masks stay on device"| EMB["WeSpeaker embeddings"]
  FB --> EMB
  EMB -->|"centroids on device"| MATCH["GEMM vs voiceprint index + top-k"]
  DECP -->|"token ids, frames, confidences (small)"| H1["host"]
  ALN -->|"tokens x frames matrix (small)"| H2["host: DTW, word merge"]
  SEG -->|"posteriors (small)"| H3["host: aggregation, binarize"]
  EMB -->|"256-d rows (small)"| H4["host: PLDA, AHC, VBx"]
  MATCH -->|"top-k ids + scores"| H5["host"]
```

What crosses from device to host is only what a CPU algorithm needs and is small: token
streams, alignment matrices (≤ 448 × 1500 floats per window), segmentation posteriors, 256-d
embeddings and top-k match results. PCM, spectral features, encoder states, KV caches and the
voiceprint index never leave the device. The host keeps PCM once, in a file-backed mapping
(`PcmSpool`), for VAD, for a restart, and for the CPU tier.

### 4.4 Live and batch paths

```mermaid
flowchart TB
  subgraph LIVE["Live session"]
    MIC["AudioWorklet, 16 kHz PCM16 or Opus"] -->|"WebSocket binary frames"| ING["session ingress: auth, reorder, ring buffer"]
    ING --> SVAD["streaming VAD + endpointing"]
    ING --> LDP["device PCM ring (30 s)"]
    SVAD -->|"speech only"| LASR["live ASR policy: trailing-window re-decode, LocalAgreement-2"]
    LDP --> LDIAR["online diarizer: 10 s window, 0.5 s step"]
    LDIAR --> OCL["incremental clustering: stable Speaker 1..N"]
    OCL --> IDX["voiceprint index match (device)"]
    LASR --> EVT["events: partial, final, speaker, suggestion"]
    OCL --> EVT
    IDX --> EVT
    EVT -->|"same WebSocket"| MIC
    ING -->|"FLAC segments"| ARCH[("object store, session prefix")]
  end
  subgraph BATCHP["Batch job"]
    J["job spec"] --> DECODE["fetch + decode (streaming)"] --> VADB["VAD regions"] --> LID["language ID + routing"]
    LID --> BASR["ASR windows"]
    DECODE --> BDIAR["segmentation + embeddings"] --> CL["PLDA + AHC + VBx (CPU)"]
    BASR --> POST["words, timing calibration, speaker assignment, smoothing"]
    CL --> POST --> RES["result (RawInferenceResult superset)"]
  end
  LASR -->|"class: live"| SHARED["shared batchers, one gate, one set of weights"]
  LDIAR -->|"class: live"| SHARED
  BASR -->|"class: batch"| SHARED
  BDIAR -->|"class: batch"| SHARED
  ARCH -->|"on stop: optional refine job"| J
```

### 4.5 AWS topology

```mermaid
flowchart TB
  U["Users"] --> ALB["ALB (HTTPS + WebSocket)"]
  ALB --> APIP["API pods (FastAPI)"]
  ALB -->|"/live/v1, session affinity by session id"| LR["engine router pods"]
  APIP --> RDS[("RDS Postgres")]
  APIP --> OSS[("OpenSearch")]
  APIP --> S3[("S3: media, results, live segments")]
  APIP -->|"job messages"| QI["SQS interactive"]
  APIP -->|"job messages"| QB["SQS batch"]
  APIP -->|"job messages"| QF["SQS backfill"]
  subgraph EKS["EKS, Karpenter node pools"]
    subgraph NPB["gpu-batch: Spot, g6e / g6 / g5 diversified, 1 GPU per pod"]
      EB1["engine pod"]
      EB2["engine pod"]
    end
    subgraph NPL["gpu-live: On-Demand, min 1 warm"]
      EL1["engine pod (live + interactive + spare batch)"]
    end
    WK["Python workers: finalize, postprocess, enrich"]
  end
  QI --> EL1
  QB --> EB1
  QB --> EB2
  QF --> EB2
  LR --> EL1
  EB1 -->|"result PUT"| S3
  EB1 -->|"completion event"| QE["SQS engine-events"]
  EL1 --> QE
  QE --> WK
  WK --> RDS
  WK --> OSS
  KEDA["KEDA: backlog audio-seconds, queue wait p95, live occupancy"] -.-> NPB
  KEDA -.-> NPL
  DLQ["DLQs"] -.-> QB
```

Detail in §11.

---

## 5. Component design

### 5.1 Repository and workspace

A new repository, `opentranscribe-engine` (successor to `diar-native`, which is retired when
this ships). Library crates are Apache-2.0 so kernels and patches can flow back to avencera; the
server binary's licence is an owner decision (§14).

```
opentranscribe-engine/
  Cargo.toml            workspace, edition 2024, resolver 3, [workspace.lints], [workspace.dependencies]
  rust-toolchain.toml   one pinned stable toolchain for every host crate
  deny.toml  about.toml  clippy.toml  rustfmt.toml  .cargo/config.toml
  crates/
    ot-types            wire and domain types (serde + utoipa); no GPU, no I/O; forbid(unsafe_code)
    ot-audio            fetch, ffmpeg child supervision, native decode fast path, PcmSpool
    ot-vad              Silero scan and speech-region planner (CPU)
    ot-gpu              device open, gate + scheduler, cost table, VRAM governor, DevicePcm, pinned staging
    ot-dsp              host side of our front-end kernels (log-mel, fbank feed, gather, top-k) + PTX tier crates
    ot-asr              AsrBackend trait, capability catalogue, language router, word assembly, timing calibration
    ot-asr-parakeet     scriptrs adapter (offline scheduler, optional streaming model)
    ot-whisper          native Whisper runtime (host) + PTX tier crates
    ot-asr-ct2          optional: cxx bridge to CTranslate2 (feature `ct2`)
    ot-diar             speakrs adapter: batch pipeline, online diarizer, embedding extraction
    ot-speaker          voiceprint index (device), matcher, score bands, online clustering
    ot-post             speaker assignment, dedup, boundary smoothing, segment building
    ot-pipeline         job graph, stage channels, cancellation, journal, progress
    ot-live             live session state machine, commit policy, endpointing, wire protocol
    ot-api              axum: HTTP, SSE, WebSocket, auth, limits, OpenAPI
    ot-queue            intake adapters: redis-streams, sqs
    ot-obs              metrics, tracing, logging
    ot-engine           binary: serve | router | models | tune | verify | bench
    ot-eval             evaluation harness (WER, cpWER, DER/JER, word timing, RTF, VRAM)
  kernels/              OUTSIDE the workspace: cuda-oxide device crates, pinned toolchain
    ot-dsp-kernels  ot-whisper-kernels
  xtask/                kernel builds through cudakit-build, weight export, release
  fuzz/                 cargo-fuzz targets
  upstream/             patch queue for the speakrs and scriptrs forks, UPSTREAM_PRS.md
```

Layering rule, enforced by `cargo-deny` bans and a workspace test: `ot-types` depends on
nothing internal; adapters (`ot-asr-*`, `ot-diar`) depend on `ot-gpu` and `ot-types`;
`ot-pipeline` and `ot-live` depend on traits, never on a concrete backend; only `ot-engine`
wires concrete backends. `unsafe` is allowed only in `ot-gpu`, `ot-dsp`, `ot-whisper` and
`ot-asr-ct2` (§10.1).

### 5.2 Key types and traits

Sketches, not final signatures. They fix ownership and the direction of dependencies.

```rust
// ot-gpu ------------------------------------------------------------------
pub enum Class { Live, Interactive, Batch, Backfill }            // strict order

pub struct Quantum<'a> {                                          // one bounded unit of GPU work
    pub model: ModelId, pub op: OpKind, pub shape: ShapeKey, pub batch: u16,
    pub class: Class, pub deadline: Option<Instant>, pub job: &'a JobToken,
}
pub trait Gate: Send + Sync {
    /// Blocks the calling GPU thread until the scheduler grants the quantum.
    /// Returns Err(Cancelled) if the job token fired while waiting.
    fn acquire(&self, q: &Quantum<'_>) -> Result<Permit, GateError>;
    /// Largest batch of (op, shape) whose predicted duration fits the current quantum cap.
    fn max_batch(&self, model: ModelId, op: OpKind, shape: ShapeKey, class: Class) -> u16;
}
pub struct Permit { /* on drop: records the CUDA-event duration into the cost table */ }

pub trait Governor: Send + Sync {
    fn lease_weights(&self, model: ModelId, bytes: u64, pin: Pin) -> Result<Lease, VramError>;
    fn lease_workspace(&self, model: ModelId, shape: ShapeKey, bytes: u64) -> Result<Lease, VramError>;
    fn pressure(&self) -> Pressure;                                // drives batch shrink and eviction
}

/// Audio that is already on the device. Pages are s16; consumers hold a watermark.
pub struct DevicePcm { /* arena pages, sample range, per-consumer low watermarks */ }
pub struct PcmView<'a> { pub pcm: &'a DevicePcm, pub range: Range<u64> }   // sample indices

// ot-asr ------------------------------------------------------------------
pub struct AsrCapabilities {
    pub family: Family,                      // Parakeet | Whisper
    pub languages: LanguageSet, pub translate: bool, pub vocabulary_boost: bool,
    pub timestamp_grid_ms: u16, pub max_window_s: f32, pub devices: DeviceSet,
}
pub trait AsrBackend: Send + Sync {
    fn model(&self) -> &ModelDescriptor;                           // id, revision, licence, precision
    fn capabilities(&self) -> &AsrCapabilities;
    /// Cut speech regions into model windows. Pure; no GPU.
    fn plan(&self, audio: &AudioMeta, regions: &[SpeechRegion], opts: &AsrOptions) -> Vec<WindowSpec>;
    /// Enqueue windows. Results arrive on `sink` in any order, tagged with the window index.
    fn submit(&self, ctx: &JobCtx, pcm: PcmSource<'_>, windows: Vec<WindowSpec>,
              sink: WindowSink) -> Result<(), AsrError>;
    /// Top languages for a set of probe windows (Whisper only; Parakeet returns Unsupported).
    fn detect_language(&self, ctx: &JobCtx, pcm: PcmSource<'_>, probes: &[WindowSpec])
        -> Result<Vec<LanguageScore>, AsrError>;
}
pub struct WindowResult { pub index: u32, pub tokens: Vec<TimedToken>, pub words: Vec<Word>,
                          pub no_speech_prob: f32, pub avg_logprob: f32 }

// ot-diar / ot-speaker ----------------------------------------------------
pub trait Diarizer: Send + Sync {
    fn run(&self, ctx: &JobCtx, pcm: PcmSource<'_>, opts: &DiarOptions) -> Result<Diarization, DiarError>;
    fn embed(&self, ctx: &JobCtx, pcm: PcmSource<'_>, spans: &[SpeakerSpans]) -> Result<Vec<Voiceprint>, DiarError>;
    fn open_online(&self, cfg: OnlineDiarConfig) -> Result<Box<dyn OnlineDiarizer>, DiarError>;
}
pub struct VoiceprintIndex { /* device tensor [capacity x 256], row ids, version, scope */ }
impl VoiceprintIndex {
    pub fn score(&self, ctx: &JobCtx, queries: &DeviceTensor, top_k: u8) -> Result<Vec<Vec<Match>>, IndexError>;
}

// ot-pipeline -------------------------------------------------------------
pub struct JobCtx { pub id: JobId, pub class: Class, pub cancel: CancelToken,
                    pub deadline: Option<Instant>, pub trace: TraceCtx, pub progress: ProgressTx }
```

`PcmSource` is an enum of `Host(&[f32])` and `Device(PcmView)`. Until the device-input patches
land upstream (S5, P3), the Parakeet and speakrs adapters take the `Host` arm from the
`PcmSpool` mapping; the trait does not change when they switch.

### 5.3 GPU gate and scheduler

**Model.** Borrowed from Triton's dynamic batcher (priority levels, per-queue policy, bounded
queue delay) and from scriptrs' scheduler (length buckets, a decoder lane whose rows refill),
with one addition: a **global gate** across models.

- A **quantum** is one launch group whose end is observable with one CUDA event: one encoder
  batch, one group of decoder steps (scriptrs checks rows every `STEPS_PER_CHECK` steps), one
  segmentation batch, one embedding batch, one front-end batch, one index scoring call.
- Quanta are **not pre-emptible**. Pre-emption happens between them. So the worst case a live
  quantum waits is one running quantum, which is why its length is bounded:
  `max_quantum` = 40 ms while any live session is open, 250 ms otherwise (defaults; tuned per
  device class from the cost table).
- Each batcher asks `Gate::max_batch(...)` for the largest batch whose **predicted** duration
  fits the cap. Predictions come from the **cost table**: an exponentially weighted mean of
  measured CUDA-event durations per `(model, op, shape, batch)`, seeded by a warm-up pass at start
  and persisted next to the tune files.
- **Ordering.** `Live` is strict priority, earliest deadline first inside the class.
  `Interactive`, `Batch`, `Backfill` share what is left by deficit round-robin with weights
  8 : 4 : 1, so backfill always advances. Inside a class and model, requests are served
  round-robin **per job**, not oldest-first, so one 4.7 h file cannot hold a short file behind it
  (the per-file RTF collapse in audit §2 is this starvation).
- **Batch formation.** A batcher takes windows of one shape bucket from any jobs, highest class
  first; a part-full batch waits at most `batch_wait` (5 ms batch, 0 ms live) when other work is
  runnable, exactly as scriptrs does today.
- **Tokens.** One gate token by default (strictly serial quanta, deterministic latency). A
  second token for a second runner on another stream is an experiment (E7): diarization
  convolutions and ASR GEMMs may overlap well on large cards.

**Live admission.** The gate keeps a moving estimate of the GPU duty live work uses
(Σ quantum time of class `Live` / wall time). A new live session is admitted only while projected
live duty ≤ `live_duty_cap` (default 0.5). Above it, session creation is refused with `503` and
`Retry-After`; it is never queued (audit §11.2).

**Why the gate needs upstream hooks.** speakrs and scriptrs launch from their own threads. The
gate is a one-method trait in a dependency-free crate (`gpu-gate`), called at three places:
before a scriptrs encoder batch, before each scriptrs decode step group, before each speakrs
segmentation or embedding batch (patches S3, P1 in §5.13). Our own runtimes (`ot-whisper`,
`ot-dsp`, `ot-speaker`) call it natively.

### 5.4 Device memory, zero-copy flow and kernel strategy

**DevicePcm.** A job's PCM is uploaded once, as s16, in 30 s pages (0.96 MB each), through a
pool of page-locked write-combined staging buffers with asynchronous copies (the `HostStaging`
pattern in `scriptrs/src/cuda.rs`). Each consumer (ASR front end, segmentation, embedding
front end) advances a low watermark; a page is freed when every consumer has passed it. One hour
of audio is 115 MB on the device; the arena is capped (0.5 GB by default = 4.3 hours in flight)
and decode is **back-pressured** by it.

**Front-end kernels (ours, `ot-dsp`).** Written with cuda-oxide and built through
`cudakit-build`, following speakrs' `fbank` / `fbankdft` kernels:

| Kernel | Input → output | Reference for parity |
|---|---|---|
| `pcm_gather_f32` | DevicePcm pages + window list → `[B, 160000]` f32 (segmentation input) | exact |
| `logmel_whisper` | pages → `[B, 80 or 128, 3000]`: Hann 400, hop 160, power, mel, `log10`, clamp to max−8, `(x+4)/4` | `whisper/audio.py` |
| `logmel_parakeet` | pages → `[B, 128, T]`: pre-emphasis 0.97, n_fft 512, window 400, hop 160, log, per-feature normalisation | NeMo `AudioToMelSpectrogramPreprocessor`; scriptrs `frontend.rs` |
| `kaldi_fbank80` | pages → `[B, T, 80]` for WeSpeaker | speakrs `fbank` kernels (reuse; FP32 only, speakrs measured TF32 moving log-mel by up to 2.7) |
| `cosine_topk` | `[Q, 256]` · `[N, 256]ᵀ` → top-k ids and scores per row | exact vs CPU |

The DFT is a GEMM against a precomputed basis (as speakrs does), so it runs on cuBLASLt plans and
needs no FFT library.

**Kernel strategy per model.**

| Model | Runs on | Kernels | Precision | Status |
|---|---|---|---|---|
| Silero VAD v5 + v6 (fusion) | CPU | scriptrs native Silero (`native/silero.rs`); upstream measured about 0.5 s per audio hour and found GPU launches cost more than the step | f32 | exists; needs a public scan API (S6) |
| Language ID | GPU | Whisper encoder + one decoder step (§5.6) | FP16 | ours, part of `ot-whisper` |
| Parakeet TDT 0.6B v3 | GPU | scriptrs encoder / attention / decode kernels, cuBLASLt FP16 GEMMs, CUDA graphs per shape | FP16 (default), TF32, FP32 | exists |
| Whisper large-v3-turbo, large-v3, small, base | GPU | **ours** (`ot-whisper-kernels`): conv stem, layer norm, attention softmax, KV-cache gather, logit rules, top-k; cuBLASLt `MatmulPlan` for every GEMM | FP16 weights, FP32 accumulation; FP32 mode for parity | to write (§5.7) |
| Whisper (CPU tier, and GPU until native passes) | CPU / GPU | CTranslate2 through `ot-asr-ct2` | int8 (CPU), float16 (GPU) | bridge to write |
| Segmentation-3.0 (PyanNet) | GPU / CPU | speakrs SincNet, tiled LSTM with projections, dense kernels | FP32 (TF32 moved one file's DER by 4.5 points upstream) | exists |
| WeSpeaker ResNet34-LM | GPU / CPU | speakrs fbank + ResNet trunk (TF32, FP16 trunk tiers, Winograd) | TF32 default | exists |
| PLDA, AHC, VBx, reconstruction | CPU | speakrs (`kodama`, `ndarray`) | f32/f64 | exists |
| Voiceprint index scoring | GPU | cuBLAS `Sgemm` + `cosine_topk` | FP32 | ours, small |
| Nemotron streaming (optional) | GPU | scriptrs streaming encoder kernels | FP16 | exists |
| Speaker gender (optional, privacy-gated) | CPU | linear head on the 256-d embedding, or a port of the current classifier | f32 | open (R11) |

3080 Ti specifics: speakrs ships exact `sm_86` cubins, so diarization kernels load without a
JIT; scriptrs ships PTX only (X8). Neither has a tuned 3080 Ti recipe (X11): `ot-engine tune`
runs both tuners at backfill priority on first start and stores the result on the models volume.

### 5.5 Memory budget for 12 GB and the load/evict policy

**Derivation of each line.**

| Item | Size | How derived |
|---|---|---|
| CUDA context, cuBLAS/cuBLASLt handles, kernel modules, graphs | 0.45 GB | [E] typical single-process context 0.3-0.5 GB; paid once instead of twice (worker + sidecar today) |
| Diarization weights (segmentation 1.5 M + ResNet34 6.6 M params, FP32) | 0.04 GB | [E] params × 4 B |
| Diarization workspace at batch 32 | 1.0 GB | [E] ResNet layer-1 activation = 32 ch × 80 mel × ~1000 frames × 4 B × 32 = 0.33 GB per tensor, about three live. Anchor: the ORT sidecar holds 2.25 GB [M] |
| Parakeet v3 weights, FP16 | 1.30 GB | [P] weight file size |
| Parakeet workspace, 30 s bucket at batch 8, two cached shapes | 1.65 GB | [E] sub-sampling stem output = 256 ch × 1504 × 64 × 4 B = 98.6 MB per window → 0.79 GB at batch 8, ×1.3 for later stages, + 0.15 GB decode lane (64 rows × 376 × 1024 × 4 B), + a second smaller shape. Requires patch S1; today the cache takes half of free VRAM (X3) |
| Whisper turbo weights, FP16 | 1.62 GB | [E] 809 M params × 2 B |
| Whisper turbo workspace, 8 windows, beam 5 | 1.0 GB | [E] cross-attention K/V = 4 layers × 2 × 1500 × 1280 × 2 B = 30.7 MB per window; self-attention KV ≈ 4.6 MB per hypothesis at 224 tokens; encoder transients ≈ 0.4 GB with head-chunked attention. Anchor: CTranslate2 turbo adds 1198 MB at batch 8 and 2382 MB at batch 16 on this card [M] |
| Language-ID model (Whisper base, when no larger Whisper is resident) | 0.15 GB | [E] 74 M × 2 B |
| DevicePcm arena | 0.50 GB | cap; 115 MB per audio hour |
| Voiceprint indexes | 0.06 GB | cap; 10 MB per 10 k profiles |
| Live session state (8 sessions) | 0.13 GB | [E] 1 MB each for L1; 15 MB each for L2 [P] |
| Headroom for fragmentation and spikes | 1.0 GB | policy: 8% of the card |

**Profiles on a 12 GB card (12.0 GB usable when headless; the governor subtracts whatever
`mem_get_info` shows other processes or a desktop already hold).**

| Profile | Resident | Total | Fits? |
|---|---|---|---|
| **Default: Parakeet v3 + Whisper turbo + diarization** | all weights and workspaces above | 0.45 + 0.04 + 1.0 + 1.30 + 1.65 + 1.62 + 1.0 + 0.5 + 0.06 + 0.13 + 1.0 = **8.75 GB** | **Yes, with about 3.2 GB of elastic pool** (larger batches when idle of live work) |
| Parakeet v3 + Whisper **large-v3** | large-v3 weights 3.10 GB [E, 1550 M × 2 B]; workspace 2.2 GB at 4 windows, 4.1 GB at 8 (cross-attention K/V is 246 MB per window with 32 decoder layers) | 11.4 GB at 4 windows; 13.3 GB at 8 | **Only with shrunken workspaces.** At 8 windows the governor releases Parakeet's workspace (−1.65) and, if still short, its weights (−1.30). Anchor: faster-whisper large-v2 fp16 batch 8 totals 6090 MB [P] |
| All three ASR models | weights alone 6.0 GB | > 12 GB with any workspace | **No.** At most two ASR families' weights are resident |
| 8 GB card | one ASR family + diarization | ≈ 5.6-6.0 GB | One family at a time, swap on demand |
| Lightweight (4-6 GB) | Whisper small (0.49 GB) or Parakeet-110M (0.23 GB) + diarization at batch 16 | ≈ 2.5-3 GB | Yes |

**Policy: weights are sticky, workspaces are elastic.**

1. Everything that allocates device memory holds a **lease** from the governor. A lease is
   refused (not over-committed) when the budget is short; the batcher then asks for a smaller
   shape.
2. Eviction order under pressure: (a) idle cached workspaces and their graphs, least recently
   used first; (b) workspaces of the lowest class with runnable alternatives; (c) weights of an
   ASR model that is not pinned, has no queued or running work and has been idle longer than
   `min_residency` (120 s); never (d) live session state, the voiceprint index of an open
   session, or pinned weights.
3. **Pins** come from configuration: on 12 GB the default pins diarization and both ASR families
   (turbo). Selecting large-v3 as the Whisper model unpins Parakeet automatically and says so in
   `/v1/capabilities`.
4. **Loading** a model is a backfill-class job: read the memory-mapped safetensors file, upload,
   capture graphs for the two most common shapes, run a 5 s golden clip, then mark ready. Estimated
   1-4 s when the file is in the page cache [E] (E4 measures it). Jobs that need an absent model
   wait in a `model-pending` queue; the switch is made only when their predicted wait exceeds
   twice the load cost or the resident model is idle, which prevents thrash between two families.
5. OOM is handled, not fatal: a failed allocation shrinks the cap for that shape, evicts per the
   order above and retries the quantum once; a second failure fails that job's window with a
   retryable error and leaves every other job untouched.

### 5.6 Ingest, VAD, language-ID routing and engine selection

**Fetch and decode.** The job names its media by presigned URL or by a path under an allow-listed
scratch root. The Rust side does the network I/O; the `ffmpeg` child has no network (§10.5).
For containers that can be read front to back (WAV, MP3, FLAC, Ogg, WebM, fragmented MP4) the
bytes are streamed into the child's stdin while they download, so decoding starts with the first
bytes. For containers that need seeking (MP4 with its index at the end) the compressed object is
first spooled to scratch, size-capped, and the child reads the file. Either way the child runs
`-map 0:a:<n> -ac 1 -ar 16000 -f s16le pipe:1` (track index from the app's
`audio_stream_index`), and `ot-audio` reads the pipe in 1 s blocks into the `PcmSpool` and hands
blocks to VAD and to the DevicePcm uploader as they arrive. No whole-file WAV is written and no
later stage waits for the end of the file. Decode concurrency is bounded (default = cores / 2),
and the pipe gives natural backpressure to ffmpeg. Using the same FFmpeg and resampler as v0.7.0
also means the PCM is the same, which keeps the WER comparison clean.

**VAD.** Silero v5/v6 fusion from scriptrs on the CPU pool, streaming over the blocks. It emits
speech regions with the user's settings (`vad_threshold`, `vad_min_silence_ms`,
`vad_min_speech_ms`, `vad_speech_pad_ms`, the fields in `engine/config.py`). Regions feed the ASR
planner and gate GPU work in live mode. Note: upstream measured VAD planning *hurting* Parakeet on
far-field speech (AMI far-field 23.2% → 25.3% [P]); the Parakeet default is therefore overlap
windows, with VAD used to skip long non-speech only. Whisper keeps VAD-chunked windows, which is
what faster-whisper's batched pipeline does today.

**Engine selection (per request).**

```
asr.family    = "auto" | "parakeet" | "whisper"          (per-user default, per-request override)
asr.model     = catalogue id, optional (e.g. "whisper-large-v3-turbo", "parakeet-tdt-0.6b-v3")
asr.language  = BCP-47 code | null
asr.task      = "transcribe" | "translate"
asr.on_unsupported = "reroute" (default) | "fail"
```

**Routing rule (the language-ID step).**

1. `task = translate` → Whisper with a translation-capable model. If none is installed: `fail`,
   or transcribe with a warning when the request allows it (today's behaviour in
   `transcriber._resolve_task_and_language`).
2. Language given: Parakeet only if the family is `parakeet` or `auto` **and** the language is
   one of its 25; otherwise Whisper.
3. Language not given: run **language ID** on up to three VAD-selected 30 s probes (start,
   middle, end) with the Whisper encoder and one decoder step, on the largest Whisper model
   resident, or on a pinned Whisper-base when none is (0.15 GB). Combine by probability-weighted
   vote. Then apply rule 2, with one extra condition: Parakeet is chosen only when the top
   language is in its set with probability ≥ 0.8.
4. Family forced to `parakeet` but language ID says an unsupported language with probability
   ≥ 0.8: follow `on_unsupported` (default reroute to Whisper, recorded as a warning in the
   result).
5. Safety net after decoding with Parakeet: if mean token confidence over the first two minutes
   is below a threshold calibrated on E9, re-run language ID on more probes and reroute once.

The result records what happened: `language.source = request | lid`, `language.prob`,
`asr.route_reason`. Rule 3 exists because Parakeet v3 cannot say "none of my languages" and
produces fluent wrong text on one it does not know (X9; the same finding Desert Ant report for
their Parakeet build [P]).

**Shared scheduler and GPU.** Both families are `AsrBackend`s under the same gate and governor.
A batch of mixed requests simply produces windows in two batchers; the gate interleaves their
quanta. Nothing is duplicated per family except weights and workspaces.

### 5.7 ASR backends

#### Parakeet (`ot-asr-parakeet`)

A thin adapter over `scriptrs::TranscriptionScheduler` built from
`LongFormTranscriptionPipeline` on a native bundle (`ParakeetDeployment::v3()`, FP16). It maps
`WindowSpec`/`Class` onto the scheduler's requests, forwards the gate (S3), sets the cache budget
from the governor (S1), and converts `TimedToken`s to words with `dialogrs`' rule (a token
starting with a space opens a word; `words.rs` is 82 lines and is ported with attribution).
Long-form defaults are upstream's: 30 s windows, 8 s overlap. Language is pinned through
scriptrs' language filter once routing has decided it.

Capability flags: `translate = false`, `vocabulary_boost = false`, `timestamp_grid_ms = 80`.
A request with custom vocabulary that routes to Parakeet gets a warning in the result, not a
silent drop.

#### Whisper, native (`ot-whisper`)

The blueprint is scriptrs: safetensors weights memory-mapped and uploaded once; FP16 linear
weights with FP32 accumulation on tensor cores; one CUDA graph per `(shape, batch)` with
power-of-two batch ladder; a decode lane whose rows refill between steps; everything launched
through cudakit.

- **Weights.** `xtask export-whisper` converts the Hugging Face checkpoints
  (`openai/whisper-large-v3-turbo`, `large-v3`, `small`, `base`; MIT) to our layout with a
  manifest (tensor names, shapes, SHA-256, source revision, alignment heads, tokenizer files).
- **Encoder.** Two 1-D convolutions (kernel 3; the second with stride 2) as im2col GEMMs or a
  direct kernel, GELU; sinusoidal positions; N pre-norm transformer blocks (20 heads, width 1280
  for the large models); final layer norm. The shape is always `[B, 1500, 1280]`, so one graph
  per B in {1, 2, 4, 8, 16}. Attention probabilities are computed in head groups to bound the
  transient (`B × 20 × 1500 × 1500 × 2 B` = 90 MB per window if materialised at once).
- **Decoder.** Token + learned position embeddings; per layer masked self-attention with an
  appended KV cache, cross-attention against K/V computed once per window at admission, MLP;
  final norm; logits by a GEMM against the tied embedding (51 866 × 1280). The lane holds R rows;
  a row is `(window, beam)`. Beams of one window share the cross-attention K/V by index. Beam
  reordering uses parent pointers with periodic compaction rather than copying caches every step.
  A finished row is refilled from waiting windows at the next step boundary (continuous
  batching), which CTranslate2 cannot do.
- **Search and rules.** Greedy and beam (default 5, as v0.7.0). On the device: suppressed
  tokens, blank suppression at the first step, repetition penalty, no-speech probability from the
  first step, per-group log-softmax and top-k. On the host: beam bookkeeping, no-repeat n-gram,
  the temperature fallback ladder on compression ratio and average log-probability. Prompt and
  hotwords are prefix tokens exactly as faster-whisper builds them.
- **Long-form.** VAD-chunked independent windows (no conditioning on previous text), the same
  algorithm as faster-whisper's `BatchedInferencePipeline`, so results are order-independent and
  batch freely across files.
- **Word timestamps.** After decoding, one teacher-forced pass per window batch over
  `[sot sequence, no-timestamps, text tokens, eot]` captures the cross-attention of the model's
  alignment heads. On the device: softmax, z-normalise over tokens, median filter (width 7), mean
  over heads. The `tokens × frames` matrix goes to the host; DTW and word assembly run on the CPU
  pool (`ot-asr`), a port of `whisper/timing.py` plus faster-whisper's duration heuristics
  (median-duration cap, sentence-boundary clipping, `hallucination_silence_threshold`).
- **Parity plan.** Layer-by-layer against PyTorch `openai/whisper` in FP32 on stored activations;
  token-exact greedy decoding in FP32 on a fixture set; FP16 judged by WER and token agreement;
  then against CTranslate2 4.8.4 (v0.7.0's engine) on AMI/ICSI for WER and word timing (§9).

#### Whisper through CTranslate2 (`ot-asr-ct2`, feature `ct2`)

A `cxx` bridge to CTranslate2's C++ `models::WhisperReplica`: `encode`, `generate`,
`detect_language` and `align` are all public there with `StorageView` inputs [P]. The existing
`ct2rs` crate (MIT) does not document `align`, so we bind the four calls ourselves and pin the
CTranslate2 version to the one v0.7.0 runs. Roles:

1. **Stepping stone:** Whisper on GPU inside the Rust engine at milestone M2, with output that
   matches v0.7.0 by construction (same library, same algorithm, our port of faster-whisper's
   Python glue).
2. **CPU and lightweight tier** (int8), permanently.
3. **Parity reference** and kill switch for the native runtime.

Its limits are accepted because it is bounded: a quantum is a whole `generate()` call, so with
this backend live latency is protected by small batches and a separate stream rather than by
step-level pre-emption; it brings `libcudart` and cuDNN, so it ships in a separate image flavour
(`-ct2`) and never in the driver-only default once native Whisper is the default.

#### Lightweight models

Whisper small/base/tiny are just more entries in the Whisper catalogue on either backend.
Parakeet-110M is added if scriptrs' `ParakeetDeployment` can describe its layout (E12).

### 5.8 Word timing

Requirement: accurate word-level timestamps for both families. Measures:

1. **Per-model constant offset.** The diar-native spike showed the dominant error is a constant
   lateness: +40 ms for faster-whisper turbo and +110 ms for Parakeet (v2 through NeMo); removing
   it gives 10 ms and 50 ms median [M]. The model manifest carries `timing.offset_ms`, measured by
   `ot-eval timing` on a labelled set for each model, precision and engine version, and the result
   records the offset applied.
2. **Onset refinement for Parakeet (experiment E2).** The segmentation model already produces
   speech posteriors on a 16.9 ms grid for the same audio. A word boundary that falls within
   ±80 ms of a speech onset/offset edge is snapped to it. No extra model, no extra GPU pass. It
   ships only if it lowers the measured error.
3. **Not chosen for v0.8.0:** a CTC forced aligner as a third stage (another model, another
   licence, and the audit records that the wav2vec2 alignment stage was removed for cost).
4. **Honest labelling.** The catalogue exposes `timestamp_grid_ms` (20 for Whisper, 80 for
   Parakeet) and the measured median error, and the settings UI shows it next to the speed claim,
   so "faster, slightly coarser word timing" is an informed choice.

### 5.9 Diarization and embeddings (batch)

`ot-diar` holds **one** `OwnedDiarizationPipeline` per GPU (X6) in `ExecutionMode::Cuda` (1 s
step; `CudaFast` for the lightweight tier).

- **Inference** uses the split speakrs already exposes: `run_inference_only` produces
  segmentation posteriors and chunk embeddings on the GPU thread, under the gate;
  `finish_post_inference` (PLDA transform, AHC initialisation, VBx, reconstruction, exclusive
  segments, centroids) runs on the CPU pool. A long file therefore never holds the GPU for its
  clustering.
- **Output** maps one-to-one onto today's contract: `exclusive_segments` → `diarize_records`;
  `segments` → overlap regions; `speaker_centroids()` (L2-normalised mean of the chunk embeddings
  of each label, with embedding count and speech seconds) → `native_speaker_embeddings`, in
  `SPEAKER_XX` order.
- **Automatic speaker count** as community-1 does; `num_speakers`/min/max hints are accepted and
  reported as `unsupported_hint` (same behaviour as the sidecar today; X7).
- **Embedding extraction for given spans** (`Diarizer::embed`): used by the migration (§8), the
  acoustic re-check, and "extract voiceprint for this speaker" requests. For each span: cut into
  windows of at most 10 s; spans shorter than the model's minimum are extended symmetrically
  into neighbouring audio only when the neighbour belongs to the same speaker, otherwise skipped;
  `embed_batch` across all spans of all speakers in the request; pool per speaker as the
  duration-weighted mean, then L2-normalise. This is the same quantity `speaker_centroids()`
  returns for inline diarization, so migration vectors and inline vectors are comparable (E8
  measures how close).
- **CPU tier:** speakrs' native CPU backend, same code path.

### 5.10 Post-processing (`ot-post`)

Pure functions over words and turns; no GPU, no I/O.

1. Window merge and de-duplication of overlapping windows (scriptrs merges its own; Whisper
   VAD windows do not overlap).
2. Timing offset and optional refinement (§5.8).
3. **Speaker assignment**: word ↔ exclusive-segment overlap, nearest segment for a word in a
   gap. Ported from `transcription/speaker_assigner.py` so results match v0.7.0; `dialogrs`'
   jitter rule is not adopted silently because the app has its own boundary smoothing.
4. **Boundary smoothing** (`smooth_word_speakers`), ported from `boundary_resolver.py`, with its
   settings passed in the request. The GPU-free fixtures in `backend/tests/fixtures/boundary/` are
   the regression set for the port.
5. Segment building (sentence/pause/speaker-change splitting as today).

The result carries both `raw_segments` (before assignment) and final `segments`, so the Python
side can keep calling its own `run_cpu_finalize` during the transition and the two can be diffed.
Garbage-word cleanup stays in Python at save time (a per-user DB setting applied at the save
chokepoint).

### 5.11 Batching policy (defaults for the 3080 Ti; all revisited by E3/E6)

| Runner | Unit | Default batch | Bounded by |
|---|---|---|---|
| Parakeet encoder | windows in one length bucket | up to 8 at 30 s, up to 32 for short buckets (upstream `frames_per_batch` scaled from 8192 to about 24 000 mel frames) | quantum cap; workspace lease |
| Parakeet decode lane | rows | 64 rows, step groups of `STEPS_PER_CHECK` | quantum cap |
| Whisper encoder | 30 s windows | 8 (4 while a live session is open) | quantum cap; lease |
| Whisper decode lane | rows = windows × beam | 80 rows (16 windows × beam 5), step groups of 8 steps | quantum cap; lease |
| Whisper alignment pass | windows | 16 | quantum cap |
| Segmentation | 10 s windows | 32 | quantum cap |
| Embedding | masked windows | 32 (16 under pressure) | quantum cap; lease |
| Front end (mel/fbank/gather) | windows | same as the consumer's batch | fused into the consumer's quantum where possible |
| Live ASR window | trailing window per session | batched across sessions in the same bucket, `batch_wait` 0 | deadline |
| Index scoring | queries | all pending | — |

### 5.12 Backpressure, cancellation, crash recovery

**Backpressure** is end to end and visible:

- API: a bounded admission count per class (default 256 queued jobs per worker) and a bounded
  backlog in audio-seconds. Beyond either: `429` with `Retry-After` derived from the cost table.
  Live: `503`, never queued.
- Inside a job: bounded channels between stages (decode → VAD → planner → batcher → post). A full
  DevicePcm arena or a full window bucket (`bucket_capacity`) stops the decoder reading the pipe,
  which stops ffmpeg.
- Host memory: PCM is file-backed (`PcmSpool`), so resident memory is bounded by the page cache,
  not by audio length; the admission check uses spool disk space instead of v0.7.0's 2 GB-per-task
  RAM slot.

**Cancellation.** Every job has a `CancelToken` checked at each gate acquisition, at each stage
channel operation and in the decode loop. Worst-case reaction is one quantum plus one block
(< 300 ms). `DELETE /v1/jobs/{id}?reason=user` ends in state `cancelled`. Engine shutdown ends
running jobs in state `aborted` with `requeue = true`. The Python client maps these to the two
existing exceptions (`TranscriptionCancelledError` → ack, no requeue; `TranscriptionAbortedError`
→ requeue), preserving the #823/#809 contract.

**Crash recovery.**

- *The app is the source of truth.* A job is identified by an idempotency key
  (`<task_id>:<run_epoch>`). Submitting an existing key attaches to the existing job. A Celery
  redelivery or retry therefore re-attaches instead of starting duplicate GPU work.
- *Leases.* A job whose event stream has no attached client for `lease_ttl` (60 s) is cancelled;
  an app that died does not leave the GPU working for nobody.
- *Heartbeats.* The engine emits a heartbeat event every 5 s per running job; the client task
  turns it into `transcription_heartbeat:{task_id}`, so the existing reaper logic is unchanged.
- *Journal.* Each job appends completed window results and diarization artifacts to a journal
  file in scratch. After an engine restart, a re-attached job resumes from the journal instead of
  from zero. (At engine speeds a 4.7 h file is tens of seconds of GPU work, so the journal lands
  in M5, after idempotent re-run is proven.)
- *GPU faults.* A CUDA error that poisons the context makes the worker stop admitting, fail its
  jobs as `aborted(requeue)`, and exit non-zero for the supervisor to restart. The process is
  never signalled from outside (root `CLAUDE.md`): the container's stop grace period covers a
  drain, and the worker releases its context itself.

### 5.13 Upstream patch queue

Each item is offered upstream first. Until merged, it lives in a fork pinned by commit, listed in
`upstream/UPSTREAM_PRS.md` (the practice diar-native already has).

| # | Crate | Change | Why | Size |
|---|---|---|---|---|
| S1 | scriptrs | Explicit workspace-cache budget instead of `free / 2` | Second model on the card (X3) | small |
| S2 | scriptrs | Request priority and deadline in the scheduler; per-job round-robin | Live before batch; no head-of-line blocking | medium |
| S3 | scriptrs | Optional `Gate` hook before encoder batches and decode step groups | Global scheduling | small |
| S4 | scriptrs, speakrs | Device ordinal as a parameter, or accept an existing `cudakit::Runtime` | Multi-GPU in one process later; today worked around with one process per GPU | small |
| S5 | scriptrs | Accept device-resident features (or DevicePcm views) | Zero-copy front end (X5) | medium |
| S6 | scriptrs | Public VAD scan API over native Silero | Whisper path and live endpointing | small |
| S7 | scriptrs | Per-window result callback (for progress and for live partials) | Progress events; live | small |
| S8 | scriptrs | Pinned cubins for sm_80/86/89 as speakrs has | Cold start (X8) | build-only |
| P1 | speakrs | Optional `Gate` hook and cancel check before segmentation and embedding batches | Global scheduling, cancellation (X7) | small |
| P3 | speakrs | Segmentation and fbank entry points that read device-resident PCM | Zero-copy (X5) | medium |
| P4 | speakrs | 3080 Ti (and A10G) built-in recipes from our tuner runs | X11 | data only |

If upstream declines S2/S3/P1, the fork is permanent for those three small patches; the design
does not depend on any other patch being accepted.

---

## 6. Engine ↔ app contract

### 6.1 Shape

HTTP/1.1 and HTTP/2 with JSON bodies; Server-Sent Events for job events; WebSocket for live
audio; raw binary bodies for vectors. The OpenAPI 3.1 document is **generated from the Rust
types** (`utoipa`) and committed; the Python client and its pydantic models are **generated from
that document** and a CI test fails when they drift. gRPC was considered and not chosen: the app
has no gRPC stack, the nginx/PKI overlays and the browser already speak HTTP and WebSocket, and
SSE plus WebSocket cover the two streaming needs.

Every request type uses `#[serde(deny_unknown_fields)]`. An unknown field is `422`, not ignored.
This closes the trap documented in `transcription/CLAUDE.md`, where an old sidecar silently
ignored a `device` field and answered 200.

| Method and path | Purpose |
|---|---|
| `GET /healthz` | Liveness; 200 while the process serves |
| `GET /readyz` | 200 only when pinned models are loaded and verified; body lists per-model state |
| `GET /v1/capabilities` | Engine version, schema versions, devices, installed models with licence, languages, `translate`, `vocabulary_boost`, `timestamp_grid_ms`, measured timing error, resident/evicted state, limits, live capacity |
| `POST /v1/jobs` | Create a batch job (`202` + job id; `200` + existing job when the idempotency key is known; `429` when full) |
| `GET /v1/jobs/{id}` | State, progress, stage timings so far |
| `GET /v1/jobs/{id}/events` | SSE: `progress`, `heartbeat`, `warning`, `completed`, `failed`, `cancelled`, `aborted`; resumable with `Last-Event-ID` |
| `GET /v1/jobs/{id}/result` | Result JSON (zstd) when no `result_url` was given |
| `DELETE /v1/jobs/{id}?reason=user\|superseded` | Cooperative cancel |
| `POST /v1/embeddings:extract` | Voiceprints for given spans (§8); NDJSON stream of per-item results |
| `PUT /v1/voiceprint-indexes/{id}`, `PATCH`, `GET`, `DELETE` | Device-resident voiceprint index (§7.6) |
| `POST /v1/live/sessions`, `GET`, `DELETE /v1/live/sessions/{sid}` | Reserve, inspect, end a live session (control plane, app only) |
| `GET /live/v1/stream` (WebSocket) | Live audio in, events out (data plane, browser or app) |
| `POST /v1/models:load`, `:evict`, `GET /v1/models` | Admin: residency control |
| `GET /metrics` | Prometheus |

### 6.2 Job specification

```json
{
  "idempotency_key": "task-uuid:3",
  "class": "batch",
  "media": { "url": "https://minio/…presigned GET…", "audio_stream_index": 0,
             "expected_duration_s": 3758.2, "content_type": "video/mp4" },
  "result": { "url": "https://minio/…presigned PUT…", "inline_max_bytes": 0 },
  "asr": { "family": "auto", "model": null, "language": null, "task": "transcribe",
           "on_unsupported": "reroute", "beam_size": 5, "repetition_penalty": 1.0,
           "hallucination_silence_threshold": null,
           "vocabulary": ["OpenTranscribe", "PyAnnote"], "word_timestamps": true },
  "vad": { "threshold": 0.5, "min_silence_ms": 2000, "min_speech_ms": 250, "speech_pad_ms": 400 },
  "diarization": { "enabled": true, "return_centroids": true, "return_overlap": true,
                   "speaker_hints": { "min": null, "max": null, "num": null } },
  "speaker_attributes": { "gender": false },
  "match": { "index_id": null, "top_k": 3 },
  "post": { "assign_speakers": true, "boundary_smoothing": { "enabled": true } },
  "limits": { "max_duration_s": 21600 },
  "trace": { "traceparent": "00-…", "request_id": "…" }
}
```

It is the frozen `config_snapshot` the app already builds (`engine/config.py`), plus where the
media is. Privacy stays per call: `return_centroids`, `gender` and `match` are set by Python
after its gates (`voiceprints_allowed`, per-upload consent). The engine has no default that
returns biometric data.

### 6.3 Job lifecycle

```
queued → fetching → running(stage: prepare | transcribe | diarize | finalize) → completed
                                   ├→ cancelled      (user or superseded; terminal, not retried)
                                   ├→ aborted        (engine shutdown or GPU fault; requeue = true)
                                   └→ failed         (code, retryable flag, message)
```

- **Progress events** carry `stage` from the app's own vocabulary (`core/enums.TranscriptionStage`:
  `prepare | transcribe | diarize | finalize`; `speakers` stays a Python stage), a fraction, and
  audio-seconds done per stage, so the notification card renders steps as it does today
  (`test_transcription_stage_wire.py` remains the gate on the Python side).
- **Errors** have stable machine codes (`media_unreadable`, `no_audio_track`,
  `duration_limit_exceeded`, `model_unavailable`, `translation_unsupported`, `capacity`,
  `gpu_fault`, `internal`) and a `retryable` flag. The Python retry policy
  (`services/transcription_retry.py`) keys off the code, not the text.
- **Stage timings** separate `queue_ms` from work (`fetch_decode_ms`, `vad_ms`, `lid_ms`,
  `asr_ms`, `align_ms`, `diar_infer_ms`, `cluster_ms`, `post_ms`, `total_ms`), fixing the sidecar
  gap where queue time hid inside `duration_ms` (audit §5.8).

### 6.4 Result schema (`schema_version: "1.0"`)

```json
{
  "schema_version": "1.0",
  "job_id": "…", "idempotency_key": "task-uuid:3",
  "engine": { "version": "0.8.0", "git": "…", "device": "RTX 3080 Ti", "kernel_tier": "sm80" },
  "audio": { "duration_s": 3758.2, "speech_s": 3312.0 },
  "language": { "code": "en", "prob": 0.99, "source": "lid" },
  "asr": { "family": "parakeet", "model": "parakeet-tdt-0.6b-v3", "revision": "…",
           "precision": "fp16", "route_reason": "auto:language_in_set",
           "timing": { "grid_ms": 80, "offset_ms": -110, "refined": false } },
  "raw_segments": [ { "text": "…", "start": 0.48, "end": 4.10,
                      "words": [ { "word": "Hello", "start": 0.48, "end": 0.80, "probability": 0.97 } ] } ],
  "diarization": {
    "provider": "engine", "model": "pyannote-community-1", "revision": "…",
    "exclusive_segments": [ { "start": 0.41, "end": 4.22, "speaker": "SPEAKER_00" } ],
    "segments": [ … ],
    "overlap_info": { "count": 12, "duration": 9.4, "regions": [ … ] },
    "num_speakers": 3, "warnings": ["unsupported_hint:max"] },
  "speakers": [ { "label": "SPEAKER_00", "centroid_b64": "…1024 bytes, f32le…", "normalised": true,
                  "embedding_count": 412, "speech_seconds": 1290.5,
                  "matches": [ { "ref": "profile-uuid", "cosine": 0.83, "margin": 0.31, "band": "confident" } ] } ],
  "embedding_model": { "id": "wespeaker-voxceleb-resnet34-LM", "family": "pyannote-community-1",
                       "dim": 256, "revision": "…", "kernel": "speakrs-0.8.1" },
  "segments": [ { "start": 0.48, "end": 4.10, "speaker": "SPEAKER_00", "text": "…", "words": [ … ] } ],
  "stage_timings": { "queue_ms": 12, "fetch_decode_ms": 2100, "asr_ms": 2900, "…": 0 },
  "usage": { "gpu_ms": 4100, "audio_s": 3758.2 },
  "warnings": []
}
```

**Mapping to today's `RawInferenceResult`** (`engine/job.py:126-152`), done by the Python
adapter so everything after the seam is untouched:

| `RawInferenceResult` field | From |
|---|---|
| `language` | `language.code` |
| `raw_segments` | `raw_segments` (same keys: `text,start,end,words[{word,start,end,probability}]`) |
| `diarize_records` | `diarization.exclusive_segments` |
| `overlap_info` | `diarization.overlap_info` |
| `native_speaker_embeddings` | `{label: decode(centroid_b64)}`; labels are `SPEAKER_{i:02d}` in centroid order, the invariant in audit §5.6 |
| `speaker_gender` | `speakers[].gender` when requested and available |
| `diarization_provider` / `_model` | `diarization.provider` / `.model` (provenance: `record_transcription_run`) |
| `stage_timings` | `stage_timings` |

Two deliberate changes, both visible in the schema rather than silent: centroids are returned
**L2-normalised** and say so (today they are un-normalised and normalised client-side), and
`cosine` in `matches` is **raw cosine**, never OpenSearch's `(1 + cos) / 2` score; the Python
side must not pass it through `cosine_space` conversion (the repo-wide trap in root `CLAUDE.md`).

### 6.5 Versioning and compatibility

- Path version (`/v1`) for breaking changes; `schema_version` (semver) in every result; additive
  fields bump the minor.
- The app calls `/v1/capabilities` at start and on reconnect and refuses to dispatch to an
  engine whose major schema it does not know. Capabilities, not version sniffing, decide what the
  settings UI offers (families, models, languages, live).
- One contract test suite, **run against any engine build**, replays golden jobs and checks the
  result with tolerances (cosine for vectors, one segmentation frame for boundaries, WER band for
  text). It is the "golden `RawInferenceResult` contract test" the audit lists as missing.

### 6.6 What changes in the Python app

| Area | Change |
|---|---|
| New | `app/clients/engine/` (generated client), `transcription/engine_native.py` (job submit, SSE relay to progress/heartbeat/cancel, result → `RawInferenceResult`) |
| `tasks/transcription/core.py` | The GPU task becomes an **engine-client task** on a new `engine` queue with a threads pool sized for I/O (default 32). It holds no model and no GPU. `_process_and_save_critical` moves out of the slot-holding path because there is no slot |
| `tasks/transcription/preprocess.py` | No WAV is produced. It keeps metadata extraction and the waveform/rendition dispatch, and mints the presigned URLs |
| Speaker matching | Unchanged for batch (OpenSearch kNN in `SpeakerMatchingService`); it now reads centroids from the engine result |
| `services/voiceprint_extractor.py` (#1231 seam) | Calls `POST /v1/embeddings:extract` |
| Settings | `asr.family`, `asr.local_model`, live settings; capability-driven UI; 12 locales for every new string |
| Removed at GA | `transcriber.py`, `diarizer*.py`, `diar_sidecar_status.py`, `native_provision.py`, `vram_budget.py`, `host_memory_admission.py`, the three engine entry paths (`_GpuStage`, `_GpuRawStage`, split stages), gpu-split and gpu-scale overlays, the diar-native overlays. One release keeps the old path behind `engine.backend = python` for rollback, then it is deleted (repo rule: never two paths for one job) |
| Compose | `docker-compose.engine.yml` (+ `-gpu.yml`), started only through `./opentr.sh`; one `media-engine` service per GPU from `ENGINE_GPUS`, plus the router when there are two |

---

## 7. Live transcription, live diarization, live identification

### 7.1 End-to-end flow for browser-recorded audio

1. **Start.** The browser calls `POST /api/live/sessions` on FastAPI. Python authenticates, runs
   the legal gate and the privacy gates, checks the per-user session cap, creates the `MediaFile`
   row (status processing, `is_live`), builds or refreshes the user's voiceprint index on the
   engine if voiceprints are allowed (§7.6), and calls `POST /v1/live/sessions` on the engine with
   the session configuration and a prefix-scoped presigned POST policy for archival. The engine
   reserves capacity or answers `503`.
2. **Token.** Python returns `{ws_url, session_token}`. The token is a JWS (ES256) with
   `aud = engine`, `sid`, `sub`, `org`, limits and a 60 s expiry to connect. The engine holds only
   the app's **public** key.
3. **Capture.** `getUserMedia` (mono, with the browser's echo cancellation and noise
   suppression as user options) → an `AudioWorklet` that resamples to 16 kHz and emits 20 ms
   frames → 100 ms binary WebSocket messages. Default payload is PCM16 (256 kbit/s, trivial on a
   LAN). Opus at 24-32 kbit/s through WebCodecs `AudioEncoder` is negotiated when the server
   offers it and the browser supports it.
4. **Ingress.** The engine verifies the token and the `Origin`, binds the socket to the
   session, reorders by sample index, and writes to a host ring and a device PCM ring (30 s).
5. **Processing** (§7.3-7.6) emits events on the same socket.
6. **Archive.** The engine encodes received audio to FLAC segments (30 s) and uploads them
   under the session prefix as it goes, so a browser crash loses at most the last segment.
7. **Stop.** A `stop` control message (or the token's maximum duration; the app's existing
   limit is 120 minutes) flushes, emits the last finals and a `session.result`, uploads a
   `RawInferenceResult`-shaped result to the presigned URL and notifies the app.
8. **After.** Python concatenates the segments into the canonical media object, saves the live
   transcript through the normal save path, runs postprocess and enrichment, and, when the user
   setting "refine after recording" is on (default), dispatches an ordinary batch job on the
   archived audio. The refined transcript replaces the live one atomically; confirmed speaker
   identities carry over by time overlap.

### 7.2 Wire protocol (`/live/v1/stream`)

Client → server:

| Frame | Content |
|---|---|
| text `hello` | `{token, codec: "pcm16" | "opus", sample_rate: 16000, resume: {last_event_id, next_sample} | null}` |
| binary audio | `u8 type=1 · u32 seq · u64 first_sample_index · payload` |
| text `pin` | `{speaker: 2, ref: "profile-uuid"}` after the user confirmed an identity in the app |
| text `stop` | end of session |

Server → client (text JSON, each with a monotonically increasing `event_id`):

| Event | Content |
|---|---|
| `ready` | negotiated codec, limits, model, commit policy |
| `partial` | `{utterance, words[{word,start,end,probability,speaker?}], stable_until}`: replaces the open utterance's unstable tail |
| `final` | `{utterance, words[…], speaker}`: immutable |
| `speaker.new` | `{speaker: 3, first_heard: 81.2}` |
| `speaker.merge` | `{from: 3, into: 1}`: the only way a number ever changes |
| `speaker.suggestion` | `{speaker: 1, candidates: [{ref, cosine, margin}], band, evidence_s}` (§7.6) |
| `throttle` | the client is sending faster than allowed |
| `error` / `end` | terminal, with a code |

Transport choice. WebSocket is the default because it passes through the existing nginx, PKI and
mTLS overlays and needs no new infrastructure. WebRTC would add jitter buffering and NAT traversal
but needs ICE/TURN servers, which is the wrong trade for a self-hosted product whose capture is a
single mono stream. WebTransport is the likely successor (datagrams, no head-of-line blocking) and
the session layer is written against a `Transport` trait so it can be added. A server-to-server
client (a meeting bot, a telephony bridge) uses the same WebSocket protocol with a service token.

Disconnects: the session survives 30 s. `hello.resume` continues from `next_sample`; the server
replays events after `last_event_id` from a bounded log. After the grace period the session is
stopped and finalised with what it has. An abandoned-session sweeper in Python reconciles
`GET /v1/live/sessions` against its rows.

### 7.3 Live ASR on the batch weights (default)

Per session, every `hop` (Parakeet 320 ms, Whisper 1000 ms), if the streaming VAD saw speech
since the last hop:

1. Form the **trailing window**: audio from the last committed word boundary (minus 1 s of
   context) to now, capped at 20 s (Parakeet) or 28 s (Whisper).
2. Submit it as one window at class `Live` with deadline `now + hop`. It joins the same length
   bucket batches as any other window; several sessions' windows batch together.
3. Compare the new hypothesis with the previous one for this window (**LocalAgreement-2**,
   Macháček et al. 2023): the longest common word prefix that is also older than `now − 0.6 s` is
   **committed** and emitted as `final`; the rest is emitted as `partial`.
4. **Endpointing:** 600 ms of VAD silence commits everything pending for the utterance and
   resets the window, which bounds finalisation latency and window length.
5. Word times are the window's times shifted to the session timeline, with the model offset.

Cost [E]: one Parakeet re-decode of a 10-20 s window is of the order of 10-20 ms on the 3080 Ti
(from the published 5090 single-utterance rate scaled by about 0.35), about three times a second,
so roughly 3-6% GPU duty per talking session; batching across sessions lowers it. Whisper turbo
costs a full fixed 30 s encoder pass per hop (about 40-60 ms [E]) plus a short decode, once a
second: roughly 6-10% per talking session. E6 replaces these with measurements.

**Optional streaming profile (L2).** `live.asr = "streaming"` loads a Nemotron cache-aware model
through scriptrs' `StreamingModel`; chunks of all sessions are batched once per chunk interval
under the same gate. It is the right profile for the AWS live pool at scale and for sub-300 ms
partials. It is not installed by default (extra 1.3 GB, different licences).

### 7.4 Latency budget and targets (3080 Ti, 8 concurrent talking sessions, batch backlog present)

Partial latency = client batching (≤ 100 ms) + network + wait for the next hop (0 to hop) +
gate wait (≤ one quantum, 40 ms) + compute.

| Metric | Parakeet (default) | Whisper turbo | Streaming profile |
|---|---|---|---|
| First partial word after it is spoken, p50 / p95 | ≤ 400 / 700 ms | ≤ 1.2 / 2.0 s | ≤ 300 / 450 ms |
| Finalisation (word becomes immutable), p50 / p95 | ≤ 1.2 / 2.0 s | ≤ 3.5 / 5.0 s (the paper reports 3.3 s) | ≤ 1.3 / 1.8 s at 1120 ms look-ahead |
| Finalisation after end of utterance | ≤ 0.9 s | ≤ 1.6 s | ≤ 0.9 s |
| Gate wait for a live quantum, p99 | ≤ 50 ms | ≤ 50 ms | ≤ 50 ms |
| Generic speaker number for a new speaker, p50 / p95 after onset | ≤ 1.5 / 2.5 s | same | same |
| Identity suggestion, p50 / p95 of that speaker's speech | ≤ 3 / 6 s | same | same |
| Index scoring call, p99 (N ≤ 100 k profiles) | ≤ 1 ms | same | same |

These are acceptance targets for M6; the measurement method is in §9.5.

### 7.5 Live diarization with stable speaker numbers

Built on speakrs' public `SegmentationModel` and `EmbeddingModel` (the same weights as batch),
following the online design of Coria et al. 2021 (the `diart` method):

1. Every 500 ms, run segmentation on the trailing 10 s window from the device PCM ring (class
   `Live`; windows from all sessions batch together).
2. Powerset decode gives up to three **local** speakers with frame activity for that window.
3. For each local speaker with at least 0.5 s of non-overlapped speech in the window, extract a
   masked embedding (overlap-cleaned mask, as the batch pipeline does).
4. **Map local to global.** Solve the assignment between this window's local speakers and the
   session's centroids by cosine distance with the constraint that two local speakers of one
   window cannot map to the same global speaker. A local speaker farther than `delta_new` from
   every centroid, with enough speech, creates a **new global speaker**; the session number is the
   order of first speech (Speaker 1, Speaker 2, …).
5. **Update** a centroid only from embeddings backed by enough clean speech (`rho_update`), as a
   running sum, so short interjections cannot drag it.
6. **Stability rules.** Numbers are never reused or reordered. If two centroids stay closer than
   `merge_cosine` (0.80) for `merge_patience` updates, the engine emits `speaker.merge{from, into}`
   and the client relabels; nothing else renumbers. A `pin` from the app (user-confirmed identity)
   makes a centroid an anchor that is never merged away.
7. **Labelling words.** Frame decisions are aggregated over overlapping windows with a
   configurable look-back (default 1.0 s). `final` words carry the aggregated label; `partial`
   words carry a provisional one.

At stop, the batch pipeline (full VBx) can re-diarize the archive (the refine job). Live labels
are mapped onto the refined clusters by maximum time overlap so pins and confirmations survive.

Cost [E]: two 10 s segmentation windows per second and at most six embeddings per second per
session, well under 1% of a 3080 Ti per session; state is host-side centroids plus the 0.96 MB
device ring.

### 7.6 Live identification against enrolled profiles

**Ownership.** Which profiles a user may be matched against is a privacy and tenancy decision.
Python makes it (`voiceprints_allowed`, per-upload consent, organisation sharing rules) and
pushes the resulting set. The engine never queries Postgres or OpenSearch and never persists an
index to disk.

**Index.** `VoiceprintIndex` is one device tensor `[capacity, 256]` of L2-normalised FP32 rows,
a row-id table (opaque references chosen by the app), a `version`, a `scope` (user or
organisation) and a TTL.

| Call | Semantics |
|---|---|
| `PUT /v1/voiceprint-indexes/{id}` | Full snapshot: binary body = header (count, dim, model id + revision, version) + ids + vectors. Rejected with `409` if the embedding model revision differs from the engine's (no cross-model matching, ever) |
| `PATCH …/{id}` | Delta: upserts and deletes with `base_version` → `new_version`; `409` on a version mismatch, after which the app sends a snapshot |
| `GET …/{id}` | `{version, count, bytes, loaded_at, sessions}` |
| `DELETE …/{id}` | Drop now |

**Keeping it in sync.** Loaded at session start (step 1 of §7.1): Python compares its current
version with `GET`, sends a snapshot or nothing. While any session uses the index, Python's
existing change points for voiceprints (profile created, updated, merged, deleted; consent
revoked; erasure) publish to a Redis stream; a small sync task turns each into a `PATCH` to every
engine that reports the index. Three safeguards make staleness bounded rather than assumed away:
the engine evicts an index 15 minutes after its last session; every session re-checks the
version every 30 s through the app; and a delete (revocation, erasure) is also applied by version
bump, so a missed `PATCH` is repaired at the next check. Because the index is memory-only, the
erasure and retention sweeps have nothing to clean on the engine.

**Scoring.** For each global speaker whose centroid changed this step: one GEMM
`centroids · indexᵀ` and a top-k kernel, all on the device; only `k` ids and scores come back.
Arithmetic: 10 k profiles × 256 = 2.56 M multiply-adds per query (microseconds); 1 M profiles =
256 M (about a millisecond) and 1 GB of device memory, which is the multi-tenant cloud case where
indexes are per organisation and LRU-evicted under the governor's cap.

**Confidence handling.** The engine reports evidence; it never decides identity.

| Band | Rule (defaults, calibrated in E10) | What the UI does |
|---|---|---|
| `confident` | cosine ≥ 0.75 **and** margin over the runner-up ≥ 0.10 **and** ≥ 3 s of that speaker's clean speech **and** the same top candidate on 2 consecutive updates | Shows "Speaker 1 — looks like *Name*?" with accept / reject |
| `possible` | 0.55 ≤ cosine < 0.75, or margin too small | Shows a quieter hint, expandable candidate list |
| `unknown` | below | Nothing; the generic number stays |

- A suggestion is **never applied on its own** to stored data. Accepting it goes through the
  app's existing suggestion-confirmation path (provenance `voice_match`), then the app sends
  `pin`. This is the same rule the repo applies to LLM speaker suggestions.
- Hysteresis: a shown suggestion is withdrawn only if its score stays below the `possible`
  floor for 5 s or another profile beats it by the margin; flicker is treated as a defect.
- The 0.75 default equals the confidence the indexer already trusts for voiceprint suggestions
  (`tasks/CLAUDE.md`), and the measured separation on this stack is wide (same-speaker mean 0.85,
  different-speaker mean 0.09 [M, `transcription/CLAUDE.md`]). E10 measures false-accept and
  false-reject rates on enrolled-speaker trials built from AMI speakers that recur across
  meetings, and fixes the thresholds; the acceptance target is ≤ 1% false accepts in the
  `confident` band.
- The same index and scoring serve batch jobs (`match.index_id`), so "matching against enrolled
  voiceprints" is one mechanism. For batch, Python may keep OpenSearch kNN as the system of
  record for very large libraries; both return raw cosine on the same model, so they agree.

### 7.7 Scheduling and capacity

Live quanta are class `Live` (§5.3). Capacity on a 3080 Ti follows from duty: at ≤ 50% live duty
and about 5% per talking Parakeet session [E], roughly 8-10 simultaneous talkers with batch work
still progressing in the other half; with the streaming profile, tens of sessions. The engine
publishes `live_sessions_active`, `live_duty` and `live_capacity_estimate`; session creation uses
them for the `503` decision and the AWS autoscaler uses them as its signal.

### 7.8 Failure handling

| Failure | Behaviour |
|---|---|
| Browser disconnects | 30 s resume window; then finalise from what was received; archive segments remain |
| Engine restarts | Session ends with `error: engine_restart`; the client reconnects to a new session on the same file; archive and already-saved finals are kept; refine covers the gap |
| GPU overload | Partials are skipped before finals are delayed (a hop is dropped if its deadline passed); the `partial_skipped` counter is an SLO input |
| Index out of date | Version check fails → app snapshot → suggestions pause, numbers continue |
| Token expires mid-session | The app renews with a control call before expiry; the engine closes with `4004`-style code on revocation, mirroring `/ws` |

### 7.9 Frontend notes

`MediaRecorder` with no timeslice (today) is replaced for live mode by the `AudioWorklet` path;
record-then-upload stays for non-live recording. New UI: live transcript view with unstable-tail
styling, speaker chips with numbers, suggestion accept/reject, a "refining…" state. All strings in
the 12 locales; light/dark parity. Browser-side inference (ORT-web, LiteRT.js) was considered for
live segmentation and rejected for v0.8.0: it would be a second implementation of the model with
its own accuracy (the audit notes ORT-web WebGPU has no LSTM), while the server path costs under
1% of a GPU per session.

---

## 8. Speaker-embedding migration API

**Goal.** After the upgrade there is one voiceprint space: WeSpeaker ResNet34-LM as shipped in
pyannote community-1, 256-d, extracted by the engine. `speakers_v3` (512-d) and `speakers_v4`
(256-d, produced by pyannote/ONNX code paths) are both re-embedded from stored segment
timestamps into a new index, then removed.

**Engine call.**

```
POST /v1/embeddings:extract            (class: backfill by default; interactive for single-speaker UI actions)
{
  "idempotency_key": "migrate:file-uuid:embrev-…",
  "media": { "url": "…presigned GET…", "audio_stream_index": 0 },
  "items": [ { "ref": "speaker-uuid-1", "spans": [[12.40, 19.85], [44.10, 51.00], …] },
             { "ref": "speaker-uuid-2", "spans": [ … ] } ],
  "policy": { "max_spans_per_item": 8, "max_seconds_per_item": 90, "min_span_s": 1.0,
              "prefer": "longest_non_overlapped", "pool": "duration_weighted_mean" }
}
→ application/x-ndjson, one line per item as it completes, then a trailer:
{ "ref": "speaker-uuid-1", "embedding_b64": "…", "normalised": true, "spans_used": 6,
  "speech_seconds": 41.3, "quality": { "intra_cosine_mean": 0.81 }, "status": "ok" }
{ "ref": "speaker-uuid-2", "status": "insufficient_speech" }
{ "trailer": { "embedding_model": { "id": "…", "revision": "…", "dim": 256 }, "decode_ms": 1800, "gpu_ms": 95 } }
```

Properties the migration needs, and how the engine provides them:

- **One decode per file**, however many speakers it has; all spans of all items go through
  `embed_batch` together. The file is decoded as a stream; only requested spans are uploaded.
- **Same quantity as inline centroids** (§5.9), so a migrated profile matches a newly
  diarized speaker. E8 verifies this before the migration is trusted (target cosine ≥ 0.95
  between a migrated vector and the inline centroid of the same speaker and file).
- **Quality signal.** `intra_cosine_mean` over the spans used flags a "speaker" row that is
  really two people; Python quarantines low-quality results from profile centroids instead of
  silently averaging them in.
- **Resumable and idempotent.** Keyed by file and embedding-model revision; a repeat returns the
  cached result for 24 h. The NDJSON stream lets Python persist per item.
- **Polite.** Backfill class: it uses GPU time only when nothing else wants it and has a
  guaranteed minimum share so it finishes.
- **Model identity in every response**, and stored with every vector. An index or profile whose
  vectors carry a different revision is never compared (`409` on index upload).

**Python side (outline; the plan for it belongs to the app team).** Create `speakers_v5` with
`embedding_model_revision`; walk files with speakers (cursor paging, a fan-out message per file
carrying only that file's speaker ids, per `tasks/CLAUDE.md`); call the engine; write per-file
speaker vectors; recompute profile centroids from member speakers; switch the alias; verify
counts; delete v3/v4 and their code. Files whose media is gone keep their names but have no
voiceprint and are reported, not guessed. Privacy gates apply per file exactly as for a new
upload. Sizing [E]: decode dominates (roughly 2-4 s per audio hour per core for compressed
media); the GPU cost is negligible; a 1 000-hour library on 8 decode workers is of the order of
10 minutes of wall time.

---

## 9. Testing, parity and benchmark strategy; acceptance targets

### 9.1 Test layers

| Layer | What | Where it runs |
|---|---|---|
| Unit and property (`proptest`) | Window planners; word assembly; DTW; LocalAgreement (a committed word never changes); online clustering (a speaker number is never reused); gate invariants on a simulated clock (priority order, quantum bound, no starvation, deficit accounting); governor (leases never exceed budget; eviction order) | every lane, CPU only |
| Concurrency | `loom` models for the gate and the lease table | CPU, nightly |
| Kernel parity | Every device kernel has a scalar Rust reference in the same crate; GPU output is compared element-wise at a tolerance set per precision (the pattern in speakrs' `tests/`) | GPU, wave run |
| Layer parity | Stored activations exported from the reference implementation (PyTorch `openai/whisper`, NeMo, pyannote) by pinned scripts; per-layer comparison in FP32 | GPU, wave run |
| End-to-end model parity | FP32 greedy token-exact against the reference on a fixture set; FP16 by token agreement and WER | GPU, wave run |
| Contract | Golden jobs against any engine build with tolerances (cosine ≥ 0.999 for vectors, ± one segmentation frame for boundaries, never byte equality); OpenAPI and generated-client drift; `deny_unknown_fields` behaviour | CPU for schema, GPU for golden |
| App integration | Existing Python gates stay: `test_pipeline_execution_matrix.py`, `test_transcription_stage_wire.py`, `test_user_cancel_cooperative.py`, `test_file_provenance_hooks.py`, plus an "engine actually served" test (the #669 lesson) | live stack, wave run |
| Fuzzing (`cargo-fuzz`) | Live frame parser and control JSON; job spec; PCM/WAV sniffing; Opus packet path; FLAC segment writer; NDJSON; index snapshot header. Native decode fast path is differentially fuzzed against ffmpeg output | nightly, corpus committed |
| Fault injection (`fail` points) | Allocation failure mid-batch; ffmpeg crash; stalled fetch; client disconnect storm; result PUT failure; simulated context loss | wave run |
| Soak | 24 h mixed live + batch + backfill; no VRAM or RSS growth; no stuck job | before each milestone exit |
| Shadow mode | The engine processes real uploads at backfill priority alongside v0.7.0; results are diffed and discarded | owner's stack, before the default flips |

Fuzzing "of decoders" is addressed in two ways: the decoders we do not own (FFmpeg) run in a
sandbox with no network and tight limits, so a decoder bug is contained rather than assumed
absent; everything we parse ourselves is fuzzed.

### 9.2 Benchmark protocol

- **Baseline first.** v0.7.0 measured on the same GPUs with the audit's protocol (§9 there):
  timer fix Q1 only, phases retargeted off GPU 0 (Q8). The 3080 Ti (GPU 1) is the reference card;
  the A6000 on GPU 2 is used when idle. This is milestone M0 and nothing is claimed before it.
- **Data.** AMI test split (16 meetings, `Mix-Headset`) and a stratified ICSI subset from
  `/mnt/nas/datasets/speech` with their RTTM and text references; the ladder
  `benchmark/test_audio/{0.5h,1.0h,2.2h,3.2h,4.7h}`; the hand-labelled 2 282-word clip from
  diar-native for word timing. To add: AMI word-level alignments (the NXT annotations, same
  CC-BY-4.0 licence) for word timing at scale, and a FLEURS subset for language routing and the
  non-English Whisper path.
- **One scorer for both systems.** `ot-eval` reads both engines' outputs in one format and calls
  one implementation per metric: WER and cpWER through `meeteval` with the Whisper normaliser
  (the tool `score_earnings21_cpwer.py` already uses); DER and JER at collar 0 and 0.25 with
  overlap scored; word timing as median / mean / p95 of |Δstart| and |Δend| over matched words,
  raw and offset-corrected.
- **Throughput.** RTFx = audio seconds / wall seconds from job accepted to result stored.
  Closed-loop clients at concurrency 1, 2, 4, 8, 16 on the ladder and on a short-clip mix; median
  of three runs; machine otherwise idle. Report aggregate and per-file p50/p95.
- **Memory.** VRAM by NVML at 10 Hz plus the governor's high-water marks; host memory from the
  container's cgroup peak.
- **Cold start.** Container start → `/readyz`, with a cold and a warm page cache; first-job
  penalty.
- **Live.** A replay client feeds real-time audio with known word times over the WebSocket;
  latency = event arrival − reference word end, for partial and final; with and without a batch
  backlog; 1, 4, 8 sessions.

### 9.3 Acceptance targets

B = the v0.7.0 baseline measured in M0 on the same card and data. Targets with a number are
commitments to test; where the number is derived from a published figure it is marked [E] and
will be restated after E1.

**Accuracy (must hold before a family becomes selectable by default).**

| Metric | Whisper path (CTranslate2 backend) | Whisper path (native) | Parakeet path |
|---|---|---|---|
| WER, AMI test and ICSI subset | within ± 0.2 abs of B (same library, same weights) | ≤ B + 0.3 abs | reported; must be ≤ B + 1.0 abs on English (published results suggest it is lower) |
| cpWER | within ± 0.5 abs of B | ≤ B + 0.5 abs | reported; ≤ B + 1.0 abs |
| Word start error, median (raw / offset-corrected) | ≤ 45 / 15 ms | ≤ 45 / 15 ms | ≤ 120 / 60 ms; p95 ≤ 300 ms |
| Non-English WER (FLEURS subset) | within ± 0.3 abs of B | ≤ B + 0.5 abs | n/a outside its 25 languages |
| Language routing | wrong-family routes ≤ 1% of files; zero Parakeet runs on a language outside its set with LID probability ≥ 0.8 | | |

| Metric | Diarization and embeddings |
|---|---|
| DER (collar 0 and 0.25), AMI and ICSI | ≤ B + 0.5 abs per set |
| JER | ≤ B + 1.0 abs |
| Speaker-count exact match | ≥ B − 2 points |
| Centroid vs v0.7.0 native centroid, same file and speaker | cosine ≥ 0.98 median (informational: both are re-embedded anyway) |
| Migration vector vs inline centroid | cosine ≥ 0.95 median, ≥ 0.90 p05 |

**Throughput and resources on the RTX 3080 Ti.**

| Metric | Target | Basis |
|---|---|---|
| Aggregate RTFx, Parakeet + diarization, concurrency 8, ladder | ≥ 300x and ≥ 8 × B | [E]: 4011x published on a 5090 × ~0.35 for the card ≈ 1 400x ASR; ~600x diarization from the A10's 432x incl. start-up; serial on one GPU ≈ 420x; minus decode and overheads |
| Aggregate RTFx, Whisper turbo native + diarization | ≥ 120x and ≥ 3.5 × B | [E]: encoder ≈ 2.3 TFLOP per 30 s window; with FP16 tensor cores and continuous decoder batching ≈ 200-300x ASR-only |
| Aggregate RTFx, Whisper turbo via CTranslate2 backend | ≥ 60x and ≥ 1.7 × B | cross-request window batching, no Python |
| Per-file RTFx at concurrency 8 vs concurrency 1 | ≥ 40% of the single-file value for the shortest file | per-job round-robin; B collapses to about 13% (39x → 5x on the A6000 [M]) |
| 1 h file, single job, Parakeet / Whisper turbo native | ≤ 15 s / ≤ 40 s | from the above |
| Peak VRAM, default profile (both families + diarization + 4 live sessions) | ≤ 10.5 GB | §5.5 budget 8.75 GB + elastic use, 1.5 GB left |
| Engine host RSS at concurrency 8 on the ladder | ≤ 4 GB | file-backed PCM; today 2 GB per task |
| H2D audio bytes per job / PCM bytes | ≤ 1.05 (after M5) | the "audio on the device once" check, read from a counter |
| Cold start to ready, warm / cold page cache | ≤ 20 s / ≤ 60 s | weights 3 GB FP16 + graph capture |
| Cancel reaction time, p99 | ≤ 300 ms | one quantum + one block |
| Live | §7.4 | |

**Reliability gates.** Zero lost jobs across the fault-injection suite; zero cross-job impact
from one job's failure; 24 h soak flat in VRAM and RSS; SIGTERM drain completes within the stop
grace period with every job terminal or `aborted(requeue)`.

---

## 10. Build, release, supply chain, security, observability

### 10.1 Rust practice

- **Workspace lints** in `[workspace.lints]`: `clippy::all`, `clippy::pedantic` selectively,
  `clippy::undocumented_unsafe_blocks = deny`, `unsafe_op_in_unsafe_fn = deny`,
  `missing_docs = warn` on public items; `cargo clippy --workspace --all-targets -- -D warnings`
  and `cargo fmt --check` are commit gates; `cargo nextest` for tests; `cargo llvm-cov` for
  coverage with a ratchet floor, as the backend does.
- **Errors.** `thiserror` enums per library crate with stable machine codes at the API edge; no
  `anyhow` in libraries; no `unwrap`/`expect` outside tests and startup invariants
  (`clippy::unwrap_used = deny` in library crates); panics on GPU threads are caught at the runner
  boundary, fail the affected jobs and trigger a worker restart rather than poisoning shared state.
- **Unsafe and FFI policy.** `#![forbid(unsafe_code)]` in every crate except `ot-gpu`, `ot-dsp`,
  `ot-whisper`, `ot-asr-ct2`. In those: each `unsafe` block carries a `// SAFETY:` comment; raw
  device pointers never cross a crate boundary (only `DeviceTensor`/`PcmView`); CUDA graph capture
  follows cudakit's contract (buffers outlive graphs; teardown under the exclusive-device lock);
  FFI lives in dedicated crates with a safe wrapper and no logic. `cargo geiger` output is
  published per release; Miri runs on the pure-Rust unsafe (staging buffers, arenas).
- **Async.** tokio for I/O only; structured concurrency (`JoinSet`, cancellation tokens); no
  blocking call on a runtime thread (`clippy::await_holding_lock`, a debug-build watchdog on
  poll time); bounded channels everywhere.
- **Benchmarks.** `criterion` for CPU hot paths (resample, VAD, DTW, VBx step, word assembly,
  protocol parse) with stored baselines; GPU kernels are timed by CUDA events through
  `ot-engine tune --dry-run` (the method of speakrs' tuner: warm-up, alternating order, medians).

### 10.2 CUDA build reproducibility

- Host crates build with **no CUDA toolkit**; at run time only `libcuda` (from the driver) and
  cuBLAS/cuBLASLt are loaded, by versioned soname, through cudakit.
- Device kernels are compiled **offline** (`cargo xtask kernels build`) in a builder image pinned
  by digest that carries the pinned cuda-oxide revision, its toolchain and `ptxas`. Outputs (PTX
  per tier, exact cubins for sm_75/80/86/89/90/120, a manifest of SHA-256 digests and entry
  points) are **committed** in generated artifact crates, the scheme `cudakit-build` implements.
- CI runs `xtask kernels check` (artifacts match the manifest; entry points match the host's
  expectations; PTX ISA ≤ the version the oldest supported driver can JIT) and, in a job using
  the builder image, rebuilds the PTX and compares bytes.
- Fallback if cuda-oxide blocks us (R7): cudakit loads any PTX or cubin, so a kernel can be
  written in CUDA C and compiled by `nvcc` in the same offline step without changing host code.
- The driver's JIT cache (`CUDA_CACHE_PATH`) lives on the models volume so PTX-only modules
  (scriptrs today) are compiled once per driver version, not once per start.

### 10.3 Dependencies and supply chain

- `cargo-deny`: advisories (deny), licences (allow-list: Apache-2.0, MIT, BSD-2/3, ISC, Zlib,
  Unicode, MPL-2.0; everything else needs a written exception), bans (duplicate majors of
  `cudarc`-class crates; a second copy of cudarc would open its own libraries, per cudakit's
  README), sources (crates.io plus the two pinned forks only).
- `cargo-about` generates `THIRD_PARTY_LICENSES`; a model-licence notice is generated from the
  model manifest (CC-BY-4.0 requires attribution for Parakeet and community-1; MIT for Whisper,
  Silero and segmentation-3.0).
- `cargo-auditable` embeds the dependency list in the binary; `cargo-vet` records audits for
  new dependencies; a CycloneDX SBOM is produced per image.
- `Cargo.lock` committed; builds use `--locked`; updates happen in their own PRs (the backend's
  pinning rule, #492). Base images are pinned by digest.
- Forks of speakrs/scriptrs are pinned by commit, with each patch listed against its upstream PR.
- Images are signed and carry provenance per `docs/design/container_image_signing_plan.md`;
  Trivy gates publication (repo and owner rule).

### 10.4 Container images

| Image | Contents | Size driver |
|---|---|---|
| `davidamacey/opentranscribe-engine:<v>-cuda-amd64` | `ot-engine`, pinned FFmpeg from `backend/docker/ffmpeg.sh`, cuBLAS/cuBLASLt runtime; **no** cuDNN, no CUDA runtime, no Python | cuBLAS ≈ 0.8 GB [P] |
| `…-engine:<v>-cuda-ct2-amd64` | plus CTranslate2 and cuDNN; needed for GPU Whisper until the native runtime is the default | cuDNN ≈ 1.2 GB [P] |
| `davidamacey/opentranscribe-engine-lite:<v>-cpu-{amd64,arm64}` | speakrs CPU backend + CTranslate2 CPU (int8) | small |

Multi-stage builds; runtime stage on a `-slim` base; non-root user 1000:999 (the UID/GID the
models volume already uses); read-only root filesystem; `cap_drop: ALL`; `no-new-privileges`;
writable paths are the scratch volume and the models volume only; `HEALTHCHECK` on `/healthz`;
`stop_grace_period` long enough to drain. Capability lives in the repository name and is
restated in the tag, and the platform set is asked from `scripts/docker-build-push.sh
list-platforms`, following issue #680's rule. Models are not baked in: `ot-engine models pull`
fetches pinned revisions with SHA-256 verification into the models volume, records licences, and
`models export|import` moves a bundle to an air-gapped host. `/readyz` turns 200 only after a
golden-clip smoke run per pinned model.

### 10.5 Security of the engine API

| Concern | Control |
|---|---|
| Who may call | The engine port is never published on the host. Every control-plane request carries a short-lived JWS (ES256; `aud`, `exp` ≤ 60 s, `jti`, scopes `jobs`, `live`, `index`, `admin`) minted by the app; the engine holds only the public key (mounted, rotatable by key id). mTLS between app and engine in multi-node deployments. Live sockets use a per-session token minted the same way. Algorithms are FIPS-approved and rustls uses the `aws-lc-rs` provider so the `FIPS_MODE` suites can cover the engine |
| No ambient data access | The engine has no database or search credentials. Media and results travel by presigned URL; hosts must match a configured allow-list; redirects are not followed; resolved addresses are checked against the allow-list (SSRF) |
| Paths | Only under configured scratch roots, opened beneath a directory handle (`cap-std`), symlinks not followed |
| Untrusted media | The Rust side downloads to the scratch spool with a size cap; the FFmpeg child runs as a separate user with no network, a seccomp allow-list, CPU-time and address-space limits scaled to the declared duration, and only a pipe back to the engine. A crash or timeout fails one job |
| Input limits | Max duration, sample rate, channels, windows, vocabulary terms, job-spec bytes (256 KiB), index size, live message size (64 KiB), live send rate (≤ 4× real time), sessions per subject |
| Biometric data | Centroids and matches are returned only when the request says so; indexes are memory-only with TTL; logs and traces never contain transcript text, audio or vectors |
| Scratch | Spool and journal files are created 0600 and deleted at job end; the existing tmpfs scratch overlay keeps them out of persistent storage where required |

### 10.6 Observability

- **Metrics** (Prometheus, `/metrics`): `engine_jobs_total{class,outcome}`,
  `engine_stage_seconds{stage,family}`, `engine_queue_wait_seconds{class}`,
  `engine_backlog_audio_seconds{class}`, `engine_audio_seconds_total{family}`,
  `engine_gpu_busy_seconds_total{model,class}`, `engine_quantum_seconds{model,op}`,
  `engine_gate_wait_seconds{class}`, `engine_batch_size{model,op}`,
  `engine_vram_bytes{kind}` (weights, workspace, pcm, index, free),
  `engine_model_state{model}`, `engine_evictions_total{kind}`, `engine_asr_route_total{family,reason}`,
  `engine_live_sessions`, `engine_live_duty`, `engine_live_latency_seconds{kind}`,
  `engine_live_partials_skipped_total`, `engine_errors_total{code}`. The existing
  `pipeline_stage_duration_seconds` on the Python side is fed from the result's stage timings so
  dashboards keep working.
- **Traces**: OpenTelemetry over OTLP; the app's `traceparent`/`request_id` is propagated; one
  span per job and stage; quantum spans sampled.
- **Logs**: structured JSON with job id and trace id, no content.
- **Per-job timing** is in every result (§6.3), which is what issue #1171 (persisted stage
  records, RTF, waterfall) needs.

### 10.7 Service-level objectives

| SLO | Objective |
|---|---|
| Readiness | ≥ 99.5% per month outside planned upgrades |
| No lost work | 100% of accepted jobs reach a terminal state or `aborted(requeue)` |
| Interactive queue wait | p95 ≤ 2 s |
| Batch completion (backlog below capacity) | p95 ≤ duration / 100 + 30 s (Parakeet); ≤ duration / 40 + 30 s (Whisper turbo) on the reference card |
| Live | §7.4 targets; ≤ 1% of hops skipped |
| Error budget policy | A burnt live budget lowers `live_duty_cap`; a burnt batch budget is a scale-out signal in the cloud and an alert at home |

---

## 11. AWS scale-out

**Unit of scale: one engine pod per GPU.** The engine already multiplexes users inside the
process, so there is no GPU time-slicing or MPS layer.

| Instance family | GPU | Role | Notes |
|---|---|---|---|
| **G6e** (`g6e.2xlarge`, `g6e.4xlarge`) | 1 × L40S, 48 GB | Default batch pool | Enough memory for every model resident with large batches; pick the size by CPU need (decode and clustering are CPU work; upstream benchmarks used 16 cores per GPU) |
| **G6** (`g6.xlarge`, `g6.2xlarge`) | 1 × L4, 24 GB | Small tenants, live pool at low volume | Lowest hourly cost; the L4 is slow per GPU (speakrs 310x vs 432x on an A10 and 1453x on a 4090 [P]) |
| **G5** (`g5.2xlarge`) | 1 × A10G, 24 GB | Alternative batch and live | Ampere sm_86: the same kernel tier and tuning as the 3080 Ti, so homelab results transfer |
| **G7e** | RTX PRO 6000 Blackwell, 96 GB | Maximum per-GPU throughput | AWS states up to 2.3× G6e inference performance [P]; the sm_120 kernel tier exists upstream. Use when measured cost per audio hour is better |
| P-family | A100 / H100 | Not planned | These models are small; the price is for memory and interconnect we do not use |

The choice between them is made by measurement, not by this table: milestone M8 produces
**cost per audio hour** = hourly price ÷ audio hours processed per hour, per family, per ASR
family, at the pool's real mix. Prices are deliberately not quoted here.

**Queues.** Three SQS standard queues by class (interactive, batch, backfill), each with a dead
letter queue after three receives. A message is the job spec with presigned URLs. Engine pods
long-poll (pull model, so backpressure is natural), extend visibility with their heartbeat
(`ChangeMessageVisibility`), and delete on a stored result. Ordering is not needed; duplicates are
harmless because the job is idempotent on its key and the result object's existence is the
commit. Results go to S3 by presigned PUT; a completion event goes to an `engine-events` queue
that Python workers consume to run finalize and postprocess. The engine needs no IAM permission
on user data.

**Scaling signals (KEDA, with Karpenter provisioning nodes).**

| Pool | Primary signal | Guardrail | Scale-in |
|---|---|---|---|
| Batch | `backlog_audio_seconds ÷ (target_drain_seconds × pod_audio_seconds_per_second)`; backlog is published by the app at dispatch (it knows durations); pod throughput is the measured `engine_audio_seconds_total` rate. Target drain 300 s | Queue-wait p95 above its SLO adds a step. `ApproximateNumberOfMessagesVisible` is only a fallback because messages vary by 1000× in audio length | To zero when idle; Spot |
| Live | `live_sessions ÷ (0.6 × live_capacity_estimate)` | Session-creation `503`s > 0 adds a step | Never while sessions are open: the pod marks itself do-not-disrupt and drains |
| Backfill | Runs on spare batch capacity; its own pods only for a scheduled migration | — | — |

**Spot.** On the two-minute interruption notice a pod stops pulling, finishes running quanta,
returns its messages (visibility 0) and exits; another pod re-runs the job. Batch and backfill
run on Spot across several families and zones; the live pool is On-Demand with a minimum of one.

**Cold start.** The driver-only image is small, models are synced from S3 to instance NVMe by an
init container (or baked into the node image), the JIT cache is restored with them, and readiness
needs seconds after that. A low-priority placeholder pod keeps one batch node warm when the
owner wants sub-minute burst response.

**Live routing.** The ALB forwards `/live/v1` to router pods, which pin a session to an engine
pod by session id and re-create it elsewhere if that pod dies (§7.8).

**Observability.** Prometheus scraping the engine metrics plus the NVIDIA DCGM exporter; the
same dashboards as self-hosted.

---

## 12. Phased delivery

Durations are planning estimates for a team of three to four engineers and are restated after
M1. Work follows the repo's wave model: lanes in their own worktrees run unit and contract
checks; GPU, integration, soak and benchmark runs happen once per wave on the integration branch.

| Milestone | Scope | Exit criteria |
|---|---|---|
| **M0 Baseline and harness** (2 weeks) | Measure v0.7.0 on the 3080 Ti and A6000 per the audit protocol; build `ot-eval`; add AMI word alignments and a FLEURS subset; capture golden contract fixtures | Baseline table committed; scorer reproduces a published speakrs DER within 0.3 abs; every later claim has its B |
| **M1 Deciding spikes** (3 weeks) | E1, E2, E3, E5, E9, E14 (§13); open S1-S3 and P1 upstream | Every [E] in §5.5 and §9.3 that decides the design is replaced by a measurement; go/no-go on native Whisper scope; fork policy settled |
| **M2 Engine core: Parakeet + diarization batch** (5 weeks) | `ot-types`, `ot-audio`, `ot-vad`, `ot-gpu` (gate and governor v1), `ot-asr-parakeet`, `ot-diar`, `ot-post`, `ot-pipeline`, `ot-api`; Python client behind `engine.backend = native`; compose overlay | Ladder and AMI through the app with no Python on the hot path; diarization targets met; Parakeet targets met; cancel, progress, heartbeat, requeue tests green; throughput ≥ target |
| **M3 Whisper (CTranslate2), routing, lightweight and CPU tier** (4 weeks) | `ot-asr-ct2`; language router; catalogue and capabilities; `-ct2` and `-lite` images | Whisper accuracy and timing within the CTranslate2 column of §9.3; routing target met; CPU-only stack passes its suite; both families served from one scheduler under one VRAM budget (profile table verified) |
| **M4 Voiceprints** (3 weeks) | `embeddings:extract`; voiceprint index; batch matching; migration rehearsal with the app team | E8 and E10 targets; rehearsal on a `--fresh` copy of a real library; v3/v4 removal plan approved |
| **M5 Zero-copy and hardening** (4 weeks) | DevicePcm; `ot-dsp` kernels; device-input patches; cost table; journal; fault injection; soak | H2D ratio ≤ 1.05; soak and fault suites green; quantum bound holds (gate-wait p99 ≤ 50 ms) |
| **M6 Live** (6 weeks; protocol and frontend can start after M2) | `ot-live`; online diarizer; live identification; archive and refine; frontend; i18n | §7.4 targets on the 3080 Ti with a batch backlog; identification false accepts ≤ 1% in the confident band; 12 locales |
| **M7 Native Whisper** (10-14 weeks, parallel track from M1) | Front end → encoder → decoder and search → alignment → long-form → tuning | Native column of §9.3; ≥ 1.5× the CTranslate2 backend's throughput; then it becomes the GPU default and the default image drops CTranslate2 |
| **M8 AWS** (4 weeks, after M5) | Queue intake; Helm chart; KEDA and Karpenter; cost matrix; Spot test | Scale 0 → N → 0 with no lost job; Spot interruption test; cost-per-audio-hour table |

**v0.8.0 general availability** = M2-M6 complete, old Python hot path still selectable for one
release, then deleted. Whether GA waits for M7 is an owner decision (§14, D2).

---

## 13. Risks and unknowns, ranked, with the experiment that resolves each

| # | Risk / unknown | Why it matters | Experiment and decision rule |
|---|---|---|---|
| R1 | **Native Whisper: parity and effort.** No one has published a Rust-kernel Whisper with batched beam search and DTW word timing | It is the largest new code and the multilingual path depends on it | **E14** (3 weeks): turbo front end + encoder + greedy decoder in FP32, one kernel written end to end through cuda-oxide and `cudakit-build`. Pass = token-exact on fixtures and encoder ≥ CTranslate2 speed → continue M7. Fail → CTranslate2 remains the GPU Whisper engine for v0.8.0 and live Whisper uses small batches |
| R2 | **Parakeet word timing on our data.** One spike on v2 through NeMo showed 110 ms median (50 ms offset-corrected) [M] | "Accurate word-level timestamps" is binding; speaker assignment depends on it | **E2**: `ot-eval timing` on the labelled clip and AMI alignments for scriptrs v3; with and without offset; with and without onset refinement; cpWER through assignment. Ship refinement only if it helps; publish the measured error in the catalogue |
| R3 | **Upstream dependence.** Single maintainer, moving APIs, hooks we need (X3, X4) | A fork we cannot shed is permanent cost | Submit S1 (small) first to learn the response; keep adapters thin; pin; if S2/S3/P1 are declined the fork is three small patches (§5.13) |
| R4 | **12 GB behaviour with three models.** Fragmentation, cuBLASLt workspaces, graphs per shape, the `free/2` cache | Decides whether both families stay resident (G4) | **E3**: load Parakeet + speakrs + CTranslate2 turbo (then native) on the 3080 Ti with S1; sweep batch sizes; record peak and steady VRAM; 2 h mixed load for fragmentation. **E4**: time 50 load/evict cycles per model (cold and warm page cache) and confirm memory returns to the floor. Replace §5.5 numbers |
| R5 | **Live latency under batch load.** The quantum bound assumes predictable kernel times and no hidden waits | Decides the live SLO | **E6**: replay 1/4/8 sessions with a saturated batch queue; measure gate wait and partial/final latency; tune `max_quantum`. **E7**: the same load with one vs two gate tokens (ASR and diarization overlapping on separate streams); keep two only if batch throughput rises without breaking the live gate-wait target |
| R6 | **3080 Ti performance far from the published 4090/5090 numbers**; no tuned recipe | Every throughput target is scaled from other cards | **E1**: speakrs and scriptrs as published, on the 3080 Ti, AMI and ladder: RTFx, VRAM, DER, WER; run both tuners. Restate §9.3 |
| R7 | **cuda-oxide immaturity** | Blocks our own kernels | Part of E14; fallback is CUDA C to PTX offline (§10.2) |
| R8 | **Silent output drift** against what the app and its tests expect (labels, exclusive segments, smoothing, segment splitting) | The audit's top risk | Golden contract tests; shadow mode on real uploads; port fixtures for smoothing; dual output (`raw_segments` and `segments`) during transition |
| R9 | **CTranslate2 and cudakit in one process** (two allocators, cuDNN, library versions) | M3 design | **E5**: same-process coexistence on the primary context, bounded CTranslate2 allocator, 2 h mixed run. Fail → CTranslate2 runs in a helper process per GPU with the same trait |
| R10 | **Language-ID routing errors** | A wrong route to Parakeet produces fluent nonsense | **E9**: Whisper base/turbo LID on FLEURS and on our short/noisy clips; choose probe count and thresholds; measure the confidence safety net |
| R11 | **Gender attribute.** The sidecar's classifier runs on ONNX Runtime, which this design removes | Feature parity (privacy-gated) | Identify the model; either port it to the CPU pool or replace it with a linear head on the 256-d embedding; decide with the owner (D9) |
| R12 | **Live identification thresholds** | False accepts are worse than no suggestion | **E10**: enrol AMI speakers from one meeting, test on others; false-accept/false-reject curves; fix bands |
| R13 | **Decode becomes the bottleneck**, and sandbox overhead | At 300x+ the GPU is no longer the slow part | **E11**: ffmpeg child throughput per codec; pipe vs file; native fast path equivalence (PCM difference and WER difference) |
| R14 | **Model licences and redistribution.** CC-BY-4.0 attribution; community-1 is gated on the Hub while avencera redistributes converted weights; Nemotron licences | AGPL project must ship or fetch lawfully | Legal check of the manifest; default set is MIT + CC-BY-4.0 only; optional models are fetched by the user with the licence shown |
| R15 | **Host matrix.** Driver for CUDA 12.4+, desktops with the display on the GPU, WSL | Homelab reality | Startup self-check with clear refusals; governor subtracts existing usage; document minimums |
| R16 | **Migration quality** | Voiceprints are user-visible identity | **E8** (targets in §9.3) before any v3/v4 deletion |
| R17 | **Lightweight additions** (Parakeet-110M layout; int8 community-1 on CPU) | Optional tier | **E12**, **E13**: effort and accuracy; adopt only if they pass the checklist in §3.3 |

---

## 14. Decisions needed from the owner

| # | Decision | Recommendation |
|---|---|---|
| D1 | Default ASR family after upgrade | Keep Whisper turbo as the default for existing installations (no silent change of output); offer `auto` and Parakeet prominently; make `auto` the default for new installs once routing passes E9 |
| D2 | Does v0.8.0 GA wait for native Whisper (M7)? | No. Ship with the CTranslate2 backend for GPU Whisper if M7 has not passed its gate, and say so in the release notes; make native the default in the following release |
| D3 | Licences of the new code | Libraries Apache-2.0 (so patches and kernels can go upstream); the server binary under the project's AGPL-3.0 |
| D4 | Fork policy if upstream declines the scheduler hooks | Carry the three small patches; revisit each upstream release |
| D5 | Offer the optional streaming model (Nemotron) | Yes as an opt-in download with its licence shown; not in the default set |
| D6 | "Refine after recording" default | On |
| D7 | Where the engine lives | Its own repository and image, released with a compatibility range the app checks through `/v1/capabilities` |
| D8 | Remove gpu-split and gpu-scale overlays at GA | Yes; one engine per GPU plus the router replaces both |
| D9 | Keep the gender attribute | Only if a model with a clear licence is ported (R11) |
| D10 | Raw-audio archive for live sessions | Engine-side FLAC segments by presigned POST policy (crash-safe) rather than a browser upload at stop |

---

## 15. Standards applied and how each is checked

| Standard (owner rules) | Applies as | Checked by |
|---|---|---|
| API: thin handlers over services, never block, long work queued, timeouts and bounds everywhere, contract generated from code, client types generated from the contract | `ot-api` handlers only validate and enqueue; all work is jobs; every queue and wait is bounded; OpenAPI from `utoipa`; Python client generated | Clippy async lints and the poll-time watchdog; contract drift test; property tests on bounds; review question "what refuses when this is full?" |
| Rust: format, lint, type checks as commit gates; split by concern; no dead code, no duplicates | Workspace lints; one crate per concern; adapters thin | `cargo fmt --check`, `clippy -D warnings`, `cargo deny`, `cargo machete`/udeps in hooks; layering test |
| Docker: multi-stage, slim, non-root, Trivy before publish; `davidamacey/<project>` | §10.4 | Image build CI; Trivy gate; existing release stages |
| Database: SQL only in the repository layer, cursor paging, an index and a plan test per query | Engine has no database. The Python migration side follows them (cursor paging over files; fan-out messages carry only their own ids) | App-side review and tests |
| Testing: real tests that were seen to fail; no skipped or loosened assertions; integration against real services | §9.1; GPU tests require a GPU and fail without one when requested (the cudakit `REQUIRE_GPU` pattern), never silently skip | Red-then-green recorded in the lane report; wave runs |
| Docs first, libraries before hand-rolling | §3 and §16; custom code is limited to what no library provides (Whisper kernels, scheduler, governor, live policy) | Review question "which documented pattern or library does this replace, and why?" |
| Repo rules: `./opentr.sh` only, never kill CUDA processes, GPU 0 untouched, i18n in 12 locales, no two paths for one job | Compose overlay driven by `opentr.sh`; self-draining worker; `ENGINE_GPUS` never defaults to 0; UI strings; old path deleted after one release | Existing guards plus an overlay test in the style of `test_opentr_fresh_aux_isolation.py` |

---

## 16. References

avencera (source read at the commits named at the top):

- https://github.com/avencera/speakrs — README, `docs/cuda.md`, `CHANGELOG.md`, `benchmarks/`
- https://github.com/avencera/scriptrs — README, `src/scheduler.rs`, `src/cuda/`
- https://github.com/avencera/dialogrs — README, `src/words.rs`, `src/attribution.rs`
- https://github.com/avencera/cudakit — README, `docs/design.md`, `CHANGELOG.md`
- https://github.com/avencera/hf-fetch
- https://github.com/NVlabs/cuda-oxide (kernel compiler; status statement quoted in X12)
- https://docs.rs/cudarc/latest/cudarc/driver/safe/struct.CudaContext.html (primary context, thread binding)

Models and licences:

- https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3 (CC-BY-4.0; 25 languages; 6.34% Open ASR average)
- https://huggingface.co/nvidia/parakeet-tdt_ctc-110m (CC-BY-4.0; English; 7.49% average)
- https://huggingface.co/nvidia/nemotron-speech-streaming-en-0.6b (NVIDIA Open Model License; chunk sizes and WER)
- https://huggingface.co/nvidia/nemotron-3.5-asr-streaming-0.6b (OpenMDW-1.1; 40 locales)
- https://huggingface.co/pyannote/speaker-diarization-community-1 (CC-BY-4.0, gated; DER table)
- https://huggingface.co/avencera/speakrs-models (converted community-1 weights used by speakrs)
- https://github.com/openai/whisper (MIT) and `whisper/timing.py` (word timestamps by cross-attention DTW)
- https://huggingface.co/spaces/hf-audio/open_asr_leaderboard

Alternatives evaluated:

- https://github.com/OpenNMT/CTranslate2 — `include/ctranslate2/models/whisper.h` (`encode`, `generate`, `detect_language`, `align`)
- https://github.com/SYSTRAN/faster-whisper (benchmarks: large-v2 fp16 batch 8, 13 min in 17 s, 6090 MB)
- https://github.com/jkawamoto/ctranslate2-rs (`ct2rs`)
- https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/user_guide/batcher.html (dynamic and sequence batchers, priority levels, queue policy)
- https://github.com/ggml-org/whisper.cpp
- https://github.com/k2-fsa/sherpa-onnx
- https://github.com/huggingface/candle , https://github.com/tracel-ai/burn , https://github.com/pykeio/ort
- https://github.com/NVIDIA/NeMo
- https://github.com/pdeljanov/Symphonia (codec support table)
- https://github.com/moonshine-ai/moonshine and https://arxiv.org/abs/2602.12241 (Moonshine v2)
- https://github.com/cactus-compute/cactus and https://cactuscompute.com/blog/whistle
- https://desertant.com/blog/who-and-eye/ , https://desertant.com/models/voz/ , https://huggingface.co/desert-ant-labs/who

Streaming and online diarization:

- Macháček, Dabre, Bojar, "Turning Whisper into Real-Time Transcription System", IJCNLP-AACL 2023 demos, https://aclanthology.org/2023.ijcnlp-demo.3 ; https://github.com/ufal/whisper_streaming (LocalAgreement; 3.3 s latency)
- Coria, Bredin, Ghannay, Rosset, "Overlap-aware low-latency online speaker diarization based on end-to-end local segmentation", ASRU 2021; https://github.com/juanmc2005/diart

AWS:

- https://docs.aws.amazon.com/ec2/latest/instancetypes/ac.html (accelerated instance specifications)
- https://docs.aws.amazon.com/lambda/latest/dg/lambda-managed-instances-gpu.html (GPU memory per family: G5 A10G 24 GB, G6 L4 24 GB, G6e L40S 48 GB)
- https://aws.amazon.com/about-aws/whats-new/2026/01/amazon-g7e-instances-generally-available/ (G7e, RTX PRO 6000 Blackwell, 96 GB, up to 2.3× G6e)
- https://docs.aws.amazon.com/eks/latest/userguide/ml-inference-autoscaling-hpa-keda.html (queue depth as the primary trigger, latency as the guardrail)
- https://docs.aws.amazon.com/eks/latest/userguide/ml-compute-management.html
- https://aws.amazon.com/blogs/containers/scalable-and-cost-effective-event-driven-workloads-with-keda-and-karpenter-on-amazon-eks/

In this repo and diar-native:

- `docs/design/v080_backend_hot_path_audit.md`; `backend/app/transcription/CLAUDE.md`;
  `backend/app/tasks/CLAUDE.md`; `backend/app/transcription/engine/job.py`
- `/mnt/nvm/repos/diar-native/docs/ASR_TRITON_NOTES.md` (word-timestamp spike),
  `docs/PERFORMANCE.md`, `docs/API.md`
