# v0.8.0 research: a native (Rust) GPU speech stack for OpenTranscribe

- **Date:** 2026-12-04
- **Status:** research input for the v0.8.0 "optimization processing" plan. It is not a plan
  and contains no code changes.
- **Scope (owner decisions received while this was being written):**
  1. v0.8.0 is **optimization only**, but it now **includes live (streaming) transcription and
     live speaker identification**, built into the **same Rust GPU service** as batch
     processing. Security, governance, search and BYO-ASR are out of scope.
  2. The v0.7.0 Python pipeline is the **benchmark baseline only**. v0.8.0 is a **clean-sheet,
     end-to-end Rust media pipeline**: ingest → decode/preprocess → transcription with word
     timestamps → diarization → post-processing. It is fully async, its stages overlap, it
     serves many concurrent requests, it keeps **one shared copy of each model's weights** on
     the GPU and it **batches across requests**.
  3. Development, test and first deployment target: **RTX 3080 Ti 12 GB** (GPU 1). AWS
     scale-out comes after v0.8.0.
- **Method:** I read the upstream repositories through the GitHub API (`gh api`), the model
  cards through the Hugging Face API, and the vendor docs. I also read the local repos
  `/mnt/nvm/repos/diar-native` and this worktree. Every external claim has a citation in §15.
  Numbers measured on this host come from diar-native's `validation/RESULTS.md` and
  `docs/VRAM_AND_TIERS.md` and are marked **[measured here]**. Anything I worked out myself
  is marked **[estimate]**, and v0.8.0 Phase 0 must measure it before anyone relies on it.

---

## 1. Executive summary

1. **Upstream speakrs has been rewritten, as reported.** Since 0.6.0 (Oct 2026), speakrs runs
   CUDA diarization on **its own GPU kernels**, written in Rust with NVIDIA's `cuda-oxide`,
   shipped as PTX/cubin and loaded through avencera's `cudakit` crate. ONNX Runtime is gone from
   the CUDA and CPU paths, and cuDNN/cuBLAS/OpenBLAS are no longer needed for them. On an RTX
   4090 it is **30–36× faster than its own old ONNX Runtime CUDA path at the same DER**. The
   latest release is **0.8.1 (2026-11-23)**. Our `diar-native` 0.3.3 vendors an ORT-era
   speakrs (crate 0.5.0 + 9 patches). It is **125 commits and 4 releases behind, across 300
   changed files**. Upstream has already taken most of our fixes, and the rest no longer apply
   (§5). The RTX 3080 Ti (sm_86) is supported through the `cuda-rtx30`/`sm80` kernel tier.
2. **avencera has a complete Apache-2.0 native speech stack**, all written by one maintainer
   in the last two months: **speakrs** (diarization), **scriptrs** (NVIDIA Parakeet TDT ASR
   with token timestamps, a **cross-request batching scheduler**, and **streaming** Nemotron ASR
   with per-stream GPU caches), **dialogrs** (scriptrs + speakrs → speaker-attributed words,
   WIP 0.1.1), **cudakit** (a driver-only CUDA host layer) and **hf-fetch** (model download).
   This is very close to the engine the owner described (§3, §6).
3. **The avencera "speech-to-text API" is a hosted commercial service**
   (`api.avencera.com`, InfraOps LLC, early access, $0.06–0.07/h, OpenAI-compatible). It is
   **not an Apache-2.0 open-source server**. No server repo is public. Its engines are the
   Apache-2.0 crates, but no open-source wrapper exists that we could adopt. OpenTranscribe has
   to build its own service around the crates (§4).
4. **The biggest risks are ASR quality, not speed:**
   - **Word timing.** Our own spike measured Parakeet word starts **~2.75× worse than
     faster-whisper** (median 110 ms against 40 ms; 50 ms against 10 ms after bias correction).
   - **Language coverage.** Parakeet v3 covers 25 European languages, but OpenTranscribe
     promises Whisper's 100+.
   - **Translation.** Parakeet does not translate.

   So a **Whisper path has to stay** for other languages and for translation (§7, §8). On the
   other side, dialogrs reports **lower cpWER than WhisperX + pyannote on all six of its
   sets** at 17.7× the speed. cpWER is the metric that reflects word-to-speaker attribution
   (§6).
5. **Recommendation: Architecture A (§10), a single GPU-owner Rust service per card**
   (working name `ot-engine`). It is built directly on the speakrs, scriptrs and cudakit
   crates. Each model is loaded once and served by an internal scheduler: scriptrs'
   `TranscriptionScheduler` for batch ASR, the `StreamingModel` for live audio, and one
   speakrs pipeline. A two-class priority loop keeps live latency and lets batch work fill the
   rest of the GPU. axum (WebSocket/HTTP) and tonic (gRPC) sit in front.
   - **Triton-centric designs lose here.** The Whisper TRT-LLM recipe ships with timestamps
     off. vLLM word timestamps are still an unmerged PR. Diarization is mostly CPU clustering
     logic, not a single model graph. Our own Triton/TRT diarization spike gained ~1.9×, where
     upstream's native kernels gained ~30×. Triton remains a good fit for non-hot-path models
     later.
   - **Phase 0 measures before anything is built:** the three avencera crates on the 3080 Ti,
     against the v0.7.0 baseline, for speed, VRAM, WER and word timing.
6. **diar-native's future: replace the vendored-fork engine with a thin wrapper on crates.io
   `speakrs` 0.8.x** that keeps the current 4-route HTTP contract, so the Python app does not
   change in v0.8.0 Phase 1. Then fold it into `ot-engine`. Most of diar-native's hardening
   no longer applies: the ORT pin, the `_exit` teardown workaround, OpenBLAS `DT_RPATH`, the
   ORT CUDA memory knobs and the fbank pool patches (§5).
7. **Live transcription and live speaker ID (§9)** can be built from the same crates:
   - **Streaming ASR:** scriptrs `StreamingModel` with Nemotron streaming EN or Nemotron 3.5,
     80–1120 ms chunks, ~15 MB of GPU cache per stream, token timestamps. Licence caveat: the
     NVIDIA Open Model License.
   - **Online diarization:** a diart-style rolling-buffer loop on **speakrs' public
     segmentation and embedding models**, plus periodic full re-diarization, which is cheap at
     hundreds of times real time.
   - **Live speaker ID:** cosine match of online cluster centroids against enrolled wespeaker
     voiceprints. These are the **same embedding space** OpenTranscribe already stores.
   - **When the session ends:** a batch-quality final pass.
8. **Kernel blueprint (§11).**
   - speakrs/scriptrs kernels are **Rust (`cuda-oxide`) compiled offline to PTX/cubins**. They
     sit in a standalone kernel crate, ship as per-tier artifact crates and are built with
     `cudakit-build`.
   - At run time they load through cudakit's driver-only host stack. Weights are safetensors.
     Activations are allocated once per batch class and replayed through CUDA graphs. Host
     input goes through pinned staging.
   - We can copy this toolchain wholesale for our own gap models.
   - **True zero-copy between our stages needs small upstream API additions:** device-buffer
     inputs and a shared stream/event. Until then the minimum is one H2D copy per engine per
     job.

---

## 2. Baseline: what v0.7.0 runs today (facts from this repo)

| Stage | Today | Where |
|---|---|---|
| ASR | faster-whisper 1.2.1 / CTranslate2 4.8.4 `BatchedInferencePipeline`, `word_timestamps=True` (cross-attention DTW). WhisperX wav2vec2 alignment is **not** in the pipeline: it was removed as too slow. Whisper `large-v3-turbo` by default, `int8_float16` | `backend/app/transcription/transcriber.py`, `config.py`; `backend/requirements*.txt` |
| Audio load | `whisperx.load_audio` (ffmpeg subprocess) | `backend/app/transcription/audio.py` |
| Diarization | `diar-native` sidecar, the default (Rust/axum + vendored ORT speakrs, community-1 weights). PyAnnote fork as silent failover | `backend/app/transcription/CLAUDE.md`, `diarizer_native.py` |
| Voiceprints | 256-d wespeaker embeddings through sidecar `/embed_window` and centroids from `/diarize` | `services/native_embedding_client.py`; diar-native `docs/API.md` |
| Orchestration | Celery (`--pool=threads`, one shared ModelManager), transcribe ∥ diarize overlap | `backend/app/tasks/CLAUDE.md` |

**Measured on this host [measured here]** (3080 Ti; diar-native `PLAN.md`,
`docs/VRAM_AND_TIERS.md`):

- **End-to-end speed:** upload→presented **54.4 s for 66.5 min (73× RT)** and **120.3 s for
  2.1 h (63× RT)**, after the native-diarization flip and the transcribe∥diarize overlap.
- **Bottleneck:** transcription is #1. Diarization is hidden inside transcription's time
  window.
- **VRAM:**
  - The idle floor is **7,575 MiB**. diar-native holds 4,136 MiB (~547 MiB of ONNX weights,
    plus ORT arena and cuDNN workspace), Whisper turbo int8_float16 2,038 MiB, and the
    redaction models 1,346 MiB.
  - Each concurrent job adds **~490 MiB**.
  - On an L4, the ORT sidecar grew to **~21 GB** under concurrency (exhaustive cuDNN search).
    That is why diar-native 0.3.3 added memory knobs (diar-native `CHANGELOG.md`).
- **Diarization speed:** with all patches, ORT speakrs ran AMI at **89× RT** on the 3080 Ti
  (diar-native `docs/UPSTREAM_PRS.md`).
- **Word timing** (Karpathy 10-min clip, 2,282 hand-labelled words, A6000):

  | Engine | Median Δstart | Median after bias correction | Speed |
  |---|---|---|---|
  | faster-whisper turbo | 40 ms | 10 ms | ~24× RT including load |
  | Parakeet-TDT-0.6b-v2 (NeMo) | 110 ms | 50 ms | ~109× RT pure |

  Source: diar-native `docs/ASR_TRITON_NOTES.md`.

---

## 3. avencera package inventory

The `avencera` org has 51 public repos (`gh api orgs/avencera/repos`, 2026-12-04). The
website is https://avencera.com. Relevant repos first; the rest are grouped at the end.

