# v0.8.0 optimization, Wave 2: batch ASR and the full end-to-end pipeline

- **Date:** 2026-12-05.
- **Parent plan:** `docs/design/v080_optimization_plan.md` (**[MP §n]**). Its §11 rulings are
  binding (D1–D4, D6a, D8, D14–D21). Lane IDs and gate G2 are defined in its §9 and §8.2.
- **Other sources, cited by tag:** `v080_cleanroom_engine_design.md` **[CR §n]**,
  `v080_engine_plan_reconciliation.md` **[RC §n]**, `v080_rust_whisper_survey.md` **[WS §n]**,
  `v080_research_native_stt_stack.md` **[R §n]**, `v080_backend_hot_path_audit.md` **[A §n]**,
  `v080_opt_wave0_baseline_and_gates_plan.md` **[W0 §n]**, `v080_byo_asr_and_fixes_plan.md`
  **[BYO]**.
- **Status:** executable briefs. Each lane section is meant to be handed to a fresh agent, which
  needs only this file, the files it names and the Wave 0 results it lists.
- **Scope.** Parakeet through scriptrs; Whisper through the CTranslate2 bridge (the fallback and
  parity reference, D14); language-ID routing; the lightweight tier; word timestamps for every
  engine; the licence-aware model catalog with the hosted / self-hosted profile and
  "Recommended" picks (D4, D15); the job service, the Python thin client and the OpenAI facade
  that make the pipeline run end to end.
- **Out of scope.** Track WN (`ot-whisper`, lanes LN-B..LN-E) is planned separately. This plan
  only fixes the interfaces Wave 2 must give it (§2.6). Live (Wave 4), the assembly cutover and
  Python deletion (Wave 3) and the speaker-embedding cutover (Wave E) are not here.
- **Wave 1 plan.** `v080_opt_wave1_plan.md` (**[W1 §n]**) was written in parallel. This plan
  follows its interfaces (§2.1), its deviations V1–V19 where they touch Wave 2, and its
  "Carried into the Wave 2 plan" list ([W1 §22]; §2.7 here). The native Whisper plan is
  `v080_opt_wn_native_whisper_plan.md` (**[WN §n]**).

Facts re-verified for this plan (2026-12-05), beyond the inputs:

