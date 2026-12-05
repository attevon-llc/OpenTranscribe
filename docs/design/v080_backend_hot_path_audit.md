# v0.8.0 backend hot-path audit (media processing, as it runs at v0.7.0)

Status: read-only audit, 2026-12-04. Branch `release/v0.8.0` (identical to `release/v0.7.0`,
HEAD `60705238f`). Nothing was run: no containers, no GPU, no benchmarks. Every number below
was quoted from a file in the repo, with its hardware named. Line numbers are against this
HEAD. Paths are repo-relative unless absolute. Citations into `/mnt/nvm/repos/diar-native`
come from a read-only sub-audit of that repo; a `~` before a line number means approximate.

Purpose. Owner direction for v0.8.0: **the v0.7.0 Python pipeline is the benchmark baseline.**
v0.8.0 is a clean-sheet, end-to-end Rust media pipeline: ingest/decode, ASR with word
timestamps, diarization, then post-processing. It should be async and pipelined, share GPU
model weights, and scale from a homelab to AWS. This document records:

- where the time, memory and process boundaries are today;
- what a Rust pipeline has to replace, and where it meets the Python app that stays;
- which tests and benchmarks keep the change honest.

Dev card: RTX 3080 Ti, 12 GB (GPU 1). GPU 0 is never touched (root `CLAUDE.md`). GPU 2 (A6000)
can be used when it is idle.

---

## 0. Summary

1. **Per-file latency is set by ASR.** The diar-native sidecar runs concurrently with Whisper
   (`engine/gpu_stages.py:403-410`), so the GPU stage costs about max(ASR, diarization). Native
   diarization runs at about 184x realtime on an A6000 (diar-native `docs/PERFORMANCE.md`).
   Whisper turbo runs at about 105x on the same card (`docs/BENCHMARK_RESULTS.md:340-371`).
   Inside ASR, faster-whisper's batched pipeline does Silero VAD and log-mel feature extraction
   on the CPU, in numpy, before any GPU decode (`transcription/transcriber.py:426-430`). It then
   builds a Python dict per word (`transcriber.py:181-247`).
2. **Concurrency stops paying off early.** Aggregate RTF on an A6000 stays around 39-46x from
   concurrency 1 to 16. Per-file RTF falls from 39x to 5x at concurrency 8
   (`docs/BENCHMARK_RESULTS.md:420-474`). The model is one CTranslate2 model shared by a
   threads-pool Celery worker; each thread runs its own VAD, features and word loop under the
   GIL. On the 12 GB card, automatic concurrency is 1 (`transcription/config.py:431-445`).
3. **Each file is decoded whole into RAM, more than once, across processes** (#1073 step 2 is
   still open). Host RAM per task (2 GB default) caps concurrency before VRAM does on common
   hosts (`transcription/config.py:40-48`, `transcription/host_memory_admission.py`).
4. **The cleanest seam for a native engine is `RawInferenceResult`**
   (`transcription/engine/job.py:126-152`), produced by `Engine.run_gpu_stage`
   (`engine/engine.py:115-135`). Everything after it is DB, OpenSearch and notification work,
   and it is already JSON-serialisable (gpu-split ships it through Redis). The local ASR
   "provider" abstraction is **not** a seam: `services/asr/local_provider.py` is a stub, and
   the `TranscriberBackend` registry is reserved and has no callers
   (`engine/backends/__init__.py:11-25`).