| Repo | Purpose | Maturity (2026-12-04) | Licence | Relevance to v0.8.0 |
|---|---|---|---|---|
| [speakrs](https://github.com/avencera/speakrs) | Diarization: a pyannote community-1 port (segmentation-3.0 → powerset → aggregation → wespeaker-resnet34 → PLDA → VBx). Own CUDA kernels, native CPU, CoreML, MIGraphX (ORT). Rust crate, Python wheel, CLI | **0.8.1** (2026-11-23); releases 0.4.1, 0.5.0, 0.6.0, 0.7.0, 0.8.0, 0.8.1; 194★; breaking API changes in 0.6 and 0.8 | Apache-2.0. Models: CC-BY-4.0 (`avencera/speakrs-models`, **ungated**) | **Core.** Replaces diar-native's engine (§5) |
| [scriptrs](https://github.com/avencera/scriptrs) | ASR: NVIDIA **Parakeet TDT 0.6B v2 (en) / v3 (25 European langs)**. Native CUDA (no ORT/PyTorch; needs the driver + cuBLAS 12/13), CoreML. Long-form overlap chunking, Silero VAD (v5+v6 fusion, CPU), **token-level timestamps and confidences**, `TranscriptionScheduler` (**cross-request batching**), and **streaming** with Nemotron Speech Streaming EN 0.6B / Nemotron 3.5 ASR Streaming 0.6B. Precision FP16 (default), TF32 or FP32; optional FP8/INT8/NVFP4 | **0.5.1** (2026-11-24); "early: the public API is still moving"; 64 commits; 8★; benchmarks on RTX 5090 only | Apache-2.0. Models CC-BY-4.0 (Parakeet); Nemotron = NVIDIA Open Model License | **Core ASR candidate** for English/European audio, and for live |
| [dialogrs](https://github.com/avencera/dialogrs) | `DialogPipeline` = scriptrs long-form + speakrs run on the same audio at the same time, words → speaker turns, plus per-speaker 256-d centroids | **0.1.1** (2026-11-24), "Work in progress", 23 commits; no server | Apache-2.0 | **Reference implementation** for our assembly stage; possibly a dependency |
| [cudakit](https://github.com/avencera/cudakit) | CUDA host stack that needs only the driver (loads `libcuda` at run time, never `libcudart`). cuBLAS/cuDNN optional and loaded at run time. Module registry, buffers, graph capture | 0.3.0; shared layer of speakrs + scriptrs | Apache-2.0 | Transitive. Matters for how two engines share one GPU context (§10.4) |
| [hf-fetch](https://github.com/avencera/hf-fetch) | Small blocking HF downloader (ureq + rustls), shares the Python HF cache | Active | Apache-2.0 | Model provisioning |
| [blob-beam](https://github.com/avencera/blob-beam) | Resumable S3/GCS/HTTPS downloads and checksummed S3 uploads, pure-Rust SigV4 | Active | Apache-2.0 | Optional: media fetch from MinIO/S3 |
| [cloudlease](https://github.com/avencera/cloudlease) | Leases/cleanup for short-lived cloud GPU machines (AWS, Vast.ai, …) plus a leased-work queue (Cloudflare Workers) | Active, no licence file | **none stated** | Background only. Looks like the infrastructure behind the hosted API; we cannot use it |
| [homebased](https://github.com/avencera/homebased) | Background task/agent orchestration, GPU job queue on a shared machine | Active | none stated | Not relevant |
| [smrze](https://github.com/avencera/smrze) | WIP local transcript + summary CLI (yt-dlp, ffmpeg, MLX) | WIP | none stated | Prior art only (macOS/MLX) |
| [sam3rs](https://github.com/avencera/sam3rs) | Native Rust/CUDA SAM 3 segmentation | Active | Apache-2.0 | Not speech. Shows the same kernel approach |
| [endure](https://github.com/avencera/endure) | Durable redb-backed Rust app state | Active | Apache-2.0 | Not needed |
| [sqs_listener](https://github.com/avencera/sqs_listener) | Rust SQS listener | Old (2026-10 touch) | Apache-2.0 | Possibly for AWS pull workers; a maintained AWS SDK is preferable |
| [DiariZen](https://github.com/avencera/DiariZen) (fork) | Fork of the DiariZen diarization toolkit | Fork | MIT | Research reference only |
| HF: `avencera/speakrs-models`, `scriptrs-models`, `parakeet-tdt-0.6b-v{2,3}-cuda`, `silero-vad-v{5,6}-safetensors` | Pre-converted weights (safetensors / CoreML / ONNX) | Updated Oct–Nov 2026 | CC-BY-4.0 (Silero: MIT) | Provisioning source (see the redistribution question, §13) |

The other repos are unrelated: rustywind, easywind, yamine, splitmonic, fast_rss,
moleculer-rs, svgmini, codemode-mcp, sqlx-turso, Elixir projects, archived forks and so on.

The author also contributes to **NVIDIA `cuda-oxide`** (NVlabs, Apache-2.0, v0.5.0
2026-12-01), the Rust→PTX kernel compiler the kernels are written in. We do **not** need it
to build, because the PTX is shipped in `speakrs-ptx-sm{75,80,120}` crates.

---

## 4. The avencera speech-to-text API: what it actually is

- **Hosted, commercial, early access.** Avencera is "a speech-to-text API in early access,
  from InfraOps LLC (Texas)", priced at $0.07/h with speaker labels and $0.06/h without. Key
  sign-ups "open soon". All benchmarks are on an RTX 5090 (avencera.com).
- **API shape:**
  - OpenAI-compatible: base URL `https://api.avencera.com/v1`, `POST /audio/transcriptions`,
    `model="avencera/parakeet-tdt-0.6b-v2"`, `extra_body={"speaker_labels": true}`.
  - Formats: `text|json|verbose_json|srt|vtt` and `diarized_json`.
  - There is also `POST /v1/audio/diarizations` (`model=avencera/speakrs-community-1`), which
    returns `turns[]` or RTTM.
  - Limits: 2 h / 100 MB per sync request. Up to 24 h goes "through a job", and no job or
    webhook endpoints are documented.
  - Word-level fields in the response are not documented.
- **Licence: none.** None of the site pages say the server is open source or self-hostable,
  and there is **no server repo** among the 51 public repos. The Oct 2026 kernel blog post
  says "API service opening soon" without mentioning open-sourcing it. The closest public
  Apache-2.0 pieces are the **dialogrs library**, which has no server, and the **scriptrs
  scheduler docs**. Those docs show how "a server can turn [`SchedulerFull`] into a busy
  reply" but include no server.
- **What this means for us.** We cannot adopt "their server" as our engine. Pointing
  OpenTranscribe at `api.avencera.com` would be a cloud-ASR provider like Deepgram. That is
  BYO-ASR, which is out of scope, and it would end the self-hosted privacy story. **What we can
  adopt is every engine crate.** The hosted API is also useful as an existence proof that a
  production service runs speakrs + scriptrs behind an OpenAI-shaped API. Our API should
  probably mirror that shape (`/v1/audio/transcriptions` + `diarized_json`) for client
  compatibility.

---

## 5. The speakrs GPU-kernel rewrite and the future of diar-native

### 5.1 Is the rewrite real? Yes. Verified in the upstream repo

| Claim | Evidence |
|---|---|
| ORT removed from the CUDA path | v0.6.0 release notes: "Run `ExecutionMode::Cuda` and `CudaFast` on a native NVIDIA backend instead of ONNX Runtime (breaking): the `cuda` feature no longer enables ONNX Runtime and builds without a CUDA toolkit… needs a Turing (compute capability 7.5) or newer GPU. The filterbank, ResNet34 embedding, and segmentation all run on the GPU." |
| Own kernels | v0.6.0: "TF32 tensor-core and Winograd ResNet trunk convolutions, FP16 tensor-core trunk convolutions…, a tiled LSTM with a resident recurrence…, and an FFT filterbank". The crate layout has `crates/speakrs-cuda-kernels/src/{lstmproj,resnet,wideconv}`, `crates/speakrs-ptx-sm{75,80,120}`, `src/inference/cuda/{embedding/trunk,fbank,segmentation,tuning,…}` |
| Kernel source language | Rust `#[kernel]` functions compiled with NVIDIA `cuda-oxide` to PTX/cubins for sm_75–sm_120 (avencera blog, 2026-10-26) |
| Host layer split out | v0.8.0: "Move the CUDA host stack… into the shared `cudakit` crate" (cudakit 0.3, `cudakit-cudarc` fork) |
| Model format | CUDA modes load **`segmentation-3.0.safetensors` + `wespeaker-multimask-tail.safetensors`** plus PLDA `.npy` files and embedding metadata, not ONNX (v0.6.0; `docs/cuda.md`). Export script `scripts/cuda/export_weights.py --runtime-assets <dir>`; pre-exported on HF `avencera/speakrs-models` (CC-BY-4.0, ungated) |
| No BLAS | v0.6.0: "Remove the `default-linalg`, `intel-mkl`, `openblas-static`, and `openblas-system` features: PLDA setup now uses a small built-in Rust solver" |
| CPU fallback | `cpu` feature = native Rust PyanNet/WeSpeaker/fbank on safetensors, **no ORT** (v0.6.0). Only `migraphx` (AMD) still uses ORT (`ort` 2.0.0-rc.15) |
| Library fallback | The `cuda` feature embeds every kernel tier and keeps **cuDNN 9 / cuBLAS 12** as a fallback, loaded only for a layer that has no kernel. GPU-specific features (`cuda-rtx30` = `cuda-sm80`, `cuda-rtx40`, `cuda-a100`, `cuda-sm90`, `cuda-rtx50` = `sm120`, `cuda-rtx20` = `sm75`) are **driver-only** and save ~2 GB of image (README; `docs/cuda.md`) |
| Tuning | `speakrs cuda tune` writes a per-GPU/driver/version tune file. Built-in recipes exist for T4, A100, RTX 4060 Ti, 4090, 5060 Ti and 5090. **No built-in recipe for the 3080 Ti or A10**; they use device-class defaults unless tuned (`docs/cuda.md`) |
| Speed vs the ORT version | RTX 4090: VoxConverse dev **1236.3 s → 32.4× faster** (`cuda`), Earnings-21 **2692.1 s → 35.8× faster**. DER unchanged: VoxConverse dev 7.0123% → 7.0119% (blog). v0.6.0 notes: "1786x… up from 59x with the ONNX Runtime backend, with matching DER" |
| Absolute speed | VoxConverse dev 7.0% DER at **1912× RT (4090)** / **2922× (5090)**; `cuda-fast` (2 s step) 3646× / 5633× at 7.4% DER. 10-file subset including start-up: T4 294×, **A10 432–436×**, L4 310–312×, A100 1296× (README) |
| Concurrency | `clone_shared` in CUDA modes "loads a second copy of the models on its own CUDA stream instead of sharing ORT sessions" (v0.6.0). The weights are ~tens of MB, so the copy is cheap. A bounded queue (`QueueConfig`, default capacity 64, `try_push` → `QueueError::Full`) and `run_batch_stream` overlap decode, inference and clustering across files (v0.6.0/0.7.0) |

**3080 Ti (sm_86): supported.** `cuda-rtx30` ("RTX 30 series, A10, other Ampere") maps to
the `sm80` tier. The blog says sm_86 is among the shipped cubins. The A10 is also sm_86 and
measures 432–436×. The RTX 30 series has **no built-in tuned recipe**, so Phase 0 should run
`speakrs cuda tune` on GPU 1 and record the result. **[estimate]** 3080 Ti throughput should
be about the A10's (more SMs and bandwidth than an A10), so roughly 400–600× RT against
today's 89×. **VRAM use of the native backend is not published anywhere I found**, so it
must be measured.

### 5.2 How far our fork is behind

- **Vendored base.** `vendor/speakrs` is pinned at upstream `b0756b1` (2026-07-20; crate
  version 0.5.0). Our fork `attevon-llc/speakrs` `master` (`a5f3f39`) is **9 commits ahead
  and 125 behind** `avencera/speakrs` `master`. `b0756b1...master` touches **300 files**
  (`gh api …/compare`).
- **Releases missed:** 0.6.0 (native CUDA/CPU, no ORT/BLAS), 0.7.0 (Python wheels, sm120
  FP16 trunk, GPU kept busy across batches), 0.8.0 (cudakit, Windows, `speakrs diarize` CLI
  with WAV/FLAC/MP3/Ogg/M4A decoding, hf-fetch, `cuda-fast` speaker-prior fix), and 0.8.1
  (`DiarizationResult::speaker_centroids`).
- **Our patches upstream has absorbed** (v0.6.0 notes; upstream PRs #24/#25/#30; our issues
  #9, #12–17):
  - activation-aware exclusive segments
  - the all-zero fbank fix
  - the typed fbank session pool
  - the multimask batch-size fix
  - vectorized VBx with bounded parallel AHC
  - `clone_shared`
  - `RuntimeConfig` fbank pool settings
- **Patches made obsolete by the rewrite:** the constant-folded segmentation ONNX export, the
  CUDA EP memory knobs (`SPEAKRS_CUDA_MEM_LIMIT_MB`/conv search), and the ORT session
  sharing. The CUDA path does not use ORT any more.
- **Gains from moving up:** ~30× diarization compute on the GPU path. No cuDNN/cuBLAS
  (driver-only builds), no OpenBLAS, no ORT `.so` pinning. Upstream now ships
  `speaker_centroids` (which we currently compute in diar-core), the Python wheel and the
  `speakrs` CLI.
- **Rebasing the patch set is not meaningful.** The files it patched (`load/sessions.rs`, ORT
  fbank) no longer exist in the same form. "Catching up" means **depending on crates.io
  `speakrs = "=0.8.x"`**, not vendoring.

### 5.3 Which diar-native features are still needed

| diar-native feature | After speakrs 0.8 |
|---|---|
| axum sidecar, 4 routes (`/diarize`, `/embed_window`, `/healthz`, `/readyz`), `DIAR_MAX_INFLIGHT` admission | **Still needed** (no upstream server). Small. Re-implement on the new engine and keep the wire contract |
| Vendored fork + `patches/0001…patch` + `bootstrap_vendor_speakrs.sh` | **Drop.** Depend on the crates.io release (pin exact) |
| ORT `=2.0.0-rc.12` pin, 3 ORT `.so`s in the backend image, `ort_compat.rs` aarch64 fp16 cap | **Drop** for diarization. Kept only if the gender model stays on ORT |
| `fn main() -> !` / `_exit` teardown workaround (ORT `.fini_array` bug, issue #19) | Probably moot without ORT. Keep the guard test until that is proven |
| OpenBLAS bundling + `DT_RPATH` (`test_diar_native_openblas_*`) | **Drop.** No BLAS upstream |
| Provisioning (gated community-1 → self-export → marker → 5-stage verify) | **Simplify.** Upstream `ModelManager`/`required_model_files` + hf-fetch. Weights pre-exported and **ungated** on `avencera/speakrs-models` (CC-BY-4.0). Whether to keep self-export is an owner decision (§13) |
| Centroids, exclusive segments | **Upstream** (`speaker_centroids` 0.8.1, `exclusive_segments` 0.6.0) |
| `/embed_window` (embedding of an arbitrary window, used for voiceprints) | Re-implement on the public `EmbeddingModel::embed_batch` / `MaskedEmbeddingInput` API (exported in 0.8.0). **Check embedding drift:** the CUDA default is `cuda_embedding_math = Tf32`. Stored voiceprints were made by ORT FP32, so measure the cosine shift or set `CudaMath::Fp32` |
| Gender model (wav2vec2 classifier, 189.5 MB ONNX, run on CPU today) | Not upstream. Keep it on ORT-CPU in the wrapper, or move it to the Python side. Owner call |
| Multi-GPU placement (`DIAR_NATIVE_GPU`) | `CUDA_VISIBLE_DEVICES` per process is enough. Whether speakrs exposes a device ordinal is an **open question** (cudakit `Gpu` = "one context and one stream") |
| CUDA memory knobs | Replace with **measurement**. The native backend's memory model is different; nothing has been published |
| `RUST_LOG` stage timings, request log, version oracle (`/healthz` JSON) | Keep (cheap) |

### 5.4 Options for diar-native

| Option | What | Pros | Cons |
|---|---|---|---|
| **D1. Keep and rebase diar-native** | Port the vendored tree to 0.8.1 and re-derive patches | Familiar | Patches target code that no longer exists, so this is really a rewrite. The vendoring machinery adds no value now |
| **D2. Thin new wrapper (recommended for Phase 1)** | A new small crate (or a diar-native 0.4.0 that deletes `vendor/`, `patches/` and the ORT/BLAS plumbing) on `speakrs = "=0.8.1"` with `cuda-rtx30` (homelab) or `cuda` (portable). Same 4-route HTTP contract and `/healthz` JSON | **The Python app does not change** (`diarizer_native.py` unchanged), so diarization gets ~5× faster in isolation [estimate] with no app work. Retires the ORT/BLAS/teardown debt | Diarization was already hidden behind ASR, so the latency gain shows up only once ASR is faster. It is mainly a throughput and VRAM gain |
| **D3. Adopt upstream's server** | None exists (§4) | n/a | Not possible |
| **D4. Link speakrs directly into a native ASR+diar service** (`ot-engine`, §10) | speakrs becomes a library inside the GPU-owner process, next to scriptrs (the dialogrs pattern) | One process owns the GPU. Shared audio buffer (no WAV-path round trip). One scheduler. Live and batch share weights | Larger build. Depends on scriptrs/cudakit co-existence (§10.4) |

**Recommendation: D2 now (Phase 1), then D4.** D2's HTTP surface becomes `ot-engine`'s
diarization routes, so the wrapper is not throwaway. The diar-native repo's useful long-term
assets are the validation corpora/baselines (`validation/`, `docs/TEST_CORPORA_AND_BASELINES.md`)
and the release discipline. Both should move with the engine.

---

## 6. scriptrs and dialogrs in detail (the ASR half)

**scriptrs** (avencera/scriptrs, Apache-2.0, 0.5.1):

- **Models.** Parakeet TDT 0.6B v2 (English) and v3 (25 European languages: bg cs da de el en
  es et fi fr hr hu it lt lv mt nl pl pt ro ru sk sl sv uk). NVIDIA weights unchanged,
  CC-BY-4.0. Streaming: Nemotron Speech Streaming EN 0.6B and Nemotron 3.5 ASR Streaming 0.6B
  (40+ locales; NVIDIA Open Model License).
- **GPU path.** Native CUDA through cudakit. Kernels are shipped as PTX: `encoder.sm75`,
  `decode.sm75`, `quant.sm75`, `attention.sm80`. The driver JIT-compiles them for sm_86, so
  the 3080 Ti should run them, but **avencera has not benchmarked any 30-series card**. cuBLAS
  12/13 is required at run time, unlike speakrs' driver-only builds.
- **Output.** `TranscriptionResult { text, chunks[{start,end,text}], tokens[TimedToken{token_id,
  text, start, end, confidence}] }`. These are **token** timestamps, and words are built from
  tokens (dialogrs does this). TDT frames are 80 ms (Parakeet v3 card).
- **Long-form.** 30 s windows with 8 s overlap. On CUDA, 16 windows per batch through one
  model, with CPU-prep workers ahead of it. Optional Silero VAD on CPU (~0.5 s per audio
  hour), which helps on sparse speech and hurts far-field audio.
- **Cross-request batching.**
  - `TranscriptionScheduler` gives one model to many threads and batches windows across
    requests in length buckets.
  - The decoder runs up to `decoder_rows` (64) rows. A finished row takes the next window
    between decode steps, which is continuous batching.
  - `max_requests` (1024) bounds the queue, and `try_submit` → `SchedulerFull` gives
    backpressure.
  - RTX 5090 results: 128 clients 4531× RT, p95 353 ms (LibriSpeech); Earnings-21 4292–4661×.
- **Numbers (RTX 5090).**
  - LibriSpeech clean: 1534× one at a time, 5451× scheduled, 1.93% WER.
  - Six hard English sets: **20.7% WER vs Whisper large-v3 23.1%, at 3918× against 191×**.
  - Earnings-21 long-form: 4011×, 8.24%.
  - FP16 peak memory **~7 GB** at default batching. Low-precision modes save only 0.4–0.7 GB.
- **Maturity.** Early, with a moving API, a single maintainer and 8 stars. Releases 0.4.0,
  0.5.0 and 0.5.1 came within weeks. 0.5.1 fixed token timestamps running backward at window
  seams, so the timestamp path is fresh code.

**dialogrs** (0.1.1, WIP):

- **How it works.** `DialogPipeline::new(transcriber, diarizer).run(&audio)` runs both at the
  same time on 16 kHz mono f32. It splits tokens into timestamped words and gives each word
  the speaker whose turn contains it. `dialog.speakers` = L2-normalised mean 256-d speakrs
  embeddings per label.
- **Benchmark** (6 English sets, 114 h, RTX 5090): **WER 20.7%, cpWER 28.0%, DER 21.9% at
  1355× RT**, against WhisperX large-v3 + pyannote community-1 at 23.1% / 30.5% / 21.8% at
  77×. That is 114 h in **5 min 3 s against 1 h 29 min**.
- **What OpenTranscribe needs beyond it.**
  - Its word→speaker rule is simpler than OpenTranscribe's `speaker_assigner.py` /
    `boundary_resolver.py` logic.
  - It has no server, no streaming and no voiceprint matching.
  - Use it as the reference and test oracle, not as the whole engine.

---

## 7. State-of-the-art comparison (late 2026)

Legend: WT = word timestamps; D = diarization included; Rust = native Rust runtime available.

| Option | WT | D | GPU efficiency / batching | Rust? | Licence (code / weights) | Maturity | Fit |
|---|---|---|---|---|---|---|---|
| **scriptrs (Parakeet TDT)** | Token timestamps, 80 ms grid, words built from tokens | No (pair with speakrs) | Native kernels, cross-request scheduler, 4000×+ RT on 5090 | **Yes** | Apache-2.0 / CC-BY-4.0 | Early (0.5) | **High** for en + 25 European langs |
| **speakrs 0.8** | n/a | **Yes** (community-1 quality) | Native kernels, ~1900–2900× RT | **Yes** | Apache-2.0 / CC-BY-4.0 | 0.8, fast-moving | **High** |
| **faster-whisper / CTranslate2** (today) | **Yes**, DTW on cross-attention; our measured best timing | No | Batched pipeline. CT2 workers on one device **share weights**. ~121× RT turbo fp16 batch 16 on A6000 (Runcrate) | Via **`ct2rs`** (MIT, 0.11.4, exposes `generate`/`align`/`detect_language`) | MIT / MIT (Whisper) | faster-whisper **last release v1.2.1, Oct 2025**; CT2 active (4.9.2, 2026-12-04) | Keep for 100+ languages and translation |
| Triton + TensorRT-LLM Whisper | **No.** The reference client sends `<|notimestamps|>`; known issues with the BLS example | No | In-flight batching, highest raw Whisper throughput | No (gRPC client only) | BSD-3 Triton; TRT-LLM (GitHub: NOASSERTION) | Mature serving, weak WT | Low for our needs |
| vLLM Whisper | Segment only. Word timestamps = **PR #47664 (unmerged)**; RFC #66344 | No | Continuous batching | No | Apache-2.0 | Mature LLM server | Watch list |
| whisper.cpp (`whisper-rs`) | DTW token timestamps, but off with flash-attn and broken with VAD. One Spanish test: mean 290 ms error | No | Roughly unbatched faster-whisper speed on CUDA | `whisper-rs` (Unlicense) is **archived** on GitHub | MIT | Mature on edge | Low |
| candle / burn (Whisper ports) | Weak or none | No | No serving-grade batching | Yes | Apache-2.0 / MIT+Apache | Frameworks | Low |
| NeMo Parakeet / Canary (Python) | Parakeet: native TDT. Canary-1b-v2: word timestamps for ASR via NFA (auxiliary CTC); segment only for translation | Sortformer separately | Good batched GPU | No | Apache-2.0 / CC-BY-4.0 | Mature | Reference only. scriptrs is 3.1× NeMo at batch 1 |
| Qwen3-ASR + Qwen3-ForcedAligner | Only via a separate aligner (11 langs; PyTorch batch only) | No | vLLM serving | No | Apache-2.0 / Apache-2.0 | 2026 | Interesting for CJK; not hot-path |
| sherpa-onnx | Model-dependent | Offline pyannote-style diarization | ORT-based | **Official Rust crate** (v2.0.3) | Apache-2.0 | Mature, edge-oriented | Fallback / CPU tier |
| parakeet-rs | Parakeet + Sortformer via ORT | Sortformer (streaming) | ORT EPs (CUDA/TRT) | Yes | MIT | 0.4.4 | Superseded by scriptrs on speed (scriptrs 6.1× it) |
| WhisperX (wav2vec2 forced alignment) | Yes (CTC alignment) | pyannote | Slow (77× in dialogrs' bench, incl. diar) | No | BSD-2 | Mature | Baseline only (we already removed it) |
| NVIDIA Riva / NIM | Yes | Yes | Excellent | No | **Production use requires NVIDIA AI Enterprise** (~$4,500/GPU/yr). The developer tier is research/test only | Mature | **Excluded** for an open-source self-hosted product |

**Word-timestamp alternatives.**

- **CTC forced aligners** (`ctc-forced-aligner`, BSD-2; torchaudio `forced_align`) are still
  available. The torchaudio roadmap kept `forced_align` after first planning to remove it.
- These aligners add a second acoustic model and its latency.
- **FA-Bench** (2026) finds Whisper words systematically ~150 ms early and some ASR APIs more
  than 50 ms late. It also finds a coarse timestamp grid (Parakeet's 80 ms) caps accuracy.
- **Conclusion:** calibrate each engine's constant bias, which our spike showed recovers most
  of Parakeet's gap. Add an aligner only if the WSER/cpWER gates fail.

**Audio decode/resample.**

- **NVDEC is video-only.** NVIDIA documents no API for decoding audio on the GPU, so audio
  decoding stays on the CPU.
- **Symphonia** (MPL-2.0, pure Rust) handles MP3/AAC-LC/FLAC/Vorbis/ALAC/WAV in
  MP4/MKV/OGG/WebM containers, but it has **no Opus and no HE-AAC**, which are common in WebM
  and M4A.
- So **ffmpeg stays the universal decoder**: a subprocess, or `ffmpeg-next` bindings
  (WTFPL binding; FFmpeg itself LGPL/GPL depending on build).
- Symphonia + `rubato` (resampling) can be a fast path for the common codecs.

**Serving and queues in Rust.** axum (HTTP/WebSocket), tonic (gRPC), tokio. apalis (MIT,
v1.3.0) if a Rust-side job library is wanted. Celery stays the app's orchestrator (§10).

---

## 8. What a 12 GB RTX 3080 Ti can run at once

| Component | VRAM | Source |
|---|---|---|
| Today: diar-native (ORT, warm arena) | 4,136 MiB | [measured here] |
| Today: faster-whisper turbo int8_float16 | 2,038 MiB | [measured here] |
| Today: redaction models (toxic-bert/xlm-r) | 1,346 MiB | [measured here] |
| Today: per concurrent job | ~490 MiB | [measured here] |
| faster-whisper turbo fp16, batch 16 | 4.4–4.6 GiB peak | Runcrate (A6000/L40S/5090) |
| faster-whisper turbo int8, unbatched | ~1.5 GB | faster-whisper #1030 |
| scriptrs Parakeet FP16, default batching | ~7 GB peak on a 5090 | scriptrs README. **Tune `batch_size`/`decoder_rows` down for 12 GB [estimate: 3–4 GB at batch 8 / rows 32]** |
| scriptrs streaming | ~15 MB GPU cache per open stream + the model (~0.6B params; the card lists a ~2.25 GB footprint) | scriptrs README; Nemotron card |
| speakrs native CUDA | **unpublished**; weights are tens of MB, activations at batch 32 windows | **must measure** [estimate ≤1.5 GB] |
| CUDA context | ~0.3–0.5 GB per context [estimate]. One process = one primary context is cheaper than N sidecars | general CUDA behaviour; measure |

**[estimate] Architecture A budget on 12 GB:**

| Item | VRAM |
|---|---|
| Context | 0.5 GB |
| Parakeet batch ASR | 3.5 GB |
| Nemotron streaming, model + 32 streams | ~1.7 GB |
| speakrs (shared by batch and live) | 1.5 GB |
| Whisper turbo int8 fallback (lazily loaded, evictable) | 2.0 GB |
| **Total** | **≈9.2 GB** |

This leaves ~2.8 GB, which is enough to keep the redaction models (1.3 GB) on the card too.

**Throughput, scaled from published 5090/A10 numbers [estimate, to verify in Phase 0]:**

- **Diarization:** ~400–600× RT (A10 class).
- **Parakeet long-form:** ~1,000–2,000× RT. The 3080 Ti has roughly ⅓–½ of a 5090's FP16
  tensor throughput and ~½ its memory bandwidth.
- **End-to-end:** the pipeline is then likely limited by **CPU decode and clustering**, not
  the GPU. A realistic Phase-0 target is **≥300× RT end-to-end per 3080 Ti for English** (today
  63–73×), and unchanged Whisper speed for the other languages.

---

## 9. Live transcription and live speaker ID

### 9.1 What avencera's crates offer for streaming

| Capability | Status | Details |
|---|---|---|
| **Streaming ASR** | **Yes (scriptrs, CUDA only)** | `StreamingModel` (an `Arc`-shared model) + `Stream` per session: `push(&audio)`, `process(&mut [&mut Stream])` batches **one chunk from every ready stream** into one encoder batch and keeps each stream's encoder caches and decoder state **on the GPU**. Chunk = 80/160/560/1120 ms (EN lookahead 0/1/6/13). `max_streams` 64, `max_batch` 32 by default, ~15 MB cache per stream. `stream.transcript()` returns `TranscriptionResult` **with `tokens[]` timestamps**. Latency on a 5090, one stream: 2.7 ms per 160 ms chunk (FP16, 58× RT). Many streams at 160 ms, FP16: **64 streams 1573× aggregate, p99 9.1 ms per chunk; 256 streams 2069×, p99 21.4 ms**. WER equals NeMo (2.68% at 160 ms, 2.32% at 1120 ms) |
| Streaming VAD | Yes (scriptrs `vad`, Silero v5+v6 on CPU) | Silero on CPU, by design (GPU launch overhead is higher than the work) |
| **Online/incremental diarization** | **No** (speakrs is file/batch only) | speakrs criticises pyannote-rs's online assignment. It has no streaming API. Its **`SegmentationModel` and `EmbeddingModel` are public** with CUDA configs (`with_mode_and_config`, `embed_batch`, `MaskedEmbeddingInput`), so a streaming loop can be built on them |
| Live speaker attribution | No (dialogrs is offline) | n/a |

### 9.2 Best Apache-2.0-compatible streaming ASR with word timestamps

| Model | Latency | WT | Langs | Licence (weights) | Runtime options |
|---|---|---|---|---|---|
| **Nemotron Speech Streaming EN 0.6B** (cache-aware FastConformer-RNNT) | 80–1120 ms chunks | Token timestamps (scriptrs) | en | **NVIDIA Open Model License** (HF `license: other`). Commercial use allowed with attribution and notice; **not OSI** | **scriptrs (Rust, native)**, NeMo-Speech.cpp (C++, Apache-2.0), NeMo |
| **Nemotron 3.5 ASR Streaming 0.6B** | Lookahead 0/3/6/13 | Token timestamps | 40+ locales, `auto` LID | NVIDIA Open Model License | scriptrs, NeMo |
| **Kyutai STT** `stt-1b-en_fr` / `stt-2.6b-en` (delayed streams) | 0.5 s / 2.5 s delay | **Word timestamps** | en+fr / en | **CC-BY-4.0**; Rust server (`moshi-server`) Apache-2.0 | moshi-server (candle, websocket, batched): "H100 400 streams in real time", L40S 64 connections at 3× RT |
| sherpa-onnx streaming Zipformer/Paraformer | ~100s of ms | Token timestamps | Per model (zh/en/…) | Apache-2.0 code; model licences vary | sherpa-onnx (official Rust crate) |
| Whisper streaming (LocalAgreement-style re-decode) | ~2–3 s+ | DTW | 100 langs | MIT | Re-decodes over a sliding window, so it is GPU-expensive. Only for languages the others lack |

**Recommendation for v0.8.0 live:**

- **scriptrs `StreamingModel` with Nemotron EN** (or Nemotron 3.5 for European languages). It
  runs in the same process and on the same cudakit stack as batch, with the best published
  multi-stream latency.
- **Owner decision needed:** the NVIDIA Open Model License (§13).
- The licence-clean alternative is **Kyutai stt-1b-en_fr (CC-BY-4.0)**. It has no in-process
  Rust library we could share weights with: candle-based and served by its own `moshi-server`.

### 9.3 Live speaker ID = online diarization + voiceprint matching, in Rust on the GPU

Recommended design, all on speakrs' own models so **live, batch and stored voiceprints share
one embedding space** (wespeaker-resnet34, 256-d):

1. **Rolling local diarization (diart's method).**
   - Every 0.5–1 s, run speakrs `SegmentationModel` (segmentation-3.0) on the last ~5–10 s
     buffer of each live session. Batch these across sessions into one GPU call.
   - For each locally active speaker, compute a masked wespeaker embedding with
     `EmbeddingModel::embed_batch`, again batched across sessions.
   - **Incremental clustering** against the session's centroids, with diart's three knobs:
     τ_active, ρ_update and δ_new, plus cannot-link between local speakers.
   - Diart reports the latency/quality trade-off from 500 ms to 5 s: AMI DER ~34% at 0.5 s and
     ~27.5% at 5 s in a third-party run. It is MIT, but Python, so it is the algorithm
     reference and the code is ours.
2. **Periodic re-diarization.** Every 30–60 s, re-run the **full speakrs batch pipeline** on
   the session audio so far and remap live labels onto the new clustering. Emit
   `speaker_relabel` events.
   - [estimate] At ~400× RT, a 30-min session costs ~4.5 s of GPU per re-run. Re-running only
     a trailing window keeps that bounded.
3. **Live speaker ID.**
   - At session start, load the user's enrolled voiceprints. Today they are in OpenSearch; the
     Python app can pass them, or the engine can fetch them through an internal API.
   - Compare each online cluster centroid by **raw cosine**. Mind the repo-wide OpenSearch
     `(1+cos)/2` trap (root `CLAUDE.md`): use `cosine_space.py`'s convention when thresholds
     cross the boundary.
   - Use hysteresis (N consecutive matches) and emit `speaker_suggestion{profile_id,
     confidence}`.
   - Keep today's product rule: **suggestions surface with confidence and are not silently
     applied**.
4. **End of session.** Enqueue a normal batch job on the recorded audio. It produces the
   final transcript, with Whisper for unsupported languages, full speakrs and the voiceprint
   match. The live transcript is the draft; the batch result replaces it.

**Alternative: end-to-end streaming diarizers.**

- **Streaming Sortformer v2** (CC-BY-4.0, ≤4 speakers, 1.04 s).
- **Nemotron 3 Diarization** (Sept 2026, **OpenMDW-1.1**, ≤8 speakers, 0.32–1.04 s latency;
  DIHARD III 13.55% DER at 0.32 s).
- Both have better online DER than clustering approaches. But they output **speaker-activity
  slots, not voiceprint embeddings**, so live speaker ID would still need wespeaker
  embeddings.
- No native Rust runtime exists: NeMo-Speech.cpp is C++ (Apache-2.0), and parakeet-rs runs
  Sortformer through ORT.
- **Watch item for v0.9.** Not v0.8.0.

### 9.4 Transport, framing, backpressure and GPU sharing with batch

- **Transport: WebSocket** first. Use axum's WebSocket extractor, behind nginx/ALB, which
  both proxy WebSockets.
  - **Client→server:** binary frames of PCM16 LE mono 16 kHz, 20–100 ms each, plus a JSON
    `start` message `{language, lookahead_ms, session_token}`.
  - **Server→client:** JSON events `partial`, `final{words[{w,start,end,conf}]}`,
    `speaker{label}`, `speaker_relabel`, `speaker_suggestion`, `error`, `busy`.
  - Consider mirroring the **OpenAI Realtime transcription** event shape (DeepInfra serves
    Nemotron that way) for client compatibility.
- **WebRTC** (webrtc-rs Apache-2.0, str0m MIT, LiveKit Rust SDK Apache-2.0) gives Opus,
  jitter buffering and NAT traversal. Defer it unless browsers on lossy networks are a target.
- **Auth stays in Python.** The FastAPI app issues a short-lived signed session token, which
  `ot-engine` verifies (shared key or JWKS). The engine never touches the user DB.
- **Backpressure.**
  - Each session gets a bounded ring buffer of N seconds. If a session falls behind, coalesce
    chunks: one `process` call takes all pending audio for that stream.
  - Global admission: `max_live_streams`, sized from §9.5. On overflow, reply `busy` (the
    scriptrs `SchedulerFull` pattern).
  - Never use unbounded queues.
- **Sharing one GPU and one set of weights.** One GPU-owner process holds:
  - one `StreamingModel` (live ASR),
  - one `TranscriptionScheduler` (batch ASR),
  - one speakrs model set (batch **and** live diarization/embeddings).

  A **two-class scheduler** decides what runs:
  1. **Live tick.** Every chunk period (e.g. 160 ms), call `StreamingModel::process` with all
     ready streams, and run the live segmentation/embedding batch every 0.5–1 s. These have
     deadlines.
  2. **Batch fill.** Between ticks, run batch work in **bounded slices**. Cap the batch
     encoder/decoder batch so one step is ≤ ~20–30 ms [estimate; measure] to limit
     head-of-line blocking.
  3. If live p95 chunk latency passes its budget, shrink batch slices. That is the control
     loop.

  CUDA stream priorities are a second lever if cudakit exposes them (**open question**).
- **Limitation.** The scriptrs scheduler and the speakrs pipeline each run their own internal
  threads. A strict global priority may need upstream hooks: a "step" API or a pause signal.
  That is a candidate upstream contribution.

### 9.5 3080 Ti live and batch budget [estimate, Phase 0 must measure]

- **Live capacity.**
  - 5090 FP16 numbers: 64 streams at 160 ms → p99 9.1 ms per batched chunk (1573× aggregate).
  - Scaled ×2–3 slower for the 3080 Ti: 64 streams → ~20–30 ms per 160 ms tick, a GPU duty of
    **~15–20%**.
  - Add the live diarization batches, ~5–10% [estimate].
  - **VRAM:** model ~1.2–2.3 GB + 64 × 15 MB ≈ 1 GB.
  - **Planning number: 32 concurrent live streams** at 160–560 ms chunks with p95 under
    ~300 ms end-to-end. The ceiling is 64 if the measurements hold.
- **Batch alongside** with 32 live streams, using ~25–35% of the GPU: Parakeet + speakrs batch
  keeps roughly the remaining 65–75%. Taking §8's estimates, that is still **several hundred
  × RT for batch** on English.
- **Memory:** live + batch + speakrs + an evictable Whisper fallback ≈ 9–10.5 GB of 12 GB
  (§8).

---

## 10. Candidate architectures for the hot path

### 10.1 Architecture A (recommended): clean-sheet Rust GPU-owner service, `ot-engine`

```
                 FastAPI (Python): auth, DB, OpenSearch, LLM, UI API, speaker profiles
                       |  gRPC (tonic) job submit / status          ^ result JSON + events
                       v                                             |
 Celery (thin) or queue consumer ──►  ot-engine (Rust, 1 process per GPU, CUDA_VISIBLE_DEVICES=N)
                                       ├─ ingest: object_store/blob-beam → MinIO/S3 fetch (async)
                                       ├─ decode pool (CPU): ffmpeg (subprocess or ffmpeg-next) /
                                       │    symphonia fast path → rubato → 16 kHz mono f32
                                       ├─ VAD (Silero, CPU)
                                       ├─ GPU executor (owns the CUDA context; two-class scheduler)
                                       │    ├─ scriptrs TranscriptionScheduler (Parakeet TDT, 1 copy)
                                       │    ├─ scriptrs StreamingModel (Nemotron, 1 copy)
                                       │    ├─ speakrs pipeline (+ Segmentation/Embedding models, 1 copy)
                                       │    └─ [optional] CT2 Whisper via ct2rs (1 copy, lazy, evictable)
                                       ├─ CPU post: clustering (speakrs), word assembly, speaker
                                       │    assignment + boundary resolution (ported), confidence
                                       ├─ live: axum WebSocket sessions → ring buffers → live tick
                                       └─ API: axum HTTP (/v1/audio/transcriptions-compatible,
                                            /diarize, /embed_window, /healthz, /readyz, /metrics)
```

- **Process model.** One GPU-owner process per card, which means one CUDA context and one
  copy of each model's weights. Inside it:
  - tokio handles network and I/O;
  - a bounded CPU pool handles decode and clustering;
  - dedicated OS threads drive the GPU engines. Both crates' APIs are blocking and
    thread-based, so call them from `spawn_blocking` or own threads, never on async workers.
- **Pipelining.**
  - Within one job, ASR and diarization run **at the same time on one in-memory buffer**
    (dialogrs pattern). No WAV-path round trip through a shared volume.
  - Across jobs, job N+1's fetch and decode overlap job N's GPU stage. speakrs'
    `run_batch_stream` already overlaps decode, inference and clustering across files.
- **Cross-request batching.** Upstream already does it:
  - the scriptrs scheduler batches windows across requests and runs continuous decoder rows;
  - speakrs batches segmentation/embedding windows per file and overlaps files.

  Live streams batch one chunk per stream per tick.
- **Weight sharing.** One instance of each model. Concurrency comes from the scheduler, not
  replicas. This avoids today's per-process duplication and ORT arena growth. Caveat: speakrs
  `clone_shared` makes a cheap per-stream copy; prefer one pipeline + queue.
- **Backpressure and admission.**
  - Admission is counted in **audio-seconds in flight** plus a live-stream count.
  - `try_submit`/`try_push` failures map to HTTP 429 / gRPC `RESOURCE_EXHAUSTED`.
  - The pull consumer (below) only takes a job when there is budget.
- **Contract with the Python app.**
  - Celery keeps owning orchestration, retries and priority, as locked in diar-native decision
    3. The Celery transcription task becomes a thin gRPC client that submits `{media object
    key, language, options}` and receives the same segment/word/speaker structure the v0.7.0
    pipeline produces.
  - The v0.7.0 Python path stays behind a flag **as the benchmark baseline and as the fallback
    for unsupported languages or translation** until Whisper moves into the engine.
- **Whisper in the engine (later phase).** Use `ct2rs` with the `whisper` + `cuda` features.
  CT2 workers on one device share weights. Port faster-whisper's batched pipeline: features,
  VAD windows, `generate` batches, then `align` → DTW word merge.
  - This is the one non-trivial port. It is MIT on both sides.
  - It needs the CUDA toolkit libraries in the image (cuBLAS/cuDNN), which loses the
    driver-only benefit for that build.
- **Horizontal scaling on AWS (post-v0.8.0).**
  - The engine is stateless: one container per GPU.
  - **Pull-based queue**: SQS or Redis Streams with a visibility timeout and idempotent job
    IDs. An engine pulls only with spare admission budget.
  - Autoscale the instance group on **queue backlog per instance**, the AWS-documented SQS
    pattern.
  - Live sessions: an ALB with WebSocket listeners routes to an engine with free live slots
    (slot registry in Redis).
  - **Instance types:**

    | Instance | GPU / memory | On-demand | Kernel build |
    |---|---|---|---|
    | g6.xlarge | L4 24 GB | ~$0.80/h | `cuda-rtx40` |
    | g5.xlarge | A10G 24 GB | ~$1.01/h | `cuda-rtx30` (speakrs measured 432× on A10) |
    | g6e | L40S 48 GB | | |
    | g7e | RTX PRO 6000 Blackwell 96 GB | | `cuda-rtx50` (sm120) |
    | g4dn | T4 16 GB | | `cuda-rtx20`; the budget option (294×) |

  - Driver-only builds per family keep images small.

### 10.2 Architecture B: Triton-centric (Triton as model server, Rust orchestrator)

- **Shape.** `tritonserver` (BSD-3, v2.75.0) hosts the models, with a Rust orchestrator
  calling it over gRPC. The owner already operates this pattern in OpenProcessor:
  `nvcr.io/nvidia/tritonserver:26.06-py3`, an explicit model-control-mode, per-model
  `config.pbtxt` with `dynamic_batching` and `instance_group`.
  - **ASR options:** a TRT-LLM Whisper BLS; or Parakeet exported to ONNX/TRT with the TDT
    greedy loop in a Python BLS model.
  - **Diarization options:** a segmentation + embedding TRT/ORT model plus clustering in the
    orchestrator. Or diar-native's never-built `diar-ffi` C-API custom backend.
- **Honest assessment:**
  - **For:** the industry-standard tooling. Dynamic batching, Prometheus metrics, model
    lifecycle, multi-framework support, perf_analyzer. It also fits auxiliary models
    (redaction classifiers, embeddings) and OpenProcessor ops know-how.
  - **Against: ASR.** No word timestamps in the TRT-LLM Whisper path (the reference prompt
    uses `<|notimestamps|>`; GitHub issue #6144 on the BLS example). vLLM's word timestamps
    are unmerged.
  - **Against: Parakeet in Triton.** It needs an export and a Python BLS decode loop. That
    gives back most of what scriptrs' native decode gains (scriptrs is 3.1× NeMo at batch 1).
  - **Against: diarization.** It is mostly CPU logic (powerset decode, aggregation, PLDA,
    VBx/AHC) around two small nets. Our own Triton spike measured **TRT embedding ≈ 1.9×** the
    eager stage and ORT-CUDA LSTM **~6× slower than cuDNN** (diar-native `RESULTS.md` §4).
    speakrs' native kernels are **~30×** its own ORT path.
  - **Against: weights and containers.** ORT/Python backends historically **duplicate weights
    per instance** (onnxruntime_backend #18). Triton containers are multi-GB.
  - **Against: streaming.** Stateful streaming (encoder caches per stream) needs the sequence
    batcher and custom state handling. scriptrs already does this natively.
- **Verdict.** Not the hot path in v0.8.0. Keep Triton as an option for **auxiliary** models
  and for a future TRT-LLM Whisper if word timestamps land there.

### 10.3 Architecture C: incremental (Python stays the engine host)

- **Shape.**
  - diar-native → thin speakrs 0.8 wrapper (D2).
  - Add a `scriptrs` ASR provider **inside the Celery worker** through the scriptrs Python
    wheel (abi3, CUDA on Linux x86_64).
  - Keep faster-whisper for other languages.
  - Live: a Python WebSocket service calling the scriptrs/speakrs Python bindings.
- **For:** fastest route to a measured gain, with small change.
- **Against:**
  - Model ownership is split across processes (Celery worker + sidecar), so weights are not
    shared between batch and live.
  - The Python GIL and thread pools are in the hot loop.
  - Cross-request batching works only inside each Python process.
  - It does not meet the owner's clean-sheet goal.
- **Use it as Phase 0/1 scaffolding** (benchmarks, D2), not as the end state.

### 10.4 Recommendation and comparison

| | A: Rust GPU-owner | B: Triton + Rust orchestrator | C: Incremental Python |
|---|---|---|---|
| Word timestamps | scriptrs tokens (+ CT2 `align` for Whisper) | Weak for Whisper | Same as A |
| One weight copy per model | **Yes** | Per instance (backend-dependent) | No (per process) |
| Cross-request batching | **Native** (scriptrs scheduler, speakrs queue) | Dynamic batcher, but the decode loops live in BLS | Per process |
| Live + batch on the same weights | **Yes** (one process, priority loop) | Hard (sequence batcher + custom state) | No |
| Diarization speed | Native kernels (~30× ORT) | TRT ~1.9× eager [measured here] | Native kernels via wrapper |
| Ops maturity | New service; we own it | Industry standard | Known |
| Upstream risk | **High** (single maintainer, early APIs) | Low | Medium |

**Choose A**, delivered in phases (§14), with C's pieces as scaffolding and B kept for
auxiliary models.

**Biggest open technical question for A:** scriptrs and speakrs each create a cudakit `Gpu`
("one context and one stream"). Phase 0 must confirm that both share the device's primary
context in one process and can run at the same time without serialising. If they cannot, the
fallback is two engine processes per card. That costs some memory but still means one weight
copy per model.

---

## 11. Kernel blueprint and zero-copy design

Owner direction: where avencera's crates do not cover a need (live speaker ID, other
processing models), OpenTranscribe writes **its own Rust GPU kernels**, using speakrs' kernel
code, tooling and baselines as the blueprint. The target is **end-to-end zero-copy on the
GPU**:

- decoded audio is uploaded once;
- features, embeddings and logits stay in device memory between stages;
- nothing goes back to the host or over HTTP between stages.

### 11.1 How speakrs (and scriptrs) structure their GPU code

Everything below comes from the upstream sources (paths are under `avencera/speakrs` unless
noted).

| Layer | What they do | Where |
|---|---|---|
| **Kernel source** | Device kernels are **Rust**, written with NVIDIA **cuda-oxide** (`use cuda_device::{DisjointSlice, SharedArray, kernel, thread, warp}`; `#[kernel] pub fn fbank_frame_window(...)`). **Not** CUDA C, not cust, not candle-kernels. Each kernel's doc comment states its launch geometry and memory layout | `crates/speakrs-cuda-kernels/src/{fbank,fbankdft,sincnet,segmentation,segdense,lstm,lstmproj/*,resnet/*,wideconv/*,embedding}.rs` |
| **Kernel crate isolation** | The kernel crate is a **standalone workspace** (`[workspace]` in its own `Cargo.toml`, `publish = false`) pinned to the nightly cuda-oxide needs (`nightly-2026-08-28`). It has **one Cargo feature per "area"**, and each area compiles to its own PTX module | `crates/speakrs-cuda-kernels/{Cargo.toml,rust-toolchain.toml}` |
| **Build system** | Offline. `cargo xtask cuda-kernels build` calls **`cudakit-build`**, which compiles each area to PTX at a pinned cuda-oxide rev, pins cubins with a pinned `ptxas` (CUDA 13) for sm 75/80/86/89/90/120, and generates **`<app>-ptx-<tier>` crates** (`speakrs-ptx-sm75`, `-sm80`, `-sm120`) holding the artifacts. `check` verifies hashes, PTX ISA, entry points and the cubin matrix in CI with no GPU. **Consumers never need nvcc, the CUDA toolkit or a nightly compiler** | cudakit `docs/guide.md` "Kernel toolchain"; speakrs v0.6.0 notes |
| **Host runtime** | **cudakit** (over the `cudakit-cudarc` fork of cudarc 0.19): driver API loaded at run time (no `libcudart`); `Runtime<KernelArea>` = one context + **one stream** + module cache. `load_embedded` picks the exact cubin or falls back to PTX JIT, never silently. `Gpu`/`Runtime` are `Send + Sync`, and the context is made current on any calling thread | cudakit README and guide §3–4 |
| **Library ops** | GEMM-shaped work goes to cuBLAS/cuBLASLt through cudakit (`Sgemm`, `SgemmBatched`, `MatmulPlan` with fused bias/ReLU/GELU, FP32/FP16/BF16, tuned and persisted), or a cuDNN conv planner. speakrs' fbank is **two cuBLAS GEMMs** (DFT basis, mel projection) around cuda-oxide framing and log/CMN kernels. Driver-only builds replace those library calls with their own kernels (Winograd, tensor-core convs) | `crates/speakrs-cuda-kernels/src/fbank.rs` header; cudakit guide §5 |
| **Weights** | Exported once from PyTorch to **safetensors** (`scripts/cuda/export_weights.py`; scriptrs `dev-tools/nemo/export_native.py`). Loaded from a `SafetensorsFile` and uploaded with `stream.clone_htod(...)` at model load into device buffers the model owns | `src/inference/cuda/segmentation/weights.rs`, `src/inference/cuda/fbank.rs` (`clone_htod` of the window, DFT basis and mel tables) |
| **Memory** | No general arena. Each model keeps **`ActivationStorage`**, one allocation sized for a **batch class**. It grows only to a larger class, and growing **invalidates every CUDA graph captured on the old buffers** (`Captured<G>` is bound to the storage generation). Host input goes through **pinned, write-combined staging** (`alloc_pinned`), "so the upload is an asynchronous DMA" | `src/inference/cuda/embedding/storage.rs`, `src/inference/cuda/fbank.rs` (`CudaFbank` per-batch memory) |
| **Device-resident handoff (already inside speakrs)** | v0.6.0: "the filterbank features stay on the device". `CudaFbank::compute_device` "computes features for waveform rows already on the device" and returns `[rows, frames, mel]` on the device straight into the embedding trunk | `src/inference/cuda/fbank.rs` |
| **CUDA graphs** | Each batch class is captured once after an eager warm-up. Replays refill inputs in place ("refill, never reallocate"). Graph capture accounted for ~1.33× in one step (blog) | cudakit guide §6; blog |
| **Kernel selection and tuning** | Per layer, by batch size and math mode: user tune file > built-in recipe (measured per GPU) > device-class default > library fallback. `speakrs cuda tune` writes tune files keyed by GPU, driver, artifacts, version and accuracy policy | `docs/cuda.md`; `src/inference/cuda/{candidate,tuning,implementation/*}` |
| **Accuracy discipline** | Python reference dumps (`scripts/cuda/make_reference.py`), per-kernel parity tests (the SincNet kernel matched cuDNN bit for bit in FP32), end-to-end DER on fixed corpora, and "byte-identical RTTMs or DER that doesn't get worse" as the merge rule. FP16 range tests (`fp16_range_tests.rs`) guard overflow layers | blog; `src/inference/cuda/*_tests.rs` |
| **Concurrency** | One stream per `Runtime`. `clone_shared` = another model copy on its own stream. Pipelining comes from host threads: decode workers ahead, clustering overlapped with the next file's inference, the next embedding batch launched before the current one is read back (v0.7.0) | release notes |

scriptrs follows the same pattern:

- `crates/scriptrs-cuda-kernels/src/encoder`, with PTX areas `encoder.sm75`, `decode.sm75`,
  `quant.sm75` and `attention.sm80`;
- `src/cuda/{encoder,decoder,kernels,streaming}`;
- the frontend in `src/frontend/stream.rs`;
- per-stream encoder caches resident on the GPU.

So the **streaming encoder/decoder pattern already exists upstream**.

### 11.2 Patterns we can copy for new models

| New need | Blueprint to copy | Notes |
|---|---|---|
| **Streaming ASR encoder/decoder** | scriptrs `StreamingModel` (cache-aware FastConformer + RNNT, per-stream caches on the GPU, one batched `process` across streams) | Already done upstream. Use it rather than re-implement. If a non-Nemotron streaming model is wanted (e.g. a Kyutai/Mimi-style model), copy the scriptrs encoder area and the `MatmulPlan`-based attention |
| **Speaker embedding extractor** (live ID, `/embed_window`) | speakrs `CudaFbank::compute_device` → ResNet34 trunk (Winograd/tensor-core areas) → pooling, with masks (`MaskedEmbeddingInput`) | Exists. We need only a **public device-input entry point** (see §11.4) |
| **VAD** | Upstream deliberately runs Silero **on the CPU** (its LSTM steps cost more in kernel launches than the work). If GPU VAD is wanted, reuse speakrs' **segmentation-3.0** frame activity output on the GPU, which is already computed for diarization: "speech present" = any speaker active | Prefer reusing the segmentation output. Do not port Silero |
| **Online diarization step** (§9.3) | speakrs `SegmentationModel` (SincNet + tiled/resident LSTM + dense) + `EmbeddingModel` batched across live sessions; incremental clustering on the host (tiny) | Mostly host orchestration plus batching. No new kernels |
| **Mel front-end for ASR** | scriptrs `src/frontend` (log-mel for Parakeet/Nemotron); speakrs fbank (Kaldi fbank via DFT GEMMs) | Two different front-ends exist. Do not unify them: the models were trained on their own features |
| **A new end-to-end streaming diarizer** (Nemotron 3 Diarization / Sortformer: FastConformer/Transformer encoder + AOSC cache) | scriptrs' FastConformer encoder kernels + speakrs' LSTM/dense areas + cudakit `MatmulPlan` attention | The "gap model" case below |
| **Whisper (multilingual fallback)** | Not via kernels: use **CTranslate2 through `ct2rs`**, a mature library with `align` | Writing Whisper kernels is a large project with no unique gain. CT2 already fuses well. Zero-copy into CT2 is limited (its `StorageView` can take device memory, but the C++ API boundary is coarse) |

### 11.3 What porting a gap model takes (e.g. Nemotron 3 Diarization, ~100M parameters)

This is the speakrs/scriptrs recipe, written as work items:

1. **Reference and export.** A Python script loads the NeMo/PyTorch model, exports
   **safetensors** (plus a JSON of shapes and hyper-parameters) and dumps per-layer reference
   tensors for fixed inputs. Model: scriptrs `dev-tools/nemo/export_native.py`, speakrs
   `scripts/cuda/{export_weights,make_reference}.py`.
2. **Host forward pass on cudakit.**
   - Linear and attention projections → `MatmulPlan` (FP16 operands, FP32 accumulate, fused
     bias/activation).
   - Convolution subsampling → copy speakrs `wideconv` or the cuDNN planner first.
   - LayerNorm, softmax, RoPE, GLU/Swish, depthwise conv → small cuda-oxide kernels in a new
     area of **our own kernel crate** (`ot-cuda-kernels`, standalone workspace and xtask, the
     same `cudakit-build` `Project`).
3. **Parity tests** per layer against the reference dumps, with tolerances per precision.
   Then the end-to-end metric (DER/WER) on the diar-native corpora. Merge rule: no metric
   regression (speakrs' rule).
4. **Batch classes and graphs.** `ActivationStorage` per batch class, one graph capture per
   class, streaming state (the speaker cache) in device buffers owned by the session.
5. **Optimise only what profiling shows** (nsys): FP16 tensor-core paths, fused kernels, and
   a tune file for the 3080 Ti.

**Effort signals.**

- avencera reports ~5 days building a proof harness for the first kernel PR, then rapid
  iteration with AI agents and ~$150 of rented GPUs for the speakrs kernel campaign (blog).
- **[estimate]** For a ~100M-parameter encoder with a reference harness in place: ~2–4 weeks
  to a correct FP32 port, plus 1–3 weeks of performance work.
- The **toolchain cost is one-time**: a GPU build box with CUDA 13 `ptxas` and the pinned
  nightly (`scripts/setup-gpu-box.sh` in cudakit). After that, every CI run is
  driver/toolkit-free.

**Licences.** Our kernels are Apache-2.0 code. cuda-oxide is Apache-2.0. Model weights keep
their own licences (§13 item 4).

### 11.4 Stage-to-stage device-buffer handoff in `ot-engine`

```
CPU decode (ffmpeg/symphonia) ─► pinned write-combined ring (per job, fixed size)
     │  cuMemcpyHtoDAsync on the ingest stream, once per audio block
     ▼
device waveform ring (f32 or i16, per job) ──────────────────────────────┐
     │ event E_audio(job, block)                                         │
     ├─► [ASR stream]  mel front-end ─► encoder ─► decoder ─► tokens (small D2H, pinned)
     ├─► [diar stream] SincNet/segmentation ─► frame activity ─┐          │
     │                 fbank (compute_device) ─► ResNet trunk ─► embeddings (small D2H)
     └─► [live stream] streaming chunks (Nemotron caches), live seg/emb batches
host: clustering (AHC/VBx/PLDA, tiny), word assembly, speaker assignment, JSON out
```

- **Upload once.** Decode on the CPU (NVDEC has no audio). Write 16 kHz mono samples into a
  **pinned, write-combined** host ring (speakrs already does this for fbank staging). Issue
  one async H2D copy per block into a per-job **device waveform buffer**.
  - Budget [estimate]: 1 h of 16 kHz audio is 230 MB as f32 and 115 MB as i16.
  - Admission must therefore count *resident audio-seconds*. Long files can be streamed
    through a device ring of N windows instead of being uploaded whole.
- **One context, several streams, ordered by events.** All engines must run in **one CUDA
  context** (the primary context via cudakit). Each engine keeps its own stream (cudakit's
  one-stream-per-`Runtime` model). The producer records an event after the upload, and each
  consumer stream waits on it (`cuStreamWaitEvent`) before reading. No host synchronisation
  sits between stages.
  - Caveat: cudakit's graph capture "needs the GPU to itself" on its stream, so captures must
    not overlap launches from other threads onto **that** stream.
- **Batching across requests without host copies.** A small gather kernel assembles windows
  from several jobs' device waveforms into the model's batch-class input buffer, using a
  device array of (job pointer, offset) pairs. Outputs scatter back by the same index.
  - This replaces today's per-request host-side `Vec<f32>` batching.
  - scriptrs' scheduler and speakrs' batchers do this on the host today, so it is the
    **main upstream change** we need (below).
- **What legitimately returns to the host:** small results only. Token IDs with timestamps
  and confidences (KB). 256-d embeddings (N × 1 KB) for CPU clustering and voiceprint
  matching. Segmentation activity (frames × 3). All of it goes through pinned async D2H on the
  producing stream.
  - Keeping clustering on the CPU is deliberate. Upstream overlaps it with the next file's
    GPU work.
- **No HTTP between stages.** All stages are in-process function calls. HTTP and gRPC exist
  only at the service edge (Python app ↔ engine, browser ↔ engine for live).

**Upstream API gaps for true zero-copy.**

- Today `scriptrs::…::run(&audio)`, `TranscriptionScheduler::submit(Vec<f32>)` and
  `speakrs::OwnedDiarizationPipeline::run(&audio)` take **host** slices. speakrs has
  device-input paths internally (`compute_device`), but they are not exposed end to end.
- What we need is either:
  - (a) **upstream PRs** adding "submit device buffer + event" entry points and a
    shared-`Runtime`/stream injection, the same style as our earlier fbank-pool and
    `RuntimeConfig` contributions; or
  - (b) a thin **fork layer** that exposes them. Prefer (a).
- Until then, **one host→device copy per engine per job** (2 copies) is the practical
  minimum, and it is small next to decode and inference: about 230 MB per audio hour, ~20 ms
  at PCIe 4.0 rates [estimate].

### 11.5 avencera work on speakers + transcripts that we can build on

- **dialogrs** `DialogPipeline` (Apache-2.0): scriptrs + speakrs on the same audio at the
  same time, word splitting from tokens, word → speaker turn, per-speaker centroids. Use it as
  the reference assembly and as the cpWER test oracle. Its benchmark harness compares against
  WhisperX + pyannote across 6 sets.
- **speakrs v0.7.0** added "a speaker-labeled transcript example" to the Python package
  (`crates/speakrs-python/examples`), plus **`speaker_centroids` in 0.8.1** for matching
  speakers across recordings. That is exactly the voiceprint hook live speaker ID needs.
- **smrze** (no licence stated, macOS/MLX): diarized transcripts with "word timing JSON". It
  is product prior art only; we cannot reuse its code without a licence.
- **The hosted API's `diarized_json` + `speaker_labels`** shape (§4) is a reasonable output
  contract to mirror.

---

## 12. What stays Python and what moves to Rust

| Stays in Python (FastAPI / Celery) | Moves to Rust (`ot-engine`) |
|---|---|
| HTTP API for the UI, auth/MFA/OIDC/LDAP, sessions, issuing live-session tokens | Media fetch from MinIO/S3 for processing |
| Postgres/Alembic models, file records, transcript persistence | Decode/resample (ffmpeg / symphonia + rubato), VAD |
| OpenSearch indexing and search, voiceprint storage (`cosine_space.py` conventions) | ASR: Parakeet (batch + streaming). Later Whisper through ct2rs |
| LLM features (summaries, chat/RAG, speaker-ID suggestions by LLM) | Diarization, speaker embeddings (`/embed_window`), centroids |
| Redaction, notifications, admin settings (`SystemSettings`) | Word assembly, speaker assignment / boundary resolution (port `speaker_assigner.py`, `boundary_resolver.py`, keeping their tests as oracles) |
| Celery orchestration (retries, priorities, routing) and non-hot-path tasks | Live sessions (WebSocket), online diarization, live voiceprint matching |
| v0.7.0 pipeline as **baseline + language/translation fallback** | Metrics (Prometheus), admission and backpressure |

---

## 13. Risks and open questions for the owner

1. **Bus factor and API churn.**
   - speakrs, scriptrs, dialogrs and cudakit are one maintainer's work. scriptrs calls its API
     "still moving". speakrs broke its API in 0.6 and again in 0.8. The kernels were largely
     agent-written (blog).
   - **Mitigation:**
     - pin exact versions;
     - mirror tags in `attevon-llc`;
     - upstream our fixes, as we already did with 5+ PRs and issues;
     - keep the v0.7.0 Python path runnable as a fallback;
     - gate every bump on our accuracy corpora (diar-native `validation/`).
2. **Word-timing quality.** Parakeet's 80 ms grid and +110 ms bias, against faster-whisper's
   40 ms, were measured here. **Decision gate:** Parakeet must match the v0.7.0 baseline on
   WSER/cpWER for our corpora after constant-offset calibration. Otherwise English stays on
   Whisper.
3. **Language and translation coverage.** Parakeet v3 and Nemotron 3.5 cover 25 European
   languages and 40+ locales respectively. Whisper must stay for everything else and for
   translation. **Decision:** keep it in the Python worker for v0.8.0, or port it with ct2rs
   inside v0.8.0?
4. **Model licences.**
   - CC-BY-4.0 (Parakeet, community-1 exports, Sortformer v2, Kyutai) only requires
     attribution, recorded in `NOTICE`.
   - **The NVIDIA Open Model License (Nemotron streaming) is not OSI-approved.** Is it
     acceptable for an Apache-2.0 product's default live model? If not, use Kyutai
     (CC-BY-4.0), with no shared-weight in-process path.
   - Nemotron 3 Diarization uses **OpenMDW-1.1**.
   - The app's optional **CrisperWhisper** models are **CC-BY-NC-4.0** (v1) or non-commercial
     (v2). That is a pre-existing licence flag unrelated to v0.8.0 speed work, recorded here
     because it was found.
5. **Model provisioning policy.** diar-native's rule is "self-export from gated community-1,
   never redistribute". avencera redistributes community-1-derived weights **ungated** under
   CC-BY-4.0. **Decision:** download from `avencera/speakrs-models` pinned to a revision
   (simpler, no HF token), or keep self-export with upstream's export script?
6. **Voiceprint continuity.** Stored voiceprints come from the ORT FP32 path. The native CUDA
   default is TF32 embedding math. Measure the cosine drift on enrolled profiles, then choose
   `CudaMath::Fp32` or a one-time re-embed (the latter means a reindex window; see the
   root-`CLAUDE.md` reindex warning).
7. **VRAM of the native engines on 12 GB is unpublished.** The scriptrs default peak is ~7 GB
   on a 5090. Phase 0 must measure the co-resident footprint and set batch caps.
8. **Two cudakit engines in one process:** context sharing, concurrency and stream
   priorities (§10.4). Getting a strict live-over-batch priority may need upstream hooks.
9. **Gender detection.** Keep it (ORT-CPU in the engine), move it to Python, or drop it?
10. **Decode robustness.** ffmpeg remains a dependency because Symphonia lacks Opus and
    HE-AAC. Choose between a subprocess (simple, isolated) and `ffmpeg-next` (in-process,
    LGPL linkage considerations).
11. **faster-whisper is stagnating** (last release Oct 2025, while CTranslate2 is active).
    That is one more reason to own the Whisper pipeline logic, through ct2rs, rather than
    depend on the Python wrapper long-term.
12. **AWS GPUs.** T4, A10G, L4, L40S and Blackwell are all covered by speakrs kernel tiers.
    scriptrs has been benchmarked only on a 5090, so it needs verifying on L4/A10G before any
    AWS sizing.

---

## 14. Suggested phasing for the v0.8.0 planner

Each phase ends with a measurement against the **v0.7.0 baseline**: the same corpora, the same
GPU 1, and the same metrics. The metrics are RT factor end-to-end, VRAM peak and floor, WER,
DER, cpWER/WSER and word Δstart.

- **Phase 0: measure, no product code.** Use upstream release binaries, wheels and examples
  in `.claude/tmp`, on GPU 1:
  - **speakrs 0.8.1 CLI** (`cuda` and `cuda-rtx30` builds), plus `speakrs cuda tune`, on
    AMI-16, Karpathy, VoxConverse dev. Compare against diar-native 0.3.3's logged numbers
    (RESULTS §2, §4.15). Record VRAM peak and floor.
  - **scriptrs** long-form and scheduler on our English corpora. Measure WER, and word timing
    against `karpathy_10m.ref.words.json` with diar-native's `validation/asr_timestamp_spike.py`.
    Record VRAM against `batch_size`/`decoder_rows`.
  - **dialogrs bench**, compared on cpWER with the v0.7.0 pipeline output.
  - **scriptrs `stream_bench`** (Nemotron EN) at 8/16/32/64 streams: p99 per chunk and VRAM.
  - **Co-residency:** one process holding scriptrs (batch + streaming) and speakrs. Confirm
    context sharing and concurrent kernels (nsys timeline).
  - **Output:** a go/no-go table for §13 items 2, 6, 7 and 8.
- **Phase 1: diarization swap (D2).** Thin wrapper on `speakrs = "=0.8.1"` with the
  unchanged HTTP contract.
  - Delete the vendored/ORT/BLAS plumbing.
  - Run the voiceprint drift check.
  - Repoint the backend image's `diar-native-bin` stage.
  - The existing integration tests guard it (`test_diar_native_*`).
- **Phase 2: `ot-engine` batch path.**
  - axum/tonic service; ingest, decode and VAD; scriptrs scheduler + speakrs; word assembly
    and ported speaker assignment.
  - The result contract matches the v0.7.0 pipeline output. The Celery task becomes a gRPC
    client.
  - Use the v0.7.0 path for non-covered languages and translation, behind a flag.
  - Admission, metrics, and the 429 contract.
  - Open the upstream PRs for device-buffer inputs and a shared stream/event (§11.4). Use
    one H2D copy per engine until they land.
  - Set up our `ot-cuda-kernels` crate, the `cudakit-build` xtask and the GPU build box
    (§11.3), and use it first for the gather/scatter batching kernel.
- **Phase 3: live.**
  - WebSocket sessions, Nemotron streaming, and online diarization on speakrs models.
  - Live voiceprint suggestions, the two-class scheduler, and the live-draft → batch-final
    handoff.
  - Frontend live view (12 locales, light/dark parity per repo rules).
- **Phase 4 (decision-dependent): Whisper in Rust** via ct2rs, ported from faster-whisper's
  batched pipeline. The Python worker retires from the hot path.
- **After v0.8.0: AWS scale-out.** Queue-pull consumers, per-family driver-only images,
  backlog-per-instance autoscaling, L4/A10G sizing runs.

Which standing rules apply (global `CLAUDE.md`):

- **Rust:** fmt, clippy and cargo-deny gates. diar-native already has `deny.toml` and
  `clippy.toml` to copy.
- **API:** thin handlers, no blocking in async, bounded queues and timeouts everywhere, and a
  contract generated from code (tonic protos / OpenAPI from axum).
- **Docker:** multi-stage, non-root, Trivy.
- **Tests:** every port of Python logic (speaker assignment) keeps the Python tests as golden
  oracles.
- **Waves:** one test wave per merged batch.

---

## 15. References

**avencera / speakrs / scriptrs / dialogrs**

1. speakrs repo and README: https://github.com/avencera/speakrs
2. speakrs CUDA backend details: https://github.com/avencera/speakrs/blob/master/docs/cuda.md
3. speakrs releases v0.6.0 / v0.7.0 / v0.8.0 / v0.8.1 (release notes quoted in §5):
   https://github.com/avencera/speakrs/releases
4. speakrs compare `b0756b1...master` (125 ahead, 300 files):
   https://github.com/avencera/speakrs/compare/b0756b1...master
5. Our fork: https://github.com/attevon-llc/speakrs; upstream PRs/issues by attevon-admin:
   https://github.com/avencera/speakrs/pulls?q=author%3Aattevon-admin
6. scriptrs repo, README, CHANGELOG: https://github.com/avencera/scriptrs
   (`src/types.rs` `TimedToken`; `src/streaming.rs` `StreamingModel`)
7. dialogrs: https://github.com/avencera/dialogrs
8. cudakit: https://github.com/avencera/cudakit
9. hf-fetch: https://github.com/avencera/hf-fetch; blob-beam: https://github.com/avencera/blob-beam;
   cloudlease: https://github.com/avencera/cloudlease; smrze: https://github.com/avencera/smrze
10. avencera org repo list: https://github.com/orgs/avencera/repositories
11. Avencera hosted API: https://avencera.com, https://avencera.com/openai-compatible-transcription-api,
    https://avencera.com/speaker-diarization-api
12. Kernel blog post (2026-10-26): https://avencera.com/blog/writing-gpu-kernels-in-rust-speakrs-60x-faster-than-pyannote
13. HF models: https://huggingface.co/avencera/speakrs-models,
    https://huggingface.co/avencera/scriptrs-models, https://huggingface.co/avencera/parakeet-tdt-0.6b-v3-cuda
14. NVIDIA cuda-oxide: https://github.com/NVlabs/cuda-oxide; cudakit guide (kernel areas,
    graphs, toolchain): https://github.com/avencera/cudakit/blob/master/docs/guide.md;
    speakrs kernel crate: https://github.com/avencera/speakrs/tree/master/crates/speakrs-cuda-kernels;
    speakrs CUDA host code (`fbank.rs` pinned staging and `compute_device`, `embedding/storage.rs`
    `ActivationStorage`): https://github.com/avencera/speakrs/tree/master/src/inference/cuda

**Local sources (this host)**

15. `/mnt/nvm/repos/diar-native/{CLAUDE.md,CHANGELOG.md,PLAN.md,docs/VRAM_AND_TIERS.md,docs/ASR_TRITON_NOTES.md,docs/UPSTREAM_PRS.md,docs/API.md,validation/RESULTS.md}`
16. This worktree: `backend/app/transcription/CLAUDE.md`, `transcriber.py`, `config.py`,
    `NOTICE`, `backend/requirements*.txt`
17. OpenProcessor Triton layout: `/mnt/nvm/repos/OpenProcessor/docker/hardened/triton/Dockerfile`,
    `docker-compose.yml`, `models/*/config.pbtxt`

**ASR / alignment / serving**

18. faster-whisper: https://github.com/SYSTRAN/faster-whisper; turbo benchmark issue #1030:
    https://github.com/SYSTRAN/faster-whisper/issues/1030
19. Runcrate Whisper benchmark (turbo fp16 batch 16 VRAM/RT): https://www.runcrate.ai/benchmarks/whisper,
    https://dev.to/runcrate/whisper-large-v3-hours-of-audio-per-dollar-on-four-gpus-rtx-5090-l40s-rtx-a6000-and-h100-five-3j7o
20. CTranslate2 parallel execution (workers share weights on the same device): https://opennmt.net/CTranslate2/parallel.html
21. ct2rs (Rust CTranslate2 bindings, Whisper `align`): https://github.com/jkawamoto/ctranslate2-rs
22. TensorRT-LLM Whisper on Triton: https://github.com/triton-inference-server/tensorrtllm_backend/blob/main/docs/whisper.md;
    issue #6144: https://github.com/NVIDIA/TensorRT-LLM/issues/6144
23. vLLM Whisper word timestamps: PR #47664 https://github.com/vllm-project/vllm/pull/47664;
    tracking #25750 https://github.com/vllm-project/vllm/issues/25750; RFC #66344 https://github.com/vllm-project/vllm/issues/66344
24. Triton dynamic batcher: https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/user_guide/batcher.html;
    Triton server: https://github.com/triton-inference-server/server
25. Triton ORT backend weight duplication per instance: https://github.com/triton-inference-server/onnxruntime_backend/issues/18;
    concurrent instances tutorial: https://github.com/triton-inference-server/tutorials/blob/main/Conceptual_Guide/Part_2-improving_resource_utilization/README.md
26. Parakeet TDT 0.6B v3 model card: https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3
27. Canary-1B-v2 model card and paper: https://huggingface.co/nvidia/canary-1b-v2, https://arxiv.org/abs/2509.14128
28. Qwen3-ASR / ForcedAligner: https://github.com/QwenLM/Qwen3-ASR, https://arxiv.org/abs/2601.21337
29. FA-Bench (timestamp accuracy benchmark): https://arxiv.org/abs/2609.32396, https://github.com/olewave/fa-bench
30. torchaudio future / `forced_align` retained: https://github.com/pytorch/audio/issues/3902
31. ctc-forced-aligner: https://github.com/MahmoudAshraf97/ctc-forced-aligner
32. whisper.cpp: https://github.com/ggml-org/whisper.cpp; whisper.cpp DTW caveats:
    https://github.com/ThomasPraun/frameshell/pull/35; whisper-rs (archived): https://github.com/tazz4843/whisper-rs
33. sherpa-onnx: https://github.com/k2-fsa/sherpa-onnx; Rust crate: https://crates.io/crates/sherpa-onnx
34. parakeet-rs: https://github.com/altunenes/parakeet-rs
35. ort: https://github.com/pykeio/ort; candle: https://github.com/huggingface/candle; burn: https://github.com/tracel-ai/burn
36. WhisperX: https://github.com/m-bain/whisperX
37. CrisperWhisper licence: https://huggingface.co/nyralabs/CrisperWhisper, https://github.com/nyrahealth/CrisperWhisper
38. NVIDIA NIM licensing FAQ: https://forums.developer.nvidia.com/t/nvidia-nim-faq/300317;
    community summary: https://github.com/Enterprise-AI-Atlas/awesome-nvidia-licensing/blob/main/README.md
39. NVDEC is video-only: https://docs.nvidia.com/video-technologies/video-codec-sdk/12.2/nvdec-application-note/index.html,
    https://forums.developer.nvidia.com/t/nvdec-video-audio-in-opengl/115232
40. Symphonia codec support: https://github.com/pdeljanov/Symphonia; rubato: https://github.com/HEnquist/rubato;
    ffmpeg-next: https://github.com/zmwangx/rust-ffmpeg
41. apalis: https://github.com/apalis-dev/apalis
42. pyannote community-1 (CC-BY-4.0, gated): https://huggingface.co/pyannote/speaker-diarization-community-1
43. NeMo: https://github.com/NVIDIA-NeMo/NeMo; NeMo-Speech.cpp: https://github.com/NVIDIA/NeMo-Speech.cpp

**Streaming / live**

44. Nemotron Speech Streaming EN 0.6B: https://huggingface.co/nvidia/nemotron-speech-streaming-en-0.6b;
    Nemotron 3.5 ASR Streaming: https://huggingface.co/nvidia/nemotron-3.5-asr-streaming-0.6b;
    NVIDIA Open Model License: https://www.nvidia.com/en-us/agreements/enterprise-software/nvidia-open-model-license/
45. DeepInfra Nemotron realtime (OpenAI-Realtime-compatible WebSocket): https://deepinfra.com/nvidia/Nemo3-ASR-Streaming
46. Kyutai STT / delayed streams: https://github.com/kyutai-labs/delayed-streams-modeling,
    https://huggingface.co/kyutai/stt-2.6b-en; moshi (Rust server): https://github.com/kyutai-labs/moshi
47. Streaming Sortformer paper: https://arxiv.org/abs/2507.18446; v2 card (CC-BY-4.0):
    https://huggingface.co/nvidia/diar_streaming_sortformer_4spk-v2
48. Nemotron 3 Diarization (OpenMDW-1.1): https://huggingface.co/nvidia/Nemotron-3-Diarization
49. diart (online diarization, MIT): https://github.com/juanmc2005/diart, https://pypi.org/project/diart/
50. WebRTC in Rust: https://github.com/webrtc-rs/webrtc, https://github.com/algesten/str0m, https://github.com/livekit/rust-sdks

**AWS**

51. EC2 GPU instance pricing (third-party trackers; verify on the AWS pricing page):
    https://www.thundercompute.com/blog/ec2-gpu-instances, https://wring.co/blog/aws-gpu-instance-pricing-guide
52. Scaling on SQS backlog per instance: https://docs.aws.amazon.com/autoscaling/ec2/userguide/as-using-sqs-queue.html
53. ALB WebSocket support: https://docs.aws.amazon.com/elasticloadbalancing/latest/application/load-balancer-listeners.html