| Claim | Check | Result |
|---|---|---|
| The local model catalog lives in `services/asr/catalog.py` [MP §9 L2-H] | `backend/app/core/local_whisper_catalog.py`; `services/asr/CLAUDE.md` | **No.** `core/local_whisper_catalog.py` (#1246, stdlib only) is the ONE list of local models (13 ids, CrisperWhisper included). `services/asr/catalog.py` reads it through `provider_model_dicts()`. A download flow already exists: `api/endpoints/local_models.py`, `services/local_models/`, `tasks/local_model_download.py`, `LocalModelLibrary.svelte` |
| A "deployment profile" setting must be added [MP §11 D4] | `backend/app/core/config.py:208`, `core/capabilities.py:392`, `frontend/src/lib/edition.ts` | `DEPLOYMENT_EDITION` (`community` / `cloud`) already exists on both sides. Wave 2 reuses it |
| scriptrs takes work per window | `scriptrs/src/scheduler.rs:463-482` at `859cea0` (0.5.1) | `submit(audio: impl Into<Arc<[f32]>>)` takes the **whole request** as host f32. A 4.7 h file is 1.09 GB. Slicing is therefore required by the 300 MB RSS gate, not only by fairness |
| scriptrs VAD and language are per request [MP §3.6] | `scheduler.rs:270-330`, `config.rs:9`, `long_form.rs:70-96` | **No.** `into_scheduler_with_config(config, scheduler)` fixes `LongFormConfig` (mode, language) for every request of that scheduler |
| scriptrs exposes a Silero scan | `scriptrs/src/long_form/vad.rs:23` | `pub(crate)`. Not usable from outside at 0.5.1 (upstream proposal U8, [W1 §15.5]) |
| scriptrs runs on CPU on Linux | `scriptrs/Cargo.toml:22-32`, `src/backend.rs` | No. Linux needs the `cuda` feature. The default feature `online` enables Hub downloads and must be off |
| `ct2rs::Whisper` gives batched encode / generate / align | docs.rs `ct2rs` 0.11.4, `ct2rs-sys` 0.11.5 | The high-level `ct2rs::Whisper` takes samples of one request. The batched calls are in **`ct2rs-sys`**: `Whisper::encode(&StorageView, to_cpu) -> StorageView<'static>`, `generate(features, prompts, &WhisperOptions)`, `detect_language(features)`, `align(encoder_output, start_sequence, text_tokens, num_frames, median_filter_width)` |
| faster-whisper's batched pipeline windows are plain VAD regions | faster-whisper 1.2.1 `transcribe.py:254-470`, `vad.py:51,220`, `assets/silero_vad_v6.onnx` | Silero **v6**, `get_speech_timestamps` with `max_speech_duration_s = 30`, then `collect_chunks` **concatenates** speech spans into windows of ≤ 30 s, and `restore_speech_timestamps` maps times back |
| v0.7.0 word times are faster-whisper's | `backend/app/transcription/transcriber.py:35,133,181` | No. `_collect_segments` clamps, `_validate_word_timestamps` enforces order and caps, and `_interpolate_low_confidence_words` rewrites words with probability < 0.3. The baseline contains these steps |
| Post-processing is dedup + assignment + smoothing [MP §9 L2-D] | `backend/app/utils/segment_dedup.py:570`, `utils/segment_postprocess.py` | `clean_segments` first runs **NLTK punkt sentence splitting** (`split_sentences_nltk`, `:393`). Boundary smoothing runs later, at save time, inside `finalize_segments` with a DB-read config |
| The BYO golden fixture exists [MP §9 L2-G] | `rg openai_verbose_json_words backend/` | Missing. `backend/tests/fixtures/asr/` does not exist; the BYO lanes merged with inline fixtures |
| Host tools for Rust lanes | `which cargo cmake nvcc` | cargo 1.100, cmake and the CUDA toolkit are present, so lanes can compile every feature. No lane runs a GPU |

---

## 0. Rules for every Wave 2 lane

1. **Worktree, branch, target dir.** `git worktree add .claude/worktrees/<lane> -b
   v080/<lane>-<slug> release/v0.8.0`. Rust lanes use
   `CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/<lane>`. Remove both
   when the lane merges (`git worktree remove`, `git worktree prune`). Never run
   `pre-commit install` from a worktree (root `CLAUDE.md`).
2. **Light checks only.** Unit and contract tests for the touched code, with each new test
   **watched failing first**; hooks on touched files through
   `scripts/safe-precommit.sh run --files <paths>`. **No stack, GPU, compose, integration, e2e or
   full-suite run in a lane.** Rust lanes may *compile* CUDA and CT2 features; they never open a
   device. Anything that needs a GPU or the stack is listed as **[M2]** and is run by the
   coordinator in §18.
3. **Docs before code.** Each brief lists the pages and sources to read. Cite them in a `Docs:`
   commit trailer. Custom code is justified against the library it does not use.
4. **Commits.** One per concern, conventional, ONE scope, no commas. Never `--no-verify`.
5. **GPU rules (root `CLAUDE.md`).** GPU 0 is never named or used. Nothing kills a process. GPU 2
   is used only in M2 and only when `nvidia-smi` shows it idle.
6. **Fixtures and models.** No weights are committed. Fixtures are small JSON or ≤ 30 s audio
   under an open licence (AMI/ICSI CC BY 4.0 with the citation of `/mnt/nas/datasets/speech/README.md`;
   Common Voice CC0). The Karpathy set is an acceptance fixture only, never a tuning input [W0 §8.3].
   A lane that needs a recorded model output uses the recorder script its brief names, on **CPU
   only**, offline (`HF_HUB_OFFLINE=1`, `CUDA_VISIBLE_DEVICES=`), on at most three clips of ≤ 30 s.
   If the model is not in the local cache the lane does not download it: it lists the recording
   as "pending coordinator" and continues on synthetic fixtures.
7. **Rust standards (`rules/rust.md`, [MP §13]).** fmt, clippy `-D warnings`, `missing_docs`,
   `cargo test --locked`, `cargo deny`. No `unwrap` outside tests. `forbid(unsafe_code)` in every
   Wave 2 crate except the FFI and GPU modules named in the briefs, each `unsafe` block with a
   `// SAFETY:` comment. Every queue and channel is bounded. Blocking upstream calls never run on
   a tokio worker.
8. **Where outputs go.** Summaries under `docs/benchmark-results/v080/wave2/` (< 5 MB). Raw
   hypotheses and run logs in the main checkout's git-ignored `benchmark/results/v080/`. Scratch
   in `<worktree>/.claude/tmp/`, deleted at lane end.
9. **No Alembic revision is planned in Wave 2.** A lane that finds it needs one stops and reports;
   migrations merge serially [MP §14.1].
10. **Wave 0 results are inputs, not guesses.** Every number marked *provisional* below is
    replaced by the value in `docs/benchmark-results/v080/go-no-go.md` and
    `docs/benchmark-corpus/parity_thresholds.json` before the lane codes against it. A lane whose
    spike row is missing or red stops and reports.

---

## 1. Lane overview and order

| Lane | What | Can start | Blocks | Model / effort |
|---|---|---|---|---|
| **L2-0** | ASR foundation: the Wave 2 crate scaffold, `ot-engine-asr` traits and types, `ot-engine-vad`, the model descriptor reader, the hypothesis example | G1 merged | every Rust lane (scaffold); L2-A, L2-B, L2-E, L2-K, L2-I | opus / high |
| L2-C | GPU executor and VRAM governor, model registry, residency and evict policy, per-model dynamic batchers | G1 merged; S5, S7, S14 | L2-A/B wiring, L2-E | opus / high |
| L2-D | Post-processing port (`ot-engine-assemble`) with Python as the golden oracle | G1 merged | L2-E | sonnet / high |
| L2-H | #366 P1–P4: one local ASR catalog for both families, engine model descriptors generated from it, per-file override, the engine picker | G1 merged (BYO-B/C are merged) | L2-L, L2-I, L2-K strings | sonnet / medium |
| L2-F | Python thin client, `engine_job`, preprocess-lite, `engine.pipeline_backend`, cloud/BYO → `external`, waveform, `Jobs.Forget` | G1 merged (contract only) | M2 | sonnet / high |
| L2-N | Measurement harness for G2 (bench through the engine, metrics scrape, fairness, cancel and RSS probes) | G1 merged | M2 | sonnet / medium |
| L2-A | Parakeet path (scriptrs adapter, slices, words, calibration) | L2-0; S2 | L2-E, L2-J | sonnet / high |
| L2-B | Whisper path on the CT2 bridge, the shared word-assembly module, CrisperWhisper variant | L2-0; S3 | L2-K, L2-I, L2-E, LN-C | opus / high |
| L2-K | Language-ID routing | L2-B; S9 | L2-E | sonnet / high |
| L2-I | Lightweight Whisper tier and the CPU int8 engine build | L2-B, L2-H; S9 | M2 light row | sonnet / medium |
| L2-L | Licence-aware catalog, deployment profile filter, "Recommended", restricted-model download | L2-H | L4-I, LN-D | sonnet / medium |
| L2-E | Job service: `Jobs.Submit` over the stage DAG, `external`, progress, cancel, reattach, `Forget` | L2-A or L2-B, L2-C, L2-D, L2-K, L1-E | L2-G, M2 | sonnet / high |
| L2-G | OpenAI-compatible facade | L2-E | — | sonnet / medium |
| L2-J | *Conditional:* Parakeet TDT-CTC 110M | S9 pass, L2-A | M2 light row | sonnet / high |
| L2-M | *Conditional:* device front end (`ot-dsp`) for Parakeet and speakrs | L1-G2b, S12, U3 and U4 upstream or in the forks | G3 H2D row | opus / high |
| **M2** | Coordinator measurement session = gate G2 | everything above merged | L2-R | coordinator |
| **L2-R** | G2 write-up, measured catalog notes, final calibration constants | M2 | Wave 3 | sonnet / high |

Six lanes start at once (L2-0, L2-C, L2-D, L2-H, L2-F, L2-N). L2-0's scaffold commit comes
first and the Rust lanes branch from it (§2.2); the files two lanes share are listed in §17.1.
L2-0 is small on purpose and merges first, so L2-A and L2-B run in parallel on fixed
interfaces.

```mermaid
flowchart LR
  L0["L2-0 foundation"] --> LA["L2-A Parakeet"] & LB["L2-B Whisper bridge"]
  LB --> LK["L2-K LID"] & LI["L2-I light tier"]
  LH["L2-H catalog"] --> LL["L2-L licences"] & LI
  LA --> LJ["L2-J 110M (cond.)"]
  LC["L2-C governor + batchers"] --> LE["L2-E job service"]
  LD["L2-D assemble"] --> LE
  LA & LB & LK --> LE
  LE --> LG["L2-G facade"]
  LF["L2-F thin client"] --> M2["M2 = G2"]
  LN["L2-N harness"] --> M2
  LE & LI & LL & LG --> M2 --> LR["L2-R write-up"]
  LM["L2-M device front end (cond.)"] -.-> G3["G3 H2D row"]
```

---

## 2. Shared interfaces (fixed here so lanes run in parallel)

L2-0 lands these exactly. A lane that needs a change proposes it to the coordinator; it does not
edit another lane's trait.

### 2.1 What Wave 2 consumes from Wave 1 (from [W1 §2], read 2026-12-05)

| From | Item | Used by |
|---|---|---|
| L1-A | `engine/` workspace and gates; exact pins in `[workspace.dependencies]`; the layering test; `engine/docker/Dockerfile` with **one** flavour, driver-only (the `-ct2` flavour is L2-B's, [W1 §3.4]) | all |
| L1-B | `engine.proto` with every v1 message declared; the **feature list** and `required_features` (an engine answers `FAILED_PRECONDITION` to an unknown feature); `backend/app/engine_client/{contract.py,mapping.py}` (`check_capacity`, `required_features`, `job_result_to_raw_inference`, `ResultAssembler`) | L2-E, L2-F, L2-G |
| L1-C | `ot-engine-core`: `JobCtx { id, file_ref, class, fairness, cancel, deadline, progress, meter }`, `Class`, `FairnessKey`, **`ClassQueue<T>`** (the one ordering implementation: class, backfill share, round-robin over `FairnessKey`, FIFO), `Admission` / `Permit`, the `Stage` trait and `StageName` enum (`vad`, `asr`, `assemble` are already in it), `EngineError`, the metrics of [W1 §2.5], `TransferMeter` | all Rust lanes |
| L1-D | `ot-engine-audio`: `PcmSpool` (one file per job, **s16 or f32 chosen per job**; `read_f32`, `read_s16`, `map_f32`), `SpoolReader` (follows the writer's watermark), three waveform resolutions, the decode error table | L2-0, L2-A, L2-B, L2-E |
| L1-E | `ot-engine-diar`: the runner that owns both speakrs models; `Embed`; `jobs/diar_only.rs` (`asr.family = EXTERNAL` with no transcript is already a diarization-only job, feature `jobs.diarize`) | L2-C (leases), L2-E, L2-F |
| L1-F | `docker-compose.engine.yml` (+ `-gpu`), `--with-engine`, the internal secret, `engine/models/manifest.toml` and `ot-engine models pull`, `verify` and `lock`, `BENCH_DIAR_ENGINE` | L2-A, L2-B, L2-F, L2-N, M2 |
| L1-G2a | `ot-engine-gpu`: `NvmlSampler`, `StaticLedger` behind the **`Governor` trait**, `DeviceBackend` / `FakeDevice`, `PinnedPool` (upload blocks are write-combined and write-only). L1-G2b (DevicePcm) is the held branch `v080/L1-G2b-device-pcm` | L2-C, L2-M |
| L1-G | `engine/kernels/`, `cosine_topk` | L2-M |
| L1-I / L1-J | The upstream ledger `engine/upstream/UPSTREAM_PRS.md` and [W1 §15]: **U1** scriptrs `CacheBudget` (both caches; fork by the start of Wave 2), **U3** speakrs device PCM, **U4** scriptrs device features (fork by the start of Wave 3), **U5** scheduler priority and fairness, **U7** per-window callback, **U8** public Silero scan; the pin checker; the fork | L2-A, L2-0, L2-J, L2-M |
| L1-K | `ot-engine-config`; a key lands with the code that reads it, so the ASR model tables, batching keys, `[lid]` and `[catalog]` are added by the Wave 2 lanes named below | L2-A, L2-B, L2-C, L2-K, L2-L |

### 2.2 Crates and files Wave 2 adds

```
engine/crates/
  ot-engine-vad/                 L2-0   Silero scan over PcmSpool blocks -> speech probabilities and regions (CPU)
  ot-engine-asr/                 L2-0   traits, types, options, model descriptors, calibration, word validation
    src/parakeet/                L2-A   (L2-J adds the 110M layout)
    src/whisper/                 L2-B   plan, features, prompt, words (shared), post, crisper, ct2 runtime, scheduler
    src/whisper/native.rs        LN-D   (track WN; not this wave)
    src/lid.rs, src/route.rs     L2-K
    examples/asr_file.rs         L2-0   one backend on one file -> ot-parity-hyp/v1 (used in sweep T2a)
  ot-engine-gpu/                 L2-C   evicting governor, registry, batcher, runner (frontend.rs: L2-M)
  ot-engine-assemble/            L2-D
  ot-engine-server/src/jobs/     L2-E
  ot-engine-server/src/openai/   L2-G
```

L1-A creates every Wave 1 crate up front so two lanes never race on the member list [W1 §2.1].
Wave 2 keeps that rule: **L2-0's first commit** adds `ot-engine-vad`, `ot-engine-asr` and
`ot-engine-assemble` as documented empty libraries, with their layering-test entries
(`ot-engine-asr` and `ot-engine-vad` depend on `ot-engine-core` and `ot-engine-audio`;
`ot-engine-asr` also on `ot-engine-gpu`, and on `ot-engine-vad`, because `WindowPlanner::push`
takes its `VadFrames`; `ot-engine-assemble` on nothing internal). L2-D and
every later lane branch from that commit.

**Cargo features added in Wave 2** (forwarded by `ot-engine-server`, next to those of [W1 §2.1]):

| Feature | Enables | Image |
|---|---|---|
| `parakeet` (implied by `cuda-rtx30` and `cuda`) | scriptrs with its `cuda` and `long-form` features | GPU images |
| `ct2` | CTranslate2 on CPU through `ct2rs-sys` | the lite image (with `cpu`) |
| `ct2-cuda` | CTranslate2 with CUDA and cuDNN | the `-ct2` GPU flavour only |
| `test-fakes` | fake backends, fake runtime, fake PCM | tests only |

```
engine/config/models.gen.json    L2-H   GENERATED from the Python catalog; drift-checked
engine/kernels/ (dsp area)       L2-M
engine/models/manifest.toml      L1-F's file; L2-A, L2-B, L2-I add one set per ASR model (hashes locked in T2a)
backend/app/core/local_asr_catalog.py        L2-H (renamed from local_whisper_catalog.py), L2-I, L2-L
backend/app/engine_client/                   L2-F
backend/app/tasks/transcription/engine_task.py   L2-F
scripts/generate-engine-model-catalog.py     L2-H
scripts/engine_fixtures/                     L2-B, L2-D (recorders and golden generators)
```

### 2.3 Core ASR types (`ot-engine-asr/src/lib.rs`)

Sketches. They fix ownership and direction; L2-0 may adjust names, not shape.

```rust
pub enum Family { Parakeet, Whisper }
pub enum Task { Transcribe, Translate }

/// One word. Times are seconds on the ORIGINAL file timeline, after calibration.
pub struct Word { pub text: String, pub start_s: f64, pub end_s: f64, pub probability: f32 }
pub struct Segment { pub text: String, pub start_s: f64, pub end_s: f64, pub words: Vec<Word>,
                     pub avg_logprob: Option<f32>, pub no_speech_prob: Option<f32> }

/// A model window. `spans` are sample ranges at 16 kHz on the original timeline.
/// Whisper windows hold several spans (faster-whisper concatenates speech); Parakeet slices hold one.
pub struct WindowSpec { pub index: u32, pub spans: Vec<Range<u64>> }

/// Bounded read access to a job's PCM behind the writer's watermark.
/// Implemented for L1-D's `SpoolReader` and by test fakes. Never hands out the whole file.
pub trait PcmRead: Send + Sync {
    fn watermark(&self) -> u64;                         // samples readable now; grows while decode runs
    fn is_complete(&self) -> bool;
    fn read_f32(&self, range: Range<u64>, out: &mut [f32]) -> Result<(), PcmError>;
    fn read_s16(&self, range: Range<u64>, out: &mut [i16]) -> Result<(), PcmError>;
}
pub enum PcmSource<'a> { Host(&'a dyn PcmRead), Device(DevicePcmView<'a>) }   // Device arm: D16

pub struct AsrCapabilities { pub family: Family, pub languages: LanguageSet, pub translate: bool,
    pub vocabulary_boost: bool, pub timestamp_grid_ms: u16, pub max_window_s: f32,
    pub cpu: bool, pub cuda: bool }

pub trait AsrBackend: Send + Sync {
    fn descriptor(&self) -> &ModelDescriptor;           // §2.5
    fn capabilities(&self) -> &AsrCapabilities;
    /// Turns newly final speech regions into windows. Pure, incremental, no GPU.
    fn planner(&self, opts: &AsrOptions) -> Box<dyn WindowPlanner>;
    /// Enqueues windows. Results arrive on `sink` in any order, tagged with `index`.
    /// Returns Err(Busy{retry_after}) instead of blocking when its queue is full.
    fn submit(&self, ctx: &JobCtx, pcm: PcmSource<'_>, windows: Vec<WindowSpec>,
              opts: &AsrOptions, sink: WindowSink) -> Result<(), AsrError>;
}
pub trait WindowPlanner: Send {
    fn push(&mut self, vad: &VadFrames, pcm_len: u64) -> Vec<WindowSpec>;   // windows now final
    fn finish(&mut self, pcm_len: u64) -> Vec<WindowSpec>;
}
pub struct WindowResult { pub index: u32, pub segments: Vec<Segment>, pub language: Option<LanguageScore>,
    pub mean_token_confidence: f32, pub stats: WindowStats }   // stats: queue, compute, h2d, d2h

pub trait LanguageIdentifier: Send + Sync {
    fn detect(&self, ctx: &JobCtx, pcm: PcmSource<'_>, probes: &[WindowSpec])
        -> Result<Vec<Vec<LanguageScore>>, AsrError>;   // per probe, descending probability
}

/// Every backend's output passes this before it leaves the crate ([MP §3.7]: words are mandatory).
pub fn validate_words(segments: &[Segment], audio_len_s: f64) -> Result<(), WordError>;
```

`AsrOptions` carries exactly the `JobRequest.asr` fields of [MP §4.2]: `language`, `task`,
`beam`, `batch_class_cap`, `vad { enabled, threshold, min_silence_ms, min_speech_ms,
speech_pad_ms }`, `hotwords`, `initial_prompt`, `hallucination_silence_threshold`,
`repetition_penalty`, `word_timestamps` (always true; a request with false is rejected).

### 2.4 The Whisper runtime seam (bridge now, native later)

```rust
// ot-engine-asr/src/whisper/runtime.rs  (L2-B defines; ct2.rs implements; LN-C may implement)
pub struct WhisperDims { pub n_mels: u16, pub n_frames: u16, pub multilingual: bool }
pub enum FeatureBatch<'a> { Host { data: &'a mut [f32], batch: usize }, Device(DeviceFeatures<'a>) }
pub struct Hypothesis { pub tokens: Vec<u32>, pub avg_logprob: f32, pub no_speech_prob: f32 }
/// CTranslate2's alignment shape: DTW path pairs plus per-text-token probabilities.
pub struct Alignment { pub pairs: Vec<(u32 /*token*/, u32 /*frame*/)>, pub text_token_probs: Vec<f32> }

pub trait WhisperRuntime: Send + Sync {
    type Encoded;                                        // stays on the device between calls
    fn dims(&self) -> WhisperDims;
    fn encode(&self, features: FeatureBatch<'_>) -> Result<Self::Encoded, AsrError>;
    fn detect_language(&self, enc: &Self::Encoded) -> Result<Vec<Vec<LanguageScore>>, AsrError>;
    fn generate(&self, enc: &Self::Encoded, prompts: &[Vec<u32>], opts: &DecodeOptions)
        -> Result<Vec<Hypothesis>, AsrError>;
    fn align(&self, enc: &Self::Encoded, sot: &[u32], text_tokens: &[Vec<u32>], num_frames: &[usize])
        -> Result<Vec<Alignment>, AsrError>;
}
```

`whisper/words.rs` takes `(tokenizer, text_tokens, &Alignment, window timing, options)` and
returns `Vec<Word>`. It never sees CTranslate2 types. That is the whole reason the module can be
written once.

### 2.5 Model descriptors and model pins: two files, two jobs

- **Pins** (repository, revision, every file's sha256 and size) stay in L1-F's
  `engine/models/manifest.toml`, one set per model, named by `engine_id`. Wave 2 lanes add the
  sets; the coordinator locks the hashes before the GPU leg of sweep T2a with
  `ot-engine models lock --set <engine_id>` [W1 §8.4, §16]. Until then `verify` fails closed.
- **Where the files are.** Catalog ASR models (Whisper CT2 dirs, Parakeet safetensors) are
  downloaded by the **existing** flow (`scripts/model_download/` at setup, the model library in
  the app) into the Hugging Face hub cache, as today. The engine mounts that cache **read-only**
  and loads `snapshots/<pinned revision>/`. `ot-engine models verify` checks the set in place;
  `ot-engine models pull` is not used for them. Whisper files are therefore not duplicated while
  the Python path still exists.
- **Descriptors** (what a model is) are generated from the Python catalog:
  `engine/config/models.gen.json`, schema `ot-engine-models/v1`, written by L2-H (JSON: the
  Python standard library writes it and `serde_json` reads it, so no serialiser is hand-written).
  It is read by L2-0's `ot-engine-asr/src/descriptors.rs` (`deny_unknown_fields`, embedded with
  `include_str!`). L2-0 commits a three-model fixture of the same schema under
  `ot-engine-asr/tests/fixtures/models.min.json`.
- **One drift test** (L2-H) fails when the catalog's `repo_id` and `revision` differ from the
  manifest set of the same `engine_id`.
- VRAM figures are **not** in either file. The governor's reservation is the profile's
  `[models.<id>.vram]` table, which L1-K's budget check sums [W1 §2.4]. The UI's VRAM hint stays
  a catalog field.

| Descriptor field | Meaning |
|---|---|
| `engine_id` | the key used in profiles and in the manifest, e.g. `whisper-large-v3-turbo` |
| `catalog_id` | what the DB and the UI store, unchanged from v0.7.0 (`large-v3-turbo`) |
| `repo_id` | the Hub repository, to find the cache directory |
| `family` | `whisper` or `parakeet` |
| `runtimes` | `ct2`, `native`, `scriptrs` (LN-D appends `native`) |
| `tier` | `default`, `light` or `restricted` |
| `languages` | a named set (`whisper-99`) or an explicit list of codes |
| `tasks` | `transcribe`, and `translate` only where the weights support it |
| `english_only` | forces `language = en`, as `_resolve_task_and_language` does today |
| `timestamp_grid_ms` | 20 for Whisper, 80 for Parakeet TDT |
| `timing_offset_ms` | the per-model constant bias; 0 for Whisper, the S2 value for Parakeet |
| `word_normaliser` | `none` or `crisperwhisper` |
| `licence` | `id`, `commercial_use`, `acceptance_required` (true only for models gated by L4-I), `url` |

```json
{"schema": "ot-engine-models/v1", "models": [
  {"engine_id": "whisper-large-v3-turbo", "catalog_id": "large-v3-turbo",
   "repo_id": "mobiuslabsgmbh/faster-whisper-large-v3-turbo", "family": "whisper",
   "runtimes": ["ct2"], "tier": "default", "languages": "whisper-99", "tasks": ["transcribe"],
   "english_only": false, "timestamp_grid_ms": 20, "timing_offset_ms": 0, "word_normaliser": "none",
   "licence": {"id": "MIT", "commercial_use": true, "acceptance_required": false,
               "url": "https://huggingface.co/openai/whisper-large-v3-turbo"}}
]}
```

### 2.6 What Wave 2 gives track WN

| Interface | Where | WN lane that uses it |
|---|---|---|
| `AsrBackend`, `WindowPlanner`, `WindowResult`, `validate_words` | §2.3 | LN-D (`whisper/native.rs` implements `AsrBackend`) |
| Whisper window planner (faster-whisper's VAD windows), prompt builder, tokenizer, v0.7.0 word post-steps | `whisper/{plan,prompt,post}.rs` (L2-B) | LN-C, LN-D reuse them unchanged |
| The shared word-assembly module over `Alignment` | `whisper/words.rs` (L2-B) | LN-C feeds it the DTW path of its own alignment matrix |
| Golden word fixtures recorded from faster-whisper 1.2.1 (tokens + alignment → words) | `engine/crates/ot-engine-asr/tests/fixtures/fw_words/` (L2-B) | LN-C acceptance: "word lists equal faster-whisper's when fed CT2 tokens" |
| `WhisperRuntime` trait and its fake | §2.4 | LN-C may implement it for the align and LID steps; its decode lane is its own |
| `LanguageIdentifier` | §2.3 (L2-K's impl is generic over `WhisperRuntime`) | LN-C swaps the runtime; routing code does not change |
| Per-model batcher, the evicting governor's leases, the model registry, the `Gate` (LN-C adds its step-group checkpoint and the graph registry, as their first caller) | `ot-engine-gpu` (L2-C) | LN-C decode lane |
| `runtimes` in the descriptors and `models.<id>.backend` (`ct2` or `native`) in the profile | §2.5, L1-K | LN-D, LN-E |
| `FrontEnd` host API for device features | `ot-engine-gpu/src/frontend.rs` (L2-M) | LN-B adds `logmel_whisper` to the same registry |
| The G2 Whisper rows and their threshold keys | `parity_thresholds.json`, §19 | GN reuses them |

### 2.7 What the Wave 1 plan hands to Wave 2, and where it is taken up

From [W1 §22] and [W1 §21]:

| Wave 1 says | Taken up in |
|---|---|
| L2-A's first commit activates the scriptrs fork if U1 is unmerged, and sets the cache budget from the profile | §10.3, §10.6 |
| L2-C replaces `StaticLedger` behind `Governor` and adds the ASR model tables and batching keys to the config schema and every profile | §5.3 |
| L2-E extends `jobs/` from diarization-only to the full DAG; L2-F is `mapping.py`'s first production caller | §15.3, §8.3 |
| L2-M and LN-C are the first consumers of DevicePcm; the lane that reads it merges `v080/L1-G2b-device-pcm` with its own first commit | §16B |
| The VAD question (U8) is decided here, before L2-A and L2-B start | §4.3 |
| The memory bound of V6 and the transfer labels of V7 must show in G2's wording | §19, §22 items 13 and 25 |
| V5: speakrs batches at file level; the engine cannot form cross-request diarization batches | §5.3 (the batcher is for CT2, LID and later `ot-whisper`) |
| V8: a job cancelled inside a diarization unit ends at once but its budget is released when the unit returns | §15.4 |
| V19: `tools/engine-spikes/` stays as it is until L5-A | §10.2 |

If Wave 1's code differs from its plan at merge time, the coordinator edits §2.1 here before
L2-0 starts.

---

## 3. Cross-cutting design the lanes implement

### 3.1 Requests and stages overlap

Per job, the DAG of [MP §3.11.3] is: fetch → demux/decode (child) → `PcmSpool` → VAD scan →
window planner → ASR batcher ∥ diarization → word assembly → result. Wave 2 adds these rules:

- **No stage waits for the end of the file.** VAD scans blocks as they land. A planner releases a
  window as soon as the scan has passed its end. ASR of minute 1 runs while minute 40 decodes.
- **Jobs overlap.** Windows of all jobs share the per-model batchers. A full edge blocks its
  producer back to the decoder's pipe (L1-C). Nothing queues without a bound.
- **ASR and diarization run at the same time** on separate model runners and CUDA streams, under
  one governor (L2-C). Whether they also overlap in time on the device is S5's answer.
- **LID does not hold the pipeline.** Routing is decided on the first probe; later probes verify
  it (§12).
- **Results reorder on the host.** Each job has a reorder buffer keyed by window index; segments
  are emitted in order.

### 3.2 Model placement on the 3080 Ti (12 GB) and the load / evict policy

Planning numbers, **replaced by S1/S7 at G0** and by M2's measurement:

| Resident on `rtx3080ti-12g` | Estimate | Source |
|---|---|---|
| CUDA context, cuBLAS handles, kernel modules | 0.45–0.5 GB | [CR §5.5] |
| speakrs community-1, weights + workspace at batch 32 | 1.0–1.5 GB | [MP §3.3], S1 |
| Parakeet v3 FP16 weights 1.30 GB + capped workspace 1.65 GB | 2.95–3.5 GB | [CR §5.5]; needs the cache budget (D6a) |
| Whisper large-v3-turbo on CT2, at the baseline's compute type, batch class ≤ 8 | 2.0–3.2 GB | [R §8], [CR §5.5]; S3, S7 |
| Headroom (`gpu.headroom_mb`) | 1.0 GB | profile |
| **Total with both families and diarization pinned** | **≈ 8.7 GB** | fits; ≈ 2.5 GB elastic for larger batch classes |
| Lazy: Whisper large-v3 for `task = translate` | ≈ 3.1 GB weights | evicts the Parakeet workspace, then Parakeet weights |
| Lazy: Whisper base for LID, only when no Whisper is resident | 0.15 GB | [MP §3.6] |

Policy (L2-C builds it, L2-A/L2-B report into it):

1. **One weight copy per model.** Concurrency comes from batching, never from replicas.
2. **Everything that allocates holds a lease**, through the `Governor` trait L1-G2a defined
   [W1 §2.3]. L2-C replaces the Wave 1 ledger behind that trait with the evicting governor. A
   refused lease makes the batcher ask for a smaller class. The governor subtracts what other
   processes hold (NVML) and `gpu.reserved_external_mb`. While the Python GPU worker still runs
   Whisper on the same card (Waves 1–2), that reservation is its measured peak [W1 §8.4]; a
   measurement with the engine serving ASR sets it to what is really there (§18).
3. **Sticky weights, elastic workspaces.** Eviction order: idle cached workspaces and graphs
   (LRU) → weights of a `lazy` model that has no queued or running work and has been idle for
   `min_residency_s` (default 120). Never a model with work in flight, never a `pinned` model.
4. **A load is a backfill-class unit.** A job that needs an absent model waits in its class
   queue. The switch happens only when the model to evict is idle, or when the waiting job's
   predicted wait exceeds twice the measured load time. That stops two families from thrashing.
   `admission.load_wait_s` bounds the wait; then `RESOURCE_EXHAUSTED` with `retry_after_ms`.
5. **OOM is handled once.** A failed allocation shrinks that model's batch-class cap, evicts per
   rule 3 and retries the unit once. A second failure fails that window with a retryable error
   and touches no other job.
6. **The scriptrs caches are bounded** by U1's `CacheBudget::Bytes`, set from the profile
   [W1 §15.1]; if S7 chose the load-order workaround instead, Parakeet loads **last** and the
   registry enforces that order.
7. **CTranslate2 is bounded from outside.** Its allocator is set by environment before the first
   CT2 call: `CT2_CUDA_ALLOCATOR` (the default `cuda_malloc_async` pool, or `cub_caching`) and,
   for `cub_caching`, `CT2_CUDA_CACHING_ALLOCATOR_CONFIG` (`bin_growth,min_bin,max_bin,
   max_cached_bytes`; the last value is the bound). S5 says which one holds a bound next to
   cudakit. Its use is checked against NVML after every batch-class change.

### 3.3 Data transfer between stages

- **One host materialisation of PCM** per job: the `PcmSpool`. Every consumer reads ranges from
  it. No Wave 2 code builds a whole-file `Vec`.
- **Interim path (this wave):** speakrs uploads its own spans; scriptrs and CT2 take features
  computed on CPU threads, in buffers allocated once per worker and reused. **Every device copy
  of Wave 2 is issued inside an upstream crate or CTranslate2**, so it is counted with
  `memory = "upstream"` [W1 §2.5, §21 V7]. The engine issues none of its own until DevicePcm
  lands, and then only through `PinnedPool`, whose upload blocks are write-only: a pageable
  engine copy cannot be written.
- **The spool is f32 when a consumer needs host f32** [W1 §6]. speakrs maps it whole with no
  copy. scriptrs wants an owned `Arc<[f32]>`, which a mapping cannot be, so Parakeet copies one
  bounded slice at a time (§10). Whisper reads its windows by range.
- **The Whisper encoder output never returns to the host.** `encode(features, to_cpu = false)`
  keeps it on the device; LID, `generate` and `align` all read it there. Only tokens, alignment
  pairs and probabilities come back.
- **Counted, not assumed.** Every backend adds its bytes to `ot_engine_h2d_bytes_total{kind}` and
  `ot_engine_d2h_bytes_total{kind}` and reports them in `WindowStats`; the job sums them into
  `stage_timings.transfer`. Bytes copied inside an upstream crate or CT2 are counted from the
  shapes the adapter passed (an exact figure for uploads, a declared estimate for CT2's internal
  alignment download), and S12's nsys totals check the estimate.
- **Target path (D16):** L2-M moves Parakeet and speakrs input to device features and device PCM.
  It is not required for G2. G2 records the interim bytes; G3, GN and G5 hold the 121 MB budget.

### 3.4 What is measured, per wave, against the v0.7.0 baseline

| Quantity | Tool | Baseline key |
|---|---|---|
| WER, cpWER, WSER, word Δstart p50/p90, % ≤ 100/200 ms, bias | `scripts/score_asr_parity.py` + `scripts/parity_gate.py --family` (`whisper`, `parakeet`, `light`) | `baseline/scores_tierS.json` |
| DER/JER (unchanged by ASR, re-checked) | `scripts/score_diar_parity.py` | same |
| Solo RTF per ladder file, aggregate throughput at concurrency 1/2/4/8 | L2-N `bench phase` through the engine | `baseline/throughput.json` |
| Fairness: shortest ladder file at concurrency 8 ÷ solo | L2-N `--fairness` | v0.7.0 ≈ 13% |
| VRAM floor, peak, per-model bytes; host RSS per job | L2-N scrape of `ot_engine_vram_bytes{kind}`, `docker stats` | baseline VRAM rows |
| H2D and D2H bytes per audio hour by kind, pageable copies, CPU front-end seconds | L2-N scrape → `eff.*` keys | S12 |
| Queue time, compute time and batch-size histogram per model | L2-N scrape of the per-model set | S14 knees |
| Time to first audio on the S13 video fixtures | `ot_engine_decode_first_audio_seconds` | S13 |
| Cancel latency, reattach | L2-N probes | — |

---

## 4. L2-0: ASR foundation (scaffold, traits, VAD, model descriptors, hypothesis example)

### 4.1 Why

- L2-A and L2-B are the two largest lanes of the wave and must run in parallel. They can only do
  that on a fixed trait and type set (§2.3–2.5).
- The engine VAD has no owning lane in [MP §9] and scriptrs' Silero scan is private
  (`long_form/vad.rs:23`). Both families and Wave 4's endpointing need one.
- A per-file example over the trait lets the coordinator score each family on GPU 1 in sweep T2a,
  weeks before the job service exists.

### 4.2 Read first

- [MP §3.6, §3.7, §4.2, §4.4]; [CR §5.2, §5.6]; [WS §3.3]; [W0 §3.0] (the `ot-parity-hyp/v1`
  schema); `docs/benchmark-results/v080/go-no-go.md`.
- scriptrs at the pinned tag: `src/long_form/vad.rs`, `src/long_form/planner.rs`
  (`VadSegmentationConfig`), `Cargo.toml` features. `engine/upstream/UPSTREAM_PRS.md` and
  [W1 §15.5] for the state of U8 (public Silero scan).
- faster-whisper 1.2.1 `faster_whisper/vad.py` (`SileroVADModel.__call__`: 512-sample frames with
  64 samples of context, batched state) and `assets/silero_vad_v6.onnx`. Silero VAD README and
  licence (MIT): https://github.com/snakers4/silero-vad.
- `ort` on docs.rs at the version L1-E pinned for the `gender` feature (session builder, CPU
  execution provider, how the library is linked, how downloads at build time are switched off).
  Do not add a second ORT linkage.
- `serde` and `serde_json` docs (`deny_unknown_fields`); `rules/rust.md`.

### 4.3 Files and types

- **Commit 1 is the scaffold** of §2.2: the three new crates as documented empty libraries, the
  layering-test entries and the feature table. Other lanes branch from it.
- `engine/crates/ot-engine-asr/Cargo.toml`: features `parakeet`, `ct2`, `ct2-cuda` (all off by
  default) and `test-fakes`. `#![forbid(unsafe_code)]`.
- `src/lib.rs`, `src/types.rs`, `src/options.rs`, `src/error.rs`: §2.3 as written. `AsrError`
  has `Busy { retry_after_ms }`, `Cancelled`, `Unsupported`, `ModelMissing`, `Oom`, `Backend`.
- `src/descriptors.rs`: `ModelDescriptor`, `Licence`, `LanguageSet`; `Descriptors::embedded()`
  and `Descriptors::from_str()`; lookup by `engine_id` and by `catalog_id`; `cache_dir(revision)`
  (the hub-cache snapshot path; the revision is the manifest set's, §2.5).
- `src/calibration.rs`: `apply_offset(words, offset_ms)` (shift, clamp at 0, keep `start < end`).
  The offset comes from the descriptor. It is applied in exactly one place: the backend's result
  path, before `validate_words`.
- `src/validate.rs`: `validate_words` (every segment has ≥ 1 word unless its text is empty;
  `0 ≤ start < end ≤ audio_len + 0.5`; words ordered inside a segment; probability in [0, 1]).
- `src/testing.rs` (feature `test-fakes`): `FakeBackend` (scripted words per window, a
  configurable delay per batch, records submit order) and `FakePcm`.
- `examples/asr_file.rs`: `--backend fake|<engine_id> --audio <wav> --out <hyp.json>
  [--family-opts …]`. Decodes a 16 kHz WAV through `FakePcm`, runs VAD → planner → backend →
  `validate_words`, writes `ot-parity-hyp/v1` with `system_meta`. Real backends register behind
  `parakeet` (L2-A) and `ct2` / `ct2-cuda` (L2-B).
- `engine/crates/ot-engine-vad/`: `VadModel` trait (`fn push(&mut self, pcm: &[f32]) ->
  &[f32]`, one probability per 512 samples, fed block by block from a `PcmRead` as the spool
  grows), `VadFrames` (probabilities + frame → sample map),
  `regions(frames, threshold, min_silence_ms, min_speech_ms, pad_ms)` for generic use (Parakeet
  slicing, Wave 4 endpointing). Whisper's planner applies faster-whisper's own rules to the same
  `VadFrames` (§11); it does not call `regions`.

**VAD implementation: the decision [W1 §22] asks for (record it in the crate's module docs).**

1. If the pinned scriptrs tag exposes a public Silero scan (U8 merged upstream), wrap it. Pure
   Rust, no new dependency.
2. Otherwise run **Silero v6 ONNX on the CPU through `ort`**, the linkage the `gender` feature
   already uses, behind a feature `vad-ort` that is on in **every** image (the lite image has no
   `gender`, but it needs the VAD). It is the same model faster-whisper ships, which keeps the
   Whisper window parity honest. Before writing the session wrapper, check docs.rs for a
   maintained Silero crate on `ort` and use it if it loads a pinned local file with no download;
   say which in the commit. The model file goes into the model volume with a pinned sha256 (a
   set `silero-vad-v6` in `engine/models/manifest.toml`); it is not committed.
3. Adding the scan patch to the scriptrs fork extends the ruled patch list (D6a, D16). It is not
   done without the owner's answer (§23 Q1).

### 4.4 Tests (red first)

Rust, `cargo test -p ot-engine-asr -p ot-engine-vad --features test-fakes`:

- `validate_words_rejects_unordered_and_out_of_range`: **watch it fail** against a stub that
  returns `Ok`.
- `validate_words_requires_words_for_non_empty_text` (the "every engine has word timestamps"
  rule, [MP §3.7]).
- `descriptors_min_fixture_parses`, `descriptors_reject_unknown_key`,
  `cache_dir_uses_the_pinned_revision`.
- `calibration_shifts_once_and_clamps_at_zero`.
- `vad_regions_from_recorded_probabilities`: a committed probability array (≤ 30 s clip) gives
  the expected regions for two parameter sets.
- `fake_backend_reports_busy_when_full`.
- `silero_matches_faster_whisper_probabilities` (`#[ignore]`, reads `OT_ENGINE_TEST_MODELS` as
  [W1 §0] rule 9 defines; **[T2a]**, CPU): the frame probabilities on the fixture clip are within
  0.02 of the recorded faster-whisper values and the thresholded frames agree on ≥ 99.5%
  (provisional).

Python, `backend/tests/unit/test_engine_hyp_example_schema.py`: a committed sample output of
`asr_file` loads through `scripts/parity/schema.py`. **Watch it fail** with a sample that lacks
`words[].start`.

### 4.5 Commands

```bash
cd .claude/worktrees/L2-0
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L2-0
(cd engine && cargo fmt --all -- --check \
  && cargo clippy -p ot-engine-asr -p ot-engine-vad --all-targets --features test-fakes -- -D warnings \
  && cargo test -p ot-engine-asr -p ot-engine-vad --features test-fakes --locked \
  && cargo run -p ot-engine-asr --example asr_file --features test-fakes -- --help \
  && cargo deny check)
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_engine_hyp_example_schema.py
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)
```

### 4.6 Commits

1. `chore(engine): add the Wave 2 crates to the workspace`
2. `feat(engine): add ASR backend traits and word validation`
3. `feat(engine): add the model descriptor reader`
4. `feat(engine): add the Silero VAD scan crate`
5. `feat(engine): add a per-file ASR hypothesis example`

### 4.7 Acceptance, and the metric

- All of §4.4 green; the public items have docs; no `unsafe`.
- **Metric moved:** none directly. It makes each family measurable alone: in T2a,
  `asr_file` + `score_asr_parity.py` give WER and word timing per family against the baseline.

- **Model / effort:** opus / high (trait design the other lanes build on).

---

## 5. L2-C: GPU executor, VRAM governor, model registry, per-model dynamic batchers

### 5.1 Why

- v0.7.0 never mixes files in a batch, so aggregate throughput plateaus and per-file RTF
  collapses under concurrency ([A §7] items 2 and 4). The G2 row "aggregate ≥ 2× baseline" and
  the fairness row both come from this lane.
- Nothing today accounts for device memory across runtimes ([RC §3.1 W16]). Three allocators
  will share one card: cudakit crates, CTranslate2 and speakrs activations.
- The owner asked for the best placement on 12 GB: Parakeet, Whisper turbo and diarization
  resident together where the budget allows, a load / evict policy otherwise (§3.2).

### 5.2 Read first

- [MP §3.3, §3.5, §3.11.3, §3.11.4]; [CR §5.3, §5.5, §5.11]; [RC §2.3, E25].
- Triton user guide at `main` (`triton-inference-server/server`, `docs/user_guide/`):
  `batcher.md` (dynamic batcher: `preferred_batch_size`, `max_queue_delay_microseconds`,
  `priority_levels`, queue policy, `timeout_action`), `rate_limiter.md`,
  `model_configuration.md` ("Instance Groups"), `metrics.md`. We copy the semantics, not the
  server.
- cudakit README and guide at the pinned version: primary context, `mem_get_info`, streams and
  events, the library-pairing warning.
- CTranslate2 docs: https://opennmt.net/CTranslate2/environment_variables.html
  (`CT2_CUDA_ALLOCATOR`, `CT2_CUDA_CACHING_ALLOCATOR_CONFIG`) and
  https://opennmt.net/CTranslate2/parallel.html.
- `nvml-wrapper` on docs.rs (device memory, per-process memory, utilisation).
- Wave 0 results: **S5** (one process or two per card; whether CT2's allocator can be bounded;
  stream priorities), **S7** (VRAM per load order, large-v3, load / evict cycles), **S14** (batch
  knee and queue delay per model), **S3** (CT2 VRAM per batch class).
- `engine/config/profiles/rtx3080ti-12g.toml` and the `[models.<id>]` schema from L1-K.

### 5.3 Files and types (`engine/crates/ot-engine-gpu/`)

- `src/governor.rs`: `EvictingGovernor`, the Wave 2 implementation of L1-G2a's `Governor` trait
  [W1 §2.3, §10.4]. It **replaces** `StaticLedger`: delete that type in the same commit, and
  keep the trait and the ledger's tests, which the new governor must still pass.
  - Budget = `gpu.vram_budget_mb − gpu.headroom_mb − gpu.reserved_external_mb −` bytes held by
    other processes (NVML, already sampled by L1-G2a). A lease beyond the budget is **refused**,
    never over-committed. `Pressure { None, Shrink, Evict }` drives batch shrink and eviction.
  - `register_external(model, declared_bytes, probe)` covers allocators we do not own (CT2,
    scriptrs' caches, speakrs): the declared bytes are leased, and `probe` (the NVML process
    memory delta) is compared after each batch-class change. A model that exceeds its
    declaration by more than 10% raises `ot_engine_vram_overrun_total{model}` and shrinks its
    class cap.
  - If the trait lacks a method this needs, extend the trait here and update L1-E's call sites
    in the same commit.
- **Config schema** [W1 §22]: this lane adds the ASR model tables to `ot-engine-config` and to
  every shipped profile: `[models.<id>]` (`residency`, `backend`, `vram`),
  `[models.<id>.batching]` (`preferred_batch_sizes`, `max_batch`, `max_queue_delay_us`,
  `max_queue_size`, `live_open_max_batch`) and `[registry]` (`min_residency_s`, `load_order`).
  L2-A and L2-B add only their runtime-specific sub-tables.
- `src/registry.rs`: `ModelRegistry`, `ModelState { Absent, Loading, Ready, Evicting }`,
  `Residency { Pinned, Lazy }`, the `ModelLoader` trait that adapters implement
  (`weights_bytes`, `workspace_bytes(class)`, `load(&Lease) -> Box<dyn LoadedModel>`,
  `unload`), an in-flight guard per model, the load-order constraint and the policy of §3.2
  rules 3–6.
- `src/batcher.rs`: `BatcherCore<T, K>`, a **pure state machine** over a `Clock` trait, built
  **on L1-C's `ClassQueue<T>`** [W1 §2.3]. The queue already gives the order (class, the backfill
  share, round-robin over `FairnessKey`, FIFO); this type adds only batch formation and does not
  re-implement ordering. Config: `preferred_batch_sizes`, `max_batch`, `max_queue_delay_us`,
  `max_queue_size`, `live_open_max_batch`. `K` is a compatibility key, applied with
  `try_pop_where`: items with different keys never share a batch. A full queue returns
  `Busy { retry_after_ms }` (`timeout_action = reject`).
- `src/runner.rs`: `ModelRunner`: one OS thread per model, a bounded input channel, the
  executor closure the adapter supplies, and a `Gate` with one flag, `live_open` (set by nobody
  until L4-A; when set, the batcher caps a class at `live_open_max_batch` before dispatch). A
  step-group checkpoint is added by LN-C, its first caller.
- NVML sampling and its gauges exist from L1-G2a; this lane adds
  `ot_engine_vram_overrun_total{model}` and the per-model `ot_engine_model_loaded` transitions.
- Without a CUDA feature the crate builds a host-RAM governor (`cpu.ram_budget_mb`) behind the
  same trait, for the CPU engine build (L2-I).
- No new `unsafe`.

**How the scriptrs scheduler and speakrs fit.** They batch internally. Their adapters do not use
`BatcherCore`; they map the profile's batching keys onto the upstream knobs
(`SchedulerConfig { max_batch, min_batch, frames_per_batch, decoder_rows, batch_wait }` for
scriptrs) and register leases. `BatcherCore` forms batches for the CT2 bridge, for LID probes
and, later, for `ot-whisper`.

**Not built here, on purpose.** [MP §9] lists a CUDA-graph registry and per-model streams and
events in this lane. In Wave 2 no engine-owned code launches kernels or captures graphs (scriptrs
and speakrs capture their own; CT2 has none), so those types would have no caller. They land with
their first caller: LN-C (graphs) and L4-G / LN-C (streams and events). The `graphs = [...]`
profile key stays parsed by L1-K. Recorded in §22.

### 5.4 Tests (red first; all on CPU with fake loaders, a fake NVML and a manual clock)

- Governor: `lease_refused_over_budget`; `external_process_memory_reduces_budget`;
  `leases_balance_to_zero_after_drop`; `overrun_shrinks_class_cap`.
- Registry: `evict_never_targets_model_with_work_in_flight` (**watch it fail** against a plain
  LRU); `eviction_takes_workspaces_before_weights`; `pinned_model_is_never_evicted`;
  `lazy_model_respects_min_residency`; `switch_waits_for_idle_or_twice_load_time`;
  `oom_shrinks_class_evicts_and_retries_once`; `second_oom_fails_only_that_unit`;
  `parakeet_loads_last_when_profile_says_so`;
  `load_wait_timeout_is_resource_exhausted_with_retry_hint`.
- Batcher: `sends_at_preferred_size_immediately`; `sends_partial_batch_at_max_queue_delay`
  (manual clock; **watch it fail** against a batcher that waits for a full batch);
  `incompatible_keys_never_share_a_batch`; `full_queue_rejects_with_retry_after`;
  `class_cap_follows_refused_lease`; `live_open_caps_the_batch_class`;
  `batch_order_is_the_class_queue_order` (one test that the
  batcher delegates: a higher class goes first and two fairness keys with 10 and 1 items
  alternate; the ordering rules themselves are tested once, in L1-C).
- Property (`proptest`): no item lost or duplicated; per-job order recoverable from the index.
- Every shipped profile's `[models.*.batching]` validates against `BatcherConfig`.
- **[M2]** Both families + speakrs resident on GPU 1 at the profile caps; a 30-minute mixed run
  with no OOM; 10 load / evict cycles of large-v3; VRAM back at the floor.

### 5.5 Commands

```bash
cd .claude/worktrees/L2-C
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L2-C
(cd engine && cargo fmt --all -- --check \
  && cargo clippy -p ot-engine-gpu --all-targets -- -D warnings \
  && cargo clippy -p ot-engine-server --all-targets --features cuda-rtx30 -- -D warnings \
  && cargo test -p ot-engine-gpu --locked && cargo deny check)
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)
```

### 5.6 Commits

1. `feat(engine): replace the VRAM ledger with an evicting governor`
2. `feat(engine): add the model registry with residency and eviction`
3. `feat(engine): add per-model dynamic batchers`
4. `feat(engine): add model runner threads`

### 5.7 Acceptance, and the metric

- §5.4 green with and without a CUDA feature; the batcher and registry have no dependency on a
  runtime or a device; L1-E's diarization runs unchanged on the new governor.
- **Metrics moved:** aggregate throughput against concurrency (G2: Whisper ≥ 2× baseline at the
  best stable concurrency); fairness (shortest ladder file at concurrency 8 ≥ 40% of solo); VRAM
  floor and peak. **Measured by** `ot_engine_model_batch_size{model,op}`,
  `ot_engine_model_queue_seconds{model,class}`, `ot_engine_vram_bytes{kind}` scraped by L2-N,
  and the bench sweep in M2.

- **Model / effort:** opus / high.

---

## 6. L2-D: post-processing port (`ot-engine-assemble`), Python as the golden oracle

### 6.1 Why

- Wave 3 moves speaker assignment into the engine (`assembly.mode = assigned`, L3-B) so the
  Python CPU finalize can be deleted (#572, #882). That is only safe if the Rust port is proven
  equal first.
- In Wave 2 the thin client still sends `assembly.mode = raw` and Python finalizes as today. The
  engine fills `assigned_segments` when a request asks for it, and M2 runs a **shadow diff**
  (engine-assigned against Python-finalized) on the Tier S set.

### 6.2 Read first

- `backend/app/utils/segment_dedup.py` (whole file; `clean_segments` `:570` =
  `split_sentences_nltk` → `deduplicate_segments` → `_clamp_overlapping_timestamps`).
- `backend/app/transcription/speaker_assigner.py` (`assign_speakers` `:53`, word and segment
  granularity, the nearest-midpoint rule for words in a gap).
- `backend/app/transcription/boundary_resolver.py` (`BoundarySmoothingConfig`,
  `smooth_word_speakers` `:154`) and `backend/app/utils/segment_postprocess.py`
  (`finalize_segments`, `resegment_by_speaker`, `merge_consecutive_segments`).
- `backend/app/transcription/engine/stages.py:100-167` (`_FinalizeStage`: the exact order, and
  the no-diarization branch that labels everything `SPEAKER_00`).
- Tests that pin today's behaviour: `backend/tests/unit/test_segment_dedup.py`,
  `test_speaker_assigner.py`, `test_boundary_resolver.py`,
  `backend/tests/fixtures/speaker_assignment_seams.py`,
  `backend/tests/fixtures/boundary/karpathy_10m{,_native}.rawinfer.json`.
- NLTK docs for `nltk.tokenize.punkt` (`PunktSentenceTokenizer`, the `punkt_tab` parameter
  files). On docs.rs: the `punkt` crate and any other maintained Punkt implementation (licence,
  last release, whether it loads NLTK's parameters). `proptest` docs.
- [MP §4.4] (`assigned_segments`), [CR §5.10], `rules/rust.md`.

### 6.3 Files

- `scripts/engine_fixtures/gen_assembly_goldens.py`: runs the **real Python functions** on each
  input and writes `backend/tests/fixtures/engine_assembly/<case>.in.json` and `.out.json`
  (after `clean_segments`, after `assign_speakers`, after `finalize_segments` with smoothing off
  and on). `--check` regenerates in memory and diffs.
- `backend/tests/unit/test_engine_assembly_goldens_current.py`: runs `--check`, so the goldens
  cannot rot while the Python implementation still exists.
- `engine/crates/ot-engine-assemble/src/`: `lib.rs` (`assemble(raw, turns, cfg) -> Assigned`),
  `dedup.rs`, `clamp.rs`, `sentences.rs`, `assign.rs`, `smooth.rs`, `resegment.rs`.
  `#![forbid(unsafe_code)]`; pure functions; no I/O, no GPU. Input and output types convert from
  and to the L1-B proto messages.

**Not ported in Wave 2:** the acoustic re-check (`recheck_segment_words`, default off; it needs
`Embed`, so it belongs to L3-B) and garbage-word cleanup (a per-user DB setting applied at the
save chokepoint; it stays in Python).

**Sentence splitting: decision rule.** `clean_segments` splits sentences with NLTK punkt before
dedup. The goldens include that step, so the port must reproduce it.

1. First measure, with the generator, on how many golden segments the split changes anything.
2. Use a maintained Rust Punkt implementation if it gives **identical split points** on every
   golden case with NLTK's English parameters (read from the `nltk_data` model volume).
3. If none does, port the Punkt *inference* step only (no training), justified in the commit
   body against the crates rejected, with the same identity test.
4. If neither reaches identity, stop and report: L3-B then needs a design change, and the
   coordinator decides before Wave 3 planning.

### 6.4 Tests (red first)

- `goldens_equal_python`: for every case, the Rust output equals the `.out.json`: identical
  segment count, text, word text and speaker labels; times within 1 ms. **Watch it fail** against
  an identity stub. Cases: both Karpathy fixtures; every seam in
  `speaker_assignment_seams.py`; no turns at all; overlap regions; a segment-timed transcript
  (the `external` path, `granularity = segment`); contained, exact-duplicate and
  similar-overlapping segments; smoothing on and off.
- Property tests: every input word appears once in the output with unchanged text and times;
  every word has exactly one speaker; segments are sorted and do not overlap after clamping;
  dedup is idempotent.
- `sentence_split_points_equal_nltk` on the golden set.
- **[M2]** Shadow diff on Tier S: zero speaker-label differences and zero segment-count
  differences between `assigned_segments` and the Python result.

### 6.5 Commands

```bash
cd .claude/worktrees/L2-D
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L2-D
/mnt/nvm/repos/transcribe-app/backend/venv/bin/python scripts/engine_fixtures/gen_assembly_goldens.py --check
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_engine_assembly_goldens_current.py
(cd engine && cargo fmt --all -- --check && cargo clippy -p ot-engine-assemble --all-targets -- -D warnings \
  && cargo test -p ot-engine-assemble --locked && cargo deny check)
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)
```

### 6.6 Commits

1. `test(engine): add Python-generated assembly goldens`
2. `feat(engine): port segment dedup and timestamp clamping`
3. `feat(engine): port speaker assignment`
4. `feat(engine): port boundary smoothing and resegmentation`
5. `feat(engine): port sentence splitting` (per the decision rule)

### 6.7 Acceptance, and the metric

- §6.4 green; the decision on sentence splitting is written in the lane report.
- **Metric moved:** CPU seconds of finalize per audio hour, moved off the Python worker
  (`ot_engine_stage_seconds{stage="assemble"}` against the baseline `speaker_assignment` stage
  split of B2), with WSER unchanged. **Measured in M2** by the shadow diff; it becomes a user-
  visible number only at L3-B.

- **Model / effort:** sonnet / high.

---

## 7. L2-H: one local ASR catalog, generated engine descriptors, per-file override, the picker (#366 P1–P4)

### 7.1 Why

- #366 P1–P4: one source of truth for local models, a per-file model override that works, and a
  picker "ASR engine: Auto (speed) / Parakeet / Whisper".
- The engine needs model facts (revision, sha256, languages, timestamp grid, timing offset,
  licence). Two hand-kept lists would drift, so the engine's descriptors are **generated** from the
  Python catalog (API rule: contract generated from code).
- Today a per-file model is honoured only when it is a lightweight model or the pinned one
  (`tasks/transcription/pipelines.py:165-180`), because the Python worker cannot swap models.
  The engine loads lazily, so on the engine path any downloaded model can be honoured.

### 7.2 Read first

- `backend/app/core/local_whisper_catalog.py` (the ONE list today, stdlib only by design: read
  its module docstring for who imports it); `backend/app/services/asr/CLAUDE.md`;
  `services/asr/{catalog.py,factory.py,model_discovery.py}`.
- `api/endpoints/{local_models.py,asr_local_model.py,asr_provider_catalog.py,user_settings_transcription.py,transcription_defaults.py}`,
  `schemas/{media.py,processing_request.py}`, `services/local_models/{cache,downloader}.py`,
  `tasks/transcription/{pipelines.py,requested_options.py}`, `core/locked_settings.py`
  (`effective_whisper_model`), `transcription/config.py` (`_resolve_model_name`,
  `LIGHTWEIGHT_MODELS`), `scripts/model_download/whisper.py`, `scripts/download-models.sh`.
- Tests: `test_local_whisper_catalog.py`, `test_asr_local_model_capability_gate.py`,
  `test_local_model_{cache,downloader}.py`, `test_precommit_stage_ci_parity.py`.
- Frontend: `components/PerFileModelSelect.svelte`, `components/upload/UploadStepModel.svelte`,
  `components/SelectiveReprocessModal.svelte`, `components/settings/ASRSettings.svelte`,
  `components/settings/localModels/LocalModelLibrary.svelte`,
  `lib/api/{localModels,transcriptionSettings}.ts`; `frontend/CLAUDE.md` ("i18n").
- scriptrs README ("model files", `avencera/scriptrs-models` layout) and the NVIDIA model cards
  for Parakeet TDT 0.6B v2 and v3 (licence line, language list). [MP §3.6, §3.7, §14.1]; §2.5.
- `scripts/generate-openapi.py --help`; how an existing generated-file drift hook is declared in
  `.pre-commit-config.yaml`.

### 7.3 Changes

1. **Generalise the catalog.** `git mv backend/app/core/local_whisper_catalog.py
   backend/app/core/local_asr_catalog.py`; update every importer (list them with
   `rg -l local_whisper_catalog`). Still stdlib only. `LocalWhisperModel` becomes `LocalAsrModel`
   with the added fields `family`, `engine_id`, `runtimes`, `tier`, `languages`, `tasks`,
   `timestamp_grid_ms`, `timing_offset_ms`, `word_normaliser`, `revision`, `files` (per-family
   allow-list; today's `ALLOW_PATTERNS` becomes the Whisper/CT2 value), `licence_id`,
   `commercial_use`, `acceptance_required`, `licence_url`, `vram_weights_mb`. **Existing ids do
   not change** (`large-v3-turbo`, `nyrahealth/faster_CrisperWhisper`, …): they are stored in
   `asr.local_model` and `media_file.requested_whisper_model`.
2. **Add Parakeet.** `parakeet-tdt-0.6b-v3` (the 25 languages of [R §6], `timestamp_grid_ms = 80`,
   CC-BY-4.0, `runtimes = ("scriptrs",)`) and `parakeet-tdt-0.6b-v2` (English). Pinned
   revision comes from the Hub metadata API (metadata only, no weights). The file hashes are
   not kept here: they are the manifest set's (§2.5).
   `services/local_models/{cache,downloader}.py` learn the per-family file list and download at
   the pinned revision, so the existing library fetches Parakeet into the hub cache like Whisper.
   `timing_offset_ms` for Parakeet is the S2 value; L2-R replaces it with M2's.
3. **Generate the engine descriptors.** `scripts/generate-engine-model-catalog.py [--check]`
   writes `engine/config/models.gen.json` (schema of §2.5; sorted keys; byte-stable). A
   pre-commit hook `engine-model-catalog-drift` runs `--check` when either file changes; CI runs
   the same hook. `--check` also reads `engine/models/manifest.toml` with `tomllib` and fails
   when a catalog entry's `repo_id` or `revision` differs from the set of the same `engine_id`,
   or when an engine-served entry has no set.
4. **Engine preference.** A user setting `asr_family` (`auto` | `parakeet` | `whisper`) on the
   existing transcription-settings surface (`user_settings_transcription.py` and its
   validators), an admin default on `transcription_defaults.py`, the coded default `auto` in
   `core/constants.py`. No env var. The settings response also says whether the engine backend
   is active, so the UI can explain why the picker has no effect on the Python path.
5. **Per-file override.** The validator accepts any catalog id whose files are complete in the
   cache (existing error codes `unknown_local_model`, `local_model_not_downloaded`). The value
   stays in `requested_whisper_model` (no migration; add a model-level alias
   `requested_local_model` and use it in new code). The Python path keeps its current rule; the
   engine path (L2-F's request builder) sends the model.
6. **UI.** The picker in transcription settings (three options, with the language and timing
   trade-off in one line each); `PerFileModelSelect` lists downloaded models grouped by family;
   the model library shows family, languages and timestamp grid. The routing notice strings for
   L2-K (`lid_unsupported_language`, `lid_low_confidence`, `lid_recheck`) land here. All copy in
   12 locales; light and dark.
7. **Docs.** `services/asr/CLAUDE.md`, the nested schema and API notes, and the docs-site model
   page; regenerate OpenAPI and frontend types.

### 7.4 Tests (red first)

- `backend/tests/unit/test_local_asr_catalog.py` (the old test, renamed and extended): unique
  `id` and `engine_id`; every entry has a family, a licence id, a timestamp grid and a language
  set; the Parakeet v3 set is exactly the 25 codes.
- `test_engine_model_catalog_generated.py`: `--check` passes on the tree; a catalog changed in
  memory makes it fail; a revision that differs from the manifest set makes it fail. **Watch it
  fail** before the generator exists.
- `test_catalog_drives_every_list.py`: the provider catalog's `local.models`, `GET
  /local-models`, the per-file validator and the downloader's group list are all equal to the
  catalog's id set.
- `test_per_file_model_engine_path.py`: a downloaded Parakeet id is accepted and reaches the
  request options; an unknown id is 400; a not-downloaded id is 409.
- `test_asr_family_setting.py`: round trip; unknown value rejected; admin default applies.
- vitest: picker options and disabled state; per-file select groups; library row fields.
  `npm run check`, `npm run check:i18n`.
- `python3 scripts/generate-openapi.py --check` after regeneration.
- **[M2]** Browser check on `DISPLAY=:11`, light and dark: pick Parakeet, upload, see the model
  and routing notice on the file.

### 7.5 Commands

```bash
cd .claude/worktrees/L2-H
PY=/mnt/nvm/repos/transcribe-app/backend/venv/bin
$PY/pytest -v backend/tests/unit/test_local_asr_catalog.py backend/tests/unit/test_engine_model_catalog_generated.py \
  backend/tests/unit/test_catalog_drives_every_list.py backend/tests/unit/test_per_file_model_engine_path.py \
  backend/tests/unit/test_asr_family_setting.py backend/tests/unit/test_local_model_downloader.py
$PY/python scripts/generate-engine-model-catalog.py --check && python3 scripts/generate-openapi.py --check
(cd frontend && npm run check && npm run check:i18n \
  && npm run test -- src/components/PerFileModelSelect src/components/upload src/components/settings src/lib/api)
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)
```

### 7.6 Commits

1. `refactor(asr): generalise the local model catalog to ASR families`
2. `feat(asr): add Parakeet models to the local catalog and library`
3. `feat(engine): generate the engine model descriptors from the catalog`
4. `feat(asr): add the ASR engine preference setting`
5. `feat(frontend): add the ASR engine picker and per-file model choice`
6. `docs(asr): document the unified local ASR catalog`

### 7.7 Acceptance, and the metric

- One catalog; no second list anywhere (`rg` for a hard-coded model id outside the catalog and
  its tests finds none new); the descriptors are generated and drift-checked against the catalog,
  and the catalog against the pins.
- **Metric moved:** none in speed. It makes the family a per-user and per-file choice, which the
  G2 run and every later measurement select through the product's own settings.

- **Model / effort:** sonnet / medium.

---

## 8. L2-F: Python thin client, `engine_job`, preprocess-lite, routing, `external`, waveform, Forget

### 8.1 Why

- Owner ruling D8: Celery stays the job layer with its recovery, cancel, progress and retry
  rules; its tasks become thin I/O-bound clients of the engine.
- Today the GPU task holds its slot through DB writes and opens a DB session per progress emit
  ([A §7] item 6), and the file is decoded three to four times across processes (item 3).

### 8.2 Read first

- [MP §3.8, §4.1–4.4, §11 D8]; [A §6.2, §6.3]; `backend/app/tasks/transcription/CLAUDE.md`,
  `backend/app/tasks/CLAUDE.md`, `backend/app/core/CLAUDE.md`.
- `tasks/transcription/{core.py,dispatch.py,pipelines.py,preprocess.py,finalize.py,cloud_asr.py,context.py,user_settings.py}`
  (`_transcribe_stage` `dispatch.py:402`; `_run_parallel_cloud_asr_and_diarization`
  `cloud_asr.py:82`); `core/{celery_routing.py,queues.py,task_cancellation.py,task_liveness.py,enums.py}`;
  `services/{pipeline_plan.py,transcription_retry.py,file_provenance.py}`;
  `transcription/engine/{job.py,stages.py}`; `tasks/waveform.py:95`;
  `services/file_cleanup_service.py:434`; `services/erasure_receipt/`.
- `backend/app/engine_client/{_gen,contract.py,mapping.py,http_auth.py}` and the proto from L1-B
  and L1-F: `check_capacity`, `required_features`, `job_result_to_raw_inference` and
  `ResultAssembler` exist. Use them; do not write a second mapper or feature table.
- gRPC Python: https://grpc.io/docs/languages/python/basics/ (server streaming),
  https://grpc.github.io/grpc/python/grpc.html (channel options
  `grpc.max_receive_message_length`, keepalive, per-call deadline, `call.cancel()`,
  `RpcError.code()` / `trailing_metadata()`), https://grpc.io/docs/guides/status-codes/.
  `grpcio` is already pinned (`requirements.txt:445`).
- Celery docs: "Tasks → Retrying" (`self.retry(countdown=…)`), `acks_late`, routing.
- Pins that must stay green: `test_transcription_stage_wire.py`, `test_task_routes_complete.py`,
  `test_audio_processor_error_messages.py`.

### 8.3 Files and changes

- `backend/app/engine_client/client.py`: `EngineClient`. One channel per process, created
  lazily; the internal secret as call metadata (mTLS under PKI); message sizes set explicitly
  (16 MiB); `capacity()` cached with a short TTL and re-read on reconnect, checked with
  `contract.check_capacity`; `submit(request) -> Iterator[JobEvent]` (chunks reassembled by
  `ResultAssembler`); `cancel(job_id)`; `forget(file_ref)`. This lane is `mapping.py`'s first
  production caller: remove its vulture whitelist entry [W1 §4.5].
- `engine_client/errors.py`: the [MP §4.3] table as typed exceptions.
  `engine_client/request_builder.py`: `build_job_request(...)` from the frozen
  `config_snapshot`, the pipeline plan and the file's options. `fairness_key` = HMAC-SHA256 of
  the owner uuid under the deployment secret, truncated to the 16 bytes of `FairnessKey`. It
  fills `required_features` from `contract.required_features(request)` and raises
  `EngineFeatureMissing` rather than send a field the engine did not advertise.
  `engine_client/progress.py`: engine stage → `TranscriptionStage`, the 0.22 → 0.6 band, at most
  one frame per second, **no DB session per emit**.
- `tasks/transcription/engine_task.py`: Celery task `transcription.engine_job` on a new
  I/O-bound queue `engine` (threads; no GPU reservation). Decide the consumer after reading
  `docker-compose.yml` and `core/queues.py`: the default is to add the queue to the existing
  `celery-cloud-asr-worker` (network-bound, present in every deployment shape) and not to add a
  service. The task keeps `transcription_heartbeat:{task_id}` alive while the stream is open,
  polls `transcription_cancel:{task_id}` at most every 2 s and forwards `Jobs.Cancel`, maps
  errors, and returns the `RawInferenceResult`-shaped dict (`audio_path = ""`, as L1-B's mapper
  sets it).
  `RESOURCE_EXHAUSTED` → `self.retry(countdown = retry_after + jitter)`; the task does not sleep
  on a thread.
- **Chain when the engine serves the file:** `preprocess` (lite) → `engine_job` → finalize and
  save → postprocess → enrich. The finalize-and-save step calls the **same** functions the GPU
  task calls today (`Engine.run_cpu_finalize`, `_process_and_save_critical`), extracted so both
  paths share one implementation; it runs on a CPU queue and holds no GPU slot.
- **Preprocess-lite.** When the engine will decode the file, `preprocess` skips the ffmpeg WAV
  extraction and the waveform task; metadata extraction and the playback rendition stay. The
  engine reads the original by S3 key (`source.s3`).
- **Routing.** DB-backed `SystemSettings` with coded defaults in `core/constants.py`:
  `engine.pipeline_backend` (`python` | `engine`, default `python` until G3) and
  `engine.engine_families` (default empty; the coordinator adds `parakeet`, `whisper`,
  `external` as each passes its G2 rows). A family that is not enabled runs on the Python path.
  An explicit Parakeet request while Parakeet is not enabled is refused at dispatch (409
  `asr_family_unavailable`), never silently run on Whisper.
- **Cloud and BYO providers.** In `_run_parallel_cloud_asr_and_diarization`, the diarization leg
  becomes an engine job with `asr.family = external`, no transcript and `assembly.mode = raw`
  when `external` is enabled. That is the diarization-only job the Wave 1 engine already serves
  (feature `jobs.diarize`). The provider call and the engine job still run in parallel, as
  today; Python merges turns into the provider's words with the existing `assign_speakers`.
- **Waveform.** `JobResult.waveform` (the three stored resolutions, [W1 §2.6 F19]) is written
  through `_save_waveform_data`.
- **Provenance.** `asr_provider = ot-engine/<runtime>`, `asr_model`, `engine_version`,
  `kernel_tier`, `math`, `asr_routing_reason`, the timing offset applied, and the engine
  `stage_timings` (with `transfer` and `decode`) into L1-H's stage records, through
  `record_transcription_run`.
- **Erasure.** `purge_media_file` calls `Jobs.Forget(file_ref)`; a failure is PARTIAL in the
  erasure receipt (new store entry `engine_job_cache`).

### 8.4 Tests (red first; unit, with an in-process fake `Jobs` servicer from the generated stubs)

- `test_engine_status_mapping.py`: one parametrised row per line of [MP §4.3]. **Watch it fail**
  against a mapper that treats everything as `INTERNAL`.
- `test_engine_request_builder.py`: every `config_snapshot` option lands in the right field; the
  serialised request contains no user id and no owner uuid; an unadvertised feature raises;
  a major contract mismatch is refused.
- `test_engine_job_progress.py`: stage mapping; ≤ 1 frame per second (fake clock); no session
  factory call per emit.
- `test_engine_job_cancel_and_heartbeat.py`: the cancel key leads to `Cancel` within one poll;
  the heartbeat is refreshed while the stream is open and not after.
- `test_engine_routing.py`: `python` backend → today's chain; enabled family → `engine_job` on
  queue `engine`; family not enabled → Python; explicit Parakeet not enabled → 409; a cloud
  provider job carries `external`. `test_task_routes_complete.py` updated.
- `test_preprocess_lite.py`: no extraction and no waveform dispatch on the engine path. **Watch
  it fail** first.
- `test_engine_finalize_shared.py`: a result with an empty `audio_path` finalizes and saves
  without touching the file system; the waveform is stored once.
- `test_purge_calls_engine_forget.py`: called once per registered engine; failure → PARTIAL.
- **[M2]** Upload → engine → transcript on the fresh stack; cancel reaches CANCELLED within 2 s;
  a resubmitted `job_id` reattaches after `./opentr.sh restart-backend --only <worker>`.

### 8.5 Commands

```bash
cd .claude/worktrees/L2-F
PY=/mnt/nvm/repos/transcribe-app/backend/venv/bin
$PY/pytest -v backend/tests/unit/test_engine_status_mapping.py backend/tests/unit/test_engine_request_builder.py \
  backend/tests/unit/test_engine_job_progress.py backend/tests/unit/test_engine_job_cancel_and_heartbeat.py \
  backend/tests/unit/test_engine_routing.py backend/tests/unit/test_preprocess_lite.py \
  backend/tests/unit/test_engine_finalize_shared.py backend/tests/unit/test_purge_calls_engine_forget.py \
  backend/tests/unit/test_transcription_stage_wire.py backend/tests/unit/test_task_routes_complete.py
python3 scripts/audit-session-lifetime.py
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)
```

### 8.6 Commits

1. `feat(engine): add the engine gRPC client and status mapping`
2. `feat(transcription): add the engine_job task and backend routing`
3. `feat(transcription): skip audio extraction when the engine decodes`
4. `feat(transcription): send cloud ASR diarization to the engine`
5. `feat(transcription): store engine waveform peaks and provenance`
6. `feat(privacy): forget engine job state on media purge`

### 8.7 Acceptance, and the metric

- §8.4 green; no handler or task blocks on a sleep; the default stays `python`.
- **Metrics moved:** decodes per file (3–4 → 1); GPU-slot time spent on DB writes (→ 0); the
  preprocess stage (no WAV write). **Measured by** the persisted stage records (L1-H) against
  baseline row B2, and `ot_engine_decode_bytes_read_total`.

- **Model / effort:** sonnet / high.

---

## 9. L2-N: measurement harness for G2

### 9.1 Why

Every G2 row must be produced by a tool, against the Wave 0 baseline, on one stack built once.
Wave 0's tools drive the Python pipeline. They need an engine switch, and five G2 rows have no
tool yet (transfer bytes, batch sizes, fairness, cancel latency, RSS per job).

For each addition the two review questions of the global rules are answered in the commit body:
what it proves that no other step proves, and that it reuses the one `--fresh v080` stack.

### 9.2 Read first

- [W0 §2, §4, §8]; `scripts/run_benchmark.py`, `scripts/bench_parallel/{cli,backend_api,runner}.py`,
  `scripts/export_hypotheses.py`, `scripts/parity_gate.py`,
  `docs/benchmark-corpus/parity_thresholds.json`; `opentr.sh` `bench)` arm and the engine
  overlay block from L1-F; `backend/tests/unit/test_run_benchmark_gpu_targets.py`.
- [MP §3.9, §3.11.1, §3.11.3] (metric names) and the Prometheus text exposition format:
  https://prometheus.io/docs/instrumenting/exposition_formats/. Use `prometheus_client.parser`
  (already a backend dependency) to parse; do not write a parser.

### 9.3 Files and changes

- `scripts/run_benchmark.py`, `opentr.sh`: `--pipeline-backend python|engine`, `--asr-family`,
  `--asr-model`, next to L1-F's `BENCH_DIAR_ENGINE` [W1 §8.4]; `--pipeline-backend engine`
  implies the engine as the diarization engine. The engine overlays and `ENGINE_GPU_DEVICE_ID`
  are already in the bench lists and the GPU-0 guard from L1-F; assert it, do not add them twice.
- `scripts/bench_parallel/`: before a run, set `engine.pipeline_backend`,
  `engine.engine_families` and the user's `asr_family` / model through the admin API
  (`backend_api`), and record them in `metrics.json`. **Provenance assertion:** every file's
  `asr_provider` must equal the requested engine runtime; a file served by the Python path marks
  the level `stable = 'fallback'` and the run exits non-zero (L0-A's rule, extended).
- `scripts/engine_metrics_scrape.py`: reads the engine's `/metrics` before and after a run from
  **inside the stack network** (the port is never published) and writes `eff.json`: H2D and D2H
  bytes per audio hour by kind and family, pageable copies, CPU front-end seconds per audio
  hour, mean batch size and queue p95 per model, VRAM peak by kind, time to first audio.
- `scripts/bench_parallel/fairness.py`: solo RTF of the shortest ladder file, then the same
  file inside a concurrency-8 mix; reports the ratio.
- `scripts/engine_probes.py cancel|reattach|rss|shadow-assembly`: cancel latency; reattach of a
  resubmitted `job_id`; the engine's **anonymous** memory (`RssAnon`) plus the decoder child's
  RSS, per in-flight job, while the 4.7 h file runs ([W1 §6] defines the bound that way: the
  spool mapping is file-backed and reclaimable); the
  shadow diff of §6.1 (a direct `Jobs.Submit` with `assembly.mode = assigned` from inside the
  backend container, compared with the stored transcript).
- `docs/benchmark-corpus/parity_thresholds.json`: add the keys G2 needs and Wave 0 did not seed
  (`fairness.short_file_ratio_min`, `lid.wrong_routes_max`, `rss.per_job_mb_max`,
  `cancel.latency_s_max`, `light.word_coverage_min`), each with a `"why"`.

### 9.4 Tests (red first; fake runners, no stack)

`backend/tests/unit/test_bench_engine_backend.py` (`--pipeline-backend engine` selects the
engine for ASR and diarization and sets the three settings; **watch it fail** on the current
tree),
`test_engine_metrics_scrape.py` (a committed `/metrics` text fixture → the expected `eff.json`,
including the per-audio-hour division), `test_bench_fairness_ratio.py`,
`test_bench_engine_provenance.py` (a Python-served file fails the level),
`test_engine_probes_cli.py` (`--help`, argument validation), and `test_parity_gate.py` extended
for the new keys.

### 9.5 Commands and commits

```bash
cd .claude/worktrees/L2-N
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_bench_engine_backend.py \
  backend/tests/unit/test_engine_metrics_scrape.py backend/tests/unit/test_bench_fairness_ratio.py \
  backend/tests/unit/test_bench_engine_provenance.py backend/tests/unit/test_engine_probes_cli.py \
  backend/tests/unit/test_parity_gate.py backend/tests/unit/test_run_benchmark_gpu_targets.py
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)
```

1. `feat(bench): run benchmark phases through the engine`
2. `feat(bench): scrape engine transfer and batching metrics`
3. `feat(bench): add fairness, cancel, memory and shadow probes`
4. `chore(parity): add the Wave 2 gate keys`

### 9.6 Acceptance, and the metric

Every row of §19 names a command from this lane or from Wave 0. **Metric moved:** none; this
lane is how the others are measured.

- **Model / effort:** sonnet / medium.

---

## 10. L2-A: Parakeet path (scriptrs adapter, slices, words, calibration)

### 10.1 Why

- Parakeet is the speed family: the G5 target of ≥ 250× solo and ≥ 300× aggregate on the 3080 Ti
  rests on it, against 63–73× today ([R §2], [MP §1]).
- Three facts of scriptrs 0.5.1 shape the adapter (table at the top): a request is the whole
  audio in host f32; the scheduler serves the oldest request first; its shape cache takes half
  of free VRAM. Unhandled, they break the RSS gate, the fairness gate and the 12 GB budget.
- Its timestamps are token times on an 80 ms grid. Words and a per-model bias correction are
  ours to build [MP §3.7].

### 10.2 Read first

- [MP §3.5 "Fairness", §3.6, §3.7]; [CR §5.7 "Parakeet", §5.8]; [R §6]; [RC §3.1 W1, W2; E23].
- scriptrs at the tag L1-J pins: README (model files, long-form, scheduler, precision modes, the
  cuBLAS requirement) and CHANGELOG (0.5.1: token timestamps at window seams);
  `src/scheduler.rs` (module doc; `SchedulerConfig` and its `validate`; `submit` / `try_submit`;
  `PendingTranscription`: dropping it cancels windows that have not started);
  `src/long_form.rs` (`LongFormConfig`, `LongFormMode::{Fast, Vad}`, `OverlapChunkConfig`);
  `src/language.rs` (`LanguageSelection`, `ParakeetLanguage::from_code`,
  `detect_language_from_tokens`); `src/deployment.rs` (`ParakeetDeployment::{v2, v3}`,
  `supports_language`); `src/models.rs` (`ModelBundle::from_native_dir`, `Precision`);
  `src/types.rs` (`TimedToken`); `src/cuda/model.rs` (the shape cache).
- dialogrs `words.rs` (https://github.com/avencera/dialogrs, Apache-2.0): the token → word rule.
  Port it with attribution in the file header and a NOTICE line.
- [W1 §15.1] (U1: `CacheBudget::{ShareOfFree, Bytes}`, set at model load and in
  `SchedulerConfig`, covering both caches), [W1 §13] (how the fork is activated),
  `engine/upstream/UPSTREAM_PRS.md`; U5 and U7 in [W1 §15.5].
- `tools/engine-spikes/` `spike-parakeet` word assembly and its unit test (L0-E): the starting
  point for `words.rs`. The spike workspace stays as it is until L5-A retires it [W1 §21 V19].
- Wave 0: **S2** (WER, raw and bias-corrected timing, the v2 and v3 bias constants, VRAM against
  batch, cache growth, the fairness run, the ± 80 ms snap variant), **S7** (load order), **S14**
  (scheduler knee), **S12** (front-end CPU cost and feature bytes).

### 10.3 Files and design (`engine/crates/ot-engine-asr/src/parakeet/`)

- **Commit 1 activates the fork** if U1 is not in the pinned upstream tag (a one-line `[patch]`
  change that L1-J prepared) and sets `CacheBudget::Bytes` from the profile.
- **Dependency.** `scriptrs` through L1-J's `[patch]`, exact pin, `default-features = false`,
  features `cuda` and `long-form`. Not `online` (no runtime downloads, D2). Not `vad`: the engine
  VAD decides what is sent. The whole module is behind the crate feature `parakeet`; the CPU
  engine build has no Parakeet [MP §3.11.4 `cpu` profile].
- **Pins.** Sets `parakeet-tdt-0_6b-v3` and `-v2` in `engine/models/manifest.toml` (repository,
  revision, files; hashes locked in M2). The model dir is the hub-cache snapshot (§2.5).
- `mod.rs`: `ParakeetBackend` implements `AsrBackend` and L2-C's `ModelLoader`. One
  `TranscriptionScheduler` per loaded model, built with
  `LongFormTranscriptionPipeline::…::into_scheduler_with_config(LongFormConfig { mode: Fast, .. },
  SchedulerConfig { .. })`. The scheduler sits behind a small trait `SliceScheduler` so every
  test runs on a fake.
- **Profile mapping.** `[models.<id>.batching]`: `max_batch` → `SchedulerConfig::max_batch`;
  `max_queue_delay_us` → `batch_wait`. New keys under `[models.<id>.scriptrs]` (extend L1-K's
  schema in this lane): `decoder_rows`, `frames_per_batch`, `min_batch`, `feature_workers`,
  `max_requests`, `cache_budget_mb`. Values from S14 and S7. scriptrs requires
  `decoder_rows ≥ max_batch`; validate at config load, not at first job.
- `slices.rs`: **the slice planner (required, not optional).** A job is submitted as slices,
  each one contiguous range read (`read_f32`) from the spool into its own `Arc<[f32]>`:
  - target length `slice_target_s` (provisional 300 s = 19 MB of f32);
  - the cut is placed in the **longest VAD non-speech gap** between `slice_min_s` (240) and
    `slice_max_s` (600) after the slice start, so no word is split and no cross-slice merge is
    needed (scriptrs still merges its own 30 s / 8 s-overlap windows inside a slice);
  - no gap of at least `min_cut_silence_ms` (300) in that range → a hard cut at `slice_max_s`,
    at the lowest-energy 20 ms frame of the last 5 s, counted in
    `ot_engine_parakeet_hard_seams_total`;
  - with `vad.enabled` (default for Parakeet), non-speech longer than `vad.skip_silence_s`
    (10 s) is not submitted. Upstream measured VAD chunking hurting far-field Parakeet
    [CR §5.6], so VAD only skips long silence and places cuts; it never makes short windows;
  - token times are slice-relative; the planner's offset restores file time.
- `rotation.rs`: **fairness.** scriptrs serves requests oldest first, so the unit of fairness is
  the slice. The adapter holds a cursor per job and submits the next slice chosen by class, then
  round-robin by `fairness_key`, then by job. Each job has at most `slices_in_flight_per_job`
  (2) slices outstanding, which also bounds its host f32 (≤ 77 MB at the hard maximum).
  `try_submit` returning `SchedulerFull` parks the slice until a completion wakes the rotation
  (a channel, never a sleep loop). Blocking `PendingTranscription::wait()` calls run on a bounded
  waiter pool (`max_slices_in_flight`). Wave 4's re-decode windows enter here as class `Live`.
  This is the v0.8.0 answer without U5; a finished slice is also the progress unit, so U7 is not
  needed.
- **Cancel.** The job's token drops its pending slices (scriptrs cancels windows that have not
  started) and stops the cursor. Latency is at most the in-flight batch.
- **Language.** A scheduler has one `LanguageSelection` for all requests. Wave 2 uses `Auto`
  (scriptrs picks inside the model's allow-list). The job's routed language (user or LID) is
  compared with the language the tokens carry; a mismatch feeds L2-K's safety net. The lane
  drafts an upstream proposal "per-request `TranscriptionConfig` on `submit`" as **U12** in
  L1-I's ledger (code paths: `scheduler.rs` `Planner`, `queue`), and does not patch the fork
  (§23 Q1).
- **v2 / v3.** An explicit model id wins. Otherwise v3. v2 is used only when the operator
  installed and selected it; the two are separate weights and are never both pinned.
- `words.rs`: the dialogrs rule: a token that starts a word (the vocabulary's word-boundary
  marker) opens a word; other tokens extend it; punctuation attaches to the word before it. Word
  start = first token start, end = last token end, `probability` = mean token confidence.
- **Calibration.** `timing_offset_ms` from the descriptor (the S2 constant for the model),
  through `calibration::apply_offset`, once, before `validate_words`. The ± 80 ms onset snap is
  built only if S2 showed a gain; it needs segmentation posteriors, so it would be an assemble
  step in L2-E, not adapter code. Default: not built.
- **Governor.** Weights and workspace bytes from the profile's `[models.<id>.vram]`. The
  workspace lease equals `cache_budget_mb`, passed to the fork's knob (PR U1 covers both of
  scriptrs' caches, [W1 §2.6 F13]). If S7 chose the load-order workaround, the registry loads
  Parakeet last (§3.2 rule 6).
- **Transfer accounting.** Per slice: uploaded feature bytes (frames × mel bins × 4) as
  `h2d{kind="features"}`, token bytes as `d2h{kind="tokens"}`, exact from the shapes. The CPU
  front-end time inside scriptrs' workers is not observable from outside; G2 reports the S12
  rate for it and says so.
- `examples/asr_file.rs` gains `--backend parakeet-tdt-0_6b-v3|-v2` behind `parakeet`.

### 10.4 Tests (red first; all on the fake scheduler unless marked)

- `words_from_tokens_match_dialogrs_fixtures` (punctuation, apostrophes, numbers, the 0.5.1 seam
  case). **Watch it fail** against a whitespace split.
- `word_probability_is_mean_token_confidence`.
- `calibration_is_applied_exactly_once` (a 110 ms offset shifts words by 110 ms, not 220).
- `slice_cut_lands_in_longest_silence`; `hard_seam_when_no_silence_increments_metric`;
  `long_silence_is_not_submitted`; `slice_never_exceeds_slice_max`;
  `slice_offsets_restore_file_times`.
- `four_hour_job_and_thirty_second_job_interleave`: with a FIFO fake, the short job's slice is
  submitted before the long job's third slice. **Watch it fail** against "submit every slice at
  once".
- `in_flight_cap_bounds_host_pcm_bytes`; `fairness_keys_alternate_within_a_class`;
  `scheduler_full_parks_without_spinning`; `cancel_drops_pending_and_stops_the_cursor`.
- `profile_maps_to_scheduler_config_and_rejects_rows_below_max_batch`.
- `descriptor_languages_equal_scriptrs_v3` (feature `parakeet`, compile-only dependency on the enum).
- `every_parakeet_result_passes_validate_words`.
- **[T2a]** `asr_file --backend parakeet-tdt-0_6b-v3` on AMI test-16 and ICSI s8 → WER and
  timing against the baseline; the result must be within S2's numbers.
- **[M2]** G2 Parakeet rows; fairness ratio; VRAM with the cache bound; RSS per job on the 4.7 h
  file.

### 10.5 Commands

```bash
cd .claude/worktrees/L2-A
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L2-A
(cd engine && cargo fmt --all -- --check \
  && cargo clippy -p ot-engine-asr --all-targets --features test-fakes -- -D warnings \
  && cargo clippy -p ot-engine-asr --all-targets --features parakeet,test-fakes -- -D warnings \
  && cargo test -p ot-engine-asr --features test-fakes --locked parakeet \
  && cargo test -p ot-engine-asr --features parakeet,test-fakes --locked descriptor_languages \
  && cargo deny check)
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)
```

### 10.6 Commits

1. `build(engine): activate the pinned scriptrs fork` (only if U1 is unmerged)
2. `feat(engine): add Parakeet token-to-word assembly`
3. `feat(engine): add the Parakeet slice planner`
4. `feat(engine): add the scriptrs scheduler adapter with job rotation`
5. `feat(engine): wire Parakeet into the governor and the model pins`
6. `docs(upstream): propose per-request config for the scriptrs scheduler`

### 10.7 Acceptance, and the metric

- §10.4 green; no `unsafe`; no code path builds a whole-file f32 buffer (a unit test on the
  planner's byte accounting).
- **Metrics moved and how measured** (M2, L2-N tools, keys in `parity_thresholds.json`):
  solo RTF ≥ 250× on the ladder (`run_benchmark.py --pipeline-backend engine --asr-family
  parakeet`); WER ≤ baseline on English sets, ≤ baseline + 1 pp on other covered languages;
  median Δstart after calibration ≤ 80 ms and ≥ 90% of words within 200 ms; WSER ≤ baseline
  + 1.0 pp (`score_asr_parity.py`, `parity_gate.py --family parakeet`); shortest-file RTF at
  concurrency 8 ≥ 40% of solo (`fairness.py`); host RSS per job ≤ 300 MB
  (`engine_probes.py rss`); Parakeet VRAM = weights + `cache_budget_mb` ± 10%
  (`engine_metrics_scrape.py`).

- **Model / effort:** sonnet / high.

---

## 11. L2-B: Whisper path on the CTranslate2 bridge, and the shared word-assembly module

### 11.1 Why

- Whisper covers the 99 languages and translation Parakeet does not. It is the same model as the
  v0.7.0 baseline, so it **must match** it [MP §8.2].
- D14: the bridge is the first working Whisper and then the fallback and parity reference; it
  leaves the GPU path at GN. What must outlive it is written once here: the window planner, the
  prompt builder, the word-assembly module and the fixtures (§2.6).
- v0.7.0 never batches across files ([A §7] item 2). The bridge's window scheduler does; that is
  the G2 row "aggregate ≥ 2× baseline".

### 11.2 Read first

- [MP §3.5 item 1 (the Whisper cap is applied before dispatch), §3.6 (both tables), §3.11.1
  ("the bridge gets no device-input work")]; [WS §3.3, §4, §5 rows 2, 19, 20, §7]; [CR §5.7];
  [RC §2.1, E24].
- docs.rs for the pinned 0.11.x of **`ct2rs-sys`** (`Whisper::{new, encode, generate,
  detect_language, align, n_mels, is_multilingual, num_queued_batches}`, `StorageView::new`,
  `WhisperOptions`, `WhisperGenerationResult`, `WhisperAlignmentResult`,
  `WhisperTokenAlignment`, `Config`, cargo features) and of `ct2rs` (`tokenizers::hf`). The
  high-level `ct2rs::Whisper` takes one request's samples and is not used.
- CTranslate2 docs: https://opennmt.net/CTranslate2/guides/transformers.html#whisper,
  https://opennmt.net/CTranslate2/python/ctranslate2.models.Whisper.html (`generate`, `align`,
  `detect_language` semantics), the quantization page (`int8_float16`), environment variables.
- faster-whisper **v1.2.1**: `transcribe.py` (`BatchedInferencePipeline.transcribe` `:254`,
  `_batched_segments_generator` `:581`, `generate_segment_batched` `:174`, `get_prompt`,
  `_split_segments_by_timestamps` `:1060`, `add_word_timestamps` `:1603`, `find_alignment`
  `:1734`, `detect_language` `:1810`, `restore_speech_timestamps` `:1888`,
  `get_suppressed_tokens` `:1928`, `merge_punctuations` `:1954`), `vad.py` (`VadOptions`,
  `get_speech_timestamps` `:51`, `collect_chunks` `:220`, `SpeechTimestampsMap` `:285`),
  `feature_extractor.py`, `tokenizer.py` (`split_to_word_tokens`).
- This repo: `backend/app/transcription/transcriber.py` (`_transcribe_once` `:381` for the exact
  arguments v0.7.0 passes; `_resolve_task_and_language` `:83`; `_collect_segments` `:181`;
  `_validate_word_timestamps` `:35`; `_interpolate_low_confidence_words` `:133`),
  `crisperwhisper_normalize.py`, `transcription/config.py` (compute type and batch size rules),
  `backend/app/transcription/CLAUDE.md`, `tests/unit/test_crisperwhisper_normalize.py`.
- Before writing a log-mel: `mel_spec` on docs.rs and the mel code inside `ct2rs`. Use one if it
  matches faster-whisper's `feature_extractor.py` within the bound below; otherwise port that
  file on `realfft` and say why in the commit.
- Wave 0: **S3** (gap between ct2rs `align` + our word port and faster-whisper; whether
  `generate_segments` matches; runtime libraries; CrisperWhisper output; RT at batch 8 and 16),
  **S5** (CT2 and cudakit in one process; allocator bound), **S7**, **S14** (CT2 knee), **S12**
  (feature CPU cost; alignment D2H).

### 11.3 Files and design (`engine/crates/ot-engine-asr/src/whisper/`)

- `plan.rs`: `WhisperPlanner` (`WindowPlanner`). A port of `get_speech_timestamps` (user VAD
  parameters, `max_speech_duration_s = 30`) and `collect_chunks(max_duration = 30)`, applied to
  `VadFrames`. A window is a list of spans; `TimeMap` (port of `SpeechTimestampsMap`) restores
  file times. Incremental: a window is released when its last span is final.
- `features.rs`: log-mel (80 or 128 bins from the model's `preprocessor_config.json`), computed
  on the **un-padded** window (waveform padded by 160 samples, last frame dropped, `max − 8` over
  the window's own frames) and then zero-padded **as features** to 3000 frames, exactly as
  faster-whisper does ([WN §1 F13]: padding the waveform instead changes the output). A bounded
  worker pool writes into reused host buffers. They are not `PinnedPool` blocks: those are
  write-only, and CTranslate2 makes its own copy from the slice it is given.
- `prompt.rs`: the tokenizer (`tokenizer.json` from the model dir), a port of `get_prompt` (sot
  sequence, language, task, no-timestamps, hotwords, initial prompt and its truncation),
  suppressed tokens, and word-token splitting.
- `runtime.rs`: the trait of §2.4 and `FakeRuntime` (feature `test-fakes`).
- `ct2.rs`: `WhisperRuntime` on `ct2rs_sys::Whisper`. Crate features `ct2` (CPU) and `ct2-cuda`.
  It sets the CT2 allocator environment before the first call (§3.2 rule 7) and calls
  `encode(features, to_cpu = false)`, so the encoder output stays on the device for LID,
  `generate` and `align`. The compute type is the one the baseline run recorded (B3 provenance),
  held in the profile key `models.<id>.compute_type`, so the comparison is like for like. Record
  the CTranslate2 version the pinned `ct2rs-sys` builds; the baseline runs 4.8.4.
- **The `-ct2` image flavour is this lane's** ([W1 §3.4]: Wave 1 builds only the driver-only
  one). `engine/docker/Dockerfile` gains a `-ct2` target built with `ct2-cuda` and carrying
  exactly the runtime libraries S3 listed; `docker-compose.engine-gpu.yml` selects it while the
  bridge is the GPU Whisper, and `docker-compose.engine.yml` mounts the hub cache read-only
  (§2.5). Trivy runs on it in the sweep.
- **Pins.** One set per Whisper model in `engine/models/manifest.toml`, default models first
  (`whisper-large-v3-turbo`, `whisper-large-v3`, `whisper-base` for LID).
- `scheduler.rs`: **the cross-request window scheduler.** Windows of all jobs → feature workers →
  L2-C's `BatcherCore<WhisperWindow, DecodeKey>` → one runner thread: `encode` → (for jobs with
  `language = auto`, `detect_language` on that job's first window, once) → `generate` → `align`
  → results to the CPU pool. `DecodeKey` holds what CTranslate2 applies per call (model, beam,
  patience, length penalty, repetition penalty, no-repeat n-gram, max new tokens, suppress
  flags). Language, task, hotwords and prompt are per row, so jobs that differ only in those
  share batches. Batch classes and delays come from `[models.<id>.batching]`. A `generate` call
  cannot be shortened, so `live_open_max_batch` is applied before dispatch (inactive until
  Wave 4). A CT2 out-of-memory error becomes `AsrError::Oom` and follows §3.2 rule 5.
- `words.rs` (**shared with `ot-whisper`**): a port of `add_word_timestamps` over `Alignment`:
  the post-CT2 half of `find_alignment` (jump points, word boundaries from the token split,
  frame × 0.02 s), `merge_punctuations`, the median and maximum duration clamp, sentence-end
  clipping. The batched pipeline v0.7.0 runs sets `hallucination_silence_threshold = None`,
  uses `temperatures[0]` only and applies no no-speech, log-prob or compression threshold
  ([WN §1 F12]); port what that path executes, accept the request field and record it as not
  applied, and do not build the fallback ladder here. No CTranslate2 type appears in its API.
- `post.rs`: `restore_speech_timestamps`, then the three v0.7.0 steps in their order: clamp words
  to the segment, `_validate_word_timestamps`, `_interpolate_low_confidence_words`; segments
  with `end ≤ start` are dropped.
- `task.rs`: a port of `_resolve_task_and_language`. `translate` on a model without translation:
  use an installed translation-capable model (large-v3, lazy load) and record it in provenance;
  if none is installed, transcribe with a warning, as today. An English-only model forces `en`.
- `crisper.rs`: a port of `normalize_crisperwhisper` and `_repair_timestamps`, selected by
  `word_normaliser = crisperwhisper`. CrisperWhisper is the CT2 model dir
  `nyrahealth/faster_CrisperWhisper`, `tier = restricted`, English only; nothing else differs.
- `mod.rs`: `WhisperBackend` (`AsrBackend`, `ModelLoader`). Model dirs are resolved offline
  from the hub cache at the pinned revision. Weights and per-class workspace bytes come from the
  profile's `[models.<id>.vram]` (S3/S7 values) and are registered as an external allocator with
  the governor (NVML probe, §5.3).
- **Transfer accounting.** Per batch: `B × n_mels × 3000 × 4` bytes as `h2d{kind="features"}`
  (exact). Tokens as `d2h{kind="tokens"}` (exact). The alignment matrix is downloaded inside
  CTranslate2; it is counted as `d2h{kind="alignment"}` from `text tokens × frames × 4` and
  marked as a declared estimate in the G2 report, checked against S12's nsys total.
- `examples/asr_file.rs` gains `--backend whisper-<id>` behind `ct2` / `ct2-cuda`.

**Recorder (commit 1).** `scripts/engine_fixtures/record_fw_reference.py` runs faster-whisper
1.2.1 with v0.7.0's exact arguments on ≤ 3 clips of ≤ 30 s (CPU, offline, rule 6) and records,
per clip: Silero probabilities; `get_speech_timestamps` and `collect_chunks` output; one
window's features; prompt token ids; generated tokens; the CT2 `align` result; words after
`add_word_timestamps`; after `restore_speech_timestamps`; after this repo's `_collect_segments`.
Models: `tiny` (80 mel bins) and `large-v3-turbo` (128) from the cache; CrisperWhisper is
"pending coordinator" if it is not cached. Output:
`engine/crates/ot-engine-asr/tests/fixtures/fw_words/<clip>/*.json` (< 3 MB in total).

### 11.4 Tests (red first)

Replay of the recorded fixtures, one stage at a time:

- `planner_windows_equal_faster_whisper`: identical spans from the recorded probabilities.
  **Watch it fail** against a planner that emits plain regions.
- `logmel_matches_faster_whisper`: max absolute difference ≤ 1e-4 (provisional; S3's bound).
- `prompt_tokens_equal_faster_whisper`: language, task, hotwords, initial prompt, an English-only
  model.
- `words_equal_faster_whisper_given_alignment`: identical word text; start and end equal at
  10 ms; probability within 1e-6. **Watch it fail** against "one word per token". This is the
  test LN-C reuses.
- `merge_punctuations_cases`; `restore_timestamps_over_concatenated_spans`.
- `v070_post_steps_equal_python` (validate and interpolate goldens from the Python functions).
- `crisperwhisper_normalise_equals_python` (goldens from the cases of
  `test_crisperwhisper_normalize.py`).
- `task_resolution_table`.

Scheduler, on `FakeRuntime`:

- `windows_of_two_jobs_share_one_batch`; `different_decode_keys_never_share_a_batch`;
  `language_is_detected_once_per_auto_job`; `results_carry_their_window_index`;
  `oom_halves_the_class_and_retries_once`; `cancel_removes_queued_windows`;
  `queue_full_returns_busy`; `every_whisper_result_passes_validate_words`.

Python: `backend/tests/unit/test_fw_reference_recorder.py` (the recorder's writer and schema,
no model).

- **[T2a]** `asr_file --backend whisper-large-v3-turbo` on AMI test-16 and the Karpathy
  10-minute clip: WER and word timing against the baseline, and a word-level diff against S3's
  `py/fw_reference.py` hypotheses.
- **[M2]** G2 Whisper rows; CrisperWhisper word rows (recorded, no bound); a translation job
  (large-v3 loads lazily and is evicted after `min_residency_s`); VRAM per batch class.

### 11.5 Commands

```bash
cd .claude/worktrees/L2-B
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L2-B
HF_HUB_OFFLINE=1 CUDA_VISIBLE_DEVICES= /mnt/nvm/repos/transcribe-app/backend/venv/bin/python \
  scripts/engine_fixtures/record_fw_reference.py --clips <≤3 clips> --models tiny,large-v3-turbo --device cpu
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_fw_reference_recorder.py
(cd engine && cargo fmt --all -- --check \
  && cargo clippy -p ot-engine-asr --all-targets --features test-fakes -- -D warnings \
  && cargo test -p ot-engine-asr --features test-fakes --locked whisper \
  && cargo check -p ot-engine-asr --features ct2 \
  && cargo check -p ot-engine-asr --features ct2-cuda \
  && cargo deny check)
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)
```

The two `cargo check` lines compile CTranslate2 (minutes). If the host lacks a CT2 build
dependency (a BLAS backend, cuDNN headers), record which and leave the compile to sweep T2a in
the engine builder image; do not install anything on the host.

### 11.6 Commits

1. `test(engine): record faster-whisper reference fixtures`
2. `feat(engine): port the faster-whisper window planner`
3. `feat(engine): add Whisper features and prompt building`
4. `feat(engine): port faster-whisper word timestamp assembly`
5. `feat(engine): add the CTranslate2 Whisper runtime`
6. `feat(engine): batch Whisper windows across requests`
7. `feat(engine): support CrisperWhisper as a Whisper weights variant`
8. `build(engine): add the ct2 image flavour and the model cache mount`

### 11.7 Acceptance, and the metric

- §11.4 green; CTranslate2 types appear only in `ct2.rs`; `words.rs`, `plan.rs`, `prompt.rs` and
  `post.rs` build without the `ct2` feature.
- **Metrics moved and how measured** (M2): WER ≤ baseline + 0.3 pp; median Δstart ≤ baseline
  + 10 ms; words within 200 ms ≥ baseline − 1 pp (`parity_gate.py --family whisper` on Tier S
  and the Karpathy clip); solo RTF ≥ baseline; **aggregate throughput at the best stable
  concurrency ≥ 2× baseline** (`run_benchmark.py --pipeline-backend engine --asr-family whisper`,
  with `ot_engine_model_batch_size` showing batches that mix jobs); D2H per audio hour recorded
  against the 80 MB budget; Whisper VRAM per batch class against S7.

- **Model / effort:** opus / high.

---

## 12. L2-K: language-ID routing

### 12.1 Why

Parakeet has no "none of my languages" answer. Given Japanese it writes fluent wrong text
(risk R17, [MP §3.6]). So the engine identifies the language whenever Parakeet could run,
including when the user picked Parakeet, and records why it routed as it did.

### 12.2 Read first

- [MP §3.6 "Language-ID step"]; [CR §5.6 "Routing rule"]; [RC E26]; [WS §5 row 18].
- `ct2rs-sys` `Whisper::detect_language` and CTranslate2's `detect_language` page; faster-whisper
  `detect_language` (`transcribe.py:1810`) for how probes are scored.
- Wave 0 **S9**: the LID model choice, probe count (1 against 3), `lid.min_confidence` (zero
  wrong routes on the non-European fixtures), the token-confidence threshold for the safety net.
  The Common Voice (CC0) fixture set L0-E committed: reuse it, do not add a second set.
- §2.3 (`LanguageIdentifier`), §2.4, §10.3 "Language", L2-C's registry.

### 12.3 Design (`ot-engine-asr/src/lid.rs`, `src/route.rs`)

- `WhisperLid<R: WhisperRuntime>` implements `LanguageIdentifier`. It uses a resident
  multilingual Whisper; if none is resident it loads `whisper-base` (lazy, evictable; CPU on the
  CPU build). Probes go through the Whisper scheduler as op `lid` (encode + `detect_language`,
  no `generate`), so they batch across jobs.
- **Probes.** Probe 0 is the first 30 s of speech: the Whisper planner's first window. Three
  verify probes sit at 25%, 50% and 75% of the declared duration and are scored when their audio
  has been decoded.
- **Early decision, later verification.** Routing is decided on probe 0, so ASR starts while the
  file is still decoding (§3.1). Verify probes can overturn it once.
- Engine TOML (`[lid]`, values from S9): `min_confidence`, `recheck_token_confidence`,
  `probe_s = 30`, `verify_probes = 3`, `fallback_model = "whisper-base"`.

**Routing table** (`P` = the Parakeet model's language set, from its descriptor):

| # | Family asked | Task | Language setting | LID on probe 0 | Result | `asr_routing_reason` |
|---|---|---|---|---|---|---|
| 1 | whisper | any | any | not run | Whisper | `user_choice` |
| 2 | auto | translate | any | not run | Whisper | `auto_task_translate` |
| 3 | auto | transcribe | a code ∉ P | not run | Whisper | `auto_language_not_supported` |
| 4 | auto | transcribe | auto, or a code ∈ P | ℓ ∈ P, p ≥ min | Parakeet | `auto_speed` |
| 5 | parakeet | transcribe | auto, or a code ∈ P | ℓ ∈ P, p ≥ min | Parakeet | `user_choice` |
| 6 | auto or parakeet | transcribe | any | ℓ ∉ P, p ≥ min | `on_unsupported`: `reroute` → Whisper with `language = auto`; `fail` → `INVALID_ARGUMENT` | `lid_unsupported_language` |
| 7 | auto | transcribe | auto, or a code ∈ P | p < min | Whisper | `lid_low_confidence` |
| 8 | parakeet | transcribe | any | p < min | `reroute` → Whisper; `fail` → stay on Parakeet (the safety net still watches) | `lid_low_confidence` / `user_choice` |
| 9 | parakeet | translate or a code ∉ P | — | not run | `on_unsupported` as row 6 | `lid_unsupported_language` |
| 10 | on Parakeet | — | — | ≥ 2 of 3 verify probes say ℓ ∉ P with p ≥ min | reroute to Whisper, once | `lid_recheck` |
| 11 | on Parakeet | — | — | mean token confidence of the first 2 min of speech < `recheck_token_confidence` | score the verify probes now; reroute once if rows 6 or 7 would apply | `lid_recheck` |

A reroute discards the job's Parakeet windows and restarts ASR on Whisper from the spool; the
wasted time is reported as `stage_timings.asr_rerouted_s`. Per-window mixed-language routing is
out of scope [MP §3.6]. Rows 2 and 3 add two reason values to the master plan's list (§22).

### 12.4 Tests (red first)

- `routing_table`: one case per row. **Watch it fail** against a router that ignores LID (user
  Parakeet + `ja` must reach Whisper).
- `non_european_fixtures_never_reach_parakeet`: the recorded S9 probabilities of every ja, zh, ar
  and hi fixture clip, committed as `tests/fixtures/lid/s9_probs.json`, route to Whisper for
  both `auto` and explicit Parakeet. **Watched failing** before the router exists.
- `verify_probes_reroute_once`; `low_token_confidence_reroutes_once`; `never_reroutes_twice`.
- `fail_mode_errors_on_confident_unsupported`.
- `lid_uses_resident_whisper_else_loads_base` (fake registry).
- `lid_probes_batch_across_jobs_and_never_generate` (`FakeRuntime` call counts).
- `parakeet_language_set_comes_from_the_descriptor`; `routing_reason_reaches_the_result`.
- **[T2a]** Real LID on the fixture clips (`asr_file --lid-only`, GPU turbo and CPU base):
  agrees with S9. **[M2]** G2 LID row: every non-European clip and the recorded multi-language
  set go to Whisper when Parakeet is requested; LID accuracy per language recorded.

### 12.5 Commands, commits, acceptance, metric

```bash
cd .claude/worktrees/L2-K
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L2-K
(cd engine && cargo fmt --all -- --check && cargo clippy -p ot-engine-asr --all-targets --features test-fakes -- -D warnings \
  && cargo test -p ot-engine-asr --features test-fakes --locked lid route && cargo deny check)
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)
```

1. `feat(engine): identify the spoken language with Whisper`
2. `feat(engine): route ASR families by language`
3. `feat(engine): reroute once when Parakeet output looks wrong`

- **Acceptance:** §12.4 green; thresholds are config, not constants.
- **Metric moved:** wrong routes to Parakeet (target 0, key `lid.wrong_routes_max`). **Cost
  measured:** `ot_engine_model_compute_seconds{op="lid"}` per job and the share of jobs with
  `asr_rerouted_s > 0`.

- **Model / effort:** sonnet / high.

---

## 13. L2-I: lightweight Whisper tier and the CPU int8 engine build

### 13.1 Why

Small systems: 4 GB cards (#511), CPU-only and lite hosts (#1231's companion), and very high
throughput. Selectable, never the default [MP §3.7]. D19: CTranslate2 int8 stays the CPU Whisper
through v0.8.x.

### 13.2 Read first

- [MP §3.7 (candidate table and the five criteria), §3.11.4 (`cpu` profile), §11 D19]; Wave 0
  **S9** (per candidate: WER, timing, RT, VRAM/RAM; the distil verdict).
- `ct2rs-sys` cargo features for CPU backends and CTranslate2's installation and quantization
  pages (which BLAS backend, int8 on CPU, thread settings).
- `engine/docker/Dockerfile` (L1-A), `engine/config/profiles/cpu.toml` (L1-K),
  `backend/app/transcription/config.py` (today's compute-type and lightweight rules),
  `backend/app/core/local_asr_catalog.py` (L2-H), `rules/docker.md`.

### 13.3 Changes

1. **Catalog.** `tier = light` on `small`, `base` and their `.en` builds (already in the
   catalog). Add `distil-large-v3` (and v3.5) only if S9 passed its word timing; English only.
   Regenerate the descriptors and add the manifest sets.
2. **CPU build.** `ot-engine-server` features `cpu` + `ct2` (speakrs on CPU from L1-E, CTranslate2
   on CPU), with no CUDA feature. `ct2.rs` selects `Device::CPU`, `compute_type = int8` and the
   thread count from `[cpu] threads`. `engine/docker/Dockerfile` gains the `engine-lite` target
   (multi-stage, slim base, non-root). Wiring it into the lite deployment is L3-C.
3. **Profiles.** `[models.whisper-small.batching]` and `[models.whisper-base.batching]` in
   `defaults.toml`; `cpu.toml` gets `whisper-small` as its default with batch classes 1–4;
   compute type per model (`int8_float16` or `float16` on GPU, as v0.7.0 chooses) as a profile
   key. The light classes are sized so Whisper small + speakrs validate under
   `gpu.vram_budget_mb = 4000`.

### 13.4 Tests (red first)

- `test_light_tier_catalog.py`: tiers, licences and languages of each light entry; distil present
  only when the S9 flag in the lane brief says so.
- Rust `device_selection_table` (CPU profile → `Device::CPU` + int8; GPU profiles → the profile's
  compute type); `four_gb_budget_validates_with_light_models` (`config check` on a 4000 MB
  override); `light_models_have_word_timestamps`: the recorded `tiny` fixture through the whole
  host path passes `validate_words` (**watch it fail** with word timestamps switched off).
- `cargo tree -p ot-engine-server --no-default-features --features cpu,ct2 -i cudakit` prints nothing
  (added to L1-A's CI job as a step).
- **[M2]** G2 light row per adopted model (WER, timing, RTF, VRAM or RAM recorded; 100% of words
  timed); CPU int8 Whisper small completes the 0.5 h ladder file in the `engine-lite` image with
  no GPU attached.

### 13.5 Commands, commits, acceptance, metric

```bash
cd .claude/worktrees/L2-I
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L2-I
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_light_tier_catalog.py \
  backend/tests/unit/test_engine_model_catalog_generated.py
(cd engine && cargo clippy -p ot-engine-server --no-default-features --features cpu,ct2 --all-targets -- -D warnings \
  && cargo test -p ot-engine-asr -p ot-engine-config --features test-fakes --locked light device_selection four_gb)
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)
```

1. `feat(asr): mark the lightweight Whisper tier in the catalog`
2. `feat(engine): build a CPU int8 Whisper engine`
3. `feat(engine): add light-model batch classes and CPU profile values`

- **Metric moved:** the smallest system that completes a job: VRAM floor of Whisper small +
  speakrs (target < 4 GB) and CPU-only RTF on the 0.5 h file, both recorded in M2 and published
  as catalog notes by L2-R.

- **Model / effort:** sonnet / medium.

---

## 14. L2-L: licence-aware catalog, deployment profile, "Recommended", restricted downloads

### 14.1 Why

Owner ruling D4 and its follow-up: every model carries licence data; a self-hosted install may
pick any compatible model, including non-commercial ones such as CrisperWhisper, with the licence
shown when it is chosen; the hosted service offers only commercially usable models with word
timestamps; operators choose and download their own models, and the catalog marks a
"Recommended" pick per task.

### 14.2 Read first

- [MP §11 D4 and "D3/D4 follow-up", §3.7, §6.3 (what L4-I adds later)]; [WS §4, §9].
- The licence line of each model card (Whisper MIT; Parakeet CC-BY-4.0; distil-whisper MIT;
  CrisperWhisper CC-BY-NC-4.0, and Nyra Non-Commercial for 2.0); SPDX ids:
  https://spdx.org/licenses/.
- `backend/app/core/config.py:208` (`DEPLOYMENT_EDITION`), `core/capabilities.py` (`edition()`),
  `api/endpoints/{local_models.py,asr_local_model.py}`, `schemas/media.py`,
  `services/local_models/`, `NOTICE` and `test_notice_attribution.py`.
- `components/settings/localModels/{LocalModelLibrary,LocalModelRow}.svelte`,
  `PerFileModelSelect.svelte`; `frontend/CLAUDE.md` ("i18n").

### 14.3 Changes

1. **Data.** Verify and fill `licence_id`, `licence_url`, `commercial_use`,
   `acceptance_required` for every entry (fields exist from L2-H). Add `recommended_for`, with
   tasks `speed`, `multilingual`, `translation`, `light_gpu`, `cpu` (`live` is reserved for
   Wave 4). Provisional picks: Parakeet v3; Whisper large-v3-turbo; Whisper large-v3; Whisper
   small (or distil, English only, if adopted); Whisper small int8. L2-R confirms them from M2.
2. **Profile.** `services/asr/catalog_profile.py`: `catalog_profile()` is `hosted` when
   `edition() == "cloud"`; otherwise the `SystemSettings` key `asr.model_catalog_profile`
   (default `self_hosted`; an admin may tighten to `hosted`, never loosen a cloud build).
   `offered_models(profile)`: under `hosted`, only `commercial_use` models with word timestamps.
   No new env var; no second "edition" concept.
3. **One filter, every surface.** The catalog listing, download start, set-active, the per-file
   validator and the engine request builder all call `offered_models`. A model outside it is
   refused with 403 `model_not_offered_in_profile`.
4. **Engine.** `[catalog] profile` in the engine TOML. The registry refuses to load a model with
   `commercial_use = false` under `hosted`, and any model with `acceptance_required` without an
   acceptance record. Wave 2 has no acceptance store (L4-I adds it), so
   `services/asr/licence_acceptance.py::licence_accepted()` returns `False` and such models are
   neither offered nor loadable: fail closed.
5. **Restricted downloads.** For `tier = restricted`, the library row shows the licence name,
   its link and the non-commercial notice, and the existing download endpoint requires
   `acknowledged_licence_id` equal to the entry's id (400 otherwise), with the existing audit
   event. This is the "licence shown at selection" of D4, not the recorded acceptance of L4-I.
6. **UI.** A licence badge and a "Recommended" chip with a one-line reason on every model
   surface; VRAM estimate and languages; the profile shown read-only to admins. 12 locales;
   light and dark.
7. **Docs.** The docs-site model page gets a licence table generated from the catalog (the
   existing generated-table drift check), and `NOTICE` gains the CC-BY attributions.

### 14.4 Tests (red first)

- `test_hosted_profile_offers_only_commercial_models.py`: under `hosted`, CrisperWhisper is in no
  list and download, set-active, per-file and dispatch all refuse it. **Watch it fail** on the
  tree before the filter.
- `test_catalog_profile_resolution.py`: the cloud edition forces `hosted`; a community admin can
  tighten.
- `test_every_model_has_licence_data.py`: id, url and flag present; `restricted` implies
  `commercial_use = False`.
- `test_offered_models_call_sites.py`: an AST scan finds the five surfaces and fails when a new
  model-accepting endpoint does not call the filter.
- `test_restricted_download_needs_acknowledgement.py`;
  `test_acceptance_required_models_fail_closed.py`.
- `test_recommended_per_task.py`: among the models a profile offers, each task has exactly one
  recommendation and it is never a restricted model.
- Rust `registry_refuses_restricted_model_under_hosted_profile`.
- vitest for the badge, the chip and the acknowledgement dialog; `npm run check:i18n`.
- **[M2]** Browser check, light and dark, with the profile switched to `hosted`.

### 14.5 Commands, commits, acceptance, metric

```bash
cd .claude/worktrees/L2-L
PY=/mnt/nvm/repos/transcribe-app/backend/venv/bin
$PY/pytest -v backend/tests/unit/test_hosted_profile_offers_only_commercial_models.py \
  backend/tests/unit/test_catalog_profile_resolution.py backend/tests/unit/test_every_model_has_licence_data.py \
  backend/tests/unit/test_offered_models_call_sites.py backend/tests/unit/test_restricted_download_needs_acknowledgement.py \
  backend/tests/unit/test_acceptance_required_models_fail_closed.py backend/tests/unit/test_recommended_per_task.py \
  backend/tests/unit/test_notice_attribution.py
$PY/python scripts/generate-engine-model-catalog.py --check && python3 scripts/generate-openapi.py --check
(cd frontend && npm run check && npm run check:i18n && npm run test -- src/components/settings src/components/PerFileModelSelect)
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)
```

1. `feat(asr): record licence and recommendation data per model`
2. `feat(asr): filter the model catalog by deployment profile`
3. `feat(asr): require licence acknowledgement for restricted downloads`
4. `feat(engine): refuse models the catalog profile excludes`
5. `feat(frontend): show model licences and recommended picks`
6. `docs(asr): document model licences and deployment profiles`

- **Metric moved:** none in speed. The measurable outcome is the red-first hosted-profile test
  and the catalog notes (measured WER, timing, VRAM per model) L2-R publishes from M2.

- **Model / effort:** sonnet / medium.

---

## 15. L2-E: job service (`Jobs.Submit` over the stage DAG)

### 15.1 Why

This lane makes the pipeline run end to end and is where "requests and stages overlap" becomes
true (§3.1): one decode, ASR and diarization at once, windows of many jobs in shared batches,
bounded memory at any duration (#1073).

### 15.2 Read first

- [MP §3.1, §3.2, §3.8, §3.11.3 (the ensemble and backpressure rows), §4.2–4.4]; [CR §5.12, §6.3].
- L1-C's DAG, admission, reattach and cancellation APIs; L1-D's `PcmSpool` and error taxonomy;
  L1-E's diarizer trait; L1-B's feature-negotiation mechanism; §2.3, §3 and §12.3 of this plan.
- tonic docs (server streaming, `Status` and details, client-drop cancellation) and tokio docs
  (`spawn_blocking`, bounded `mpsc`, `tokio_util::sync::CancellationToken`), at the pinned
  versions. `backend/app/transcription/engine/job.py:126` (`RawInferenceResult`).

### 15.3 Files (`engine/crates/ot-engine-server/src/jobs/`)

- **This lane generalises L1-E's `jobs/diar_only.rs`** into the full pipeline. The
  diarization-only path becomes one branch of `pipeline.rs` and the old file is deleted: one
  job pipeline, not two. New features advertised in `Admin.Capacity`: `jobs.asr.whisper`,
  `jobs.asr.parakeet`, `jobs.asr.auto`, `jobs.external.transcript`, `jobs.assembly.assigned`
  (each only in a build and profile that can serve it).
- `plan.rs`: `JobRequest` → `JobPlan` (source, track, `AsrOptions`, family and model through
  L2-K's router and the descriptors, diarization options, assembly mode, class, `fairness`,
  deadline). The spool format is requested per plan: f32 when speakrs or Parakeet is in it
  [W1 §6]. A request whose `required_features` names one this build does not advertise is
  rejected with `FAILED_PRECONDITION` (L1-B's mechanism; the G2 "older engine rejects a newer
  field" row).
- `pipeline.rs`: the per-job wiring: L1-D decode → VAD task → `WindowPlanner` →
  `AsrBackend::submit` **∥** diarization → reorder → assemble (`raw`, or `assigned` through
  L2-D) → result. Every edge is a bounded channel with its capacity from config. It supports one
  ASR restart on another backend (the L2-K reroute).
- `reorder.rs`: per-job buffer keyed by window index. `progress.rs`: stage and fraction (audio
  seconds finished ÷ duration), rate-limited. `external.rs`: `asr.family = external` skips ASR;
  with a transcript and `assigned` mode it assigns over the provider's words, at word or segment
  granularity. `result.rs`: `JobResult` (segments, diarize records, overlap, normalised
  centroids keyed by label, gender if requested, provenance with model, runtime, routing reason
  and timing offset, `stage_timings` with `transfer` and `decode`, the three waveform
  resolutions), chunked above
  `result_chunk_bytes`. `forget.rs`: `Jobs.Forget`.
- Error mapping: decode failures → `INVALID_ARGUMENT` with L1-D's message keys; a missing or
  refused model → `FAILED_PRECONDITION`; `AsrError::Busy` and admission → `RESOURCE_EXHAUSTED`
  with `retry_after_ms`; a poisoned context → `UNAVAILABLE` and not-ready [MP §3.8].

### 15.4 Tests (red first; fake ASR and diarizer backends on CPU, `FakePcm`, a paused clock)

- `asr_starts_before_decode_completes`: the first window is submitted while the spool is still
  growing. **Watch it fail** against a pipeline that waits for end of file.
- `asr_and_diarization_run_concurrently` (both fakes are in flight at the same instant).
- `segments_come_out_in_order_when_windows_finish_out_of_order`.
- `cancel_reaches_cancelled_within_one_window_and_releases_admission` (for a job inside a
  diarization unit the stream ends at once and the release is deferred to the unit's return, as
  [W1 §21 V8] defines; the test covers both).
- `resubmitting_a_job_id_reattaches`; `get_returns_the_terminal_event_within_ttl`.
- `external_job_never_constructs_an_asr_backend`; `external_with_transcript_assigns_speakers`.
- `forget_drops_result_journal_and_spool`.
- `fairness_keys_with_10_and_1_jobs_alternate` (through L2-C's batcher).
- `reroute_discards_windows_and_restarts_once`.
- `full_edge_blocks_the_decoder`; `pipeline_buffers_stay_bounded_on_a_4h_stream` (a counting
  allocator around the pipeline's buffers; no whole-file `Vec`).
- `unknown_required_feature_is_rejected`; `busy_backend_is_resource_exhausted_with_retry_after`.
- `result_equals_golden_raw_inference_result` (L1-B's golden mapping; `audio_path` null;
  provenance complete).
- **[M2]** Every "both families" row of G2.

### 15.5 Commands, commits, acceptance, metric

```bash
cd .claude/worktrees/L2-E
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L2-E
(cd engine && cargo fmt --all -- --check \
  && cargo clippy -p ot-engine-server --all-targets --features test-fakes -- -D warnings \
  && cargo test -p ot-engine-server --features test-fakes --locked jobs && cargo deny check)
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)
```

1. `feat(engine): plan jobs from requests`
2. `feat(engine): run ASR and diarization over the stage DAG`
3. `feat(engine): support external transcripts`
4. `feat(engine): emit progress and assemble results`
5. `feat(engine): forget job state for a file`

- **Acceptance:** §15.4 green; no handler blocks; no unbounded channel (a review question and a
  `clippy` deny on `unbounded_channel` in this crate).
- **Metrics moved:** per-file RTF end to end and its overlap factor (Σ stage seconds ÷ wall
  seconds, from `stage_timings`); host RSS per in-flight job ≤ 300 MB at any duration; cancel
  latency ≤ 2 s. **Measured by** L2-N's bench, `engine_probes.py rss|cancel|reattach`.

- **Model / effort:** sonnet / high.

---

## 16. L2-G: OpenAI-compatible facade

- **Why.** The BYO provider (#883) gets a real server we control, and the engine gets a
  language-neutral contract for tests and third-party clients [BYO "Interfaces with the Rust
  pipeline"]. It is a compatibility surface, never the hot path.
- **Read first.** That BYO section in full; the OpenAI API reference "Create transcription"
  (https://platform.openai.com/docs/api-reference/audio/createTranscription: form fields,
  response formats, the error object); axum docs (`extract::Multipart`, `DefaultBodyLimit`,
  streaming a field to disk); `backend/app/services/asr/{_openai_response.py,openai_compatible_provider.py}`
  and `tests/unit/test_openai_compatible_provider.py`; [MP §4.1] (auth).
- **Files.** `engine/crates/ot-engine-server/src/openai/{mod.rs,request.rs,formats.rs,models.rs,errors.rs}`.
  `backend/tests/fixtures/asr/openai_verbose_json_words.json`: the shared golden fixture. It
  does not exist yet (table at the top); this lane creates it from the provider test's inline
  payload and makes that test load the file, so there is one fixture.
- **Behaviour.** `POST /v1/audio/transcriptions`: the multipart `file` is streamed to a
  size-capped scratch spool (never held in memory), then submitted as an `interactive` job with
  `source.scratch_path` through the **same** job service functions. Fields: `model` (catalog or
  engine id), `language`, `prompt` (→ `initial_prompt`), `response_format` in `json`,
  `verbose_json`, `diarized_json` (plus `text`, `srt`, `vtt` as extras),
  `timestamp_granularities[]`, `temperature` (accepted, ignored), `diarize`. `GET /v1/models`
  lists descriptors ∩ verified on disk ∩ offered-in-profile. Errors use the OpenAI error object; 429 with
  `Retry-After` from `retry_after_ms`; 413 over the size or duration limit; 401 without the
  internal secret. Word times: seconds, 3 decimals, monotonic.
- **Tests (red first).** `verbose_json_equals_the_golden_fixture` (a fixed `JobResult`
  serialises to the fixture byte for byte; **watch it fail** against an empty serialiser);
  `diarized_json_carries_segment_speakers_and_x_diarization`; `unsupported_format_is_an_openai_error`;
  `busy_is_429_with_retry_after`; `oversize_is_413_and_never_buffers` (a body above the cap with a
  counting allocator); `missing_secret_is_401`; `models_respect_the_catalog_profile`. Python: the
  provider test parses the same fixture.
- **[M2]** One file through the `openai_compatible` provider pointed at the engine.
- **Commands.** As L2-E with `cargo test -p ot-engine-server --features test-fakes --locked
  openai`, plus `pytest -v backend/tests/unit/test_openai_compatible_provider.py`.
- **Commits.** `test(asr): share one OpenAI verbose_json golden fixture`;
  `feat(engine): add the OpenAI-compatible transcription facade`;
  `feat(engine): list models on the OpenAI facade`.
- **Metric.** None in speed. Contract conformance, measured by the golden fixture on both sides.
- **Model / effort:** sonnet / medium.

---

## 16A. L2-J (conditional): Parakeet TDT-CTC 110M

- **Go condition.** S9 shows the model passes every criterion of [MP §3.7] (word timestamps
  verified on the NeMo reference, WER and timing measured), and the layout change is accepted
  upstream or is small. Otherwise the lane is not started and the catalog says nothing about it.
- **Read first.** scriptrs `src/deployment.rs` (`ModelLayout`, `ModelIo`, `DecoderDimensions`,
  `FrontendSpec`, `ParakeetDeployment`) and its README line on the exact file layout; the NVIDIA
  model card (licence line: CC-BY-4.0); S9's report; §10.
- **Work.** An upstream PR first (a deployment constructor or a data-driven layout). The fork
  carries it only with the owner's answer (§23 Q2). Then: a catalog entry (`tier = light`,
  English, the grid S9 measured), its descriptor and manifest set, and deployment selection in
  `parakeet/mod.rs`.
  The word assembly does not change.
- **Tests.** `deployment_loads_0_6b_and_110m_layouts` (header fixtures, no weights; red first);
  `token_to_word_assembly_is_unchanged`; the catalog tests. **[M2]** G2 light row.
- **Commits.** `feat(engine): support the Parakeet TDT-CTC 110M layout`;
  `feat(asr): add Parakeet 110M to the light tier`.
- **Metric.** VRAM floor and RTF of the light Parakeet, recorded. **Model / effort:** sonnet / high.

## 16B. L2-M (conditional): device front end for Parakeet and speakrs (`ot-dsp`, D16)

- **Go condition.** S12 says the gain is real, and a device-input entry point exists in
  scriptrs (U4) and speakrs (U3): merged upstream, or carried in the L1-J forks from the start of
  Wave 3 (D16). If this lane starts before LN-C, **its first commit merges the held branch
  `v080/L1-G2b-device-pcm`** [W1 §22]; otherwise it builds on LN-C's merge of it. **It is not needed for G2.** G2 records the
  interim bytes; the 121 MB budget is held at G3, GN and G5.
- **Read first.** [MP §3.4, §3.11.1]; [CR §5.4]; [R §11]; scriptrs `src/frontend.rs` and
  `FrontendSpec` (the CPU reference); speakrs' `fbankdft` kernel area; cudakit-build and
  cuda-oxide docs; L1-G's kernel README; S12.
- **Work.** `engine/kernels/` dsp area: `logmel_parakeet`, `pcm_gather_f32`; `kaldi_fbank80` is
  speakrs' kernel **reused**, not rewritten. `ot-engine-gpu/src/frontend.rs`: the `FrontEnd`
  registry (`features(kind, DevicePcmView, windows) -> (DeviceTensor, Event)`), which LN-B
  extends with `logmel_whisper`. The `PcmSource::Device` arm in `parakeet/mod.rs` and in L1-E's
  adapter. Kernel sources are Apache-2.0 (D18).
- **Tests.** Each kernel against its host reference on CPU fixtures (max absolute difference
  within S12's tolerance); `xtask kernels check` (hashes, entry points); accounting on a fake
  device: `h2d{kind="features"} = 0` and PCM crossings = 1.0 on the device path. **No kernel
  merges before its consumer path exists** [MP §13]. **Pending wave:** H2D ≤ 121 MB per audio hour
  for Parakeet and for diarization; WER and DER unchanged on the fixtures.
- **Commits.** `feat(kernels): add the Parakeet log-mel and PCM gather kernels`;
  `feat(engine): feed Parakeet and speakrs from device audio`.
- **Metric.** H2D bytes per audio hour (interim ≈ 0.4–0.65 GB → ≤ 121 MB) and CPU front-end
  seconds per audio hour (→ 0), from `engine_metrics_scrape.py`. **Model / effort:** opus / high.

---

## 17. Merge order and test sweeps

### 17.1 Merge order (coordinator, `--no-ff`, one lane at a time)

| # | Lane | Why here |
|---|---|---|
| 1 | L2-0 | the scaffold and the traits everything else compiles against |
| 2 | L2-C | L1-E must run on the new governor before any ASR model loads |
| 3 | L2-D | independent; needed by L2-E |
| 4 | L2-H | first UI lane; owns the catalog schema before L2-I, L2-L and L2-J edit it |
| 5 | L2-F | after L2-H: both touch `tasks/transcription/pipelines.py` and the request options |
| 6 | L2-N | after L1-F's bench changes are in the tree |
| 7 | L2-A | |
| 8 | L2-B | adds the `-ct2` flavour and the cache mount |
| — | **sweep T2a** | |
| 9 | L2-K | |
| 10 | L2-I | after L2-B (Dockerfile) and L2-H (catalog) |
| 11 | L2-L | second UI lane; locale files merge one lane at a time |
| 12 | L2-E | wires the backends, the router and the assembler |
| 13 | L2-G | adds its routes to the job service |
| 14 | L2-J | only on its go condition |
| — | **sweep T2b, then M2** | |
| later | L2-M | when its condition holds; tested in whichever sweep is then current |

**Files shared inside the wave** (the later lane rebases; never two writers in one worktree):

| Files | Lanes, in merge order |
|---|---|
| `engine/Cargo.toml`, `Cargo.lock` | all Rust lanes ([W1 §0] rule 7 for lock conflicts) |
| `ot-engine-asr/{Cargo.toml,src/lib.rs}` | L2-0, then A, B, K (one `mod` line and one feature each) |
| `engine/models/manifest.toml` | A, B, I, J (one set each) |
| `engine/config/defaults.toml`, `profiles/*.toml`, the config structs | C, A, B, K, I, L (each adds only the keys it reads) |
| `backend/app/core/local_asr_catalog.py`, `engine/config/models.gen.json` | H, I, L, J (regenerate at each merge) |
| `frontend/src/lib/i18n/locales/*.json` | H, then L; `npm run check:i18n` after each |
| `tasks/transcription/{pipelines.py,requested_options.py}` | H, then F |
| `engine/docker/Dockerfile`, `docker-compose.engine*.yml` | B, then I |
| `ot-engine-server/src/{main.rs,routes.rs,jobs/}` | E, then G |
| `docs/benchmark-corpus/parity_thresholds.json` | N, then L2-R |

No Alembic revision and no `audit-allowlist.txt` change is expected in this wave.

### 17.2 Sweep T2a (after merges 1–8)

One build of each artifact, each check once [global rule: review the pipeline as a whole].

```bash
cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/release-v0.8.0
scripts/safe-precommit.sh run --all-files
scripts/safe-precommit.sh run --all-files --hook-stage pre-push      # Rust test/doc/deny, vite build, bandit
python3 scripts/audit-tests.py backend/tests
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit -k \
  "engine or local_asr_catalog or catalog or per_file_model or asr_family or preprocess_lite or bench_engine or fw_reference or parity"
(cd frontend && npm run check && npm run test)
```

Then one GPU-1 leg, with the preconditions of [W0 §8.1] (GPU 1 free, owner approval to stop the
dev stack, nothing killed):

- build the engine images once (driver-only and `-ct2`), with the tools target that carries
  `asr_file`;
- download the default ASR sets through the model-download step, then
  `ot-engine models lock --set <engine_id>` for each and commit
  `chore(engine): lock the ASR model hashes` (the Wave 1 precedent, [W1 §16]);
- the `#[ignore]` model tests with `OT_ENGINE_TEST_MODELS` set (`--include-ignored`);
- `asr_file` for `whisper-large-v3-turbo` and `parakeet-tdt-0_6b-v3` on AMI test-16 and the
  Karpathy 10-minute clip, scored with `scripts/score_asr_parity.py` against the baseline and
  against S2/S3. This is a first reading per family, not the gate.

A red goes back to **one** lane as code work; the fix is re-tested with its failing checks only.

### 17.3 Sweep T2b (after merges 9–14)

The pre-merge gate on the merged tree: `scripts/safe-precommit.sh` at both stages;
`./scripts/run-integration-tests.sh` against the `--fresh v080` stack with the engine overlay;
`./scripts/e2e/run-e2e-smoke.sh`; OpenAPI and frontend types regenerated and checked; Trivy on
the three engine image flavours. The same stack and the same images then serve M2. Before M2
starts, an opus reviewer checks the sweep and the M2 runbook for duplicate runs, rebuilds,
repeated stack-ups and waits in place of signals, as the global rules require at a phase exit.
Green → annotated tag `v0.8.0-w2`.

---

## 18. M2: the coordinator measurement session (= gate G2)

One timed leg at a time on a quiet host; GPU 1; GPU 2 only when `nvidia-smi` shows it idle.
Preconditions and results layout as [W0 §8.1, §8.5]. The search and test-health timing runs do
not overlap it.

**Setup.**

```bash
cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/release-v0.8.0
./opentr.sh start dev --fresh v080 --gpu-device 1 --no-bindmount --with-engine --dry-run   # every device id = 1
./opentr.sh start dev --fresh v080 --gpu-device 1 --no-bindmount --with-engine
./opentr.sh status --fresh v080
nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv
```

- `ot-engine models verify` reports every installed ASR set as `verified` (hashes were locked in
  T2a). A set added since then is locked now, in its own commit.
- With the engine serving ASR, check what the Python GPU worker still holds on the card and set
  `ENGINE_RESERVED_EXTERNAL_MB` to that measured value. Record it; do not improvise a way to
  unload it.
- Every row sets its backend, family and model through L2-N's flags, and asserts provenance: a
  file served by the Python path invalidates the row.

| Row | What | Tool | Output (`docs/benchmark-results/v080/wave2/`) |
|---|---|---|---|
| R0 | Smoke: one file per family; provenance is the engine | `benchmark_parallel.py --pipeline-backend engine` | `README.md` |
| R1 | **Whisper accuracy**, Tier S (AMI test-16 + ICSI s8) and the Karpathy clip | upload → `export_hypotheses.py --system v080-w2-whisper-ct2` → `score_asr_parity.py` → `parity_gate.py --family whisper` | `scores_whisper.json` |
| R2 | **Parakeet accuracy**, Tier S (v3; v2 on the English sets if installed); the measured bias | same, `--family parakeet` | `scores_parakeet.json` |
| R3 | **Light tier**: each adopted light model on AMI test-16; CPU int8 Whisper small on the 0.5 h ladder file in the `engine-lite` image, no GPU | same, `--family light`; `asr_file` in the lite image | `scores_light.json` |
| R4 | **LID**: the non-European fixtures and the recorded multi-language set, with `parakeet` and with `auto` | `benchmark_parallel.py`; routing reasons from provenance | `lid.json` |
| R5 | Solo RTF on the ladder, per family | `run_benchmark.py --pipeline-backend engine --asr-family …` | `throughput.json` |
| R6 | Concurrency 1/2/4/8 on the quick corpus, per family: aggregate throughput, best stable concurrency, batch-size histograms | same + `engine_metrics_scrape.py` | `throughput.json`, `eff.json` |
| R7 | **Fairness**: shortest ladder file at concurrency 8 ÷ solo | `bench_parallel/fairness.py` | `throughput.json` |
| R8 | **Placement**: a 30-minute mixed run (Parakeet + Whisper + diarization); both families and speakrs resident at the profile caps; then 10 translate jobs (large-v3 loads and is evicted); VRAM by kind, back at the floor | `engine_metrics_scrape.py`, `nvidia-smi` | `vram.json` |
| R9 | **Efficiency**: H2D and D2H per audio hour by kind and family; copies by `memory` label; CPU front-end seconds; time to first audio on the S13 video fixtures through the engine | `engine_metrics_scrape.py` | `eff.json` |
| R10 | Cancel latency; reattach after a worker restart; anonymous memory per job on the 4.7 h file, per family | `engine_probes.py` | `README.md` |
| R11 | `external`: a mock cloud ASR job (`--with-mock-asr`) diarized by the engine | upload + provenance | `README.md` |
| R12 | Shadow assembly diff on Tier S | `engine_probes.py shadow-assembly` | `README.md` |
| R13 | Browser check on `DISPLAY=:11`, light and dark: the picker, a per-file model, licence badges and "Recommended", the routing notice, the `hosted` profile | browser | screenshots (not committed) |
| R14 | GPU 2, only if idle: the `a6000-48g` profile, both families | R0 + R5 | #713 row |

Stop every stack started here (`./opentr.sh stop --fresh v080`), restart the owner's dev stack
only if it ran before and with their approval, delete `.claude/tmp/cargo-target/w2`, and confirm
`git worktree list` shows only the main checkout and the release worktree.

---

## 19. Exit gate G2

Every row is read from M2's outputs by `scripts/parity_gate.py` against
`docs/benchmark-corpus/parity_thresholds.json` (the single home of the numbers; the values below
are [MP §8.2]'s intent, re-set by L0-G).

| G2 clause [MP §8.2] | M2 row | Threshold key (family) |
|---|---|---|
| Whisper: WER ≤ baseline + 0.3 pp | R1 | `wer` (whisper) |
| Whisper: median word Δstart ≤ baseline + 10 ms; words within 200 ms ≥ baseline − 1 pp | R1 | `word_start_median`, `word_within_200ms` (whisper) |
| Whisper: solo RTF ≥ baseline; aggregate at the best stable concurrency ≥ 2× baseline | R5, R6 | `rtf_solo`, `throughput_aggregate` (whisper) |
| Parakeet: WER ≤ baseline (English), ≤ baseline + 1 pp (other covered languages) | R2 | `wer` (parakeet) |
| Parakeet: median Δstart after calibration ≤ 80 ms; ≥ 90% within 200 ms; WSER ≤ baseline + 1.0 pp | R2 | `word_start_median`, `word_within_200ms`, `wser` (parakeet) |
| Parakeet: solo RTF ≥ 250× | R5 | `rtf_solo` (parakeet) |
| Light tier: 100% of words timed; WER and timing recorded and published; CPU int8 small completes the 0.5 h file | R3, L2-R | `light.word_coverage_min` |
| LID: every non-European and multi-language clip goes to Whisper when Parakeet is asked, with the reason recorded | R4 | `lid.wrong_routes_max` = 0 |
| Golden `RawInferenceResult` contract test green | T2b (L1-B, L2-E, L2-F tests) | — |
| Cancel reaches CANCELLED within 2 s; reattach works | R10 | `cancel.latency_s_max` |
| Host memory per in-flight job ≤ 300 MB at any duration (#1073), as anonymous memory [W1 §6] | R10 | `rss.per_job_mb_max` |
| Shortest ladder file at concurrency 8 ≥ 40% of its solo RTF | R7 | `fairness.short_file_ratio_min` |
| An older engine build rejects a request carrying a newer field | T2b (`unknown_required_feature_is_rejected`, L1-B's client test) | — |
| Efficiency: H2D and D2H per audio hour recorded per family against the §3.11.1 budgets | R9 | `eff.h2d_*`, `eff.d2h_*` (recorded; the 121 MB bound is held at G3, GN, G5) |
| Efficiency: the S13 video fixtures meet time to first audio | R9 | `eff.decode_first_audio_*` |
| Efficiency: zero pageable transfers | R9 | `ot_engine_pcie_copies_total{memory="pageable"}` = 0; `upstream` copies recorded (§22 item 13) |

Also required before the wave is closed (lane acceptance, not new gate rows): R8 (no OOM, both
families and diarization resident, VRAM back at the floor); the hosted-profile test of L2-L;
R11; R13. R12 is evidence for L3-B and does not gate.

G2 passes per family. A family that passes is added to `engine.engine_families` by the
coordinator. A family that fails stays on the Python path and its red goes back to one lane.

---

## 20. L2-R: G2 write-up, measured model notes, final calibration (after M2)

- **Inputs:** everything under `docs/benchmark-results/v080/wave2/`. **No engine code.**
- **Outputs.**
  1. `wave2/g2.md`: one line per row of §19 with value, threshold, verdict and the command; the
     dataset citation; the interim H2D per family; which families are cleared.
  2. The catalog (`local_asr_catalog.py`, then regenerate): `timing_offset_ms` per Parakeet model
     if M2's bias differs from S2's by more than 10 ms; a `measured` block per model (WER and
     median word-timing error on AMI test-16, RTF and VRAM on the 3080 Ti, the date and commit);
     the "Recommended" picks confirmed or changed, with the number that decides each. The
     docs-site model table is regenerated from it.
  3. `engine/config/profiles/rtx3080ti-12g.toml`: `[models.<id>.vram]` and batch classes set to
     what R6 and R8 measured.
  4. The master plan: the lane-table and text edits of §22, in the same commit as `g2.md`, so it
     stays the single narrative. The tracker row for Wave 2.
  5. The #366 comment draft (P1–P4 delivered; the P7 default decision is G2/G3).
- **Tests.** The catalog and generator tests; `parity_gate.py` on the committed score files
  (the CI form of G2).
- **Commits.** `docs(bench): record the Wave 2 gate results`;
  `chore(asr): publish measured model notes and calibration`;
  `chore(engine): set the 3080 Ti profile from Wave 2 measurements`;
  `docs(design): fold the Wave 2 deviations into the master plan`.
- **Model / effort:** sonnet / high. The phase-exit review of the results and of the test
  pipeline is a separate opus / high pass.

---

## 21. Standards applied in Wave 2 and how each is checked

| Standard | Lanes | Check |
|---|---|---|
| Rust (`rules/rust.md`): fmt, clippy `-D warnings`, docs, `test --locked`, deny; no `unwrap` outside tests; bounded queues; no blocking on tokio | 0, A, B, C, D, E, G, K, I, M | the L1-A hooks on touched files; both stages in T2a/T2b; named red tests |
| `unsafe` only in FFI and GPU modules, each block with `// SAFETY:` | B (`ct2.rs` uses a safe wrapper; none expected), M | review question; `forbid(unsafe_code)` in `ot-engine-asr`, `-vad`, `-assemble` |
| API (`rules/api.md`): thin handlers, nothing blocks, timeouts and bounds, contract generated from code | E, F, G | L1-B's drift hook; `required_features` tests; the bounded-pipeline tests; `audit-session-lifetime.py` |
| Database (`rules/database.md`) | F, H, L | no new table or query-per-row; settings are `SystemSettings` keys; rule 9 stops any migration |
| Python (`rules/python.md`) | F, H, I, L, N, R | `safe-precommit.sh` at both stages |
| Svelte, i18n in 12 locales, light and dark | H, L | `npm run check`, `npm run check:i18n`, vitest, R13 in a real browser |
| Docker (`rules/docker.md`): multi-stage, slim, non-root, Trivy | B (`-ct2`), I (`engine-lite`) | L1-A's image tests; Trivy in T2b |
| Configuration: typed, unknown keys rejected, infrastructure in TOML and user choices in the DB | A, B, C, K, L | `ot-engine config check`; every shipped profile validates; review question per new key |
| Docs before hand-rolling | all | each brief's read-first list in a `Docs:` trailer; custom code justified (log-mel, Punkt, the slice planner) |
| Tests that can fail | all | red-first tests named per lane; `audit-tests.py`; Python and faster-whisper as oracles for ports |
| No duplicate implementations | C (one queue order, one governor), F (one mapper), G (one fixture), H (one catalog), E (one job pipeline) | review question; the drift tests |
| Efficiency budgets | A, B, C, E, M | `eff.*` keys; R9 |
| Model licences (no weights committed; restricted models operator-downloaded; licence shown) | B, H, I, L | `git ls-files` shows no weights; the hosted-profile test; NOTICE test |
| GPU safety (never GPU 0, never kill), `./opentr.sh` only | T2a, T2b, M2 | L0-A's guard; the runbooks |
| Multi-agent lanes, one sweep per batch, where files live | all | §17; the cleanup line in every lane report |

---

## 22. Deviations from the master plan

Each is to be folded into the master plan by L2-R (or earlier by the coordinator).

| # | Master plan | This plan | Why |
|---|---|---|---|
| 1 | 13 Wave 2 lanes | **16 lanes + M2.** New: **L2-0** (scaffold, traits, VAD, descriptors, the per-file example), **L2-N** (measurement harness), **L2-R** (write-up) | L2-A and L2-B could not run in parallel without fixed traits; the VAD had no owner; five G2 rows had no tool; nobody published the measured catalog notes |
| 2 | Catalog in `services/asr/catalog.py` (L2-H, L2-L) | The source of truth is `core/local_whisper_catalog.py`, renamed `core/local_asr_catalog.py`; `services/asr/catalog.py` keeps reading it | That is where the one list already lives (#1246) |
| 3 | No engine-side descriptor source named | Engine descriptors are **generated** from the Python catalog (`engine/config/models.gen.json`) and drift-checked; pins stay in L1-F's `engine/models/manifest.toml`, with one drift test between the two | One hand-kept list, not two |
| 4 | "A profile setting" for hosted / self-hosted (D4) | Reuse `DEPLOYMENT_EDITION` (`cloud` forces `hosted`) plus a tighten-only admin setting `asr.model_catalog_profile` | The edition switch exists on both sides; no new env var |
| 5 | "Operator-side download flow for restricted models" (L2-L) reads as new | The existing model library and downloader (#1246) gain the licence acknowledgement; catalog ASR models, Parakeet included, download into the hub cache through that flow and the engine reads it read-only | One download path; Whisper files are not duplicated while the Python path exists |
| 6 | L2-A: long files sliced "if S2 shows head-of-line blocking" | Slicing is **always on** | scriptrs takes the whole request as host f32 (`scheduler.rs:463`); without slices a 4.7 h file needs 1.09 GB and the 300 MB gate fails |
| 7 | §3.6: scriptrs VAD is "a per-request toggle"; both families "take identical window lists" | scriptrs' scheduler has one config for all requests, so it runs in `Fast` mode and the engine VAD decides what is sent. One probability stream, **two planners**: faster-whisper's rules for Whisper, silence-cut slices for Parakeet | `scheduler.rs:270-330`; Whisper must reproduce the baseline's windows, and VAD chunking hurts far-field Parakeet [CR §5.6] |
| 8 | Parakeet language follows the request | The scheduler's language is `Auto` for every request; a per-request pin is a new upstream proposal; the engine checks the emitted language | Same source fact |
| 9 | Silero "through scriptrs" (§3.6) | scriptrs' scan is private. L2-0 uses it only if U8 is merged upstream; otherwise Silero v6 through `ort` on the CPU, in every image | `long_form/vad.rs:23`; [W1 §22] left the choice to this plan; the fork list is not extended without the owner (§23 Q1) |
| 10 | L2-B: "`ct2rs` Whisper" | The batched calls are in `ct2rs-sys` (`encode`, `generate`, `detect_language`, `align`); `ct2rs::Whisper` is not used. The encoder output stays on the device (`to_cpu = false`) | docs.rs; one H2D per batch and no feature round trip |
| 11 | L2-B ports `add_word_timestamps` | It also ports faster-whisper's VAD window planner and v0.7.0's own post-steps (`_validate_word_timestamps`, `_interpolate_low_confidence_words`, the clamps); it does **not** port the fallback ladder or `hallucination_silence_threshold` handling | The baseline contains the first group; its batched path never runs the second [WN §1 F12] |
| 12 | L2-D: dedup, assignment, boundary resolution | `clean_segments` starts with NLTK punkt sentence splitting, so that step is in scope with a decision rule; the acoustic re-check moves to L3-B | `segment_dedup.py:570` |
| 13 | G2: "zero pageable transfers" | Applies to copies the engine issues, and in Wave 2 it issues none. Copies inside speakrs, scriptrs and CTranslate2 are counted with `memory = "upstream"` and recorded, until the device paths land | [W1 §21 V7]; we cannot change upstream buffers without U3 and U4 |
| 14 | §4.4: "words carry calibrated times" | Whisper's offset is 0 in Wave 2; only Parakeet has a measured constant | Whisper must equal the baseline, which is uncalibrated |
| 15 | LID samples "the first 30 s of speech plus 3 spread windows" before routing | Routing on the first probe; the three spread probes verify and can reroute once | Waiting for the whole decode would stop ASR from overlapping decode (§3.1) |
| 16 | Five routing reasons | Two more: `auto_task_translate`, `auto_language_not_supported`. An explicit in-set language that LID confidently contradicts is treated as `lid_unsupported_language` | The five did not cover routes decided without LID |
| 17 | L2-C: CUDA-graph registry, per-model streams and events | Not built in Wave 2; they land with their first caller (LN-C, L4-G). The batcher is built on L1-C's `ClassQueue`, and the governor replaces L1-G2a's ledger behind its trait | No engine-owned code launches kernels in this wave; no type without a caller; one ordering implementation |
| 18 | L2-F: cloud/BYO "routed to `external`" with the provider's words | In `raw` mode the engine job is diarization-only and runs **in parallel** with the provider call, as today. `assigned` mode (Wave 3) needs the transcript first: a "transcript later" call is a question for the Wave 3 plan | Keeps today's overlap |
| 19 | L2-F routes "any family not yet gated" to Python | A second setting, `engine.engine_families`, lists the gated families; an explicit Parakeet request while Parakeet is not enabled is refused, not run on Whisper | The gate is per family; no silent substitution |
| 20 | L2-G consumes the BYO golden fixture | L2-G creates it and repoints the Python test | The BYO lanes merged without it |
| 21 | The `-ct2` image flavour comes from L1-A | L2-B adds it; L2-I adds `engine-lite` | [W1 §3.4] |
| 22 | L2-M is a Wave 2 lane | It is not needed for G2 and will usually merge in Wave 3's sweep | Its entry points depend on upstream PRs or the forks, which move at the start of Wave 3 (D16) |
| 23 | Tracker policy: write-ups are opus / high | L2-R is sonnet / high with a separate opus review | The G2 write-up applies fixed thresholds; the judgement is in the review |
| 24 | §11 D21 | The ruling text ("port them to Rust/ONNX, no torch in any image") and the decision table row ("keep `torch+cpu`") disagree | Not a Wave 2 matter; flagged for the Wave 3 plan |
| 25 | G2: "host RSS per in-flight job ≤ 300 MB" | Measured as anonymous memory of the engine plus the decoder child; the spool is f32 and file-backed in Waves 1–2 | [W1 §21 V6] |

---

## 23. Questions for the owner (defaults are what the briefs use)

| # | Question | Default used |
|---|---|---|
| Q1 | May the scriptrs fork carry more than the ruled patches: a public Silero scan (U8) and per-request config on `submit` (U12)? | **No.** Both are offered upstream. Meanwhile Silero runs through `ort` on the CPU and the scheduler language is `Auto` |
| Q2 | If upstream declines the 110M layout change, may the fork carry it (L2-J)? | **No.** L2-J is then dropped for v0.8.0 |
| Q3 | Should a self-hosted admin be able to switch the catalog to the `hosted` (commercial-only) profile? | **Yes**, tighten-only |
| Q4 | Which "Recommended" pick per task ships if M2 shows Parakeet's word timing fails its bound on some language? | Whisper large-v3-turbo becomes the pick for that language set; the catalog note says why |
