# v0.8.0 optimization, Wave 3: post-processing, parity, cutover, Python deletion, and D21 (no PyTorch in any image)

- **Date:** 2026-12-05 (revision 1).
- **Parent plan:** `docs/design/v080_optimization_plan.md` (cited as **[M §n]**). Lane IDs, gates
  (G2, G3, GE, GN) and decisions (D1–D21) are defined there. This file is the Wave 3 brief that
  [M §9] asks for (`docs/design/v080_opt_wave<N>_<slug>_plan.md`), in the shape of
  `docs/design/v080_opt_wave0_baseline_and_gates_plan.md` (**[W0 §n]**).
- **Other inputs (read, not repeated):** `v080_backend_hot_path_audit.md` (**[A §n]**, §6 is what
  the Rust pipeline must replace), `v080_test_suite_health_plan.md` (**[TS §n]**),
  `v080_search_embeddings_plan.md` (**[SE §n]**, the `local` adapter and TEI),
  `v080_security_governance_plan.md` (phase-1 redaction, R3–R8), `backend/app/services/redaction/CLAUDE.md`
  (**[RED]**), `backend/CLAUDE.md` (requirements files, deptry).
- **Status:** executable briefs. Each lane section can be handed to a fresh agent that reads only
  this file plus the files it names. Nothing here is implemented.
- **Owner ruling D21 (binding, 2026-12-04), as applied here:** every remaining torch user is ported
  to Rust/ONNX, so **PyTorch leaves every image**, checked by a test. This **supersedes** the D21
  *table row* in [M §11] ("keep `torch+cpu`"), the D21 clause in L3-D2's scope, the #572 row of
  [M §10] and the #572 comment in [M §15]. Those stale texts are listed in §17 for the
  coordinator to fix. This plan writes no other file.

### What Wave 3 delivers

1. **#1196 phase 2** ([M §7]): an opt-in engine stage that mutes or beeps redacted words in the
   audio of audio **and** video files; the phase-1 copy becomes conditional in all 12 locales.
2. **Assembly in the engine** (L3-B) and **the engine as the default in every shape** (L3-C).
3. **Parity against v0.7.0** at scale (coordinator session M3: AMI + ICSI + Karpathy, every
   family, every shape). It precedes every deletion.