5. **Biggest risk: silently changing outputs that downstream code and tests depend on.** These
   include word timestamps (faster-whisper's cross-attention DTW, not wav2vec2 alignment), the
   `SPEAKER_XX` labels and centroid order, the exclusive-segment semantics, and the progress,
   cancel and recovery protocol. There is no automated WER or RTF regression gate. DER parity
   is a script, not CI.
6. Where to find the rest:
   - §5: the diar-native replacement surface.
   - §6: what a Rust pipeline must replace, and its contract with the remaining Python app.
   - §9: how to measure the v0.7.0 baseline.
   - §11: live transcription. Nothing streams today: browser recording is
     record-then-upload, and `/ws` carries notifications only.

---

## 1. Pipeline diagram (v0.7.0, local ASR + native diarization, the default)

```mermaid
flowchart TD
  U["Browser"] -->|"presigned PUT / multipart"| API["FastAPI upload<br/>api/endpoints/files/upload.py<br/>prepare_upload / complete_upload"]
  API -->|"object"| MINIO[("MinIO media bucket")]
  API --> DISP["dispatch_transcription_pipeline<br/>dispatch.py:249<br/>plan + legal gate + Task row"]
  DISP -->|"Celery chain on Redis"| PRE

  subgraph CPU["celery-cpu-worker (prefork, conc 8)"]
    PRE["preprocess_for_transcription preprocess.py:144<br/>ffmpeg to 16 kHz mono s16 WAV in /tmp"]
  end
  PRE -->|"copy (EXDEV)"| SCR[("pipeline_scratch volume<br/>/scratch/opentranscribe/UUID/audio.wav")]
  SCR -->|"hard link"| ENG[("/scratch/opentranscribe/engine/TASK.wav")]
  PRE -.->|"fallback when no scratch"| MINIO
  PRE -->|"fire-and-forget"| WAVE["waveform / playback rendition tasks"]

  subgraph GPU["celery-worker (threads, GPU_CONCURRENT_REQUESTS default 1)"]
    GT["transcribe_gpu_task core.py:438<br/>host-RAM slot core.py:491"]
    LOAD["load_from_shared_volume audio_loader.py:75<br/>whole file as float32 ndarray"]
    ASR["Transcriber.transcribe transcriber.py:303<br/>faster-whisper BatchedInferencePipeline<br/>CPU: Silero VAD + mel features<br/>GPU: CT2 decode + DTW word timestamps"]
    COLL["_collect_diarization diarization_overlap.py:178"]
    FIN1["run_cpu_finalize<br/>dedup + vectorised speaker assignment"]
    SAVE["_process_and_save_critical finalize.py:163<br/>boundary smoothing, speakers,<br/>garbage cleanup, bulk INSERT segments"]
  end
  GT --> LOAD --> ASR --> COLL --> FIN1 --> SAVE
  LOAD -->|"diarize-async thread: HTTP POST /diarize with wav_path"| DN

  subgraph SIDE["diar-native sidecar (Rust axum + ORT, port 8701)"]
    DN["/diarize: hound or symphonia decode<br/>segmentation + WeSpeaker + PLDA/VBx<br/>centroids + gender"]
  end
  ENG -.->|"read-only mount"| DN
  DN -->|"JSON: segments, exclusive_segments, centroids, speaker_gender"| COLL

  SAVE -->|"chain"| POST
  subgraph CPU2["celery-cpu-worker"]
    POST["finalize_transcription postprocess.py:74<br/>voiceprint match via OpenSearch kNN<br/>mark COMPLETED, notify"]
  end
  POST --> ENR["enrich_and_dispatch enrich.py:31"]
  ENR --> IDX["index_transcript_search<br/>embedding queue, conc 1<br/>OpenSearch ingest pipeline embeds server-side"]
  ENR --> LLM["summaries / topics / speaker-ID / redaction / clustering<br/>nlp + redaction queues"]
  POST -.->|"post_stage / embedding_stage"| EMB["extract_speaker_embeddings_task<br/>ffmpeg full decode + /embed_window per 10 s window"]
  GT -->|"Redis PUBLISH websocket_notifications"| WS["WebSocket to browser"]
  POST -->|"Redis PUBLISH"| WS
```

Other paths that branch off the default:

- **Cloud ASR.** Runs on the `cloud-asr` queue, or in-GPU-task through `_run_cloud_asr_pipeline`
  (`core.py:609`). It always downloads the WAV from MinIO or scratch (`core.py:582-590`).
- **CPU/lightweight transcription.** `cpu_task.py` on `cpu-transcribe`. It uses the legacy
  `TranscriptionPipeline` shim (`transcription/pipeline.py`), which goes to
  `Engine.process` and then `_GpuStage`.
- **Hybrid mode.** Uses the `small` int8 model on CPU while diarization stays on GPU
  (`utils/hardware_detection.should_use_hybrid_mode`).
- **gpu-split.** Runs `_TranscribeOnlyStage` on `gpu-transcribe`. The `RawTranscriptResult`
  then travels through Redis to `diarize_gpu_task` on `gpu-diarize` (`core.py:157-212`).
- **Post-stage diarization.** Handled by `rediarize_task`, used for pyannote.ai, `asr_config`,
  and the CPU path.

---

## 2. Stage-by-stage table

The CPU/GPU column says where the stage runs. The memory column says what it holds in memory.

| # | Stage | Code | Lang / libs | CPU / GPU | Memory | Concurrency | Process boundary / serialization | Timing instrumentation |
|---|---|---|---|---|---|---|---|---|
| 1 | Upload / ingest | `api/endpoints/files/upload.py:412` (legacy multipart), `prepare_upload.py` / `complete_upload.py` (presigned), `upload_dispatch.py:112` | Python, FastAPI, minio-py `upload_file_tuned` | CPU (API) | Starlette `SpooledTemporaryFile` rolls over to disk (`upload.py:286-300`); the first chunk is magic-byte checked (`upload.py:266-275`) | API workers | Browser → MinIO direct on the presigned path; API → MinIO on legacy | `benchmark_upload_*` scripts; no stage histogram |
| 2 | Dispatch | `tasks/transcription/dispatch.py:249-400`: `_plan_for_dispatch` :53, `_run_pre_dispatch_gate` :173, chain :353-383 | Python, Celery chain | CPU (API or caller) | trivial | n/a | Celery messages on Redis; `pipeline_plan` dict rides in every stage context | Task row created here; Redis `transcription_queued:{task_id}` (`core/task_liveness.py:60`) |
| 3 | Preprocess: fetch + decode/convert/resample | `preprocess.py:144-336`; ffmpeg via `audio_processor.py:109-160` (video) and `:202-288` (audio); presigned-URL ffmpeg plus parallel metadata `preprocess.py:338-435` | Python + ffmpeg subprocess (ffmpeg-python wrapper), PyAV for metadata | CPU (`celery-cpu-worker`, prefork, `--concurrency 8`, `docker-compose.yml:600`) | ffmpeg streams; output is an **s16 16 kHz mono WAV** (≈115 MB/h) written to container `/tmp` (`preprocess.py:232-233`) | 8 prefork children shared with all `cpu`/`utility` work | WAV copied `/tmp` → scratch (EXDEV copy, `utils/scratch_volume.py:118-160`), then hard-linked into `engine/` (`preprocess.py:71-125`); MinIO temp object if scratch is absent (`services/minio_service.py:536-573`) | `stage_timing` `preprocess` (`preprocess.py:172`); `benchmark_timing` `ffmpeg`, `media_download`, `temp_upload` |
| 4 | Audio load into GPU worker | `engine/audio_loader.py:75-119` (fast path); `transcription/audio.py:36-64` `faster_whisper.decode_audio` (combined/CPU path) | Python, scipy mmap, numpy; PyAV | CPU | **Whole file as float32**: 64 KB/s, ≈691 MB for 3 h. Chunked cast avoids a second copy (#661 E4) | per GPU thread | none (shared volume) | `benchmark_timing` `gpu_audio_load` (a no-op `pass` on the fast path, `core.py:526-527`) |
| 5 | VAD / chunking | inside `BatchedInferencePipeline.transcribe`, `transcriber.py:401-427` | faster-whisper 1.2.x; Silero VAD (ONNX) and numpy log-mel | **CPU** | whole-file VAD probabilities and per-chunk features | per GPU thread (GIL-shared) | in-process | `stage_timing` `vad` (`transcriber.py:426`) also covers feature extraction up to the first batch |
| 6 | ASR decode | `transcriber.py:303-365` (OOM batch halving), `_transcribe_once` `:381-451`; model load `:269-301` | CTranslate2 4.8.4 (C++/CUDA) via faster-whisper; `compute_type` float16 default (`config.py:72`) / env `WHISPER_COMPUTE_TYPE`; beam 5; batch 16 or auto (`config.py:150-176`) | GPU | VRAM on 3080 Ti, turbo int8_float16: models resident 1090 MB, decode +2382/1198/622 MB at bs 16/8/4 (`vram_budget.py:56-69`) | One `WhisperModel(num_workers=N)` per process (`transcriber.py:290-298`); Celery threads = `GPU_CONCURRENT_REQUESTS` (`docker-compose.yml:465`); VRAM admission FIFO (`vram_budget.py`); host-RAM slot (`core.py:491`) | in-process | `stage_timing` `asr` (`transcriber.py:429`); `TIMING:` log lines; VRAMProfiler to Redis |
| 7 | Word timestamps / "alignment" | `_collect_segments` `transcriber.py:181-247`; low-confidence interpolation `:133-176`; CrisperWhisper normaliser | faster-whisper `word_timestamps=True` (cross-attention DTW). **WhisperX alignment is not used at runtime** (`requirements.txt:172-175`); no wav2vec2 | GPU (CT2 align) + CPU (Python per-word dicts) | list of dicts, ~100 B per word | per thread, GIL-bound | in-process | none separate ("no alignment stage", `core/stage_timing.py` docstring) |
| 8 | Diarization (native, default) | client `transcription/diarizer_native.py:213-690`; overlap thread `engine/diarization_overlap.py:250-411`; sidecar `/mnt/nvm/repos/diar-native/crates/diar-server/src/main.rs:299` | Rust (axum, tokio) + ONNX Runtime (CUDA EP) + vendored speakrs; Python urllib client | GPU on `DIAR_NATIVE_GPU`; one binary serves cuda and cpu per request | Sidecar holds ~2.2 GB warm ORT arena (`transcription/CLAUDE.md`); it **decodes the whole WAV again** into f32 in its own process | Sidecar semaphore `DIAR_MAX_INFLIGHT` (default 2), **unbounded wait, no 429** (sub-audit, `main.rs:~634-657`); Python side has one `diarize-async` thread per job | HTTP JSON; audio passed **by path** on the read-only scratch mount (`docker-compose.diar-native.yml`); a fallback own-copy WAV is written when the path is not on scratch (`diarizer_native.py:302-347`) | `stage_timing` `diarization` = time still waited after ASR (`diarization_overlap.py:222`); `diarization_runs_total{backend,reason}`; sidecar timings only in its own logs |
| 8b | Diarization fallback (PyAnnote fork) | `transcription/diarizer.py`, built by `ModelManager._build_diarizer` (`model_manager.py:104`) | Python, torch, pyannote fork (commit-pinned) | GPU in-process | ~1.5 GB per pipeline at bs16 (`docs/diarization-vram-profile`) | Releases Whisper first on cards under 16 GB (`diarization_overlap.py:102-125`), **which includes the 3080 Ti** | in-process | same `diarization` stage |
| 9 | Speaker assignment (word ↔ turn) | `transcription/speaker_assigner.py` (vectorised numpy overlap matrix), called from `engine/stages.py:135` / `gpu_stages.py:298` | numpy | CPU (inside the GPU task) | `(5000 × n_turns)` float32 chunks | GPU-task thread | in-process | `stage_timing` `speaker_assignment` |
| 10 | Boundary correction + save | `_process_and_save_critical` `tasks/transcription/finalize.py:163-316`: `finalize_segments` :187, speaker rows :199, garbage cleanup :221, bulk insert :260 (`storage.py:102`), status :261 | Python, SQLAlchemy | CPU, **still inside the GPU task** (`core.py:406`) | segment lists | holds the GPU Celery slot and the host-RAM slot | DB writes | ⚠️ `stage_timing` `finalize` decorates `_centroids_for_chain` (`finalize.py:140-141`), **not this function** |
| 11 | Voiceprints / matching | inline: centroids from `/diarize` → `postprocess._process_native_embeddings` (`postprocess.py:541`) → `SpeakerMatchingService` (OpenSearch kNN); embedding stage: `speaker_embedding_task.py:363`, `services/speaker_embedding_service.py:406-472`, `services/native_embedding_client.py:161-215` | Python; ffmpeg; HTTP to sidecar `/embed_window`; OpenSearch | CPU (postprocess, `cpu` queue) plus the sidecar (CPU device when advertised, #679) | Embedding stage **decodes the whole file again** via ffmpeg (`speaker_embedding_service.py:447`) | prefork cpu worker | **base64 f32 JSON per 10 s window, one POST each, sequential**: ≈853 KB per window, up to 60 tiles per segment, up to 5 segments per speaker (`native_embedding_client.py:178-181`, `:107`) | `stage_timing` `speaker_embedding`, `postprocess` |
| 12 | Post-processing (note only) | `enrich.py:31` fans out: search index, redaction, speaker attributes, clustering, ingest artifacts; `downstream.py` handles summaries and topics | Python, LLM providers, GLiNER/Presidio | nlp, redaction and embedding queues | — | per-queue pools | Celery | `post_processing_status` events |
| 13 | OpenSearch indexing | `tasks/search_indexing_task.py:76`; embeddings are generated **server-side by the OpenSearch ML ingest pipeline** (`services/search/CLAUDE.md`, "no client-side encoder"); default all-MiniLM-L6-v2 384d | Python client + OpenSearch ML Commons (CPU in the OpenSearch JVM) | CPU (OpenSearch) | — | `celery-embedding-worker --concurrency=1` (`docker-compose.yml:896`) | HTTP bulk | `stage_timing` `search_indexing`; `benchmark_timing` chunk marks |
| 14 | Status / notifications | `tasks/transcription/notifications.py:59-389`; `utils/websocket_notify.py:37-66` (Redis PUBLISH `websocket_notifications`) | Python, Redis pub/sub | CPU | — | — | Every progress emit opens a DB session and publishes (`pipelines.py:196-203`) | `transcription_status.stage` frames (`core/enums.TranscriptionStage`) |

### Measured numbers worth carrying forward (all from repo docs; none re-measured)

| What | Number | Hardware / source |
|---|---|---|
| Full pipeline, v0.4.0 (PyAnnote) | 40.3x GPU RTF; Whisper 84.6x; PyAnnote 80.2x; speaker assignment 1.3 s on a 2.78 h file | A6000, `docs/BENCHMARK_RESULTS.md:62-86` |
| Engine v1, 0.5 h solo warm | preprocess 0.84 s, GPU stage ~41.7 s (transcription 18.1 s at 104.8x, diarization 24.0 s), finalize 0.15 s | A6000, `docs/BENCHMARK_RESULTS.md:340-371` |
| Concurrency sweep, 40 files / 58 h | aggregate 38.98x / 45.93x / 39.19x / 39.53x / 30.83x at conc 1/4/8/12/16; host RAM 9.9 → 66 GB | A6000, `docs/BENCHMARK_RESULTS.md:420-445`, `docs/engine-benchmark-results/summary.md` |
| Per-file RTF under load | p50 39.3x / 12.0x / 5.2x / 4.4x at conc 1/4/8/16 | A6000, `docs/BENCHMARK_RESULTS.md:466-474` |
| Whisper turbo batch sweep, 2.2 h | bs8 75.3 s (plateau), bs16 73.5 s, bs32 71.2 s; peaks 5269 / 7125 / 10837 MB | A6000, `docs/whisper-vram-profile/README.md` |
| 3080 Ti stage VRAM | models resident 1090 MB; decode bs16/8/4 = 2382/1198/622 MB; PyAnnote 1062 MB | `transcription/vram_budget.py:56-65` |
| 3080 Ti host RSS | baseline 1.3 GB steady / 2.4 GB peak; 4 h decode +3.6 GB; in-process diarization +4.0 GB | `transcription/config.py:34-47` |
| diar-native vs PyAnnote, 10 min clip | native 3.89 s, DER 0.0515; PyAnnote 9.33 s, DER 0.0484 | 3080 Ti, n=1, `scripts/diar-native-der-parity.py:30-37` |
| diar-native speed | 66.5 min in 21.6 s (184x); AMI ES2004a in 6.6 s; e2e upload→transcript 54.4 s vs 108.4 s on the Python path | A6000, diar-native `docs/PERFORMANCE.md:15-35` |
| diar-native DER | AMI-16 13.10% (collar 0.25, overlap included); VoxConverse 4.85% | same |
| Preprocess share | ~1-2% of per-file work (p50 ~2.4 s) | A6000, `docs/BENCHMARK_RESULTS.md:~507` |

Caveats:

- The A6000 stage numbers predate the sidecar.
- The 12 GB card is characterised only by a "quick run" (`BENCHMARK_RESULTS.md:503`, conc 1-4,
  ~33-36x aggregate).
- No `vad`-versus-`asr` split has been published for any card. Measuring it is the first
  baseline task (§8).

---

## 3. Python on the hot path, and what each piece costs

The table ranks each piece by what it costs per file in the default local-ASR plus native-diar
run.

| Python piece | Cost | Evidence |
|---|---|---|
| faster-whisper `BatchedInferencePipeline` orchestration: Silero VAD over the whole file, numpy log-mel per batch, batching, prompt building | **High, unmeasured split.** All of it runs on CPU before and between GPU batches, under the GIL, once per concurrent thread | `transcriber.py:401-430`; `vad` stage exists to measure it |
| `_collect_segments`: per-segment generator consumption plus a Python dict per word, timestamp validation, interpolation, a Redis cancel poll (≤ every 2 s) | Medium. Linear in words (~30-55k words for 3-4.7 h), GIL-bound | `transcriber.py:181-247` |
| Whole-file float32 materialisation and int16→f32 scaling | Medium RAM (691 MB per 3 h, per task) | `audio_loader.py:75-119` |
| Sidecar client: urllib JSON, a background thread, TTL-cached `/readyz` probes | Low CPU. The **duplicated decode in another process** is the real cost | `diarizer_native.py:174-188`; `diar_sidecar_status.py:59-99` |
| Speaker assignment (numpy) | Low (6 s for 4.7 h / 54k words after vectorisation) | `speaker_assigner.py:1-10` |
| Finalize: boundary smoothing, speaker rows, garbage cleanup, bulk insert | Low to medium. It holds a GPU slot while doing CPU and DB work | `finalize.py:163-316`, `core.py:406` |
| Progress callback: DB session plus Redis publish per emit | Low per emit; it is on the GPU thread | `pipelines.py:196-203` |
| Voiceprint embedding stage: ffmpeg full decode, then sequential base64 JSON POSTs per 10 s window | **High for long files on that path.** Only `embedding_stage` / post-stage runs use it; inline native gets centroids for free | `speaker_embedding_service.py:447-466`, `native_embedding_client.py:185-215` |
| Preprocess ffmpeg subprocess plus `/tmp`→scratch copy plus MinIO temp fallback | Low (~1-2%) | `preprocess.py:232-276` |
| Celery chain hops, Redis messages (gpu-split ships the full word list through Redis) | Low per hop; gpu-split payloads are several MB | `core.py:157-212` |

The GPU-heavy work is already native: CTranslate2 C++/CUDA for ASR and Rust plus ORT for
diarization. The Python cost is CPU orchestration that serialises around the GPU work, and
memory duplication.

---

## 4. Provider abstractions: where a native or Triton engine plugs in

### 4.1 ASR

| Layer | What it is | Fit for a native engine |
|---|---|---|
| `services/asr/` (`base.py` `ASRProvider`, `types.py` `ASRResult/ASRSegment/ASRWord`, `factory.py`, `catalog.py`) | Cloud vendors plus a **stub** `local_provider.py` (`transcribe()` raises). Dispatch is a literal if/elif in the factory | **Not the local seam.** It would fit a *remote* ASR service (like Gladia with `base_url`). The catalog's `timestamp_granularity` and `speaker_count_hints` are a good capability vocabulary to reuse |
| `engine/backends/protocols.py:15-38` `TranscriberBackend` (`warmup`, `transcribe(ndarray, language) -> dict`, `supports_word_timestamps`) plus `_TRANSCRIBER_REGISTRY` (`engine/backends/__init__.py:19-26`) | **Reserved, no callers.** `engine.transcriber_backend` is read only by a log line | Clean shape, but it takes an **ndarray**. A sidecar wants a path. It is meant for #366 (NeMo/Parakeet) |
| `ModelManager.get_transcriber` (`model_manager.py:57-76`) returns a `Transcriber` (`transcriber.py:250`) | The real runtime seam. One cached instance per process, keyed by `config_hash` (model:compute:device:index) | **Best in-process seam.** Add a duck-typed `NativeTranscriber` with the same `transcribe(audio, options)` / `unload_model()` surface, chosen by `engine.transcriber_backend`. This mirrors exactly how `NativeSpeakerDiarizer` was added. Its output contract is `{"segments":[{"text","start","end","words":[{"word","start","end","probability"}]}], "language"}` (`transcriber.py:449-451`) |
| `Engine.run_gpu_stage(pre) -> RawInferenceResult` (`engine/engine.py:115-135`, `engine/job.py:126-152`) | ASR plus diarization plus centroids plus gender, all DB-free (`EngineConfig` is deliberately DB-free) | **Best seam for a whole-pipeline replacement** (§6). Input is `PreprocessResult` (path, duration, frozen config snapshot); output is a JSON-safe dataclass |

Cleanliness:

- The engine layer is DB-free and dataclass-typed, which is good.
- `TranscriptionConfig` is a 30+ field grab bag mixing load-time and per-task options. Issue
  #1117 already split "load config" from "task options" in `transcribe(audio, options=)`.
- Three entry paths still exist:
  - `_GpuStage` (combined; used by the MinIO fallback, the CPU path and scripts);
  - `_GpuRawStage` (the fast path);
  - `_TranscribeOnlyStage` / `_DiarizerOnlyStage` (gpu-split).

  A native engine must either cover all of them or retire the extra two.

### 4.2 Diarization

| Layer | What it is | Fit |
|---|---|---|
| `services/diarization/` (`factory.create_for_engine`, `local_provider`, `pyannote_provider`, `asr_adapter`) | **Where** speaker detection runs (the per-user plan axis). `local` delegates to `ModelManager.get_diarizer()` | Leave as is. A new engine appears behind `local` |
| `_DIARIZER_REGISTRY` / `VALID_DIARIZER_BACKENDS` (`engine/backends/__init__.py:44-60`) | Vocabulary only (`native`, `pyannote`); the classes are warmup shells | Add a key if the replacement is not "native" |
| `ModelManager._build_diarizer` / `_diarizer_current` (`model_manager.py:104-232`) | Real dispatch, re-evaluated on **every** call; native-first, PyAnnote failover, strict mode `engine.diarizer_require_sidecar` | Clean. The duck-typed surface is `diarize(audio, wav_path=, return_centroids=, request_gender=) -> (DiarizeResult, overlap_info, embeddings)`, `embed_window(audio, start, end)`, `unload_model()`, plus attributes `last_provider`, `last_model`, `last_fallback_reason` |
| `services/voiceprint_extractor.py:57-100` `VoiceprintExtractor.extract(audio_path, turns) -> Voiceprints` | Seam reserved for #1231 (Rust voiceprints) | Clean, path-based; already shaped like a sidecar call |

---

## 5. diar-native replacement surface

diar-native wraps the older ONNX-based speakrs. Upstream speakrs is reportedly moving to raw GPU
kernels outside ONNX, so this wrapper may be rewritten, thinned or removed. The list below is
**everything the backend depends on**, so a replacement can be built to this contract, or the
contract can be changed on purpose with these call sites and tests updated together.

### 5.1 Endpoints and fields actually read by the backend

**`POST /diarize`**

- Sent by `diarizer_native._post_diarize` (`transcription/diarizer_native.py:402-421`).
- Request:
  - `{"wav_path": <abs path>, "file_id": "job", "gender": bool}`.
  - `device` is never sent on `/diarize`.
- Timeout: duration-scaled, `min(DIAR_NATIVE_TIMEOUT_S=1800, 300 + duration/3.0)`
  (`diarizer_native.py:132-144`, `core/constants.py:477-488`).
- Response fields read:
  - `exclusive_segments[]{start,end,speaker}` → `DiarizeResult` (`:620-626`);
  - `segments[]` (overlapping) → overlap regions (`:192-211`, `:628-640`);
  - `centroids[][]`: **row i must be `SPEAKER_{i:02d}`**. They are L2-normalised
    client-side (`:473-493`);
  - `speaker_gender` (map) → `DiarizeResult.speaker_gender` (`:645`);
  - `num_speakers` (log only).
- Error handling:
  - HTTP 429/503 → retryable "backpressure" (`diar_sidecar_status.py:425-445`);
  - timeout → `timeout`; connection failure → `unreachable`;
  - other non-2xx on a reused WAV → one retry with an own-copy WAV (`diarizer_native.py:349-400`);
  - anything else → PyAnnote fallback, or `DiarSidecarUnavailableError` in strict mode.
- `rttm` is ignored.
- Speaker labels: the client trusts the sidecar's `SPEAKER_XX` labels. They flow into
  `create_speaker_mapping`, voiceprint matching and provenance.

**`POST /embed_window`**

- Sent by `native_embedding_client._embed_window` (`services/native_embedding_client.py:161-182`).
- Request: `{"samples_b64": <base64 f32le 16 kHz mono>}`, plus `"device": "cpu"` only when
  `/healthz.devices` contains `cpu` (`diar_sidecar_status.py:176-226`).
- Response: `{"embedding": [256 f32]}`, re-normalised client-side.
- The client fits audio to the **fixed 10 s model window** by repeat-fill or tiling
  (`fit_to_window`, `:124-160`). A replacement with a different window must change
  `NATIVE_EMBEDDING_WINDOW_SAMPLES`. Issue #571 shows what happens if it doesn't: cosine 0.012
  instead of 0.989.
- The sidecar also accepts `wav_path` + `start_s`/`end_s` (sub-audit, `main.rs:184-199`). The
  backend does not use it (§7 Q2).

**`GET /healthz`**

- Must always answer 200 while serving.
- Body fields read: `devices` (CPU routing), `models_state`, `models_reason` (diagnostics and
  error text), and the other `models_*` fields via `sidecar_diagnostics`
  (`diar_sidecar_status.py:368-396`).
- The bare string `ok` (0.2.0) is tolerated.
- The compose healthcheck probes it (`docker-compose.diar-native.yml`).

**`GET /readyz`**

- 200 only when models are verified. This is **the routing predicate** (`sidecar_ready`,
  `diar_sidecar_status.py:228-280`), and it is TTL-cached 8 s (`DIAR_NATIVE_READY_CACHE_TTL_S`,
  `:59-68`).
- A 404 is treated as pre-0.3.0 and falls back to `/healthz`.
- It is also the gate for overlapped diarization (`diarization_overlap.py:72-99`).

Not depended on: `/metrics` (none exists), the `x-diar-device` / `x-request-id` response
headers, and `rttm`.

### 5.2 Audio, files and volumes

- Audio is passed **by path**. The reused WAV must sit under
  `scratch_volume.SCRATCH_ROOT_REAL`; otherwise the client writes its own copy to
  `DIAR_NATIVE_SHARED_DIR` (`/scratch/opentranscribe/diar`, `core/scratch_paths.py:154`;
  `diarizer_native.py:82, 302-347, 580-605`).
- WAV format: 16 kHz mono s16 (the preprocess output, `audio_processor.py:136-144`) or the
  client's own s16 write.
- The sidecar mounts `pipeline_scratch:/scratch/opentranscribe:ro` and
  `${DIAR_NATIVE_MODELS_DIR}:/models:ro` (`docker-compose.diar-native.yml`).
- Reserved scratch namespaces are `engine` and `diar` (`core/scratch_paths.py:162`).

### 5.3 Model provisioning

- The **backend** lifespan runs `diar-server provision-models` as a subprocess
  (`transcription/native_provision.py`, called from `main.py:164-179` via
  `startup/warmups._provision_native_diarizer`).
- Idempotency comes from the `diar-provision.json` marker (`native_provision.py:55-56`).
- Model directory: `DIAR_MODELS_DIR` (`:132`). Opt-out: `DIAR_NATIVE_AUTO_PROVISION`
  (`:143`). Smoke clip: `DIAR_NATIVE_SMOKE_CLIP` (`:171`). `HF_TOKEN` is handed through the
  environment (`:179-186`).
- Exit codes 0/2-10 are upstream's (sub-audit, `diar-core/src/provision/mod.rs:34-60`).
- The sidecar `depends_on: backend: service_healthy` so it never starts against an empty
  `/models`.
- The diar-server binary and `libopenblasp-r0.3.26.so` are copied into the **shared backend
  image** with `DT_RPATH` (`transcription/CLAUDE.md`, #721).

### 5.4 Environment knobs

| Side | Knobs |
|---|---|
| Backend client | `DIAR_NATIVE_URL` (default `http://diar-native:8701`, `diar_sidecar_status.py:35`), `DIAR_NATIVE_SHARED_DIR`, `DIAR_NATIVE_TIMEOUT_S`, `DIAR_NATIVE_GENDER`, `DIAR_NATIVE_READY_CACHE_TTL_S`, `DIAR_NATIVE_MAX_INFLIGHT` (read for diagnostics and as the gpu-scale default concurrency), `ENGINE_DIARIZER_BACKEND` / DB `engine.diarizer_backend`, `ENGINE_DIARIZER_REQUIRE_SIDECAR` / DB `engine.diarizer_require_sidecar`, `DIAR_OVERLAP`, `USE_NATIVE_SPEAKER_EMBEDDINGS`, `ENABLE_OVERLAP_DETECTION` |
| Sidecar (compose) | `DIAR_MODE` (cpu default; cuda in the gpu overlay), `DIAR_DEVICES`, `DIAR_MODELS_DIR`, `DIAR_MAX_INFLIGHT`, `DIAR_BIND`, `SPEAKRS_LAZY_SESSIONS`, `SPEAKRS_ARENA_SHRINK`, `SPEAKRS_CUDA_MEM_LIMIT_MB`, `SPEAKRS_CUDA_CONV_SEARCH`, `SPEAKRS_CUDA_CONV_MAX_WORKSPACE`, `RUST_LOG`, `DIAR_LOG_FORMAT`, `LD_LIBRARY_PATH` (nvidia wheel libs from the backend image) |

### 5.5 Multi-GPU placement

- `docker-compose.diar-native-gpu.yml` reserves one card, `DIAR_NATIVE_GPU` or `GPU_DEVICE_ID`
  (never a bare 0).
- Every GPU worker family (`celery-worker`, `-gpu-scaled`, `-gpu-transcribe`, `-gpu-diarize`)
  points at **one** shared sidecar URL. There is no per-card sidecar.
- Under gpu-split the `gpu-diarize` worker still reserves `GPU_DIARIZE_DEVICE_ID`
  (`docker-compose.gpu-split.yml`), but it only makes HTTP calls unless PyAnnote takes over.
- ORT's CUDA device index is hard-coded to 0 inside the sidecar (sub-audit,
  `vendor/speakrs/src/inference.rs:350-365`). Placement relies on the container seeing one card.

### 5.6 Behavioural invariants a replacement must keep (or change deliberately)

1. **CPU and CUDA results differ.** Measured 2026-09-04 (`transcription/CLAUDE.md` table):
   - Embeddings: CPU vs CPU is bit-identical; CUDA vs CUDA differs by up to 2.86e-04; the
     cross-device cosine is 0.99999982.
   - Segment boundaries can shift by one frame (0.016875 s) between devices.
   - Tests compare by cosine and by a frame tolerance.
2. Community-1 automatic speaker counting. `num_speakers` / min / max hints are ignored on the
   native path. They are logged as a warning.
3. Centroid row order equals the `SPEAKER_XX` index. Centroids are returned **un-normalised**.
4. `/healthz` returns 200 in every model state. Only `/readyz` reflects whether models are
   loaded.
5. Excess requests wait inside the sidecar. Nothing is shed, so queue time counts against the
   client's timeout.

### 5.7 Tests that pin the contract

| Test | What it pins |
|---|---|
| `tests/unit/test_diar_native_handoff.py` | WAV path reuse and the `/readyz` cache (#661) |
| `tests/unit/test_diar_native_timeout_budget.py` | The duration-scaled timeout |
| `tests/unit/test_diarizer_native_embed_window.py` | The 10 s window fit (#571) |
| `tests/unit/test_diar_sidecar_retry_policy.py` | Retry on sidecar-unavailable (#656) |
| `tests/unit/test_diarizer_engine_selection.py`, `test_diar_native_gpu_precondition.py`, `test_diarization_fallback_visibility.py` | Engine selection, the GPU precondition, and fallback visibility (#1184) |
| `tests/unit/test_diar_native_openblas_bundled.py` | OpenBLAS build wiring (#721) |
| `tests/integration/test_diar_native_smoke_live.py` (gpu) | Sidecar GPU residency (#590) |
| `tests/integration/test_diar_native_is_actually_used.py` | Fails if PyAnnote is the engine that actually served (#669) |
| `tests/integration/test_diar_native_multigpu_provider_live.py`, `test_diar_native_cross_card_placement_live.py` (multi_gpu) | Multi-GPU topology |
| `tests/integration/test_diar_native_openblas_runtime.py` | OpenBLAS loaded at runtime |
| `tests/integration/test_diarization_cpu_only.py` | CPU-only hosts (#1007) |

Scripts (not CI):

- `scripts/diar-native-der-parity.py`: DER ≤ 0.15 and native-vs-PyAnnote delta ≤ 0.03, on a
  10 min clip.
- `scripts/diar-openblas-der-ab.py`, `scripts/verify-diar-native-e2e.sh`,
  `scripts/diar-native-smoke.sh`, `scripts/diar-native-handoff-ab.py`.

Also pinned through the shared surface:

- `test_engine_stages_async_diarization_join.py`;
- `test_gpu_split_completion.py`;
- `test_pipeline_execution_matrix.py` (provenance: `diarization_provider` must name the engine
  that ran).

### 5.8 Gaps in the current contract worth fixing in any replacement

- **No queue bound and no `Retry-After`.** The backend's `backpressure` reason never fires
  except on a closed semaphore.
- **No timings in the response.** Per-stage timings exist only in the sidecar's own logs.
  `duration_ms` there includes queue time (sub-audit, `reqlog.rs:181-211`).
- **No batch `/embed_window`**, and the backend does not use the path+range form.
- **No cancellation.** A client disconnect does not stop the blocking work.
- **One process serves every GPU worker.** There is no per-card affinity and no device index
  in requests.

---

## 6. What a Rust pipeline must replace, and where it meets the Python app

### 6.1 The proposed boundary

Rust owns the span from "media object exists" to "`RawInferenceResult`-equivalent JSON plus
voiceprint centroids". Python keeps:

- the API and auth;
- dispatch and the pipeline plan;
- DB writes (finalize);
- voiceprint *matching* (OpenSearch);
- enrichment, LLM features and search.

That cuts at the cleanest existing seam (`engine/job.py:126`). It also keeps every DB, privacy
and tenancy rule in the code that already enforces and tests them. A deeper cut, with Rust
writing segments to Postgres, is possible later. It would have to re-implement the
session-lifetime, provenance, quarantine and privacy-gate rules listed below.

### 6.2 Per-stage contract

| Stage (current owner) | Inputs | Outputs | Side effects that must be preserved (or re-homed) | Settings read |
|---|---|---|---|---|
| Dispatch (`dispatch.py:249`), **stays Python** | file uuid, user, request options | Celery chain; `pipeline_plan.to_context()` | `Task` row; `media_file.status`/`active_task_id`; `requested_*` options (`requested_options.py`); Redis `transcription_queued:{task_id}` (`core/task_liveness.py:60`); legal gate refusal → file ERROR (`dispatch._run_pre_dispatch_gate`); duration ceiling | pipeline plan inputs (ASR config, diarization source, privacy), per-file speaker range, model pin |
| Preprocess (`preprocess.py:144`), **Rust candidate** | `storage_path`, `content_type`, `audio_stream_index`, file uuid | 16 kHz mono PCM (today a WAV on scratch); duration | Task progress 0.05→0.20 (`update_task_status`); WS progress frames with `stage=prepare`; dispatch of waveform and playback-rendition tasks (`preprocess.py:553-615`); metadata extraction to `media_file` (`_extract_metadata_best_effort`, `:481-551`); `benchmark_timing` marks; heartbeat `transcription_heartbeat:{task_id}`; superseded-run check (`run_ownership.superseded_result`); failure → `_mark_pipeline_error` → retry policy (`services/transcription_retry.py`) | ffmpeg threads (`FFMPEG_THREADS`), audio track choice (#1263) |
| GPU stage (`core.py:438` → `pipelines.py:305` → `Engine.run_gpu_stage`), **Rust core** | PCM path, `config_snapshot` (model, language, translate, beam, batch, VAD params, hallucination threshold, repetition penalty, vocabulary/hotwords, speaker hints, `enable_diarization`, `enable_native_embeddings`, `request_gender`) | `RawInferenceResult` (`engine/job.py:126-152`): `language`, `raw_segments[{text,start,end,words[{word,start,end,probability}]}]`, `diarize_records[{start,end,speaker}]`, `overlap_info{count,duration,regions}`, `native_speaker_embeddings{SPEAKER_XX:[256]}`, `speaker_gender`, `diarization_provider`/`model`, `stage_timings`, optional `word_speaker_overrides` | **Cooperative stand-down** at stage boundaries and inside the decode loop: Redis `transcription_cancel:{task_id}` (`core/task_cancellation.py:76`), polled at most every 2 s; user cancel → ack, no requeue; worker shutdown → requeue (`tasks/transcription/CLAUDE.md`). Heartbeat for the whole body. Progress frames 0.22→0.6 with `stage=transcribe/diarize`. Retry classification: OOM backoff, `DiarSidecarUnavailableError` → `self.retry` (`core.py:650-662`); VRAM/host admission timeouts → requeue. `diarization_runs_total` metric. Translation downgrade when the model can't translate (`_resolve_task_and_language`). Privacy: **per-call** `return_centroids`/`request_gender` (one shared engine serves many users) | user VAD/decoding settings (`user_settings._get_user_transcription_settings`, `:62`), file vocabulary (`pipelines.py:94`), `job_privacy_overrides`, `engine.*` boundary settings (DB) passed in via `EngineConfig` |
| CPU finalize (`Engine.run_cpu_finalize`: dedup + `assign_speakers` + optional acoustic re-check), **either side** | `RawInferenceResult` | `JobResult.segments` with `speaker` per segment and word | none (pure) | boundary acoustic re-check keys (default off) |
| Save (`finalize._process_and_save_critical`), **stays Python** | segments, speakers, gender, centroids | chain context for postprocess (`speaker_mapping`, `native_embeddings`, …) | `transcript_segment` bulk insert; `speaker` rows (`create_speaker_mapping`); gender applied; `media_file` transcription status, language, ASR/diarization provider and model (`storage.update_media_file_transcription_status`); provenance `record_transcription_run` (`services/file_provenance.py`); garbage cleanup per user setting; "transcript ready" notification; WAV cleanup | garbage-cleanup config, boundary smoothing config (DB) |
| Postprocess (`postprocess.py:74`), **stays Python** | chain context | — | Voiceprint matching via OpenSearch kNN (privacy gate `voiceprints_allowed`, `assert_voiceprint_write_allowed`); `media_file` COMPLETED; completion notification; dispatch of post stage / embedding stage / `enrich_and_dispatch`; metering terminus; `file_pipeline_timing` row flush (`:500-540`); temp audio cleanup (scratch and MinIO) | plan (`execution`), privacy |
| Voiceprint extraction (`VoiceprintExtractor.extract`, #1231), **Rust candidate** | audio path, speaker turns | per-speaker L2-normalised 256-d vectors plus `backend` | provenance `record_inline_voiceprints` / `voiceprints` facts | privacy gate |
| Enrichment, indexing, LLM, **stays Python** | file uuid | OpenSearch chunk docs (server-side embeddings), summaries, and so on | `post_processing_status` events; quarantine-aware WS (`send_ws_event_for_file`) | per-user LLM config |

Cross-cutting rules the Rust service inherits whatever language it is in:

- **Never hold a DB transaction across slow work.** Use three phases (`tasks/CLAUDE.md`). If
  Rust writes to the DB, it is audited by `scripts/audit-session-lifetime.py` only if it is
  Python. That rule then needs a Rust equivalent.
- **Liveness and recovery.** Recovery reclaims a run with neither a queued marker nor a
  heartbeat (`core/task_liveness.py`). A Rust worker that does not keep
  `transcription_heartbeat:{task_id}` alive will have its runs reclaimed and duplicated.
- **Retry budgets.** `retry_count` covers stage failures; `transcription_infra_requeues` (Redis
  sorted set, `core/task_liveness.py:345`) covers worker loss.
- **Progress frame schema.** Every frame carries `stage` (`core/enums.TranscriptionStage`),
  pinned by `tests/unit/test_transcription_stage_wire.py`.
- **`visibility_timeout`** is 6 h (`core/celery.py`). A long Rust job reached through Celery
  must stay under it, or the task gets redelivered.

### 6.3 Integration shapes (in increasing order of disruption)

1. **Rust sidecar behind the existing seam.** A `NativeTranscriber` or `NativeEngine` client in
   the GPU task posts `{wav_path, config_snapshot}` and receives `RawInferenceResult` JSON. This
   is exactly how diar-native was integrated. It changes no Celery topology and keeps every
   recovery, cancel and progress rule in Python. Cancel needs a sidecar endpoint (or the Redis
   key read by Rust); progress needs a callback or polling channel.
2. **Rust worker consuming Redis directly.** It replaces the `gpu` / `gpu-transcribe` Celery
   consumers. Rust must then implement the Celery message protocol (or a new queue) plus
   heartbeat, cancel, requeue and progress publishing. More throughput control; much more
   surface.
3. **Rust owns preprocess through save.** It writes Postgres directly. This only makes sense
   after (1) proves parity.

---

## 7. Bottlenecks, ranked (with evidence)

1. **ASR orchestration is CPU-serialised around the GPU.**
   - VAD and features run in numpy on CPU (`transcriber.py:401-427`). Per-word Python follows
     (`:181-247`).
   - This is the single-file critical path, because diarization overlaps it
     (`gpu_stages.py:403-410`).
   - The split is unmeasured. The `vad` histogram exists
     (`pipeline_stage_duration_seconds{stage="vad"}`).
2. **No cross-file batching, so concurrency does not scale.**
   - Each thread runs its own `BatchedInferencePipeline.transcribe` on one shared CT2 model
     (`transcriber.py:290-298`). Batches never mix files.
   - Aggregate RTF plateaus at ~39-46x, and per-file RTF collapses
     (`BENCHMARK_RESULTS.md:420-474`).
   - On 12 GB, automatic concurrency is 1 (`config.py:431-445`), so the dev card is strictly
     serial. A Triton-style dynamic batcher (requests from many files fused into one decoder
     batch) is the structural fix.
3. **Whole-file decode, duplicated across processes (#1073 step 2).**
   - The Python float32 copy (`audio_loader.py:75-119`).
   - The sidecar's own f32 decode of the same WAV (sub-audit, `main.rs:~245-259`).
   - gpu-split reloads it in the diarize worker (`split_stages.py:155`).
   - The embedding stage decodes the original again with ffmpeg
     (`speaker_embedding_service.py:447`).
   - The waveform task reads it again.
   - The 2 GB/task host budget (`config.py:40-48`) is why 16 GB hosts ran 6 tasks, not 8.
4. **Model residency churn.**
   - gpu-split releases Whisper after **every** job (`engine/split_stages.py:93`). The next file
     reloads the weights.
   - **Suspected race:** with `GPU_CONCURRENT_REQUESTS>1`, `release_transcriber`
     (`model_manager.py:269-282`) unloads the one shared `Transcriber` (`transcriber.py:453-470`
     deletes `_pipeline`/`_model`). Another thread may still be decoding with it. Needs a test
     to confirm.
   - With the sidecar down on a card under 16 GB (**the 3080 Ti**), every job unloads Whisper
     for PyAnnote (`diarization_overlap.py:113-122`).
5. **Redundant WAV writes and serialisation.**
   - ffmpeg writes to container `/tmp` (`preprocess.py:232`), then the WAV is copied to scratch
     (EXDEV, `scratch_volume.py:118-160`) and hard-linked into `engine/`.
   - `_GpuStage` (MinIO fallback / CPU path) passes no `wav_path` to the sidecar
     (`gpu_stages.py:132`), so the client writes a third copy (`diarizer_native.py:323`).
   - `/embed_window` ships about 853 KB of base64 JSON per 10 s window, sequentially
     (`native_embedding_client.py:178-215`).
   - gpu-split pushes the full word list through Redis (`core.py:200-210`).
6. **GPU slot held for CPU and DB work.**
   - `_process_and_save_critical` runs inside `transcribe_gpu_task` (`core.py:406`).
   - Progress emits open DB sessions on the GPU thread (`pipelines.py:196-203`).
   - Under gpu-split with native diarization, the `gpu-diarize` worker reserves a whole card for
     HTTP calls (`docker-compose.gpu-split.yml`). The code acknowledges this as "T4"
     (`pipelines.py:368-371`).
7. **Sidecar admission is unbounded.** There is no 429 and no queue limit (§5.8). Queue time
   eats the duration-scaled timeout. N GPU workers × M threads pile onto `DIAR_MAX_INFLIGHT=2`.
8. **Observability gaps that will distort the baseline.**
   - The `finalize` histogram times `_centroids_for_chain`, not the save (`finalize.py:140-141`).
   - `asr` at `core.py:609` is cloud-only; local `asr` is at `transcriber.py:429`.
   - The sidecar reports no timings.
   - #1171 (persisted stage records, RTF, waterfall, benchmark CLI) is open and referenced
     nowhere in code.
   - There is no automated RTF or WER regression gate.

---

## 8. Quick wins vs rewrites

### Quick wins (v0.7.x, Python, each a small lane)

| # | Change | Where | Why |
|---|---|---|---|
| Q1 | Move the `finalize` stage timer onto `_process_and_save_critical` | `finalize.py:140-163` | The baseline must time the save correctly before Rust is compared against it |
| Q2 | Voiceprint embeddings: send `wav_path` + `start_s`/`end_s` (already supported by the sidecar) instead of ffmpeg full decode + base64; or add a batch endpoint | `native_embedding_client.py:161-215`, `speaker_embedding_service.py:406-472` | Removes a full decode and ~N×850 KB of JSON per file |
| Q3 | Run ffmpeg straight into the scratch dir (one write, no EXDEV copy) | `preprocess.py:232-276` | One WAV write instead of two |
| Q4 | gpu-split: keep Whisper resident when transcribe and diarize are on different devices; guard `release_transcriber` against in-flight users | `split_stages.py:93`, `model_manager.py:269` | Avoids a per-job reload and the suspected race |
| Q5 | Pass the staged `wav_path` on `_GpuStage` when one exists | `gpu_stages.py:132` | Avoids the sidecar own-copy |
| Q6 | Measure bs 8 vs 16 on the 3080 Ti | `config.py:150-176`, `hardware_detection._get_optimal_batch_size` | A6000 plateaus at bs8; frees ~1.2 GB for overlap |
| Q7 | Sidecar: add a `timings` field (decode, segmentation, embedding, clustering, queue_ms) and a bounded queue returning 429 + `Retry-After` | diar-native `main.rs` | Makes #1171 possible and the backpressure path real |
| Q8 | Retarget every bench phase except `ti_solo` off GPU 0 | `scripts/run_benchmark.py:92-112` (`a6000_solo`, `dual_gpu_scale`, `gpu_split`, `duration_curve`, `dual_a6000` all say `gpu_device=0`) | GPU 0 must never be touched (root `CLAUDE.md`); the baseline should run on GPU 1 / GPU 2 |

### Rewrite candidates (v0.8.0)

| # | Rewrite | Notes |
|---|---|---|
| R1 | **Native ASR service (#776, "diar-native shape")**: `POST /transcribe {wav_path, task, language, beam, batch, vad{…}, hotwords, word_timestamps} → {language, segments[…words…], timings}` | The deciding constraint is **word timestamps**. diar-native's `docs/ASR_TRITON_NOTES.md` (decision 2026-08-19) keeps faster-whisper/CTranslate2, because it is the only engine with production word timestamps. Its own spike measured 97.37% match and 40 ms median start error, against 95.88% and 110 ms for Parakeet. A Rust ASR on CTranslate2's C++ API must reimplement faster-whisper's Python parts: batched VAD chunking, mel features, prompt/hotword handling, `align()`-based DTW and word merging, and hallucination/repetition controls. Rust CT2 bindings exist (e.g. the `ct2rs` crate); whether they expose Whisper `align` **must be verified**. #882 (crate boundary) gates this |
| R2 | **One Rust media service**: decode once (libav or symphonia), stream windows, VAD, ASR, diarization, embeddings, all on a shared buffer and one GPU scheduler with shared weights | Closes #1073 step 2 and removes every duplicated decode (B3, B5). Owner's v0.8.0 direction. Output = `RawInferenceResult` (§6) |
| R3 | **Cross-request dynamic batching** (Triton-style), whether in Triton or a Rust scheduler | The only fix for B2. With CT2 this means a single decode loop fed from many jobs' VAD chunks. TRT-LLM Whisper is still on the watch-list until it has word timestamps (`docs/TRITON_INFERENCE_RESEARCH.md`, diar-native `ASR_TRITON_NOTES.md`) |
| R4 | Rust voiceprint extractor (#1231) | Small, path-based seam (`voiceprint_extractor.py:57-100`); becomes free if R2 returns centroids |
| R5 | Retire the three engine entry paths in favour of one | `_GpuStage`, `_GpuRawStage`, split stages. Each must otherwise be ported |

---

## 9. Measuring the v0.7.0 baseline

### Tools that exist

| Tool | What it measures | Notes |
|---|---|---|
| `./opentr.sh bench all\|phase <name> [--smoke\|--quick\|--full] [--conc N]` → `scripts/run_benchmark.py` | End to end like a user: upload, process, metrics, on an isolated `otbench` stack | Corpus `docs/benchmark-corpus/corpus.json` (40 files, ~58 h, 4 duration tiers; `--quick` is a ~10-15 h subset). Phases (`run_benchmark.py:92-112`): `a6000_solo`, `ti_solo` (gpu 1, conc 1-4), `dual_gpu_scale`, `gpu_split`, `duration_curve`, opt-in `dual_a6000`. ⚠️ Every phase except `ti_solo` says `gpu_device=0` (see Q8). Only `ti_solo` is safe to run as-is |
| `./opentr.sh bench engine` → `scripts/benchmark_engine_single.py`, `benchmark_engine_queue.py` | Engine split-stage timings inside the worker | Audio from `/app/benchmark/test_audio` |
| `./opentr.sh bench collate` → `scripts/collate_benchmark.py` | Master and whitepaper tables | |
| `scripts/benchmark_e2e.py` (+ `scripts/e2e_bench/`) | Per-stage waterfall from the Redis `benchmark:{task_id}` hash | Needs `ENABLE_BENCHMARK_TIMING=true`; `docs/PIPELINE_TIMING.md` |
| Admin timing API `GET /timing/{task_id}`, `/timing`, `/timing-summary/recent` (`api/endpoints/admin_timing.py`) | Persisted `file_pipeline_timing` rows | Same opt-in |
| Prometheus `pipeline_stage_duration_seconds{stage}`, `diarization_runs_total`, `queue_wait_seconds` | Live per-stage histograms | `docs-site/docs/operations/monitoring.md:178-202`; fix Q1 first |
| `scripts/diar-native-der-parity.py` | DER(collar 0.25) and wall time, native vs PyAnnote | Run in the GPU worker; defaults to `/tmp/der/karpathy_10m.wav` |
| `backend/scripts/benchmark_boundary.py`, `backend/scripts/score_earnings21_cpwer.py` | WSER/DER and **cpWER** (meeteval) through `Engine.process` | The only speaker-attributed WER tooling; adapt it for AMI/ICSI |
| `backend/app/scripts/gpu_stage_vram_probe.py`, `scripts/whole-stack-vram-probe.py`, `backend/app/scripts/whisper_batch_diag.py` | Per-stage VRAM | |

### Datasets

- `benchmark/test_audio/` exists **only in the main checkout**
  (`/mnt/nvm/repos/transcribe-app/benchmark/test_audio`; gitignored, absent in this worktree).
  It holds the duration ladder `0.5h_1899s.wav`, `1.0h_3758s.wav`, `2.2h_7998s.wav`,
  `3.2h_11495s.wav`, `4.7h_17044s.wav` plus the `seed_t*` corpus media. Running from a worktree
  needs a symlink or the main checkout.
- `/mnt/nas/datasets/speech/ami` (171 meetings, 99.96 h, `audio/<m>.Mix-Headset.wav` 16 kHz
  mono, `references/<m>.{txt,rttm}`, train/dev/test split) and `/mnt/nas/datasets/speech/icsi`
  (75 meetings, 71.69 h, 3-10 speakers). `MANIFEST.tsv` holds sha256 and duration. Nothing in
  the transcription benchmarks reads these yet; only the RAG/summary eval tooling references
  dataset paths.

### Baseline protocol

Run on the 3080 Ti for dev, and the A6000 (GPU 2) when it is idle:

1. Apply Q1 (timer placement) only. No other code change.
2. Record the `ti_solo` duration ladder at conc 1, with the sidecar on `cuda`. Collect:
   - `vad`, `asr`, `diarization` (wait), `speaker_assignment`, `finalize`, `postprocess`;
   - host RSS and VRAM peaks.
3. Score accuracy on the AMI test split (16 meetings) and an ICSI subset:
   - DER using the existing metrics (`app/utils/diarization_metrics.py`);
   - cpWER via meeteval against `references/*.txt`.

   This is the accuracy floor a Rust pipeline must meet.
4. Repeat step 2 at the concurrency the card allows, to capture the scaling curve, which is the
   real target of R3.

---

## 10. Test gates to rely on during a refactor

These test in-pipeline behaviour, beyond the diar-native list in §5.7. Default `addopts` is
`-m 'not integration and not gpu'` (`backend/pyproject.toml:326-355`).

| Area | Tests |
|---|---|
| Transcriber | `tests/transcription/test_transcriber_oom_backoff.py`, `test_transcriber_language.py`, `test_transcriber_per_task_options.py` (#1117), `tests/integration/test_transcriber_no_speech_real_model.py` |
| Engine stages | `tests/transcription/test_engine_job.py`, `test_engine_stages_async_diarization_join.py`, `test_gpu_split_completion.py`, `tests/unit/test_engine_boundary_recheck_split.py`, `test_engine_config_boundary.py` |
| Admission and memory | `tests/transcription/test_vram_budget.py`, `test_host_memory_admission.py`, `test_concurrent_requests_resolution.py`, `test_cuda_health.py`; `tests/integration/test_worker_shutdown_vram.py` (gpu) |
| Audio | `tests/unit/test_engine_audio_loader_scaled_read.py` (the int16→f32 scaling must not be skipped), `test_audio_stream_choice.py`, `test_audio_track_selection.py`, `test_preprocess_engine_wav_link.py`, `test_audio_processor_error_messages.py`, `test_speaker_embeddings_decode_once.py`, `tests/integration/test_preprocess_broken_inputs.py` |
| Diarization quality | `tests/integration/test_diarization_regression.py` (gpu; RTTM reference), `test_diarization_perf_gates.py` (gpu+slow; perf, soak, coexistence), `test_boundary_regression.py` (frozen inference, so it cannot see engine regressions), `tests/unit/test_diarization_metrics.py` |
| Pipeline contract | `tests/unit/test_pipeline_execution_matrix.py` (every plan cell, provenance), `test_transcription_stage_wire.py` (progress `stage`), `test_user_cancel_cooperative.py` (#823/#809 checkpoints), `test_billiard_shutdown_is_not_acked.py`, `test_task_routes_complete.py`, `test_lite_mode_queue_consumers.py`, `test_file_provenance_hooks.py`, `test_stage_timing.py` |
| Embeddings | `tests/integration/test_speaker_embedding_cpu.py`, `test_speaker_embedding_ground_truth.py`; `test_speaker_embedding_audio_fallback.py` |
| Wrappers | `scripts/run-diarization-gpu-tests.sh` (GPU 1 + GPU 2), `scripts/run-integration-tests.sh` (pre-merge gate) |

**Missing gates a Rust pipeline needs before it can replace v0.7.0:**

- An RTF regression gate on the duration ladder.
- A WER/cpWER gate on AMI/ICSI.
- A word-timestamp accuracy check (median start error, as in diar-native's spike harness
  `validation/asr_timestamp_spike.py`).
- A golden `RawInferenceResult` contract test, run against any engine with tolerances: cosine
  for embeddings, one frame for boundaries, never byte equality (see §5.6).

---

## 11. Live transcription (#69) and live speaker ID: what exists today

The owner has put live transcription and live speaker ID in v0.8.0 scope, to be served by the
same Rust GPU service.

### 11.1 Existing code: none of it streams

| Piece | Where | What it actually does |
|---|---|---|
| Browser recording | `frontend/src/stores/recording.ts` (433 lines), `frontend/src/components/upload/MediaRecordPanel.svelte` | `MediaRecorder` with `audio/webm;codecs=opus` (`recording.ts:70-71`), started with **no timeslice** (`:219`). Chunks build up in memory and become **one Blob at stop** (`:193-205`). An `AnalyserNode` drives the level meter only (`:166-191`). `recordingReady` hands the Blob to `FileUploader`, so it goes through the normal upload. Max length is `DEFAULT_RECORDING_MAX_DURATION = 120` minutes (`backend/app/core/constants.py:68-73`). **Nothing is sent while recording** |
| WebSocket | `backend/app/api/websockets.py:~759` (`/ws`, `websocket_endpoint`) | **Server→client notifications only.** It relays the Redis channel `websocket_notifications` (`:439-470`); inbound frames are JSON control messages (auth, ping). Auth is the `access_token` cookie, or a first-message `authenticate` frame within 10 s. There is an Origin check (4403), per-process, per-IP and per-user admission (`services/ws_admission`), closure on token expiry, and revocation closes (`SESSION_REVOKED_CLOSE = 4004`). There is no binary or audio frame handling |
| Streaming ASR | none | No streaming or partial-result code exists in `backend/app`, `services/asr`, or diar-native. `faster-whisper` is used only in batch mode. diar-native `/diarize` takes a complete file path |
| Browser-side diarization (#860) | none in `frontend/src` | Only roadmap and triage text. `docs/design/v080_issue_triage.md:38-40` notes that "ORT-web WebGPU has no LSTM" and proposes moving #69 and #860 to v0.9.0. **That conflicts with the new scope and needs an owner decision.** #881 ("choose ONE streaming ASR runtime") is the stated prerequisite |
| Market and plan text | `docs/market-research/market-and-roadmap.md:333-334` | "client-first plan published, not started" |

### 11.2 What the Python app must add to host a live session

The Rust service would do streaming VAD, ASR and incremental diarization.

1. **An audio ingress socket.**
   - Add a new endpoint, e.g. `/ws/live/{session}`, or a WebRTC/HTTP chunked upload. Do not
     overload `/ws`: its handler, admission budgets and outbox were sized for small JSON
     notifications.
   - Reuse `websocket_endpoint`'s auth chain: Origin allow-list, cookie or first-message
     token, `token_service` expiry and revocation closes, `ws_admission` caps.
   - Add a per-user concurrent-session cap and a GPU-capacity admission. This is the live
     equivalent of `vram_budget` / `host_memory_admission`, and it should return
     "try again later" instead of queueing.
2. **A bridge to the Rust service, without the Python event loop in the audio path.** Two
   options:
   - The API authenticates, then issues a short-lived signed session token. The browser
     streams straight to the Rust service, which verifies the token.
   - The API proxies raw frames.

   The first avoids putting Python on the hot path at all. Partial and final hypotheses come
   back on the same socket, or through Redis `websocket_notifications` using the
   quarantine-aware `send_ws_event_for_file` once a file exists.
3. **Session persistence.**
   - Create a `MediaFile` row (status `PROCESSING`, a live flag) when the session starts, so
     ownership, organization tenancy, legal gate (`app.legal.processing_gate`) and privacy
     gates (`services/privacy/gates`) apply from the first second.
   - Append the raw audio to an object in MinIO, via multipart upload as it arrives, so a
     dropped session is recoverable.
   - Checkpoint finalised segments periodically.
4. **Ending the session as a normal file.**
   - On stop, finalise the MinIO object. Then either:
     - run the standard pipeline (`dispatch_transcription_pipeline`) for a full-quality
       re-transcription; or
     - write the live segments through the same save path (`finalize._process_and_save_critical`
       → `save_transcript_segments`, speakers, provenance `record_transcription_run`) and
       continue with `postprocess` (voiceprint matching, `enrich_and_dispatch`: search index,
       summaries).
   - The second option needs live segments in exactly the `RawInferenceResult` /
     `JobResult.segments` shape from §6.2. That is a strong argument for making the streaming
     service emit the same contract as the batch one.
5. **Live speaker ID.**
   - Incremental centroids from the streaming diarizer, matched against stored voiceprints.
     Today matching is OpenSearch kNN in `SpeakerMatchingService`, called after the transcript
     is saved.
   - It must respect `voiceprints_allowed` and the per-upload voiceprint consent model
     (`docs/design/per_upload_voiceprint_consent_plan.md`).
   - Per the repo rule, **LLM speaker suggestions are never auto-applied**. The same caution
     should apply to live voice matches shown as labels.
6. **Cancellation and recovery.**
   - Disconnect handling: whether a session can be resumed or is cut off.
   - Server restart: the heartbeat/queued-marker recovery in `core/task_liveness.py` assumes
     Celery-staged runs and does not cover a socket session.
   - An abandoned-session sweeper.
7. **Frontend.**
   - Switch `MediaRecorder` to timeslice chunks or an `AudioWorklet` sending PCM.
   - Add a live transcript view.
   - All new UI text needs strings in all 12 locales (i18n rule).

---

## 12. Open questions for the owner

1. **Boundary depth.** Should v0.8.0 stop at `RawInferenceResult` (§6.1, the recommended
   first cut) or also own the Postgres writes?
2. **ASR engine.** Should it be CTranslate2 through Rust FFI (parity with today's word
   timestamps), or an engine without native word timing plus a separate aligner? The second
   adds a stage and an accuracy risk.
3. **Integration shape.** Sidecar behind the existing Celery task (§6.3-1), or a Rust worker
   on the queue (§6.3-2)? The first keeps cancel, recovery and progress in tested Python.
4. **diar-native's fate.** Keep it as the diarization half of the new service, or replace it
   with upstream speakrs' GPU kernels? Either way, §5 is the contract the backend expects today.