4. **The Python ASR/diarization deletion** (#572): L3-D1, L3-D2, L3-E, verified by a dead-code
   audit (§14).
5. **D21:** GLiNER PII and the toxicity classifiers as ONNX on `ort` in the engine; the chat
   reranker and the search `local` adapter on Python `onnxruntime` through `fastembed`; the
   Python gender classifier routed to the engine's ORT gender model; the remaining `torch.cuda`
   probes replaced; the requirements, Dockerfiles and an **image gate** that proves no `torch`
   remains (L3-J).

### Sources consulted for this plan (lanes cite them in a `Docs:` trailer)

| Topic | Source | What it settles |
|---|---|---|
| Transformers → ONNX export | Optimum ONNX "Export a model to ONNX" (`optimum-cli export onnx --task text-classification`, `--atol`, `--opset`, `--dynamo`), https://huggingface.co/docs/optimum-onnx/onnx/usage_guides/export_a_model | The toxicity and reranker exports; validation tolerance is part of the exporter. `pip install optimum[onnx]` pulls torch: **export-time only**, in a throwaway tool venv, never an image |
| PyTorch exporter | `torch.onnx.export` (TorchScript and `dynamo=True` exporters), https://docs.pytorch.org/docs/stable/onnx_export.html | Opset choice; the dynamo exporter is recommended for opset ≥ 18 |
| GLiNER ONNX | GLiNER README and docs (https://github.com/urchade/GLiNER, https://urchade.github.io/GLiNER): `convert_to_onnx.py --model_path --save_path --quantize`, `GLiNER.from_pretrained(..., load_onnx_model=True, onnx_model_file=...)`; issues #314/#319 (config needed beside the ONNX), #270 (quantised multilingual model loses quality), #191 (ONNX slower than torch in one report) | GLiNER exports exist upstream, but the **Python `gliner` package is a torch `nn.Module` wrapper**, so it cannot be the torch-free runtime. Quantisation is not assumed safe: fp32 first, int8 only if it passes parity |
| The model we run | `knowledgator/gliner-pii-base-v1.0` card and `gliner_config.json`: Apache-2.0; `span_mode = markerV0` (span mode), backbone `microsoft/deberta-v3-small`, `max_width = 12`, `max_len = 2048`; upstream ONNX in fp16 (330 MB) and uint8 (197 MB) | Span-mode decoding; an fp32 export is ours to make (CPU ORT and parity want fp32) |
| Presidio + GLiNER | Presidio issue #1883 ("`GLiNERRecognizer.load()` does not support ONNX Runtime backend"); Presidio "Adding recognizers" / `RemoteRecognizer`, https://microsoft.github.io/presidio/analyzer/adding_recognizers/ | Presidio's built-in recognizer cannot run ONNX; a custom recognizer (documented extension point) calls the engine instead |
| Rust GLiNER | `gline-rs` (https://github.com/fbilhaut/gline-rs): Apache-2.0, span **and** token mode, inference on `ort`, CPU by default, ~4× the Python implementation on CPU in its benchmark; expects `tokenizer.json` + `onnx/model.onnx`; v1.0.0 pins its transitive `ort` until it adopts a newer rc | No hand-rolled GLiNER span decoding. Its `ort` pin must match ours (`ort-sys` is a `links` crate: Cargo refuses two versions) |
| `ort` crate | docs.rs `ort` 2.0.0-rc.15 ("safe Rust wrapper for ONNX Runtime 1.31"), feature list (defaults: `download-binaries`, `copy-dylibs`, `ndarray`, `std`, `tls-native`, `tracing`; non-default `load-dynamic`, `cuda`, …), https://docs.rs/ort/2.0.0-rc.15/ort/, https://docs.rs/crate/ort/latest/features, guide https://ort.pyke.io/ (setup/linking, execution providers) | CPU execution provider only (no `cuda` feature), so the engine image gains no CUDA/cuDNN libraries from this; one workspace `ort` version shared with the D9 gender model |
| ONNX Runtime | Python API summary https://onnxruntime.ai/docs/api/python/api_summary.html; threading https://onnxruntime.ai/docs/performance/tune-performance/threading.html (intra-op threads default to physical cores; parallel sessions contend; disable spinning with `session.intra_op.allow_spinning=0`); graph optimisation https://onnxruntime.ai/docs/performance/model-optimizations/graph-optimizations.html; quantisation https://onnxruntime.ai/docs/performance/model-optimizations/quantization.html; compatibility (opset per release) https://onnxruntime.ai/docs/reference/compatibility.html | Explicit thread caps per session (API process and engine both host several sessions); the export opset must load in **both** ORT 1.31 (`ort` rc.15) and 1.32 (the Python pin) |
| Tokenisation in Rust | `tokenizers` crate, https://docs.rs/tokenizers | The same `tokenizer.json` gives identical ids in Rust and Python; a parity test proves it |
| Classification head semantics | Transformers `TextClassificationPipeline` (`function_to_apply`: sigmoid for multi-label or single-label heads, softmax otherwise), https://huggingface.co/docs/transformers/main_classes/pipelines#transformers.TextClassificationPipeline | The ORT path must apply exactly the activation today's `pipeline(top_k=None)` applies, read from each model's `config.json` |
| Torch-free embeddings and rerankers in Python | `fastembed` (Qdrant, Apache-2.0, ONNX Runtime + `tokenizers`, "no PyTorch"), `TextEmbedding`, `TextCrossEncoder` (example: `Xenova/ms-marco-MiniLM-L-6-v2`), `add_custom_model`, https://github.com/qdrant/fastembed | The search plan already names it as the torch-free `local` adapter [SE §2.3]; it also serves the chat cross-encoder |
| TEI scope | TEI "Supported models": rerankers/sequence classification only for CamemBERT, XLM-RoBERTa, GTE, ModernBERT, https://huggingface.co/docs/text-embeddings-inference/supported_models | Why the BERT reranker (`ms-marco-MiniLM-L-6-v2`) and `unitary/toxic-bert` do **not** go to TEI |
| FFmpeg checks | `streamhash` muxer, https://ffmpeg.org/ffmpeg-formats.html#streamhash-1; `astats` filter, https://ffmpeg.org/ffmpeg-filters.html#astats-1; `volume` filter (`eval=once|frame`) https://ffmpeg.org/ffmpeg-filters.html#volume | The video-hash and energy gates; why the mask envelope is applied per sample in Rust, not by a filter expression |

---

## 0. Rules for every Wave 3 lane

Everything in [W0 §0] applies (worktree, branch and target dir; light checks only; docs before
code; one commit per concern with ONE scope; never `--no-verify`; GPU rules; where files live).
Wave 3 adds:

1. **Worktree and branch:** `git worktree add .claude/worktrees/<lane> -b v080/<lane>-<slug> release/v0.8.0`.
   Rust lanes: `CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/<lane>`.
   The venv is the main checkout's: `/mnt/nvm/repos/transcribe-app/backend/venv/bin/…`.
2. **Golden oracles before deletion.** Every D21 port is proved against fixtures generated by the
   **torch implementation it replaces** (L3-H1). Those fixtures are committed before any lane that
   removes torch merges, because afterwards nothing can regenerate them. A port that has no
   committed oracle does not merge.
3. **Numerical parity bars (fixed here; L3-H1 writes them into
   `docs/benchmark-corpus/parity_thresholds.json` under `d21.*`):**

   | Port | Bar on the committed fixtures |
   |---|---|
   | GLiNER PII (engine) | identical span set (start, end, label) after Presidio's entity mapping; per-span score \|Δ\| ≤ 1e-3; identical masked text through `apply_redactions` |
   | Toxicity EN and multilingual (engine) | per-label \|Δ\| ≤ 1e-4 (fp32); identical `toxic` flag at thresholds 0.5, 0.7, 0.9 |
   | Chat reranker EN and multilingual (`fastembed`) | logit \|Δ\| ≤ 1e-4; identical ranking order on every fixture pool |
   | Search `local` embeddings (`fastembed`) | cosine ≥ 0.9999 per vector (the [SE §2.10] bar), window 128 |
   | Gender (engine ORT vs Python wav2vec2) | identical label on every fixture speaker; probability \|Δ\| ≤ 1e-3 |
   | Similarity / clustering (numpy vs torch) | \|Δ\| ≤ 1e-6 (fp32 CPU); identical cluster assignment |
   | Tokeniser (Rust `tokenizers` vs Python) | identical input ids, attention masks and offsets |

   **fp32 exports only.** Quantised (int8/fp16) exports are measured in X3 and adopted only if they
   pass the same bar (GLiNER issue #270 is the reason).
4. **Doomed tests are deleted with their allowlist lines in the same commit** ([TS §2]:
   `audit-tests` fails on a stale allowlist entry). Never fix a finding in a test the wave deletes.
   TS-A1/TS-A2 merge before the deletion lanes ([M §14.1]).
5. **`backend/app/` edits restart the hot-reloading dev backend** (root `CLAUDE.md`). Lanes work in
   their own worktree, so the live stack is untouched; the coordinator merges `backend/app/`
   batches outside measurement windows.
6. **`REDACTION_MODEL_VERSION`** is bumped exactly once, in L3-C's flip commit ([M §7]). A D21 port
   that fails its parity bar does not merge (it does not bump the version to hide a change).
7. **i18n:** any user-facing string lands in all 12 locales (`ar de en es fr it ja ko nl pt ru zh`,
   `ar` RTL); `npm run check:i18n` in the lane; one UI lane merges at a time ([M §14.1]).
8. **No torch, anywhere new.** No Wave 3 lane adds a torch import, a torch pin, or a
   `transformers` model load. L3-J's gate makes this permanent.

---

## 1. What Wave 3 replaces ([A §6.2], stage by stage)

| Stage ([A §6.2]) | v0.7.0 owner | After Wave 3 | Lane |
|---|---|---|---|
| Dispatch | Python | Python, unchanged | — |
| Preprocess (fetch, ffmpeg → 16 kHz WAV on scratch, hard link) | `tasks/transcription/preprocess.py`, `audio_processor.py`, `utils/scratch_volume.py` | Engine decodes from object storage (L1-D). Python keeps the side effects listed in [A §6.2]: metadata to `media_file`, rendition dispatch, progress 0.05→0.20, heartbeat, superseded-run check. **The WAV conversion, scratch copy and hard link are deleted** | L3-D2 |
| GPU stage (ASR + diarization + centroids + gender) | `core.py` → `pipelines.py` → `Engine.run_gpu_stage` | Engine `Jobs.Submit` via the thin task (L2-F). `_GpuStage`, `_GpuRawStage`, split stages deleted | L3-C, L3-D1, L3-D2 |
| CPU finalize (dedup + `assign_speakers` + acoustic re-check) | `Engine.run_cpu_finalize` | Engine `assembly.mode = assigned` (`ot-engine-assemble`, L2-D) | L3-B |
| Save (`finalize._process_and_save_critical`) | Python | Python, runs after the thin task returns (no GPU slot) | — (unchanged; verified in M3) |
| Postprocess, voiceprint matching | Python | Python; input from the engine | — |
| Voiceprint extraction (#1231) | `VoiceprintExtractor`, `native_embedding_client.py` | Engine `Embed` (LE-B); in-process backend deleted | L3-D1, LE-E |
| Waveform | `tasks/waveform.py` re-decodes | Engine peaks stored by L2-F; the re-decode stays only for files the engine did not process | L3-D2 (dead-code audit decides) |
| Cross-cutting: heartbeat, cancel, retry budgets, progress schema, `visibility_timeout` | Python | Python thin task (L2-F) | M3 verifies under load |
| Redaction detection (GLiNER, toxicity) | `celery-redaction` torch, GPU when free | Engine `Text` service (`ort`, CPU) called from the Python detectors | L3-H2, L3-H3 |
| Media redaction | none | Engine `Media.Redact` | L3-A1..A3 |

---

## 2. D21 inventory: every torch user in `backend/` today, and its fate

Derived 2026-12-05 with
`rg -l '^\s*(import|from) (torch|torchaudio|transformers|sentence_transformers|gliner|pyannote|whisperx|faster_whisper|ctranslate2|torchcodec)\b' backend/app backend/scripts`
plus the lazy (indented) imports. **L3-J re-derives it on the merged tree; this table is the
intent, the AST test is the proof.**

| Module | What torch does there | Fate | Lane | Parity bar |
|---|---|---|---|---|
| `services/redaction/detectors/pii_presidio.py` (GLiNER via `presidio_analyzer…GLiNERRecognizer` → `gliner`) | GLiNER span NER, GPU when free | Custom Presidio recognizer → engine `Text.Ner` (gline-rs on `ort`) | L3-H2, L3-H3 | §0 item 3 |
| `services/redaction/detectors/toxicity.py` (`transformers.pipeline`, `torch.device`) | `unitary/toxic-bert`, `unitary/multilingual-toxic-xlm-roberta` | Engine `Text.Classify` (`ort` + `tokenizers`) | L3-H2, L3-H3 | §0 item 3 |
| `services/redaction/device.py` | `torch.cuda` VRAM probe, fault handling | **Deleted** (redaction no longer touches a GPU) | L3-H3 | — |
| `services/chat/reranker.py`, `reranker_threads.py` (`sentence_transformers.CrossEncoder`, torch thread cap) | Cross-encoder `ms-marco-MiniLM-L-6-v2`, `BAAI/bge-reranker-v2-m3` | `fastembed.TextCrossEncoder` on `onnxruntime` with an explicit ORT thread cap | L3-G | §0 item 3 |
| `services/opensearch_service/client.py::_get_sentence_transformer` | dead ([SE §1 fact 8]) | Deleted (by SE-B; L3-F if SE-B has not) | L3-F | — |
| Search `local` adapter ([SE §2.3], `SentenceTransformer(backend="onnx")`, still imports torch) | query/document embeddings in process | `fastembed.TextEmbedding`; TEI (`--with-embeddings`) stays the `remote` adapter | L3-F | cosine ≥ 0.9999 |
| `services/speaker_attribute_service.py` (+ `tasks/speaker_attribute_{task,inference,migration_task}.py`, `combined_speaker_analysis_task.py`) | wav2vec2 gender classifier (`prithivMLmods/Common-Voice-Gender-Detection`) | Engine `Embed` with `request_gender` (the D9 ORT model) | L3-I1 | §0 item 3 |
| `services/similarity_service.py` | cosine via `torch.nn.functional` | numpy | L3-I2 | 1e-6 |
| `services/clustering/similarity.py` | blocked GEMM, GPU when ≥ N speakers | numpy blocked GEMM, CPU (the GPU belongs to the engine) | L3-I2 | 1e-6 + assignment |
| `utils/hardware_detection.py`, `utils/gpu_stats.py`, `utils/vram_profiler.py`, `tasks/transcription/pipeline_error.py`, `core/celery_worker_lifecycle.py`, `tasks/migration_pipeline.py` | `torch.cuda` availability, memory, `empty_cache` | Deleted with the in-process GPU path where that is their only caller; any surviving GPU display reads the engine registry (`engine:{id}` in Redis, [M §3.10]) | L3-D2 (deletions), L3-I2 (survivors) | — |
| `core/languages.py` (`faster_whisper.tokenizer._LANGUAGE_CODES`) | language set | Data in `services/asr/catalog.py` (L2-H owns the catalog) | L3-I2 | set equality with a committed snapshot |
| `services/speaker_analysis_models.py`, `services/speaker_embedding_service.py`, `transcription/diarizer.py`, `services/diarization/local_provider.py` | pyannote / WeSpeaker in process | Deleted | L3-D1 (LE-E for the v3/v4 half) | — |
| `transcription/{transcriber,audio,config,cuda_health,vram_budget}.py`, `transcription/engine/*`, `services/asr/local_provider.py`, `services/asr/model_discovery.py` | faster-whisper/CT2, torch | Deleted | L3-D2 | — |
| `app/scripts/{gpu_stage_vram_probe,whisper_batch_diag,probe_torch_thread_scope,benchmark_reranker_threads}.py`, `backend/scripts/{blackwell_patches,phase3_acoustic_probe}.py` | diagnostics for the deleted paths | Deleted (the reranker bench is rewritten against `fastembed` in L3-G only if a measurement needs it) | L3-D2, L3-G | — |
| diar-native **export toolchain** in images (torch, torchaudio, onnx, onnxscript, onnxslim, onnxconverter-common; `test_export_toolchain_in_shipped_images.py`) | exports ONNX/PLDA weights at provisioning | Gone with D2 provisioning (L1-F replaced `native_provision.py`) | L3-E, L3-J | — |
| `requirements-eval*.txt` (`sentence-transformers` for the eval judge) | dev-only evaluation | **Not an image.** Out of the gate; recorded as exception X-1 (§17) | — | — |

Packages expected to leave every image (L3-J confirms with `deptry`): `torch`, `torchaudio`,
`torchcodec`, `pyannote.audio` (+ `pyannote-database/-pipeline`; `pyannote.metrics` moves to
`requirements-dev.txt` per L3-D1), `whisperx`, `faster-whisper`, `ctranslate2` (Python),
`gliner`, `sentence-transformers`, `transformers` (if nothing else imports it), `speechbrain` if
present, every `nvidia-*` CUDA wheel, `onnxscript`/`onnxslim`/`onnxconverter-common`, and
`onnxruntime-gpu` (replaced by plain `onnxruntime`; nothing in the backend uses a GPU any more,
and `fastembed` declares `onnxruntime`, which is exactly the namespace clash
`requirements-nodeps.txt`'s header describes). `requirements-nodeps.txt` becomes empty and is
deleted with its install step. `av` loses its "held below 19 for faster-whisper" note.

**Consequence the coordinator must rule on (D23, §17):** with no torch and no CT2, the backend
images need no CUDA at all. `Dockerfile.blackwell` exists only to carry a Blackwell torch, and
`Dockerfile.lite` differs from `Dockerfile.prod` mostly by torch flavour. L3-J measures both and
proposes the consolidation; it does not rename published repositories without the ruling.

---

## 3. Lane overview and order

| Lane | Scope | Depends on | Can start | Model / effort |
|---|---|---|---|---|
| **L3-H1** | ONNX export tooling + **golden oracles** from the torch implementations + `d21.*` thresholds | none | at once (Wave 2 time is fine) | sonnet / high |
| **X3** | Coordinator CPU leg: run L3-H1's exports and golden generation on the real models, publish to the model mirror | L3-H1 merged, D22 | after L3-H1 | coordinator |
| **L3-H2** | Engine `ot-engine-text` crate: `Text.Ner` (gline-rs) and `Text.Classify` on `ort` CPU | L1-C, L1-K, L1-B (proto), L3-H1 fixtures | at G2 | sonnet / high |
| **L3-H3** | Redaction detectors on the engine; `device.py` and the redaction GPU reservation deleted | L3-H2, X3 | after L3-H2 | opus / high |
| **L3-F** | Search `local` adapter on `fastembed`; dead `_get_sentence_transformer` gone | SE-B merged (or SE-B brief amended, §17), L3-H1 fixtures | at once | sonnet / medium |
| **L3-G** | Chat reranker on `fastembed` | L3-H1 fixtures | at once | sonnet / medium |
| **L3-I1** | Gender through engine `Embed` (`request_gender`) | L1-E, L2-F, L3-H1 fixtures | at G2 | sonnet / medium |
| **L3-I2** | numpy ports, catalog language set, surviving `torch.cuda` probes → engine registry | L3-H1 fixtures, L2-H | at once | sonnet / medium |
| **L3-A1** | Engine `Media.Redact` (`ot-engine-media`) | L1-D, L2-E | at G2 | sonnet / high |
| **L3-A2** | Backend #1196 p2: `audio_mask.py`, thin task, derived cache, delivery surfaces, settings | L3-A1 (contract only), L1196-P1 (merged) | at G2 | opus / high |
| **L3-A3** | Frontend toggles, conditional phase-1 copy (12 locales), docs | L3-A2 (API shape) | after L3-A2's API commit | sonnet / medium |
| **L3-B** | Assembly cutover (`assembly.mode = assigned`) | L2-D, G2 | at G2 | sonnet / medium |
| **L3-C** | Engine default in every shape; Python GPU reservations removed; `REDACTION_MODEL_VERSION` bump | G2, L3-B | at G2 | sonnet / high |
| **S3a + M3** | Sweep of batch 3a, then the coordinator parity session | batch 3a merged | — | coordinator |
| **L3-D1** | #572 diarization deletion | M3 green (G3 accuracy), `external` green | after M3 | sonnet / high |
| **L3-D2** | ASR + preprocess-WAV deletion | M3 green, L2-B CrisperWhisper variant green | after M3 | sonnet / high |
| **L3-E** | diar-native retirement | L3-D1 | after L3-D1 | sonnet / low |
| **L3-J** | Requirements, Dockerfiles, **no-torch image gate**, image size | every port lane + L3-D1/D2/E | last | sonnet / high |
| **S3b** | Sweep of batch 3b + image gate + G3 sign-off | batch 3b merged | — | coordinator |

```mermaid
flowchart LR
  H1["L3-H1 exports + goldens"] --> X3["X3 coordinator export leg"]
  H1 --> F["L3-F local adapter"] & G["L3-G reranker"] & I1["L3-I1 gender"] & I2["L3-I2 numpy/probes"]
  H1 --> H2["L3-H2 engine Text"] --> H3["L3-H3 redaction rewire"]
  X3 --> H3
  A1["L3-A1 Media.Redact"] --> A2["L3-A2 backend masking"] --> A3["L3-A3 UI + copy"]
  B["L3-B assembly"] --> C["L3-C engine default"]
  subgraph batch3a["Batch 3a"]
    F
    G
    I1
    I2
    H2
    H3
    A1
    A2
    A3
    B
    C
  end
  batch3a --> S3a["S3a sweep"] --> M3["M3 parity: AMI, ICSI, Karpathy, shapes"]
  M3 --> D1["L3-D1"] --> E["L3-E"]
  M3 --> D2["L3-D2"]
  D1 & D2 & E --> J["L3-J image gate"] --> S3b["S3b sweep + G3"]
```

**Why two sweeps in one wave:** [M §9] makes the deletions depend on G3's accuracy rows, which
need the merged, engine-default tree measured at scale. Batch 3a (ports and cutover) gets one
sweep and M3; batch 3b (deletions and the image gate) gets one sweep. Each is a single wave run
over many merged lanes, never a run per lane.

**Overlap:** L3-H1, L3-F, L3-G and L3-I2 may code during Wave 2. Wave 4's protocol and frontend
lanes (L4-A, L4-F) may code during Wave 3 ([M §8.1]). Track WN and Wave E continue in parallel;
their merged lanes are tested in whichever sweep is current.

---

## 4. L3-H1: ONNX exports, golden oracles and D21 thresholds

### 4.1 Why

Every D21 port needs a reference that only torch can produce, and torch is about to leave. This
lane builds the export tooling and the oracle generator once, proves both on tiny random models
in the lane, and leaves the real-model run to the coordinator (X3).

### 4.2 Read first

- Optimum export guide (above), especially `--task`, `--atol`, `--opset`, `--dynamo`.
- `torch.onnx.export` page; ONNX Runtime compatibility table (pick an opset that loads in ORT
  1.31 **and** 1.32).
- GLiNER `convert_to_onnx.py` at the version pinned in `requirements-nodeps.txt` (`gliner==0.2.30`)
  and issues #314/#319; `knowledgator/gliner-pii-base-v1.0` `gliner_config.json`.
- `presidio_analyzer/predefined_recognizers/…/gliner_recognizer.py` at `presidio-analyzer==2.2.366`:
  its text chunking, `flat_ner`, `multi_label`, threshold and entity mapping. The oracle must run
  **through Presidio**, because that is what users get.
- `backend/app/services/redaction/detectors/{pii_presidio,toxicity}.py`,
  `services/chat/reranker.py`, `services/speaker_attribute_service.py`,
  `services/similarity_service.py`, `services/clustering/similarity.py`,
  `core/redaction_defaults.py`, `core/chat_defaults.py`.
- Transformers `TextClassificationPipeline` (`function_to_apply`).

### 4.3 Files

New, all outside every image:

- `tools/model-export/README.md`: what each export is, the exact commands, the licence of each
  model (Apache-2.0 for the GLiNER, toxic-bert, XLM-R toxic and bge-reranker models; verify each
  card and record it).
- `tools/model-export/requirements.txt`: fully pinned (`torch` CPU wheel, `transformers`,
  `optimum[onnx]`, `gliner==0.2.30`, `presidio-analyzer==2.2.366`, `sentence-transformers==5.7.0`,
  `onnxruntime==1.32.0`, `onnx`). Its header says: export-time only; never installed by a
  Dockerfile; L3-J's gate scans every Dockerfile `COPY`/`pip install` to prove it.
- `tools/model-export/export_models.py`: one subcommand per model
  (`gliner-pii`, `toxicity-en`, `toxicity-multi`, `reranker-en`, `reranker-multi`, `gender`):
  - text classifiers: `optimum.exporters.onnx.main_export(task="text-classification", opset=<chosen>, atol=1e-4)`;
  - GLiNER: GLiNER's own conversion path (`convert_to_onnx` logic), fp32, config and
    `tokenizer.json` copied beside it (issue #319);
  - gender: compare against the D9 engine ONNX that L1-E provisions; export only if L1-E has none;
  - writes `manifest.json` per model: source repo + revision, ONNX sha256, opset, input/output
    names, activation (`sigmoid`/`softmax`, from `config.json`), tokenizer sha256, licence.
- `tools/model-export/make_goldens.py`: runs the **current production code paths** with torch on
  the committed inputs and writes the oracles:
  - PII: `RedactionService`'s detector call with `pii_use_gliner=True` on
    `backend/tests/fixtures/redaction/segments.json` plus a new synthetic set (below);
  - toxicity: `toxicity.score_texts` (EN and a non-English sample);
  - reranker: `reranker_threads.score_pairs` on fixed query/passage pools;
  - local embeddings: `SentenceTransformer(all-MiniLM-L6-v2, max_seq_length=128)` on the
    [SE §2.3] probe texts (`parity_probe.json` if SE-B has landed it, else this lane's copy);
  - gender: `SpeakerAttributeService` on fixed speaker clips;
  - similarity/clustering: torch functions on seeded random 256-d matrices.
- `backend/tests/fixtures/d21/`: inputs (`pii_segments_synthetic.json`, 300 in-house sentences
  with planted names, emails, phone numbers in formats Presidio and GLiNER detect, lengths 5–400
  words, five non-English; `rerank_pools.json`; `gender_clips.json` pointing at short clips cut
  from AMI test-16 by time range, never committed audio) and the goldens (`*.golden.json`), each
  < 2 MB, with a `README.md` stating the generator commit and model revisions.
- `backend/tests/unit/test_d21_golden_fixtures.py`: schema and determinism checks over the
  committed goldens (every entry has a model revision; no golden is empty; the synthetic PII set
  really contains each planted entity, so an empty detector output cannot pass).
- `docs/benchmark-corpus/parity_thresholds.json`: add the `d21.*` keys of §0 item 3 with a
  `"why"` per key (L0-C owns the schema; this lane only adds keys).

### 4.4 Tests (red first)

- `tools/model-export/tests/test_export_tiny.py` (runs in the tool venv, CPU, seconds): export
  `hf-internal-testing/tiny-random-BertForSequenceClassification` and a tiny GLiNER built from
  config; load each in `onnxruntime`; outputs equal torch within `atol`. **Red first:** export
  with a wrong opset or drop the activation and watch the comparison fail.
- `test_d21_golden_fixtures.py`: watch it fail on an empty golden file and on a golden whose
  planted entity is missing.

### 4.5 Commands (lane)

```bash
cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/L3-H1
python3.12 -m venv .claude/tmp/model-export-venv
.claude/tmp/model-export-venv/bin/pip install -r tools/model-export/requirements.txt
.claude/tmp/model-export-venv/bin/pytest -v tools/model-export/tests/
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_d21_golden_fixtures.py
scripts/safe-precommit.sh run --files tools/model-export/* backend/tests/unit/test_d21_golden_fixtures.py \
  backend/tests/fixtures/d21/* docs/benchmark-corpus/parity_thresholds.json
```

The tool venv lives in `.claude/tmp/` and is deleted at lane end.

### 4.6 Commits

1. `feat(tools): add the ONNX export tool for the D21 models`
2. `test(redaction): add D21 golden fixture inputs and schema checks`
3. `chore(parity): add the D21 numerical parity thresholds`

### 4.7 X3: coordinator export leg (CPU only; may overlap anything except M0/M3/M5 timing)

1. In the tool venv on the release worktree: `export_models.py all --out <models volume>/d21-onnx/`
   and `make_goldens.py --out backend/tests/fixtures/d21/`.
2. Commit the goldens (`test(redaction): record D21 golden outputs from the torch reference`) and
   the manifests (not the weights).
3. Publish the ONNX files per D22 (default: the project's Hugging Face organisation, one repo per
   model, revision pinned) and add their revision + sha256 to the provisioning list L1-F built
   (`scripts/download-models.sh`, `scripts/model_download/`), so installs never run an export.
4. Measure fp16/int8 variants against the goldens; record the result in
   `docs/benchmark-results/v080/d21/exports.md` (adopted only if they pass the bar).

**Acceptance:** goldens committed with generator commit and revisions; every export loads in
ORT 1.31 and 1.32; manifests pinned. **Metric moved:** none directly; it unblocks every D21 lane.

---

## 5. L3-H2: engine `ot-engine-text` (GLiNER NER and text classification on `ort`)

### 5.1 Why

D21 prefers `ort` inside the engine behind CPU features. GLiNER has a maintained Rust
implementation (gline-rs) and no torch-free Python one, and putting both text models next to the
engine's existing ORT gender model (D9) keeps **one** ONNX Runtime, one model-provisioning path
and one bounded CPU pool. CPU execution provider only: the redaction models leave the GPU, which
removes the redaction worker's CUDA context (a second CUDA owner on the card, [M §3.11.3] point 4)
and its `REDACTION_GPU_DEVICE_ID` reservation.

### 5.2 Read first

`gline-rs` README and API (span mode parameters: threshold, `flat_ner`, `multi_label`,
`max_width`); `ort` 2.0.0-rc.15 docs (session builder, `with_intra_threads`, CPU EP, linking
page on ort.pyke.io); `tokenizers` crate (`Tokenizer::from_file`, truncation); ORT threading
page; L1-K's config crate; L1-C's admission and pool types; the D9 gender module in
`engine/crates/ot-engine-diar/` (the existing `ort` user); `engine/upstream/UPSTREAM_PRS.md`
(L1-J's fork rule).

### 5.3 Changes

1. **Dependency alignment first.** `cargo tree -i ort` with gline-rs added. If gline-rs pins a
   different `ort` rc than the workspace, open an upstream PR to gline-rs bumping it (Apache-2.0,
   D18) and carry it as a pinned fork under L1-J's CI rule until merged. Never two `ort` versions.
2. **Crate** `engine/crates/ot-engine-text/` (feature `text-cpu`, on in every engine build,
   including the CPU/lite build):
   - `ner.rs`: gline-rs span-mode pipeline over the GLiNER fp32 export; labels and thresholds
     passed per request; chunking identical to Presidio's GLiNER recognizer (read in L3-H1) so
     long segments split the same way.
   - `classify.rs`: `tokenizers` + `ort` session + the activation from the export manifest
     (`sigmoid` or `softmax`), truncation 512 as today; returns every label's score.
   - `models.rs`: loads from the offline model cache with sha256 verification (the L1-F
     provisioning rule), lazily on first request, evictable after `text.idle_evict_s`.
   - Bounded pool: its own rayon pool (`[text] threads`, default 4) with ORT `intra_op_num_threads`
     set to match and spinning off (ORT threading page: sessions in one process contend).
3. **Contract:** `service Text { rpc Ner(NerRequest) returns (NerReply); rpc Classify(ClassifyRequest)
   returns (ClassifyReply); }` in `engine/proto/ot_engine/v1/engine.proto`; batched texts (≤ 64 per
   call), labels, threshold, model id; reply carries per-text spans (char offsets, label, score)
   or label scores, plus `model_revision`. Features `text.ner`, `text.classify` advertised in
   `Admin.Capacity` ([M §4.1] versioning). Regenerate the Python stubs (L1-B drift hook).
4. **Admission:** `Text` calls carry `priority` (`interactive` from the API process, `bulk` from
   the scan worker); over budget → `RESOURCE_EXHAUSTED` with `retry_after_ms` like every RPC.
5. **Config:** `[text]` section in `defaults.toml` with `deny_unknown_fields`; profiles unchanged
   except `cpu`.
6. **Metrics:** `ot_engine_model_*{model="gliner-pii"|"toxic-bert"|"toxic-xlmr"}` from the
   existing fixed label set (L1-C).

### 5.4 Tests (red first, CPU, no stack)

- `tests/golden_ner.rs`: the GLiNER golden (L3-H1) through `Ner` → identical span set, score
  \|Δ\| ≤ 1e-3. Watch it fail with `flat_ner` flipped.
- `tests/golden_classify.rs`: both toxicity goldens → per-label \|Δ\| ≤ 1e-4. Watch it fail with
  softmax instead of the manifest's activation.
- `tests/tokenizer_parity.rs`: ids/masks/offsets equal the Python goldens.
- Unit: a request over 64 texts is rejected (`INVALID_ARGUMENT`); a missing model is
  `FAILED_PRECONDITION` with the model id (so Python maps it to `DetectorUnavailableError`); a
  sha256 mismatch refuses to load; the pool never exceeds `[text] threads` (instrumented test).
- Proto: the contract drift hook and `test_engine_contract_mapping.py` updated.

Until X3 has run, the golden tests read the real exports from
`$OT_TEST_MODELS_DIR` and are skipped **with a reason naming X3** in the lane; in S3a they are
mandatory (the sweep sets the variable and a missing directory fails, never skips).

### 5.5 Commands

```bash
cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/L3-H2/engine
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L3-H2
cargo fmt --all -- --check && cargo clippy -p ot-engine-text --all-targets -- -D warnings
cargo test -p ot-engine-text --locked && cargo deny check
scripts/safe-precommit.sh run --files <touched paths>
```

### 5.6 Commits

1. `build(engine): pin gline-rs on the workspace ort version` (plus the fork entry if needed)
2. `feat(engine): add GLiNER span NER on ONNX Runtime`
3. `feat(engine): add text classification on ONNX Runtime`
4. `feat(engine): serve Ner and Classify over the Text service`

**Acceptance:** goldens green; one `ort` in `cargo tree`; `cargo deny` licences clean (ORT MIT,
gline-rs Apache-2.0). **Metric moved:** text detector throughput (segments/s, CPU) and RSS per
loaded model, recorded in S3a against the torch baseline from X3. **Pending wave:** throughput
on the 300-segment set; engine RSS with both text models loaded.

---

## 6. L3-H3: redaction detectors on the engine

### 6.1 Why

The redaction worker and the API process stay Python (Presidio, spaCy, the span cache, the
fail-closed rules in [RED]), but their models move to `Text`. This is privacy-critical code: an
outage must keep the three detector outcomes of [RED] exactly.

### 6.2 Read first

[RED] in full, especially "three outcomes", "unavailable vs failed", the warm-up locks, the
coverage column and "toxicity emits a score". Presidio "Adding recognizers" (`EntityRecognizer`,
`RemoteRecognizer`). `services/redaction/{service,warmup,coverage}.py`,
`detectors/{__init__,pii_presidio,toxicity}.py`, `tests/redaction/`. The engine client from L2-F
(`backend/app/engine_client/`).

### 6.3 Changes

1. `detectors/gliner_engine_recognizer.py` (new): a Presidio `RemoteRecognizer` subclass whose
   `analyze()` calls `Text.Ner` with the same labels, entity mapping (`person/name → PERSON`, …),
   `flat_ner=False`, `multi_label=True` and confidence as today. Registered in `_build_analyzer`
   when `pii_use_gliner` is on, in place of `GLiNERRecognizer`.
   - Engine unreachable or model absent at **build** time → `DetectorUnavailableError` (today the
     build silently fell back to spaCy-only names; that silent downgrade becomes a reported skip,
     which `redaction_coverage` then records — see [RED] "done says it finished, not that it
     looked").
   - Engine error at **call** time → the exception propagates (a failure, fail closed), never `[]`.
2. `detectors/toxicity.py`: `_get_pipe`/`_place_on_device`/`_run_pipe` replaced by one client
   call to `Text.Classify` (batched, ≤ 64), same model selection by language, same score dict on
   `transcript_segment.toxicity`. Absent model → `DetectorUnavailableError`; thrown call →
   propagates. The double-checked load lock stays meaningful as the "is the model available"
   probe cache, or is deleted if the client has no load step (the lane decides from the code and
   says which).
3. `services/redaction/device.py`, `inference_guard()` and `_gpu_inference_lock` are deleted;
   every caller updated (`rg -n 'inference_guard|resolve_device|is_cuda_fault|mark_cuda_faulted' backend/app`).
4. `warmup.py`: the warm-up becomes a capability probe of the engine (`Admin.Capacity` features
   `text.ner`/`text.classify`) plus Presidio's spaCy build; no model weights load in the API
   process any more (record the API RSS change).
5. Compose: remove the redaction worker's GPU reservation and `REDACTION_GPU_DEVICE_ID` from
   `docker-compose.gpu.yml`; remove `REDACTION_DEVICE`, `REDACTION_MIN_FREE_VRAM_GB`,
   `REDACTION_GPU_DEVICE_ID` from `docker-compose.yml`, `.env.example` and settings (`env-audit`
   skill), and from `opentr.sh`'s `--gpu-device` remap and the L0-A GPU-0 guard tables.
6. Docs: [RED] updated (key files, the "CPU service is a misnomer" gotcha deleted, the GPU lock
   gotcha deleted, a new gotcha: detectors run in the engine; outage semantics), and
   `docs-site/docs/features/content-redaction.md` (models now run in the engine).

### 6.4 Tests (red first)

- `tests/redaction/test_engine_detectors_parity.py`: a fake engine client returning the L3-H1
  goldens drives the real `RedactionService.detect_and_store` → masked text equals the golden
  masked text. Red: drop the entity mapping.
- `tests/redaction/test_engine_detector_outcomes.py`: engine down at build → PII reported in
  `skipped_detectors`, absent from `redaction_coverage`, file `done`; engine error mid-scan → file
  `failed` (PII) or hard failure (toxicity) per [RED]; toxicity unavailable never withholds text.
  Extend `test_detector_unavailability.py` rather than duplicating it.
- `tests/redaction/test_edit_path_warmup.py`, `test_pii_warmup.py`: rewritten for the probe; the
  three "must-fire" lock tests are deleted only if the lock is deleted (with any allowlist line).
- Pending S3a (stack): `tests/integration/test_redaction_pipeline.py` (TS-A2's fixed version) against
  the live engine; the 300-segment golden through the real stack.

### 6.5 Commits

1. `feat(redaction): run GLiNER through the engine Text service`
2. `feat(redaction): score toxicity through the engine Text service`
3. `refactor(redaction): delete the redaction GPU device probe`
4. `chore(compose): drop the redaction worker GPU reservation`
5. `docs(redaction): document engine-hosted detectors`

**Acceptance:** goldens reproduced through the real service; outcome tests green;
`rg -n 'torch|transformers|gliner' backend/app/services/redaction` empty. **Metrics moved:**
redaction worker RSS and cold start (toxic-bert load measured at 12.05 s cold in [RED] →
engine session load), VRAM freed on the redaction card, segments/s per scan (S3a, 300-segment
set and one 1 h transcript).

---

## 7. L3-F: search `local` adapter without torch

### 7.1 Why and shape

D21: "the search plan's torch-based `local` adapter is replaced". TEI (`--with-embeddings`) is
the `remote` adapter and stays the recommended path. The `local` adapter (in-process, CPU, for
lite and no-TEI installs) is rebuilt on `fastembed.TextEmbedding`, which the search plan itself
names as the torch-free alternative [SE §2.3]; no hand-rolled mean pooling.

**Sequencing:** `backend/app/services/embeddings/` does not exist on `release/v0.8.0` today
(SE-B not merged). If SE-B has not started when this lane is dispatched, the coordinator amends
SE-B's brief to build `local` on `fastembed` from the start (§17, deviation V-3) and this lane
shrinks to the parity test and the dead-code deletion. Otherwise this lane swaps the backend.

### 7.2 Read first

[SE §2.3–2.6, §2.9–2.10]; `fastembed` README and supported-model list
(`TextEmbedding.list_supported_models()`), its cache and offline options (`cache_dir`, and
whether a `local_files_only`-style flag exists at the pinned version: **verify**, offline from
the model cache is mandatory); `tokenizers` truncation; ORT threading page.

### 7.3 Changes

- `backend/app/services/embeddings/local_adapter.py`: `fastembed.TextEmbedding(model_name, cache_dir=<model cache>, threads=<cap>)`;
  client-side truncation to `spec.window_tokens` through the existing `truncation.py`; a model not
  in fastembed's list is added with `add_custom_model` pointing at an X3 export (never a runtime
  export).
- `requirements.txt`: add `fastembed==<pin>` (read its metadata: it must declare `onnxruntime`,
  not torch; the lane pastes `pip show fastembed` `Requires:` into the commit body).
- Delete `opensearch_service/client.py::_get_sentence_transformer` and its re-export if still
  present (dead-code audit evidence in the commit body).
- `scripts/download-models.sh` / `scripts/model_download/`: pre-fetch the fastembed model files
  into the cache (SE-C owns that file first; rebase).

### 7.4 Tests

- `tests/unit/test_local_embedding_parity.py`: L3-H1 goldens → cosine ≥ 0.9999 on every probe
  text. Red: disable truncation and watch long texts fail.
- `tests/unit/test_local_adapter_offline.py`: with the network blocked (monkeypatched socket),
  a populated cache loads, an empty cache raises the adapter's "not provisioned" error.
- The existing [SE §2.9] adapter tests stay green (G3 row).

### 7.5 Commits

`feat(search): run the local embedding adapter on fastembed`; `refactor(search): delete the unused sentence-transformers loader`.

**Metrics moved:** API RSS with `local` active; query-embedding p50/p95 vs the TEI CPU
`remote` (pending S3a); image size (counted at L3-J).

---

## 8. L3-G: chat reranker without torch

### 8.1 Why and shape

`chat/reranker.py` loads `sentence_transformers.CrossEncoder` (torch) in the API process.
TEI cannot serve a BERT cross-encoder (TEI supported-models page), and the chat path is
interactive, so it stays in process ([SE §4] failure-isolation reasoning): `fastembed.TextCrossEncoder`.
`BAAI/bge-reranker-v2-m3` is used only when `chat.rag.multilingual_rerank_enabled` is on; if
fastembed does not list it, register the X3 export with `add_custom_model`.

### 8.2 Read first

`services/chat/{reranker,reranker_threads,reranker_warmup}.py`, `core/chat_defaults.py`,
`services/chat/CLAUDE.md`, issues #1269/#1270 as cited in the module docstrings; fastembed
`TextCrossEncoder` docs; ORT threading page.

### 8.3 Changes

- `reranker.py`: model construction through `TextCrossEncoder(model_name, cache_dir, threads)`;
  `_LOAD_TIMEOUT_S`, retry cooldown, offline guard and keyed cache kept.
- `reranker_threads.py`: the torch thread cap (`CHAT_RERANKER_TORCH_THREADS`) becomes an ORT
  thread cap passed at construction (one session, threads fixed); the thread-pool wrapper is
  deleted if fastembed's call is already bounded by that cap (the lane measures and says which).
  The setting is renamed only if its meaning changed; any rename goes through `env-audit` and
  `.env.example`.
- Delete `app/scripts/benchmark_reranker_threads.py` and `probe_torch_thread_scope.py`.

### 8.4 Tests

- `tests/unit/test_reranker_parity.py`: goldens → logits \|Δ\| ≤ 1e-4 and identical order. Red:
  swap the model id.
- `tests/unit/test_chat_reranker_offline_guard.py`: kept (its subject, a stalled load, still
  exists); its fake factory now stands in for `TextCrossEncoder`. If the test key changes, the
  allowlist line (`::_stalling_factory::sleep-sync`) is moved with the same reason in the same
  commit; `audit-tests` proves no stale entry.

### 8.5 Commits

`feat(chat): rerank with fastembed on ONNX Runtime`; `chore(scripts): delete the torch reranker probes`.

**Metrics moved:** API RSS after first rerank ([module docstring]: 350–500 MB with torch),
reranker cold load (warm-up thread), rerank p50/p95 for a 40-candidate pool (pending S3a).

---

## 9. L3-I1: gender through the engine

### 9.1 Why

D9 keeps the gender classifier as ORT in the engine; the Python `speaker_attribute_service.py`
still loads the torch wav2vec2 copy for stand-alone runs (attribute task, migration task,
combined analysis). Those runs become an engine call.

### 9.2 Changes

- Proto: `EmbedRequest.request_gender` (bool) and `EmbedReply.items[].gender{label, probability}`;
  feature `embed.gender` in `Admin.Capacity`; the client refuses to send it to an engine without
  the feature ([M §4.1]). Engine side in `ot-engine-diar` reuses the D9 model and its window rule
  (the 300 s clip cap of issue #1066 kept, as in the Python docstring).
- `services/speaker_attribute_service.py`: becomes a thin client over `Embed`; the model-load
  timeout machinery becomes the gRPC deadline. Privacy gates
  (`privacy.gender_inference_enabled`, the per-user setting) unchanged and still checked in
  Python before the call.
- Tasks `speaker_attribute_{task,inference,migration_task}.py`, `combined_speaker_analysis_task.py`:
  call the thin client; if Wave E's LE-B already computes gender in its re-embed pass, the
  migration task is deleted instead (dead-code audit decides).

### 9.3 Tests

- `tests/unit/test_gender_engine_parity.py`: fake engine replies vs the L3-H1 gender goldens
  (identical labels); the real comparison of engine ORT vs Python torch is the golden itself.
  Engine side: `ot-engine-diar` test on the golden clips (\|Δp\| ≤ 1e-3).
- `test_speaker_attribute_task_tracking.py`: its stalled-model-load subject disappears; the test
  becomes "an engine call past its deadline fails the task with the timeout message" and its
  allowlist line (`::load_models::sleep-sync`) is deleted in the same commit.
- Privacy: gender is never requested when the gate is off (red first).

**Commits:** `feat(engine): return speaker gender from Embed`; `refactor(speakers): infer gender through the engine`.
**Metric moved:** CPU-worker RSS (the ~380 MB wav2vec2 model and torch leave), attribute-task
seconds per speaker (pending S3a).

---

## 10. L3-I2: numpy ports, catalog language set, residual GPU probes

- `services/similarity_service.py`: numpy cosine; same public signatures minus `torch.Tensor`
  in the type unions (callers: `api/endpoints/speaker_update.py`,
  `services/speaker_matching/propagation.py`).
- `services/clustering/similarity.py`: numpy blocked `M @ M.T` with the existing block size;
  delete the GPU branch and `SPEAKER_CLUSTERING_GPU_MIN_SPEAKERS`. Measure 1k/10k/20k speakers
  in the lane on CPU (seconds, peak RSS) and put the numbers in the commit body; if 20k exceeds
  the current GPU path by > 2× wall time, report it (the engine's `cosine_topk` kernel is the
  escalation, not torch).
- `core/languages.py`: Whisper language codes from `services/asr/catalog.py` data (L2-H), pinned
  by a snapshot test equal to faster-whisper 1.2.1's `_LANGUAGE_CODES` (committed list).
- Surviving `torch.cuda` callers after L3-D2's deletions (expected: the admin system-stats GPU
  panel via `utils/gpu_stats.py`): read GPU model, memory and utilisation from the engine
  registry record (`engine:{id}`, [M §3.10]) or `Admin.Capacity`, not NVML in Python. If the
  dead-code audit shows no surviving caller, delete instead.
- **Tests:** numpy vs torch goldens (\|Δ\| ≤ 1e-6, identical clusters); language snapshot; the
  admin GPU panel reads the registry (fake Redis). Red first on each.
- **Commits:** `refactor(speakers): compute similarity with numpy`, `refactor(clustering): compute the similarity matrix with numpy`,
  `refactor(core): read Whisper language codes from the catalog`, `refactor(admin): read GPU stats from the engine registry`.
- **Metric moved:** clustering wall time and RSS at 1k/10k/20k speakers (lane, CPU).

---

## 11. #1196 phase 2: L3-A1, L3-A2, L3-A3

[M §7] is the single design (security R3–R8 adopted). The split: engine render (Rust), backend
policy and delivery (Python), UI and copy (Svelte, 12 locales). **Clarification (deviation V-5):**
when a file has a playback rendition (`services/playback_rendition.py`: originals no browser
plays), the masked derivative is rendered **from the rendition**, because that is what users
play; the video-hash gate compares against the stream the derivative copied.

### 11.1 L3-A1: engine `Media.Redact` (`engine/crates/ot-engine-media/`)

**Read first:** [M §4.5, §7, §3.11.2]; L1-D's decoder child and object-store I/O; FFmpeg
`streamhash`, `astats`, `volume` docs; the playback-rendition AAC settings in
`services/playback_rendition.py::encode_audio_rendition`.

**Changes:**
1. `Media.Redact(RedactRequest) → stream JobEvent` per [M §4.5]: `source`, `audio_stream_index`,
   `intervals[]` (already padded and merged by Python), `style = mute|tone`, `fade_ms`,
   `container_hint`, `output{bucket,key}`; `result{object_key, bytes, duration_s, sha256}`.
2. Decode the selected track through the **same sandboxed decoder child** at the source sample
   rate and channel layout (not the 16 kHz transcription format).
3. Apply a per-sample gain envelope in Rust: 0 inside each interval (mute) or a 1 kHz sine at
   −20 dBFS (tone), with `fade_ms` (default 10) linear ramps at each edge. Custom code is
   justified: FFmpeg's `volume` expression is evaluated per frame (`eval=frame`), coarser than a
   10 ms ramp, and a chain of `afade` pairs grows with the interval count; the envelope is about
   40 lines and unit-testable.
4. Encode AAC (M4A) with the rendition's settings through the pinned FFmpeg child; for video,
   remux with the source video stream copied (`-map <video> -c:v copy`), every other audio,
   subtitle and data stream **dropped** (R7: untranscribed tracks leak audio).
5. Write only to the `derived/` prefix with the least-privilege identity; multipart upload;
   sha256 computed while streaming.
6. Cancellation, admission (`bulk` class, CPU pool), metrics stage `redact`.

**Tests (CPU, fixtures generated in-test with FFmpeg's `lavfi` sources, nothing committed but
the generator):**
- envelope unit tests: zero samples inside a mute interval, ramp length = `fade_ms` × rate,
  tone RMS = −20 dBFS ± 0.5 dB, untouched samples outside (bit-exact before encode); overlapping
  and adjacent intervals; interval past EOF clamped. Red: an off-by-one ramp.
- an MKV with two audio tracks → the derivative has exactly one audio stream; a video fixture →
  `streamhash` of the derivative's video equals the source's.
- the decoder child is the sandboxed one (reuses L1-D's no-network test).
- Pending S3a: the G3 energy test end to end through the stack (L3-A2 owns it).

**Commits:** `feat(engine): render redacted audio with mute or tone`, `feat(engine): remux masked audio with the original video stream`, `feat(engine): serve Media.Redact`.
**Metric moved:** render throughput (audio seconds per wall second) and time to derivative for
the 1 h ladder file and the S13 `v1` video (pending S3a).

### 11.2 L3-A2: backend policy, cache and delivery

**Read first:** [M §7] in full; security plan §3.1–3.4; [RED]; `services/redaction/{spans,config,export_policy,reveal_audit}.py`,
`core/redaction_defaults.py`, `services/video_processing_service.py` (`_masked_video_cache_keys`,
`derived_cache_keys`), `api/endpoints/files/{media_delivery,single_file,subtitles,redaction_gate}.py`,
`api/endpoints/speaker_clusters.py` (`media-preview`), `tests/test_cache_management.py`,
`backend/app/schemas/CLAUDE.md` (contract from code). Re-derive the delivery surfaces first with
`rg -n '@router.(get|api_route)\(".*(stream|download|preview|clip|audio|video)' backend/app/api/endpoints`
(today: `files/{uuid}/stream-url`, `files/{uuid}/download-stream`, `bulk-export-stream`,
`speakers/{uuid}/media-preview`, plus the burned-in video export and playback renditions).

**Changes:**
1. `services/redaction/audio_mask.py` (pure): `intervals_for(segments, cfg, *, revealed)`;
   word spans via `word_start`/`word_end`; toxicity → the segment's range; categories selected by
   the **one** rule `apply_redactions` uses (imported); padding 150 ms, merge gaps < 300 ms
   (constants in `core/redaction_defaults.py`, re-checked against G2's word-timing p90 per [M §7]).
2. Settings (DB-backed, no env var): `redaction.mask_audio`, `redaction.audio_mask_style`
   (`mute|tone`), admin floor `redaction.force_mask_audio`, unioned in
   `config._apply_tenant_floor`. Defaults off.
3. Cache key `derived/{file_id}_{base}_amask_{fingerprint}.m4a|.mp4`; the fingerprint extends
   `export_policy_fingerprint` with the revealed set, style, `REDACTION_MODEL_VERSION` and a hash
   of the file's span set. `_masked_video_cache_keys` widened so delete, quarantine and GDPR
   erasure remove them; the MinIO lifecycle rule covers them.
4. Celery `redaction.render_masked_media` on the `redaction` queue: thin client of `Media.Redact`
   (no media bytes in Python); dispatched on first request; requests answer **202 + `Retry-After`**
   while it renders.
5. Delivery: each surface serves the derivative to exactly the readers whose text is masked for
   categories with spans in the file (R3, R5, R8); owner reveal of non-locked categories audited
   through `reveal_audit.audit_unredacted_reveal`; `export_locked` forces it for every download;
   `playback` gains `"redacted"`; `media-preview` clips rendered inline per request with the same
   intervals (not cached). Pending scan → 409 (`export_masking_is_pending`); forced and rendering
   → blocked "Preparing redacted media" (fail closed); opt-in only → original with a notice.
6. OpenAPI and frontend types regenerated (`scripts/generate-openapi.py --check`,
   `npm run check:api-types`) in the same commit as the schema change.

**Tests (red first):** `tests/redaction/test_audio_mask_intervals.py` (pad and merge; toxicity →
segment range; revealed excluded; locked never excluded); `test_masked_media_delivery_policy.py`
(who gets the derivative per surface; owner reveal audited; `export_locked`); fail closed when
forced and pending; fingerprint changes on a segment edit, a re-detect and a version bump;
`test_cache_management.py` extended (delete, quarantine and erasure remove `amask` keys); thin
task maps engine statuses like L2-F. **Pending S3a (G3):** `tests/integration/test_media_delivery_redacted.py`:
for one audio and one video fixture, `astats` RMS ≤ −60 dBFS inside every interval (mute), the
tone at −20 dBFS ± 1 dB, per-window RMS outside within 1 dB of the source, and the derivative's
video `streamhash` equal to its source's.

**Commits:** `feat(redaction): compute padded audio mask intervals`, `feat(redaction): add audio masking settings and tenant floor`,
`feat(redaction): cache masked media as a derived artifact`, `feat(redaction): render masked media through the engine`,
`feat(api): serve masked media on every delivery surface`.
**Metric moved:** request-to-playable latency for a masked 1 h file (pending S3a); zero new tables.

### 11.3 L3-A3: UI, conditional phase-1 copy, docs

**Changes:**
- The three phase-1 texts become conditional ([M §7]): `settings.contentRedaction.scopeNote`
  ("… The audio and video are not changed" → a variant "…, and the audio is masked when audio
  masking is on"), `player.redaction.audioNotRedacted` shown only when the reader is served the
  original, and a new `player.redaction.audioRedacted` ("Audio redacted") when
  `playback == "redacted"`, plus "Preparing redacted media". All in **12 locales**.
- Settings toggles: `ContentRedactionSettings.svelte` (mask audio, mute/tone), admin
  `RedactionPolicySettings.svelte` (force mask audio); light/dark parity; `$lib` aliases.
- `RedactionControls.svelte` notice logic; `RedactionControls.test.ts` covers both states.
- Docs: `docs-site/docs/features/content-redaction.md` "What redaction does not cover" rewritten
  for both states (video picture, burned-in text and faces stay out of scope, R7), plus a section
  on audio masking.

**Tests:** vitest for both notice states and the toggles (red first: the notice still says "not
redacted" while `playback == "redacted"`); `npm run check:i18n`; `npm run check`. **Pending S3a:**
browser check on `DISPLAY=:11` (toggle → masked playback → notice) in both themes.

**Commits:** `feat(frontend): add audio masking settings`, `feat(frontend): show the audio redaction state in the player`,
`docs(redaction): document audio masking`.

---

## 12. Cutover lanes: L3-B and L3-C

### 12.1 L3-B: assembly cutover

- **Changes:** `JobRequest.assembly.mode = assigned` sent by the thin task; `JobResult.assigned_segments`
  mapped straight into `JobResult.segments`; `Engine.run_cpu_finalize`'s dedup and
  `assign_speakers` call removed **for the engine path** (the module goes in L3-D2).
- **Tests:** golden contract test (L1-B fixtures) with `assigned`; the L2-D golden oracles run
  against the engine output; a test that the engine path never imports `speaker_assigner`.
  Pending S3a/M3: full AMI pass.
- **Commit:** `feat(transcription): take speaker assignment from the engine`.
- **Metric moved:** `finalize`/`speaker_assignment` stage seconds (4.7 h file: 6 s of Python
  assignment, [A §3]).
- Model/effort: sonnet / medium.

### 12.2 L3-C: the engine is the default in every shape

**Read first:** [M §3.10, §8.2 G3, §9 L3-C]; `opentr.sh` overlay logic and `--fresh` isolation
(`scripts/notes/fresh-deployments.md`); `scripts/docker-build-push.sh` and
`scripts/notes/docker-build-push.md` (#680 capability tags); `docker-compose.{gpu,gpu-scale,gpu-split,lite,prod}.yml`.

**Changes:**
1. `engine.pipeline_backend` default `engine` (DB default in `core/constants.py`); routing to
   Python for ungated families removed.
2. `--with-engine` default-on in `opentr.sh` for dev, prod, lite (engine CPU build, #1231) and
   multi-GPU (`--gpu-scale` → one engine per card); `gpu-split` retired (flag prints a removal
   notice and exits 2; overlay deleted in L3-D2).
3. **Python services lose their GPU reservations** (`celery-worker`, `celery-redaction` after
   L3-H3): only engine containers request devices. `GPU_CONCURRENT_REQUESTS` and friends become
   dead (deleted in L3-D2 via `env-audit`).
4. `scripts/docker-build-push.sh`: new `opentranscribe-engine` repository with capability tags
   (`cuda`, `cuda-ct2` until LN-E, `cpu`); `list-platforms` lists it.
5. `REDACTION_MODEL_VERSION` bumped in **this flip commit** (unit test pins the new value).
6. Docs: operations pages for the new default.

**Tests:** `docker-build-push.sh list-platforms` lists the engine (unit, no Docker);
`test_opentr_fresh_aux_isolation.py` covers the engine default; a compose-config test that no
non-engine service has a `devices` reservation in any shape (red first); the version pin test.
**Pending S3a/M3:** each shape starts with the engine and processes the smoke file.

**Commits:** `feat(transcription): make the engine the default pipeline`, `feat(compose): run the engine in every deployment shape`,
`chore(compose): remove GPU reservations from Python services`, `build(docker): publish the engine image`.
**Metric moved:** stack cold start to `/health/ready` (B6 method), ladder RTF, VRAM floor
per card (no Python CUDA context). Model/effort: sonnet / high (deviation from [M]'s medium:
it now also strips every Python GPU reservation).

---

## 13. M3: coordinator parity session (after S3a; GPU 1, GPU 2 only if idle)

Preconditions and host rules exactly as [W0 §8.1] (GPU 1 free, never GPU 0, ask before stopping
the owner's stack, nothing killed). Isolated stack:
`./opentr.sh start dev --fresh v080 --gpu-device 1 --no-bindmount` (engine default after L3-C).

| Row | What | Pass rule (from `parity_thresholds.json`) |
|---|---|---|
| P1 | **Tier S** (AMI test-16 + ICSI s8) per family: Whisper (bridge or native, whichever is the GPU default), Parakeet, `auto` | G2 Whisper/Parakeet rows ([M §8.2]) against the Wave 0 baseline |
| P2 | **Tier F** (all AMI + ICSI, overnight) for the default family | "G2 per family at scale" (G3 row 1) |
| P3 | **Karpathy** hand-labelled reference (`/mnt/nvm/repos/transcribe-app/benchmark/diarization-boundary/karpathy/karpathy_kwSVtQ7dziU/`, read-only, acceptance only, never tuning): WER, word Δstart/Δend p50/p90, DER | Whisper GN timing rows ([M §8.2] GN) recorded; WER ≤ baseline + 0.3 pp |
| P4 | DER/JER (collar 0 and 0.25, overlap included) Tier S | ≤ baseline + 0.5 pp (G1 bound, re-checked on the merged pipeline) |
| P5 | Shapes: prod built images (`./opentr.sh start prod --build` on a fresh project), lite CPU engine on 4 AMI test meetings, `--gpu-scale` one engine per card (GPU 1 + idle GPU 2 only) | Smoke completes; lite WER/DER recorded (no parity bound, [M §8.2] light row) |
| P6 | `external`: `--with-mock-asr` cloud ASR + engine diarization on one fixture; and the BYO OpenAI-compatible provider pointed at the engine facade | speakers assigned; provenance `ot-engine/speakrs` |
| P7 | Efficiency: H2D per audio hour on every landed device path | ≤ 121 MB (`eff.h2d_*`) |
| P8 | D21 throughput and RSS rows from L3-H2/H3/F/G/I1 (300-segment set, 1 h transcript, 40-candidate rerank) | recorded against X3's torch numbers; no bound unless the owner sets one |
| P9 | Image size and cold start of every image built in P5 (B6 method) | recorded; final values at S3b after L3-J |

Commands follow [W0 §8.3] (hypothesis exporter, scorers, `parity_gate.py`). Results under
`docs/benchmark-results/v080/w3/`. A red row goes to **one** fix lane; the next sweep re-runs the
failing rows only. **M3 green is the precondition for L3-D1 and L3-D2.**

---

## 14. Dead-code audit for the Python deletion (L3-D1, L3-D2, L3-E, L3-J)

The lists in this plan are **candidates**; the audit is the authority ([M §5.5] rule).

**Method (run on the merged tree after L3-C, before any deletion lane is dispatched; rerun by
each deletion lane on its rebased tree and attached to its PR description):**

1. `dead-code-audit` skill over `backend/app` and `backend/scripts`, with the engine path active
   (`engine.pipeline_backend = engine`), separating **dead**, **test-only** and
   **over-exported**. Guards it must apply: Celery task names referenced only by string
   (`core/celery*.py` routes and beat), `__all__` re-exports, import aliases, settings read by
   key, compose/`opentr.sh` references, frontend settings that call backend keys.
2. `rg` confirmation per symbol, recorded as `symbol | defining file | references (prod) |
   references (tests) | verdict`.
3. `env-audit` skill for env vars that become unread (expected: `GPU_CONCURRENT_REQUESTS`,
   `WHISPER_COMPUTE_TYPE`, `DIAR_NATIVE_*`, `GPU_SCALE_*` semantics, `REDACTION_DEVICE`,
   `REDACTION_MIN_FREE_VRAM_GB`, `REDACTION_GPU_DEVICE_ID`, hybrid-mode knobs), `.env.example`
   tiers updated in the same lane.
4. Frontend: `npm run check:i18n` (its `check-i18n-unused` half) for keys of removed settings
   (hybrid mode, diarization backend pickers, v3/v4 left to LE-E); remove from all 12 locales.
5. Tests: every test that only exercises deleted code is deleted **with** its allowlist line;
   `python3 scripts/audit-tests.py backend/tests` → `stale_allowlist_entries 0`. Test-id set
   diff before/after equals exactly the deleted ids ([TS §4] invariant).
6. After the deletion commit, rerun step 1: **no new dead symbols** (orphans the deletion created
   are removed in the same lane).

**Candidate map (expected verdict → lane):**

| Area | Files (candidates) | Lane |
|---|---|---|
| In-process diarization | `transcription/{diarizer,diarizer_native,diar_sidecar_status,diarization_runs?,native_provision}.py`, `transcription/engine/diarization_overlap.py`, `transcription/engine/backends/diarizers/`, `services/diarization/local_provider.py`, `services/speaker_analysis_models.py`, `services/native_embedding_client.py`, the in-process half of `speaker_embedding_service.py` (v3/v4 half → LE-E), `utils/diarization_metrics.py` → move to tests/dev if only scorers use it, `pyannote.audio` pins | L3-D1 |
| In-process ASR | `transcription/{transcriber,audio,config,cuda_health,vram_budget,host_memory_admission,model_manager,pipeline,errors?,reprocess?,crisperwhisper_normalize?}.py` (CrisperWhisper normalisation stays wherever L2-B's engine variant needs it: verify), `transcription/engine/*` except what the thin client imports (`job.py` dataclasses if still the seam type), `services/asr/{local_provider,model_discovery}.py`, `tasks/transcription/{cpu_task,core (GPU body),pipelines (GPU parts),audio_processor (WAV conversion)}.py`, `tasks/transcription/preprocess.py` WAV/scratch half, `utils/scratch_volume.py` engine namespace, `utils/{hardware_detection,gpu_stats,vram_profiler}.py`, `tasks/migration_pipeline.py` CUDA cleanup, `core/celery_worker_lifecycle.py` torch branches, gpu-split stages and `docker-compose.gpu-split.yml`, `docker-compose.blackwell.yml` (pending D23), `app/scripts/{gpu_stage_vram_probe,whisper_batch_diag}.py`, `backend/scripts/{blackwell_patches,phase3_acoustic_probe}.py` | L3-D2 |
| `rediarize_task.py` | post-stage diarization for pyannote.ai (cloud, **keep**), `asr_config` and the CPU path (both become engine `external` or engine jobs): keep the cloud branch, delete the rest | L3-D1 (verify) |
| diar-native | `docker-compose.diar-native*.yml`, `opentr.sh` diar-native flags and model dir resolution, Dockerfile diar-server stages, `test_diar_native_*` (contract tests already retargeted at L1-F stay as engine compat tests if the compat routes stay; else deleted), `test_diar_native_lite_image_pairing.py`, `test_opentranscribe_lite_diar_native_image.py` | L3-E |
| Export toolchain and torch guards | `test_export_toolchain_in_shipped_images.py`, `test_lite_export_requirements_declared.py`, `test_requirements_lite_torch_guard.py` (inverted into the no-torch gate), `test_no_module_level_torch_import.py` and `test_celery_lazy_torch.py` (superseded by the gate), `test_opentr_torch_device_dead_export.py`, `backend/tests/onnx/` (fbank/numeric parity of diar-native exports) | L3-J (export) / L3-E (onnx) |
| Named doomed tests ([TS §2], [M §9]) | `integration/test_diarizer_lifecycle.py`, `test_diarization_perf_gates.py`, `test_speaker_embedding_cpu.py`, `test_native_embedding_equivalence.py` + their allowlist lines (6 lines incl. 3 failure-masking) | L3-D1 |
| Transcription tests | `tests/transcription/test_transcriber_*`, `test_vram_budget.py`, `test_host_memory_admission.py`, `test_concurrent_requests_resolution.py`, `test_cuda_health.py`, `test_gpu_split_completion.py`, `test_engine_stages_async_diarization_join.py`, `unit/test_engine_audio_loader_scaled_read.py`, `test_preprocess_engine_wav_link.py`, `integration/test_transcriber_no_speech_real_model.py`, `test_worker_shutdown_vram.py` | L3-D2 |
| **Must survive** (verify, do not delete) | `test_transcription_stage_wire.py`, `test_user_cancel_cooperative.py` (retargeted at the thin task), `test_billiard_shutdown_is_not_acked.py`, `test_task_routes_complete.py`, `test_pipeline_execution_matrix.py` (rewritten for engine cells), `test_audio_processor_error_messages.py` (messages now mapped from engine errors), `test_audio_stream_choice.py`, `test_boundary_regression.py` if `boundary_resolver` is still the oracle for L2-D | — |

**Docs in the same lanes:** `backend/app/transcription/CLAUDE.md` (deleted or reduced to the thin
client), `backend/app/tasks/CLAUDE.md`, `tasks/transcription/CLAUDE.md`,
`services/diarization/CLAUDE.md`, `services/asr/CLAUDE.md`, root `CLAUDE.md` (gpu-split,
`--gpu-scale` wording, `--with-engine`), `scripts/notes/*`, docs-site operations pages.

---

## 15. Deletion and gate lanes

### 15.1 L3-D1: #572 diarization deletion

- **Scope:** [M §9 L3-D1] plus §14's L3-D1 rows. `pyannote.audio` removed from `requirements.txt`
  and `requirements-lite.txt`; `pyannote.metrics` to `requirements-dev.txt` (scorers and tests
  only); the in-process embedding backend; the diar-native **client fallback logic**.
- **Tests:** a "no PyAnnote reachable" test: an AST/import scan of `backend/app` finds no
  `pyannote.audio` import, and for each shape's compose config no service runs the in-process
  diarizer (red first on today's tree). Named test deletions with their allowlist lines.
- **Commits:** `refactor(transcription): delete the in-process diarizer`, `refactor(speakers): delete the in-process embedding backend`,
  `build(backend): drop pyannote.audio from the runtime requirements`, `test(transcription): delete tests of the removed diarizer`.
- **Acceptance:** audit clean; `audit-tests` clean; `deptry` clean. **Metric moved:** image size
  and worker RSS (in-process diarization was +4.0 GB host RSS, [A §2]). sonnet / high.

### 15.2 L3-D2: ASR and preprocess-WAV deletion

- **Scope:** [M §9 L3-D2] minus the stale D21 clause, plus §14's L3-D2 rows. CrisperWhisper stays
  selectable through L2-B's engine variant (checked before deleting `crisperwhisper_normalize.py`).
- **Tests:** CrisperWhisper still offered on a self-hosted profile (catalog test); the search
  `local` adapter tests green (G3 row); the stage-wire, cancel, routing and execution-matrix tests
  pass against the engine path; deletion test-id diff equals the deleted ids.
- **Commits:** one per concern (`refactor(transcription): delete the in-process Whisper transcriber`,
  `refactor(transcription): delete host VRAM and RAM admission`, `refactor(tasks): delete WAV staging from preprocess`,
  `refactor(compose): retire gpu-split`, `test(transcription): delete tests of the removed ASR path`).
- **Metric moved:** image size, worker cold start (`python -X importtime -c 'import app.main'`
  in the image), worker RSS. sonnet / high.

### 15.3 L3-E: diar-native retirement

As [M §9 L3-E]: `validation/` corpora and baselines into `engine/validation/`, sidecar overlays and
Dockerfile stages removed, archive notice in the diar-native repo **only with owner approval**
(a GitHub write, outside this plan's lanes). Acceptance: `rg -n 'diar-native|diar_native'` finds
only the changelog and the engine's compat-route docs. sonnet / low.

### 15.4 L3-J: requirements, images and the no-torch gate

**Read first:** `backend/CLAUDE.md` (requirements table, deptry, pins are load-bearing, mypy hook
parity), `backend/deptry.toml`, every `backend/Dockerfile*`, `scripts/check-image-hygiene.sh`
(the pattern to copy: `docker create` + `docker export`, never runs the image, exit 0/1/2),
`scripts/release/CLAUDE.md` (`scan` stage), `test_runtime_images_ship_no_pip.py`,
`test_scan_stage_image_hygiene.py`.

**Changes:**
1. Requirements: remove every package of §2's list from `requirements.txt`, `requirements-lite.txt`,
   `requirements-ci.txt` (drop the PyTorch CPU index), `requirements-test.txt`; delete
   `requirements-nodeps.txt` and both Dockerfiles' second install step; `onnxruntime-gpu` →
   `onnxruntime`; `fastembed` pinned (L3-F/G); `deptry` config updated with a reason per change;
   mypy hook `additional_dependencies` kept in parity (`test_precommit_mypy_env_parity.py`).
2. Dockerfiles: no CUDA base, no torch layers, no export toolchain; `Dockerfile.blackwell` and
   `Dockerfile.lite` per D23 (default recommendation: delete `Dockerfile.blackwell`; keep
   `Dockerfile.lite` only if `requirements-lite.txt` still differs materially, else alias the lite
   repository to the same image and say so in the release notes).
3. **Gate, three layers:**
   - `scripts/check-no-torch-image.sh <image>…` (new, header, `--help`, exit 0 clean / 1 found /
     2 could not check, never a pass on 2): exports the filesystem like `check-image-hygiene.sh`
     and fails on any `site-packages/{torch,torchaudio,torchcodec,pyannote/audio,whisperx,faster_whisper,gliner,sentence_transformers}`
     directory, any `*.dist-info` of those names, and any `libtorch*`, `libc10*`, `libcudnn*`,
     `libcublas*` file in a **Python** image. The engine images are checked for `libtorch*` only
     (they legitimately carry CUDA libs).
   - `backend/tests/unit/test_no_torch.py` (fast suite, no Docker): (a) no requirements file that
     feeds an image (derived by parsing every `COPY requirements*` in `backend/Dockerfile*`, not
     hard-coded) declares a forbidden package; (b) an AST scan of `backend/app` and
     `backend/scripts` finds no import of a forbidden module, top level or lazy; (c)
     `check-no-torch-image.sh` driven with a fake `docker` (pattern of `test_image_hygiene.py`)
     exits 1 on a planted `torch/` and 2 on an absent image. Red first: all three fail on today's
     tree.
   - Release and sweep: `scripts/release.sh`'s `scan` stage runs `check-no-torch-image.sh` on
     every built image (next to image hygiene and Trivy); `test_scan_stage_image_hygiene.py`
     extended so the stage cannot drop it.
4. Image size: `docker image ls` sizes of every image before/after recorded by the coordinator in
   S3b (`docs/benchmark-results/v080/w3/images.md`) against the G0 B6 baseline.

**Commits:** `build(backend): remove torch and the in-process model stack from the requirements`,
`build(docker): build the backend images without torch or CUDA`, `test(backend): fail on any torch in a requirements file or import`,
`feat(release): fail the scan stage on an image that carries torch`.

**Acceptance:** the three gate layers green on the merged tree; `deptry`, mypy hook parity and
`check-requirements-resolve` green; `scripts/check-dependency-parity.sh` green after rebuild
(S3b). **Metrics moved (headline of D21):** backend and lite image size, backend/worker cold
start, CI `backend-tests` job time (no torch download). sonnet / high.

---

## 16. Merge order, sweeps and gate G3

### 16.1 Merge order (coordinator, `--no-ff`, one migration lane at a time, one UI lane at a time)

Cross-plan prerequisites: TS-A1/TS-A2 merged (allowlist); L1196-P1 merged (it is); SE-B merged
or amended (L3-F); SE-C merged (download-models); L2-F, L2-D, L1-E, L2-H merged (Wave 2).

**Batch 3a:** 1. L3-H1 → (X3 runs) 2. L3-I2 3. L3-G 4. L3-F 5. L3-H2 6. L3-I1 (proto after
L3-H2 to serialise `engine.proto`) 7. L3-H3 8. L3-A1 9. L3-A2 10. L3-A3 11. L3-B 12. **L3-C last**
(it bumps `REDACTION_MODEL_VERSION` after the detector change, so one bump covers both). Proto
edits (L3-H2, L3-I1, L3-A1) merge serially and regenerate the stubs each time.

**S3a, then M3.**

**Batch 3b:** 13. L3-D1 14. L3-D2 15. L3-E 16. L3-J. Wave E's LE-E merges after L3-D1 (it
depends on it) and before L3-J if it touches requirements. Each deletion lane rebases on the
previous and re-runs the dead-code audit (§14 step 6).

### 16.2 Sweep S3a (once, on the merged batch-3a tree)

```bash
cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/release-v0.8.0
scripts/safe-precommit.sh run --all-files
scripts/safe-precommit.sh run --all-files --hook-stage pre-push
(cd engine && CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/w3 \
  OT_TEST_MODELS_DIR=<models volume>/d21-onnx \
  cargo fmt --all -- --check && cargo clippy --workspace --all-targets -- -D warnings \
  && cargo test --workspace --locked && cargo deny check)
./opentr.sh start dev --fresh w3 --gpu-device 1 --no-bindmount --with-mock-asr
./scripts/run-integration-tests.sh          # full backend gate incl. FIPS re-run, integration, gpu-marked
./scripts/e2e/run-e2e.sh                    # once
(cd frontend && npm run check && npm run build && npm run test && npm run check:i18n)
python3 scripts/audit-tests.py backend/tests
```

Plus the pending-wave items of each lane (§5–§12), the browser check for L3-A3 on `DISPLAY=:11`,
and `./opentr.sh stop --fresh w3`. Builds happen once; every check reuses that stack.

### 16.3 Sweep S3b (once, on the merged batch-3b tree)

The S3a commands, plus: `./opentr.sh start prod --build` on a fresh project (builds the images
once), `scripts/check-no-torch-image.sh` and `scripts/check-image-hygiene.sh` on every built image,
`scripts/check-dependency-parity.sh`, the release `scan` stage dry run
(`./scripts/release.sh explain scan`, then its documented dry-run form), image sizes and cold
start (B6 method), and the re-run of any M3 row a deletion could affect (P1 Tier S default family
and P6 `external`, which prove the deletions removed nothing the engine path used).

### 16.4 Gate G3 (all on the merged `release/v0.8.0`)

| # | Criterion | Evidence |
|---|---|---|
| 1 | Full AMI + ICSI pass meets G2 per family at scale; Karpathy row recorded | M3 P1–P4 |
| 2 | Engine is the default in dev, prod, lite-CPU and multi-GPU | M3 P5; L3-C tests |
| 3 | No PyAnnote, whisperx or in-process diarizer reachable (#572 exit) | L3-D1 test; S3b |
| 4 | Cloud ASR and BYO keep diarization through `external` | M3 P6 (re-run in S3b) |
| 5 | H2D ≤ 121 MB per audio hour on every landed device path | M3 P7 |
| 6 | Search `local` adapter tests green after L3-D2 (now on `fastembed`) | S3b |
| 7 | Media redaction: silence/tone inside every range, original energy outside, one audio + one video fixture; derivative video `streamhash` equals its source's | `test_media_delivery_redacted.py` in S3a |
| 8 | **D21: no `torch` in any image**, by `test_no_torch.py` (fast suite) and `check-no-torch-image.sh` on every built image | S3b |
| 9 | **D21 numerical parity** of every port on the committed goldens (`d21.*`) | S3a (cargo + pytest) |
| 10 | Image size and cold start recorded against G0 B6 for every image | S3b `images.md` |
| 11 | `REDACTION_MODEL_VERSION` bumped in L3-C's flip commit; cached spans re-detect | L3-C test; S3a |
| 12 | Phase-1 copy conditional in 12 locales; browser check both themes | L3-A3; S3a |
| 13 | Dead-code audit clean after the last deletion; `audit-tests` stale entries 0; #779's Rust-doomed lines gone | S3b |
| 14 | Redaction detectors keep the three outcomes against an engine outage | L3-H3 tests |

Green → tag the wave (annotated tag per the release rules, by the coordinator). #572 can be
closed with the §15 comment updated per §17 V-1.

### 16.5 Metrics this wave moves (recorded in `docs/benchmark-results/v080/w3/`)

| Metric | Lanes | Where measured |
|---|---|---|
| Backend / lite / engine image size | L3-D1, L3-D2, L3-J, L3-C | S3b, vs G0 B6 |
| Stack and worker cold start (`/health/ready`, `importtime`) | L3-C, L3-D*, L3-J, L3-H3, L3-G | S3b |
| Host RSS: API process, redaction worker, CPU worker | L3-H3, L3-G, L3-F, L3-I1, L3-D1 | S3a/S3b |
| VRAM freed on the redaction/worker card | L3-H3, L3-C | S3a (`nvidia-smi` per container) |
| Throughput: text detectors (segments/s), rerank p95, render RT, ladder RTF | L3-H2, L3-G, L3-A1, L3-C | S3a, M3 |
| Stage seconds: `finalize`, `speaker_assignment` | L3-B | M3 |
| CI `backend-tests` wall time | L3-J | first CI run after merge |

---

## 17. Deviations, stale texts and open owner questions

### 17.1 Deviations from the master plan and the other plans

| # | What | Why | Action for the coordinator |
|---|---|---|---|
| V-1 | D21 ruling applied: torch leaves every image | Owner ruling 2026-12-04 | Fix stale texts: [M §11] D21 **table row** ("keep `torch+cpu`"), [M §9] L3-D2 scope ("torch slimming per ruling D21 (non-hot-path torch users stay)"), [M §10] #572 row, [M §15] #572 comment, [M §8.2] G3 (add rows 8–10 of §16.4); `test_requirements_lite_torch_guard.py`'s docstring premise disappears with the test |
| V-2 | Wave 3 has **16 lanes** (L3-A split into A1–A3; new L3-F, G, H1, H2, H3, I1, I2, J), not 6 | D21 and the size of #1196 p2 | Update [M §9] lane count (65 → 75) and the per-wave count |
| V-3 | The search `local` adapter is `fastembed`, not `SentenceTransformer(backend="onnx")` | D21; [SE §2.3] already names fastembed as the torch-free alternative | Amend SE-B's brief if it has not started; else L3-F does the swap |
| V-4 | Redaction models run on CPU in the engine; no redaction GPU | One CUDA owner per card ([M §3.11.3] point 4); D21 prefers `ort` in the engine | Remove the redaction-on-GPU sentences from the search plan's VRAM table ([SE §4] "with redaction about 1.3 GB") |
| V-5 | The masked derivative is rendered from the playback rendition when one exists | Users play the rendition; [M §7] did not say | Add one line to [M §7] |
| V-6 | Gender for stand-alone runs goes through `Embed` (`request_gender`) | D9 keeps gender in the engine; the Python copy is torch | Add the field to [M §4.5] `Embed` |
| V-7 | L3-C effort sonnet / **high** (master: medium) | It also strips every Python GPU reservation | — |
| V-8 | Wave 3 runs **two** sweeps (3a, 3b) | Deletions depend on G3 accuracy ([M §9]) | — |
| V-9 | The chat reranker is a torch user D21 did not name | Found by the inventory (§2) | Owner informed; ported in L3-G |

### 17.2 Open owner questions (recommendation in bold; the briefs use it unless ruled otherwise)

| # | Question | Recommendation | Trade-off |
|---|---|---|---|
| **D22** | Where do our ONNX exports live? | **The project's Hugging Face organisation, one repo per model, pinned by revision + sha256, provisioned like D2** (upstream ONNX exports are used instead wherever they pass the fp32 parity bar) | Hosting needs an org and licence notices (all four models Apache-2.0, verified per card in L3-H1); exporting at install time would put torch back on the operator's machine |
| **D23** | With no torch or CUDA in the backend, consolidate `Dockerfile.blackwell` and `Dockerfile.lite`? | **Delete `Dockerfile.blackwell`; keep one backend image and publish `opentranscribe-backend-lite` as the same image for v0.8.0 with a deprecation note; GPU capability now lives in `opentranscribe-engine`** | Changes published repository semantics (#680); users pinned to `-lite` keep working |
| **D24** | Text detectors in the engine make redaction depend on the engine | **Accept**: the engine is already required for transcription; outage semantics stay fail-closed per [RED] | The alternative, Python `onnxruntime`, has no torch-free GLiNER and duplicates ORT |
| **X-1** | `requirements-eval*.txt` keeps `sentence-transformers` (dev-only eval judge, not in an image) | **Allow** as a recorded exception: "no torch in any image" holds; the gate checks images and image-feeding requirements | Porting the judge too is possible later with `fastembed` |

### 17.3 Risks added by this wave

| Risk | Mitigation | Trigger |
|---|---|---|
| gline-rs `ort` pin conflicts with the workspace | Upstream bump PR + pinned fork under L1-J's rule | `cargo tree -i ort` shows two versions |
| ONNX GLiNER differs from Presidio's torch path on long segments | Chunking mirrored from the Presidio source; 300-segment golden incl. 400-word texts | Golden red |
| CPU text inference slower than today's GPU redaction on large libraries | Measured in M3 P8; engine `[text] threads` per profile; int8 only if parity passes | Scan time per hour of transcript > 2× today |
| A deletion removes something the engine path still imports | §14 audit with the engine path active; S3b re-runs P1/P6 | S3b red |
| `fastembed` downloads at runtime (offline installs) | Offline-load test; pre-fetch in `download-models.sh` | Offline test red |

## 18. Standards applied in Wave 3 and how each is checked

| Standard | Lanes | Check |
|---|---|---|
| Rust gates (fmt, clippy `-D warnings`, doc, test `--locked`, deny; one `ort`) | L3-H2, L3-A1, L3-I1 | engine hooks; S3a cargo leg; `cargo tree -i ort` |
| Python rules (ruff, mypy, bandit; split by concern; ≤ ~300 lines) | all Python lanes | `scripts/safe-precommit.sh run --files`; both tiers in sweeps |
| API rules (thin handlers; 202 + `Retry-After`; contract from code) | L3-A2 | `generate-openapi.py --check`, `check:api-types` |
| Database rules | none: no new table (L3-A2 reuses the derived cache; settings are key-value) | review question |
| Svelte, i18n 12 locales, light/dark, browser check | L3-A3 | `npm run check`, `build`, `check:i18n`; `DISPLAY=:11` in S3a |
| Shell (`check-no-torch-image.sh`, `opentr.sh`) | L3-J, L3-C, L3-H3 | shellcheck hook; `--help`; fake-docker tests |
| Docker (multi-stage, slim, non-root, Trivy, hygiene, no torch) | L3-C, L3-J | `scan` stage; S3b |
| Docs before hand-rolling | all | `Docs:` trailers citing §0 sources; custom code justified (mask envelope, Presidio remote recognizer) |
| Tests that can fail; goldens from the replaced code | all | red-first notes in each commit; `audit-tests` |
| Fix, never silence; doomed tests deleted with allowlist lines | L3-D*, L3-G, L3-I1, L3-H3 | `audit-tests` stale 0 |
| GPU safety (never GPU 0; never kill) | M3, S3a, S3b | [W0 §8.1] preconditions |
| Where files live; cleanup pass per lane | all | `git worktree list`; tool venv and cargo targets deleted |

**Cleanup at the end of each lane and of the wave:** remove the lane worktree and its cargo target
dir, the `.claude/tmp/model-export-venv`, any `ot-redcheck.*` trees; `git worktree list` shows only
the main checkout, the release worktree and live lanes; report the pass in one line.
