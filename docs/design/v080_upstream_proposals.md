# v0.8.0 upstream proposals to avencera (speakrs, scriptrs, cudakit)

- **Date:** 2026-12-05.
- **Status: every PR and issue text below is HELD until our end-to-end build passes** (project rule
  of 2026-12-05). The project wants its version built and tested end to end before any of this
  reaches the upstream authors, so they never get early or wrong code. Until then nothing is
  pushed, opened or commented upstream. A maintainer opens each item once that build is
  green, and records the URL in `engine/upstream/UPSTREAM_PRS.md` (the
  ledger).
- **Licence:** everything offered here is Apache-2.0, the crates' own licence.
- **Format.** The format that already worked with this maintainer for diar-native: motivation,
  evidence, change summary, and "upstream may prefer…". A design change is opened as an issue
  first (diar-native `docs/UPSTREAM_PRS.md`, PR-4).
- **Where the evidence comes from.** Each number cited is a row of
  `docs/results/benchmarks/v080/go-no-go.md` from M0, or a row of M1. Until M0 has run, the cells
  hold `⟨Sx: what⟩` placeholders. A maintainer fills them from those rows before anything is
  opened. **No number in this document was guessed.**
- **Code paths** are file and line at the pinned tags (scriptrs `v0.5.1` = `859cea0`, speakrs
  `v0.8.1`, cudakit `v0.3.0`), read from the published crate sources on 2026-12-05.

| ID | Crate | What | Status | Evidence rows | v0.8.0 works without it? |
|---|---|---|---|---|---|
| U1 | scriptrs | explicit cache budget | patch ready, PR text ready, **held** | S2, S7 | only through S7's load-order workaround |
| U2a | scriptrs, speakrs | device ordinal | written up; patches after G0 | S5 | yes |
| U2b | scriptrs, speakrs | runtime or stream injection | design issue drafted; opens after G0 | S5 | yes; no upstream stream priorities |
| U3 | speakrs | device-resident PCM inputs | design issue drafted; opens after G0 | S12, M1 E6 | yes, on the interim host path |
| U4 | scriptrs | device-resident features | design issue drafted; opens after G0 | S12 | yes, on the interim host path |
| U5–U11 | both | proposals | written up; each opens on its trigger | per item | yes, except U8 (see there) |
| U12 | figment (not avencera) | `escape()` slices a quoted string at a character index | patch ready (local branch), **held** | none: found by our property test | yes: our loader rejects the trigger |
| U15 | scriptrs | Parakeet TDT-CTC 110M deployment, and encoders with `use_bias` | patch ready, **held** | the model's own config | yes: the 110M is optional |
| U17 | scriptrs | NeMo references and a GPU parity test for the 110M encoder | patch ready, **held** | the GPU parity run | yes: the 110M is optional |
| U21 | cudakit, scriptrs | the streaming engine on a greatest-priority stream | patch ready, **held** | M-4 live capacity (RTX 3080 Ti) | no: one streaming session misses its chunk bound beside batch work |
| U22 | speakrs | the live diarizer's models on a greatest-priority stream | patch ready, **held** | M-2B, M-3 live runs | no: the live diarizer's tick p95 is 424-587 ms beside batch work |

---

## U1: scriptrs, explicit workspace-cache budget

### Problem and upstream code path

scriptrs keeps each CUDA batch shape's buffers and captured graphs in a cache, so a later batch
of the same shape replays them. Two caches size themselves from the memory that happens to be
free when they are made:

- the model's `ShapeCache`: `src/cuda/model.rs:35` (`CACHE_SHARE_DIVISOR = 2`) and `:235-237`
  (`mem_get_info` after the weights load, then `ShapeCache::new(free / CACHE_SHARE_DIVISOR)`);
- each scheduler batcher's `EncoderCache`: `src/cuda/batcher.rs:115-123`
  (`budget: free / CACHE_SHARE_DIVISOR`, computed again when the scheduler starts).

`SchedulerConfig::{max_batch, decoder_rows}` bound batch shapes but not how many are cached.
The result depends on load order:

- a model loaded first on an empty card claims half of nearly the whole card;
- loaded last, it claims half of what the others left.

The two budgets are computed separately, from nearly the same free memory. A process that runs
both the long-form pipeline and a scheduler can therefore let the two caches together approach
**all** of the free memory.

### Our measured need

OpenTranscribe's engine holds speakrs diarization, Parakeet (scriptrs) and Whisper resident on
one 12 GB RTX 3080 Ti, and loads and evicts the evictable family at run time. A budget taken as
a share of "free at load" cannot be planned: it changes with every load order and every evict and
reload.

| Measurement | Row | Value |
|---|---|---|
| free VRAM before the Parakeet load, empty card | S2 | ⟨S2: free before load⟩ |
| free VRAM after a sweep over six window shapes | S2 | ⟨S2: free after sweep⟩ |
| resident VRAM, load order "Parakeet first" | S7 | ⟨S7: order 1 resident / peak⟩ |
| resident VRAM, load order "Parakeet last" | S7 | ⟨S7: order 2 resident / peak⟩ |
| resident VRAM, "Parakeet first" with this patch at `cache_budget_mb` | S7 | ⟨S7: order 3 resident / peak, budget used⟩ |
| both caches report the configured budget on the GPU | S7 | ⟨S7: `gpu_caches_keep_a_byte_budget` pass/fail⟩ |

### The change

Patch: `engine/upstream/patches/scriptrs/0001-explicit-cache-budget.patch` (sha256 in the
ledger). In the crate:

- `CacheBudget` (public, `#[non_exhaustive]`):
  - `ShareOfFree { divisor: NonZeroUsize }`;
  - `Bytes(usize)`;
  - `CacheBudget::HALF_OF_FREE`, which is the `Default` and today's behaviour;
  - `bytes(free)`.
- `ModelBundle::with_cache_budget(budget)` (`cuda` feature): the model's shape cache.
- `SchedulerConfig::cache_budget: Option<CacheBudget>`: `None`, the default, inherits the
  model's budget; `Some` sets that scheduler's encoder cache alone.
- Both caches evict through one helper, `evict_over_budget`. Behaviour is unchanged: least
  recently used first; the batcher never evicts the shape being added; a shape larger than the
  whole budget is kept, alone.
- README (CUDA section) and CHANGELOG (`[Unreleased]`).

### Tests

- **Host-only (run in their CI):**
  - default equals the old formula (`free / 2` for 0, 1, 7, 11 811 160 064 and `usize::MAX`);
  - divisor and byte forms;
  - a native bundle keeps its budget through `with_precision`;
  - Core ML ignores it;
  - the scheduler inherits by default;
  - four eviction tests on stand-in shapes: LRU order, recency refresh, the kept shape, emptying
    without a kept shape.
- **GPU, `#[ignore]` (their `just gpu-parity` style):** `gpu_caches_keep_a_byte_budget` loads with
  `Bytes(64 MiB)` and checks three things:
  - the shape cache stays within it (or holds one oversized shape) over three lengths;
  - a batcher with `None` inherits it;
  - `Some(Bytes(96 MiB))` overrides it.
- **Red first:** see the ledger (two planted defects, each caught by a named test).

### Is v0.8.0 viable without it?

Only through S7's workaround, loading scriptrs last. That breaks as soon as models are evicted
and reloaded, which is why the project allows a one-patch pinned fork if this is not merged
before the v0.8.0 release.

### PR text (held until our end-to-end build passes)

Title: `Add an explicit cache budget for the CUDA shape caches`

<!-- U1-PR-BODY-START -->
## Why

The CUDA backend caches each batch shape's buffers and graphs, which is what makes replays fast.
Today both caches size themselves from the memory free when they are made:

- the model's shape cache, `free / CACHE_SHARE_DIVISOR` after the weights load
  (`src/cuda/model.rs`);
- each scheduler's encoder cache, the same formula when the scheduler starts
  (`src/cuda/batcher.rs`).

That works well when scriptrs has the GPU to itself. We run Parakeet next to speakrs and a
Whisper model on one 12 GB card, and load and unload models at run time. There, the budget
depends on load order:

- loaded first, the caches may grow to half of nearly the whole card;
- loaded last, they get half of the leftovers.

The two budgets are also computed separately. A process that uses both the long-form pipeline
and a scheduler can let them together reach almost all of the free memory.

Measured on an RTX 3080 Ti (12 GB), Parakeet v3, scriptrs 0.5.1:

| | VRAM free before load | resident after a six-shape sweep | peak in a 30 min mixed run |
|---|---|---|---|
| Parakeet loaded first | ⟨S2/S7⟩ | ⟨S7⟩ | ⟨S7⟩ |
| Parakeet loaded last | ⟨S7⟩ | ⟨S7⟩ | ⟨S7⟩ |
| Parakeet first, `CacheBudget::Bytes(⟨cache_budget_mb⟩ MiB)` | ⟨S7⟩ | ⟨S7⟩ | ⟨S7⟩ |

## What changes

- `CacheBudget`, with `HALF_OF_FREE` as the default (exactly today's behaviour) and `Bytes(n)`
  for a fixed size. `#[non_exhaustive]`, so a share-of-total form can be added later.
- `ModelBundle::with_cache_budget` sets the model's shape-cache budget.
- `SchedulerConfig::cache_budget: Option<CacheBudget>`. `None` (the default) inherits the
  model's budget, so one setting at load bounds both caches. `Some` overrides it for one
  scheduler.
- The two LRU eviction loops become one helper with the same behaviour, so eviction has
  host-only tests.
- README (CUDA section) and CHANGELOG.

Nothing changes for existing users. Code that builds `SchedulerConfig` with
`..SchedulerConfig::default()`, as every example and test here does, compiles unchanged. A struct
literal that names every field needs `cache_budget: None`; that is noted in the CHANGELOG.

## Tests

- Host-only: the default equals the old `free / 2`; the byte and divisor forms; the bundle keeps
  its budget; Core ML ignores it; the scheduler inherits by default; four eviction tests on
  stand-in shapes (LRU order, a shape used again is kept, the shape being added is never evicted,
  an oversized shape stays alone).
- GPU, `#[ignore]` like the other device tests: `gpu_caches_keep_a_byte_budget` loads with a
  64 MiB byte budget and checks three things. The shape cache keeps to it over three input
  lengths. A batcher inherits it. A batcher's own budget overrides it.
- `cargo fmt`, `cargo clippy --all --all-targets --all-features -D warnings` (crate and Python
  bindings), the docs.rs doc build and `cargo test --all-features` pass. We ran the GPU test on
  an RTX 3080 Ti: ⟨S7: result⟩.

## Upstream may prefer

- One budget shared by both caches instead of one each, or a share of **total** memory instead
  of free. The enum is `#[non_exhaustive]` so either can be added; we kept today's semantics.
- Keeping the two eviction loops separate. The helper exists only so eviction is testable
  without a GPU; we are happy to drop it.
- A different name or home for the setting (for example only on `SchedulerConfig`).

Contributed under the repository's Apache-2.0 licence.
<!-- U1-PR-BODY-END -->

---

## U2: device selection (scriptrs and speakrs)

### U2a: device ordinal (one small PR per crate; patches written after G0)

- **Problem and code path.**
  - speakrs: `CudaRuntime::new(ordinal)` takes an ordinal (`src/inference/cuda/runtime.rs:38`),
    but the model loaders pass `0`: `src/inference/segmentation/cuda.rs:171` and
    `src/inference/embedding/cuda.rs:649`.
  - scriptrs opens `CudaRuntime::open(0, Options::default())` in `src/cuda/model.rs:231` and
    `src/cuda/streaming.rs:146`, and `StreamingModel` opens device `0`
    (`src/streaming.rs:166`).
- **Our need.** None for correctness: the engine runs one process per card with
  `CUDA_VISIBLE_DEVICES` [MP §3.3]. The ordinal is what U2b builds on, and it removes the "one
  process per card" constraint.
- **Proposed API.**
  - speakrs: `RuntimeConfig::with_cuda_device(ordinal)`, default 0.
  - scriptrs: an ordinal on the native load path, default 0. That could be
    `ModelBundle::with_cuda_device`, beside `with_precision`, and the same on `StreamingConfig`.
- **Tests.** Host-only, with cudakit's `test-support` fixtures: an ordinal beyond the device
  count returns the crate's no-device error.
- **Evidence.** S5 ⟨S5: one context shared across cudakit crates; concurrent launches⟩.
- **v0.8.0 without it:** yes.
- **Patch files (after G0):**
  - `engine/upstream/patches/scriptrs/0002-device-ordinal.patch`;
  - `engine/upstream/patches/speakrs/0001-device-ordinal.patch`.

### U2b: runtime or stream injection (design issue first, with a prototype patch)

- **Problem and code path.** `cudakit::Gpu::open` retains the primary context and creates a new
  non-blocking stream with no priority (`cudakit 0.3.0 src/gpu.rs:45-88`, stream at `:84`).
  cudarc can create streams with a priority (`cudarc 0.19.10 src/driver/safe/core.rs:748`
  `new_stream_with_priority`). A caller therefore cannot:
  - give a scriptrs or speakrs model a priority stream;
  - order the model's work after its own buffers with its own events (`CudaStream::wait`,
    `record_event`: `core.rs:821, 806`).
- **Our need.**
  - U3 and U4 need device buffers from our arena, in the same context, ordered by our events.
  - The live path needs a stream priority for interactive work.
- **Proposed API (to discuss).** Load a model on an already-open cudakit runtime, or at least on
  a caller-provided stream. Default behaviour unchanged.
- **Evidence.** S5 ⟨S5: stream-priority finding⟩.
- **v0.8.0 without it:** yes. Upstream streams get no priority, so the live scheduler cannot prioritise them.
- **Prototype:** `engine/upstream/patches/draft/`, written after G0.

**Issue text (held):** *"Accept a caller's cudakit runtime or stream when loading a model."*

We embed scriptrs and speakrs in one process with our own CUDA kernels. Each model opens its own
runtime on the primary context and its own unprioritised stream. We would like to:

1. hand a model a stream we created, with a priority;
2. hand it device buffers ordered by our events.

Would you accept a load option that takes an existing `cudakit` runtime or stream? The default
stays as today. We have a prototype and S5's measurements ⟨S5⟩ to share.

---

## U3: speakrs, device-resident PCM inputs (design issue first, with a prototype)

- **Problem and code path.** speakrs takes the whole recording as host `&[f32]`
  (`src/pipeline.rs:96`, `src/pipeline/types/data.rs:145`). It uploads the audio span each batch
  covers twice:
  - once for segmentation: `src/inference/cuda/segmentation.rs:330-352`, `run_span`,
    `memcpy_htod` at `:348`, then `unfold_windows`;
  - once for the embedding filterbank: `src/inference/embedding/cuda.rs:222-269`, "uploading the
    audio they cover once".

  The copies come from the caller's pageable memory. A caller whose audio is already on the
  device uploads it again.
- **Our need.**
  - ⟨S12: H2D bytes per audio hour speakrs uploads today⟩ against our budget of 121 MB per audio
    hour on landed paths;
  - ⟨S12: pinned against pageable GB/s⟩;
  - M1 row E6.
- **Proposed API.** An audio source for the CUDA modes with two forms:
  - the host slice, as today;
  - a **device span provider**: for a sample range, it returns a device `f32` buffer in the same
    context and an event to wait on.

  `run_span` and the filterbank's span path start from that buffer. A device-to-device copy into
  the graph's input buffer happens outside capture, so cudakit's `capture` contract is
  unchanged. CPU and CoreML modes are untouched. This depends on U2b (same context, our events).
- **Our side.** The DevicePcm arena and the `pcm_gather_f32` kernel.
- **Tests.**
  - Host-only for the plumbing.
  - A GPU test (theirs to run): the device-input path gives bit-identical segmentation logits
    and embeddings to the host path on one file.
- **v0.8.0 without it:** yes. Diarization keeps uploading from the host, measured and reported as
  `memory = upstream`. The H2D budget then applies only to paths that have landed [MP §3.11.1].
- **Prototype:** `engine/upstream/patches/draft/`, after G0 and S12.

**Issue text (held):** *"Let the CUDA pipeline read audio that is already on the device."*

speakrs uploads each batch's audio span once for segmentation and once for the filterbank, from
the caller's pageable slice. Our engine decodes audio to the device once and serves every model
from there. On an RTX 3080 Ti, speakrs uploads ⟨S12⟩ per audio hour today. Would a device span
provider (sample range → device buffer + event) fit your design? We have a prototype that keeps
the host path and the graph-capture contract unchanged.

---

## U4: scriptrs, device-resident features (design issue first, with a prototype)

- **Problem and code path.**
  - scriptrs computes log-mel on CPU threads (`src/frontend.rs`, `realfft`).
  - It stages the features in pinned memory (`src/cuda/encoder.rs:211` `mel_host:
    HostStaging<f32>`) and uploads them (`:691-692`).
  - A caller with a device front end cannot hand over features already on the device, and the
    CPU front end is on the critical path.
- **Our need.**
  - ⟨S12: CPU front-end seconds per audio hour⟩;
  - ⟨S12: feature bytes uploaded per audio hour⟩.
- **Proposed API.** An entry point on the encoder batch path that accepts prepared windows as
  **device features**: a device tensor view in the same context, its frame count, and an event
  to wait on. It is exposed on `TranscriptionScheduler` and the long-form pipeline too. Bucketing,
  batching and the decode lane are unchanged. Depends on U2b.
- **Our side.** `logmel_parakeet`, reading DevicePcm, matching scriptrs' own front end
  within the tolerance S12 records.
- **Tests.**
  - Host-only for the plumbing.
  - A GPU test: tokens are identical for device features copied from the CPU front end's output.
- **v0.8.0 without it:** yes, on the interim path (CPU log-mel, host features), measured.

**Issue text (held):** *"Accept log-mel features that are already on the device."*

The CPU front end costs ⟨S12⟩ CPU-seconds per audio hour for us, and the features are uploaded
again after it. Would you take an entry point that accepts device features (view + frame count +
event) in place of audio? Bucketing and decode stay as they are.

---

## U5–U11: proposals written now, opened only on their trigger

| # | Crate | Proposal | Upstream code path | Trigger to open (G0 / M1 row) | v0.8.0 without it |
|---|---|---|---|---|---|
| U5 | scriptrs | request priority, deadline and per-request fairness in `TranscriptionScheduler` | serves the oldest request first: `src/scheduler.rs:7, 730, 818` | S2's fairness run shows head-of-line blocking, or the re-decode engines need live priority (S6b) | yes: the engine submits bounded slices and rotates jobs |
| U6 | scriptrs, speakrs | an optional gate / step hook and a cancel check between batches | scriptrs' model loop and speakrs' batch loop (`pipeline/queued.rs:401-470`) | S6 red at G0, or M1 row E10 shows an interactive unit waiting behind a long file beyond the live budget | yes for batch; decides how live diarization shares the models |
| U7 | scriptrs | a per-window result callback | the scheduler merges windows before returning (`src/scheduler.rs`) | progress events need it | yes (progress per job) |
| U8 | scriptrs | a public scan API over its native Silero VAD | `src/native/silero.rs:61, 112` are `pub(crate)`; only `VadModel` / `VadSegmentationConfig` are public (`src/lib.rs:200`) | the Whisper path and live endpointing share one VAD | **no** VAD in Rust without it or a second implementation; the engine design decides |
| U9 | scriptrs | ship prebuilt cubins for sm_80/86/89 | it ships PTX only (`src/cuda/ptx/*.ptx`), JIT-compiled on first load | G5 cold start with a cold kernel cache misses its target | yes: `CUDA_CACHE_PATH` on the models volume |
| U10 | speakrs | built-in tune recipes for the RTX 3080 Ti and A10G | tune file from `SPEAKRS_CUDA_TUNE_FILE` (`src/inference/cuda/tuning/file.rs:270`) | S1 done (data-only PR, could open once held status lifts) | yes: the tune file ships on the models volume |
| U11 | speakrs | a batched CUDA path for `EmbeddingModel::embed_batch` | a loop over `embed_masked`: `src/inference/embedding.rs:319-345` | M1 row E3/E6 shows `Embed` throughput limits the migration | yes, slower |

Each is written up as an issue in the diar-native format (motivation, evidence row, proposed
API, "upstream may prefer…") when its trigger fires. Until then this table is the record.

---

## U12: figment, `escape()` slices a quoted string at a character index

Not an avencera crate: figment is Sergio Benitez's (`SergioBenitez/Figment`). It is held under
the same rule: no PR, issue or push until our end-to-end build passes.

- **Problem.** `src/value/escape.rs:22,28` (figment 0.10.19, and still on `master` at `02d975d`)
  iterates `string.chars().enumerate()` and then slices `string[..i]` with that index. `i`
  counts characters; slicing needs a byte offset. Any multi-byte character before a backslash
  in a quoted string therefore panics (`"¡\a"`: "end byte index 1 is not a char boundary"),
  or, when the index lands on a boundary, silently drops text (`"ée\n"` decodes to `é\n`
  with the `e` lost). It is reachable from the public `Value::from_str` (and so from
  `figment::providers::Env`, which parses values with it).
- **Evidence.** Our `ot-engine-config` property
  `arbitrary_env_never_panics_the_loader` failed on random operator input; minimal case
  `OT_ENGINE___` = `"¡\a"` (with the quotes). Named regression test
  `the_proptest_counterexample_is_an_error_not_a_panic`.
- **Change.** One line: `string.chars().enumerate()` becomes `string.char_indices()`. The `i`
  that `hex()` passes into errors is then a byte offset too. Local branch
  `fix/escape-char-index` in a local clone of `figment` (commit `d9d1ddf`) with a test,
  `check_escapes_after_multibyte_chars`, watched failing on the old line and passing on the new.
- **Upstream may prefer** a different error position convention for `InvalidEscape` and
  friends; the offsets those carry change from character to byte positions.
- **v0.8.0 without it.** Yes. `ot-engine-config::env` rejects a value holding `"`, `\` and
  non-ASCII text with an issue naming the variable. The fix does not depend on the patch. When
  a figment release carries the fix, delete `trips_figment_escape_bug` and its tests.

---

## U13: scriptrs, per-request config on `submit`, a language in the result, a cancel handle

Found while building the engine's Parakeet backend; held under the same rule: no PR, issue or push until
our end-to-end build passes. No patch yet (U12 is the figment fix above).

- **Problem.** `into_scheduler_with_config(config, scheduler)` fixes the `LongFormConfig`
  (mode, language selection) for every request of the scheduler (`src/scheduler.rs`, `Planner`
  variants `Single { config }` and `LongForm { config }`; `queue`, `submit`). A server that
  serves many jobs on one model cannot give one job a forced language and another `Auto`, so
  the engine runs `Auto` and compares afterwards. Three smaller gaps meet the same code:
  `TranscriptionResult` has no language, so the engine cannot tell which language the model
  chose (`language.rs` selects it inside the decoder and drops it); and `PendingTranscription::wait`
  consumes the handle, so a thread blocked in it cannot be told to stop. Dropping the handle
  cancels the windows that have not started, but only from the thread that holds it.
- **Change (proposed).** `TranscriptionScheduler::submit_with(audio, TranscriptionConfig)` with
  the scheduler's config as the default of `submit`; `TranscriptionResult::language:
  Option<ParakeetLanguage>`; `PendingTranscription::canceller(&self) -> Canceller`, a cloneable
  handle whose `cancel()` marks the request abandoned and wakes `wait`.
- **Evidence.** The engine's Parakeet backend runs `Auto` for every job and reports
  `WindowResult::language = None`; its cancel latency is the in-flight slices, not the next
  window (`tests/parakeet_backend.rs`, `cancel_drops_pending_and_stops_the_cursor`).
- **Upstream may prefer** a builder on the scheduler or a request struct over a second submit.
- **v0.8.0 without it.** Yes: language `Auto`, the language safety net compares scripts, cancel
  stops queued slices and lets the slices on the device finish.

---

## U14: cudakit, INT8 matmul operands with an exact INT32 output

Held until our end-to-end build passes, like every PR text here.

- **Problem.** cudakit 0.3.0's `MatmulPlan` takes FP32, TF32, FP16 and BF16 operands only
  (`crates/cudakit/src/matmul.rs:47`, `Operands`), and always creates the cuBLASLt descriptor
  with an FP32 scale type. cuBLASLt's INT8 tensor-core (IMMA) products need
  `CUBLAS_COMPUTE_32I`, `CUDA_R_8I` operands, a `CUDA_R_32I` output and a `CUDA_R_32I` scale
  type, so a consumer cannot run them through a plan, its tuning or its graph-safe launch.
- **Our measured need.** Native Whisper's encoder linears are 34.5 % of its GPU time and run at
  about 56 TFLOP/s, 80-90 % of the RTX 3080 Ti's FP16-with-FP32-accumulate peak
  (the quantization design notes). GA102 runs INT8 at 4× that rate, so W8A8 is
  the one lever left on that time.
- **Change** (local branch `ot/v080-int8-operands` in a local clone of `cudakit`, commit
  `7d99658`, on `v0.3.0`):
  - `Operands::I8` (`i8` buffers, `CUBLAS_COMPUTE_32I`) and `Output::I32` (`i32` buffers): the
    one INT8 row of "cublasLtMatmul()" Table 1 with an exact result (scaleType `CUDA_R_32I`,
    Atype/Btype `CUDA_R_8I`, Ctype `CUDA_R_32I`, no epilogue);
  - the descriptor takes the scale type that pairs with the compute type, and INT8 products
    pass `alpha` and `beta` as `i32`; only 0 and 1 are accepted, the values the docs give for
    that scale type;
  - `Matmul::geometry` refuses an INT8 spec that breaks the IMMA rules for regular ordering
    (in row-major terms: `b` stored transposed and `a` not, which is cuBLASLt's "TN" and a
    `Linear`'s layout; `n`, `k` and every row stride a multiple of 4; no epilogue);
  - an INT32 output allows every split-K reduction scheme (its partial sums are exact);
  - tuning fills INT8 scratch with `cuMemsetD8Async`; `MatmulElement` covers `i8` and `i32`;
  - guide section and changelog entry.
- **Evidence.** Upstream's own gates on the branch: `cargo fmt --all --check`, `cargo clippy
  --workspace --all-targets --all-features -D warnings`, the default-feature clippy, `cargo test
  --workspace --all-features`, both `cargo doc` legs with `-D warnings`. GPU tests on an RTX
  3080 Ti (sm_86, cuBLAS 13.10.0.20, `CUDAKIT_REQUIRE_GPU=1`):
  `int8_products_are_exact_for_every_candidate` (every heuristic candidate equals an i64
  reference at 48×96×256 and at 40×1280×5120 with sums of ±8.3e7, past FP32's exact
  integers) and `int8_products_accumulate_and_refuse_other_scales`. Red first: with the FP32
  scale type both GPU tests fail with `CUBLAS_STATUS_INVALID_VALUE`; without the spec checks
  `int8_specs_follow_the_cublaslt_imma_rules` fails.
- **Seen on the way, not part of the patch.** `every_candidate_matches_the_reference_for_each_operand_type`
  fails at `v0.3.0` itself on this card and library: `matmul_plan(spec).algo()` differs from
  `matmul_candidates(spec, 16)[0].algo` in word 4 of the opaque `cublasLtMatmulAlgo_t`,
  differently on each run. The products are still correct (the reference checks pass); the
  assertion compares state cuBLASLt does not promise to be stable between heuristic calls.
  Worth a separate upstream issue.
- **Upstream may prefer** INT8 output with an FP32 scale (Table 1's other INT8 row), per-row
  alpha vectors (`CUBLASLT_POINTER_MODE_ALPHA_DEVICE_VECTOR_BETA_HOST`), or the COL32 orders.
  None is needed for an exact product, and the COL32 orders exist only on Turing and Ampere.
- **v0.8.0 without it.** The INT8 encoder falls back to our own IMMA kernel in the `wq8` area
  (`mma.sync.m16n8k32`), which is more code to own.

---

## U15: scriptrs, the Parakeet TDT-CTC 110M deployment and `use_bias` encoders

Held until our end-to-end build passes, like every PR text here.

- **Problem.** `ParakeetDeployment` has two values, v2 and v3, both 0.6B models with a
  1024-wide encoder over 128 mel features and a two-layer predictor
  (`src/deployment.rs`, `DecoderDimensions::tdt_0_6b`, `FrontendSpec::parakeet_defaults`). NVIDIA's
  [`parakeet-tdt_ctc-110m`](https://huggingface.co/nvidia/parakeet-tdt_ctc-110m) (CC-BY-4.0) is a
  17-layer, 512-wide FastConformer over 80 mel features with a one-layer predictor and the same
  TDT head, 1024-piece vocabulary, blank id and duration bins as v2. The native engine already
  sizes every buffer from the weights' config, so the numbers are data; the deployment is what
  refuses them. The second difference is a feature: the model leaves NeMo's `use_bias` at its
  default (true), so every encoder linear and convolution has a bias, and
  `native/spec.rs` rejects `use_bias: true` because the CUDA encoder has no bias path.
- **Change** (local branch `ot/v080-parakeet-110m` in a local clone of `scriptrs`, on top of U1):
  - `ParakeetDeployment::tdt_ctc_110m()` and `ParakeetVersion::TdtCtc110m` (a new variant, noted
    in the changelog because a downstream `match` needs an arm), with its own layout, 80-wide
    frontend and decoder dimensions; the deployment records whether it expects biases, and
    `ParakeetSpec::validate_for` checks it, so a 0.6B deployment still refuses a biased file;
  - the spec reads `use_bias`; the streaming spec still requires `false`;
  - the CUDA encoder adds each bias after its product (a column of ones times the bias, one FP32
    GEMM with `k = 1`, so TF32 and FP16 layers do not round it), folds the depthwise bias into
    the BatchNorm shift at load, and does not use the fused attention for a biased encoder;
    without `use_bias` no call changes;
  - `dev-tools/nemo/export_native.py --only tdt-ctc-110m`, which leaves the CTC head out.
- **Why not a bias epilogue.** `Matmul` has `Epilogue::Bias`, but the encoder's linears run on
  `Sgemm`, in three precisions, with the residual accumulated through `beta`; the product-then-add
  form leaves all of them untouched. A fused epilogue is a later optimisation.
- **Evidence.** Upstream's gates on the patched tree (see `UPSTREAM_PRS.md`) and host tests for
  the layouts, the vocabulary shape, the 110M config and what its deployment refuses, and the
  BatchNorm fold. The GPU test for the bias add is `#[ignore]`; the encoder against NeMo for this
  model needs the NeMo activations of a `.nemo` dump, which `dev-tools/nemo/dump_ref.py` writes.
- **Upstream may prefer** a data-driven deployment (a constructor that takes the dimensions) over a
  third named constructor, or `use_bias` handled in the GEMM epilogue. Both fit the same tests.
- **v0.8.0 without it.** The 110M model is not offered; nothing else depends on it.

## U16: speakrs, normalize a short row's filterbank over its real frames

Held until our end-to-end build passes, like every PR text here.

- **Problem.** The WeSpeaker front end subtracts each mel bin's mean over all 998 frames of the
  10 s row (`src/inference/cpu/fbank.rs`, `CpuFbank::fill`; the CUDA `fbank_log_cmn` kernel). A row
  shorter than 10 s (the zero-padded last chunk of every recording, or a whole file shorter than
  one window) is zero padded first, and a padded frame has the log energy of the floor
  (`ln(f32::EPSILON)`, about -15.9). Averaging those frames into the mean shifts every real frame
  of the row by one constant per bin, so a speaker heard only in that span embeds far from the same
  voice in a full window. Measured on the engine's CPU backend: the inline centroid of a 3 s file
  has cosine -0.0085 to the `Embed` of the same speech in a full window. The CoreML chunk path
  already avoids it: `src/pipeline/chunk_embedding/fbank_plan.rs` gives the model only file audio
  and leaves frames past the end of the file at zero.
- **Change** (local branch `ot/v080-real-frame-cmn` in a local clone of `speakrs`, one commit on
  `v0.8.1`): `native_model::fbank::normalized_frames(samples)` is the number of frames that lie
  wholly inside a row's real samples (all 998 for a full row, and for a row too short for one
  frame). The CPU front end averages over those frames and sets the rest to zero, the normalized
  mean. On CUDA, `FbankBuffers::upload` and `upload_span` record each row's real length; after the
  unchanged full-batch pass, `compute_uploaded` runs `fbank_log_cmn` again on each short row's
  real frames alone (the kernel takes the frame count as an argument) and zeroes its padded frames
  with one `memset`. No kernel or PTX changes; a batch of full rows launches nothing extra. The
  ONNX (`migraphx`) and CoreML backends are unchanged.
- **Evidence.** Host tests: `a_short_row_normalizes_over_its_real_frames_and_zeroes_its_padding`,
  and `full_partial_short_waveforms_match_independent_f64_recipe` against an f64 recipe that
  normalizes over the real frames (both fail on `v0.8.1`). `extract_embeddings_matches_python_fixture`
  now compares the chunks inside the audio with pyannote's fixture and checks only the NaN layout of
  the padded last chunk, which differs from pyannote by design. GPU (`#[ignore]`-style env gate):
  `fbank_input_paths_agree` checks a short host row and a short span window: zero padded frames,
  a zero mean over the real frames, one constant shift per bin against the padded row.
- **Upstream may prefer** a `PipelineConfig` switch that keeps pyannote's padded normalization
  for parity work, or masking the padding in the pooling weights as well. Both fit the same tests.
- **v0.8.0 without it.** A speaker heard only in a recording's last partial chunk, or in a file
  shorter than 10 s, gets a skewed voiceprint (OpenTranscribe follow-up FU-25).

## U17: scriptrs, NeMo parity for the TDT-CTC 110M encoder

Held until our end-to-end build passes, like every PR text here.

- **Problem.** U15 adds the 110M deployment and the biased encoder, but no test holds that encoder
  against NeMo: `gpu_encoder_matches_nemo_layer_by_layer` runs v2 and v3 only, and
  `dev-tools/nemo/dump_ref.py` has no 110M arm (its fully captured layers were fixed at 0 and 23,
  and the 110M has 17).
- **Change** (one commit on `ot/v080-parakeet-110m`, after U15): `dump_ref.py --version
  tdt-ctc-110m` writes `b1` and `b8` from the hybrid checkpoint's TDT head, capturing the first and
  last layers of whichever model it loads (0 and 23 for the 0.6B models, unchanged);
  `gpu_110m_encoder_matches_nemo_layer_by_layer` checks every stage of the FP32 encoder against
  them at the 0.6B bound. The 0.6B test's per-version body moves into a shared helper.
- **Evidence.** The GPU parity run itself; upstream's fmt and clippy gates on the patched tree.
- **Upstream may prefer** this folded into U15's PR, since it only tests U15.
- **v0.8.0 without it.** The optional 110M ships without a measured encoder parity.

## U18: scriptrs, urgent requests that a scheduler serves ahead of its backlog

Held until our end-to-end build passes, like every PR text here.

- **Problem.** `TranscriptionScheduler` prepares windows oldest request first
  (`src/scheduler.rs`, `next_window`) and the model thread starts the bucket whose oldest window
  has waited longest (`ModelLoop::choose`). For a batch of files that is the right order. A short
  interactive request submitted beside a long-form backlog waits for every window of every older
  request. Measured on an RTX A6000 (OpenTranscribe's live captions beside a 60-file batch, one
  600 s batch request in the scheduler at a time): a live re-decode window that takes 30 ms alone
  (p95) came back after 1.9 s (p95), up to 8 s.
- **Change** (local branch `ot/v080-urgent-requests` on top of U1, U15 and U17):
  `TranscriptionScheduler::submit_urgent(audio)`. An urgent request goes in the pending queue
  behind earlier urgent requests and ahead of the rest, and its windows go into their bucket
  without waiting for room, behind earlier urgent windows. `choose` becomes a pure `pick` over a
  summary of each bucket: a bucket with urgent windows at its front starts them alone, at once (no
  `batch_wait`, no company), in as many rows as are free; while an urgent window waits for a row or
  decodes, no other window starts. With no urgent request, `pick` makes the same choice `choose`
  made (the oldest window first, the same number of windows per batch).
- **Why not CUDA stream priorities.** The scheduler runs the model on one thread that launches one
  batch at a time, so the wait is in the scheduler's queue, not in the GPU's; a second stream
  would need a second model thread and a second copy of the weights.
- **Evidence.** Host tests in `scheduler::tests`: the choice with no urgent window (unchanged), an
  urgent window ahead of older full batches, nothing else starting while an urgent window waits
  for a row or decodes, and the order urgent requests queue in. Checked on the patched package
  tree, no GPU: `cargo fmt --check`; `cargo clippy --lib --tests -D warnings` with features
  `long-form` and `long-form,cuda`; `cargo test --lib --features long-form scheduler` (6 passed).
- **Upstream may prefer** a priority level on `submit` (several classes, not one), or a cap on how
  long urgent windows may hold the backlog back. Both fit the same tests.
- **v0.8.0 without it.** A live caption window waits behind the batch request in the scheduler, up
  to seconds while a batch queue runs.

## U19: scriptrs, join the scheduler's threads when the last handle drops

Held until our end-to-end build passes, like every PR text here.

- **Problem.** Dropping the last `TranscriptionScheduler` clone (`src/scheduler.rs`, `Handle`'s
  `Drop`) flags the scheduler closed and wakes its threads, which were spawned detached. Each
  thread holds the shared state, model included, so the last one to exit frees the model: on
  CUDA, its cuBLAS handles, streams and context. A program that drops its scheduler at the end of
  `main` can therefore still be freeing the model on `scriptrs-scheduler` while `exit` runs the
  CUDA libraries' exit handlers. Measured with OpenTranscribe's `asr_file` example (Parakeet v2,
  one 25-minute file, RTX 3080 Ti): SIGSEGV after the output was written in 12 of 100 runs, and in
  7 of 100 under gdb, every one with `scriptrs-scheduler` in `cublasDestroy_v2` (dropping
  `Vec<Planner>`) while the main thread was in `__run_exit_handlers` unloading `libcublasLt`.
- **Change** (local branch `ot/v080-join-scheduler` in a local clone of `scriptrs`, on top of U1
  and U15; it applies with or without U17 before it): `Handle` keeps the threads' join handles
  and joins them after the close, so the model is freed on the dropping thread before drop
  returns. A scheduler thread that drops the last handle skips itself; a failed spawn joins the
  threads already started. Drop now waits for the requests already submitted to finish, as the
  threads already did.
- **Evidence.** Host tests `scheduler::tests::closing_waits_for_the_scheduler_threads` (fails
  when the handles are dropped instead of joined) and
  `scheduler::tests::a_scheduler_thread_closing_it_does_not_wait_for_itself` (fails without the
  self check: joining the current thread panics). On the GPU, the `asr_file` loop above with
  the patch: 0 of 100 runs crash (`UPSTREAM_PRS.md`).
- **Upstream may prefer** an explicit `TranscriptionScheduler::shutdown(self)` that returns once
  the threads have exited, with drop still only closing. That fits the same tests, but every
  caller has to remember it, and a drop at the end of `main` stays a crash.
- **v0.8.0 without it.** A process that frees its Parakeet model just before exiting can crash at
  exit after its work is done (the engine at shutdown, the `asr_file` tool).

## U20: scriptrs, a cap on the backlog's encoder batches

Held until our end-to-end build passes, like every PR text here.

- **Problem.** With U18 an urgent request no longer waits for the backlog's queued windows, but it
  still waits for the encoder batch already on the device: `CudaBatcher::admit` launches the
  bucket's encoder graph and the decoder's admit then waits for the stream, so the model thread
  takes the urgent window only after that batch. A backlog bucket of 30 s windows starts
  `frames_per_batch / 3008` of them, at least `min_batch` (six at the defaults). Measured on an
  RTX 3080 Ti (OpenTranscribe's live captions beside a 60-file batch, after U18): a live
  re-decode window that takes 35 ms alone (p95) came back after 1.84 s (p95) while the batch ran,
  with its queue wait in the scheduler at 0.5 ms.
- **Change** (on top of U18 in the local branch): `TranscriptionScheduler::set_backlog_batch_limit
  (Option<NonZeroUsize>)`. While a cap is set, `pick` starts at most that many windows of a bucket
  that is not urgent, and a batch the cap fills counts as full (no `batch_wait`). Urgent windows
  are not capped. The caller sets it while it serves interactive requests and lifts it with
  `None`, so the backlog pays for the smaller batches only meanwhile. With no cap, `pick` makes the
  same choice it made before.
- **Why not split a running batch.** A CUDA graph launch cannot be interrupted, and a 30 s window
  is the unit the long-form plan merges; the batch size is the one knob that shortens the launch an
  urgent window waits for.
- **Evidence.** Host tests in `scheduler::tests`: the cap bounds a backlog batch and fills it,
  urgent windows are neither capped nor delayed, and over a fixed sweep of 5,000 queues the
  uncapped choice equals the choice made before the cap (an oracle copy of the old `pick`). Red
  first: with the cap ignored, `a_backlog_cap_bounds_the_windows_one_backlog_batch_starts` fails
  (6 windows started, 1 expected). Checked on the patched tree, no GPU: `cargo fmt --check`,
  `cargo clippy --locked --all --all-targets --all-features -- -D warnings`, `cargo doc` with
  `-D warnings`, `cargo test --locked --lib` (68 passed).
- **Upstream may prefer** the cap as a `SchedulerConfig` field applied only while an urgent request
  is in flight. That misses the batch that starts between two urgent windows, which is the one the
  next window waits for, so the caller who knows when an interactive session is open sets it.
- **v0.8.0 without it.** A live caption window waits for a six-window encoder batch while a batch
  queue runs (p95 1.8 s on an RTX 3080 Ti).

## U21: cudakit and scriptrs, the streaming engine on a greatest-priority stream

Held until our end-to-end build passes, like every PR text here. This is the stream-priority part
of U2b, cut down to what the streaming model needs; U2b's runtime injection stays a design issue.

- **Problem.** `cudakit::Gpu::open` creates its stream with no priority (`src/gpu.rs:84`), and
  scriptrs' `StreamEngine::load` opens its runtime that way (`src/cuda/streaming.rs:146`). A
  streaming chunk is a run of small dependent kernels and a few host waits
  (`CudaDecoder::run_with`, `output`); beside batch work in the same process (speaker
  diarization, offline transcription), each of them waits behind the grids that work has queued.
  U18 and U20 do not reach it: the streaming model has no scheduler queue, it has its own runtime
  and thread, so the only place its work and the batch work meet is the device. Measured on an RTX
  3080 Ti (OpenTranscribe, `ot-engine-bench live-capacity`, one Nemotron EN stream at lookahead 6,
  FP16, four batch jobs with diarization beside it): `process` took 400 ms at p95 for a 560 ms
  chunk (Nemotron 3.5: 429 ms); the same engine alone runs a whole meeting at about 67 times real
  time on an RTX A6000, under 10 ms a chunk.
- **Change.** cudakit: `StreamPriority { Default, Greatest }`, `Gpu::open_with_priority` and
  `Runtime::open_with_priority`, which create the stream with `cuStreamCreateWithPriority` at the
  greatest value `cuCtxGetStreamPriorityRange` reports (cudarc's `new_stream_with_priority`);
  `Gpu::stream_priority_range`. `open` is unchanged, and `Options` keeps its fields, so callers
  that build it by struct literal (speakrs) still compile. scriptrs: the streaming engine opens its
  runtime at `StreamPriority::Greatest`. Its captured graphs launch into that stream and run at
  its priority (CUDA Runtime API, `cudaGraphInstantiateFlagUseNodePriority`: without the flag a
  graph runs at the priority of the stream it is launched into).
- **Why a stream priority.** CUDA's documented mechanism for this: "work in a higher priority
  stream may preempt work already executing in a low priority stream" (CUDA Runtime API,
  `cudaStreamCreateWithPriority`); the block scheduler starts pending blocks of the higher-priority
  stream first. U18's reasoning against priorities (one model thread, a second stream would need
  a second copy of the weights) does not apply: the streaming model already has its own runtime.
- **Evidence.** Host: `gpu::tests::the_greatest_priority_is_the_numerically_smallest_end_of_the_range`
  (cudakit). GPU: cudakit `a_greatest_priority_runtime_runs_on_the_greatest_priority_stream`
  (`CUDAKIT_REQUIRE_GPU=1`) and scriptrs `gpu_streaming_runs_on_the_greatest_priority_stream`
  read the driver's priority of the stream back (`cuStreamGetPriority`). The latency itself is
  only measured on the card: `live.streaming.chunk_ms` p95 of the capacity run above, against
  its 150 ms bound. Checked on the patched trees, no GPU: `cargo fmt`, `cargo clippy
  --all-targets --all-features -D warnings`, `cargo doc` with `-D warnings`, `cargo test`
  (cudakit all features; scriptrs `--lib --all-features`, 150 passed).
- **Upstream may prefer** a `priority` field on `StreamingConfig` (default greatest) so a caller
  can opt out, or `Options::stream_priority` in a release that may break struct literals.
- **v0.8.0 without it.** One live streaming session misses its chunk bound (p95 400 ms against
  150 ms) whenever batch work runs on the card, so the streaming capacity of a shared card is 0.

## U22: speakrs, the live diarizer's models on a greatest-priority stream

Held until our end-to-end build passes, like every PR text here. The same change U21 made for
scriptrs' streaming model, for speakrs; it needs cudakit's U21 patch.

- **Problem.** speakrs opens its runtime with `cudakit::Runtime::open` (`src/inference/cuda/runtime.rs`,
  `CudaRuntime::open`), called as `CudaRuntime::new(0)` from `open_session` of both
  `src/inference/segmentation/cuda.rs` and `src/inference/embedding/cuda.rs`, so every model has a
  stream of the default priority. OpenTranscribe loads a second copy of the models for live
  diarization (`live_spec`); its ticks are small dependent kernels the caller waits on, queued
  behind the grids of batch diarization on the same card. Measured in M-2B and M-3 (plan
  `docs/design/v080_live_latency_review_plan.md` section 1.5): the live diarizer tick took 30.6 ms
  at p95 alone (RTX A6000) and 424-587 ms at p95 beside batch work.
- **Change.** `CudaStreamPriority { Default, Greatest }` (`src/inference/cuda/options.rs`, exported
  beside `CudaGraphs`), `RuntimeConfig::cuda_stream_priority` and `with_cuda_stream_priority`,
  `CudaRuntime::with_priority`. The segmentation and embedding backends open their runtime at the
  configured priority and keep it, so `clone_shared` (`reload`) opens its copy at the same one.
  `new`, `with_ptx_tier` and the default are unchanged.
- **Why a stream priority.** As U21: the block scheduler starts the pending blocks of a
  higher-priority stream first (CUDA Runtime API, `cudaStreamCreateWithPriority`), and captured
  graphs run at the priority of the stream they are launched into. A second stream would need a
  second copy of the weights; the live copy already exists and has its own runtime.
- **Evidence.** Host: `priority_maps_to_the_same_cudakit_priority`,
  `runtime_config_defaults_to_the_default_priority`, `builder_sets_the_stream_priority`. GPU
  (ignored): `gpu_greatest_priority_runtime_uses_the_greatest_priority_stream` reads the driver's
  priority back (`cuStreamGetPriority`). The latency is only measured on the card (live diarizer
  tick p95 of the capacity run above). Checked on the patched tree, no GPU: `cargo fmt --check`,
  `cargo clippy --all-targets -D warnings` (features `cpu`, `online cuda`, `online cuda-rtx30 cpu`),
  `cargo test --features cpu --lib` (197 passed), `cargo doc`.
- **Upstream may prefer** one priority per model rather than per `RuntimeConfig`, or a field on
  `cudakit::Options` in a release that may break struct literals.
- **v0.8.0 without it.** The live diarizer's tick misses its bound whenever batch diarization runs
  on the card (p95 424-587 ms), so live speaker labels lag by a second or more.

---

## Opening sequence, once the hold lifts

All commands below need a maintainer's sign-off and must not run before our end-to-end build passes.
The fork and branch publication is open item 1 of the ledger: how CI and other machines get
patched code. The commands assume a fork under `attevon-llc`.

```bash
# 1. U1: publish the branch to a fork (once item 1 of the ledger is decided)
gh repo fork avencera/scriptrs --org attevon-llc --clone=false
git -C <scriptrs clone> push https://github.com/attevon-llc/scriptrs.git \
  ot/v080-explicit-cache-budget

# 2. U1: the PR, with the body above (after the ⟨Sx⟩ cells are filled from go-no-go.md)
sed -n '/^<!-- U1-PR-BODY-START -->$/,/^<!-- U1-PR-BODY-END -->$/{//!p}' \
  docs/design/v080_upstream_proposals.md > .claude/tmp/u1-pr-body.md
gh pr create --repo avencera/scriptrs --base master \
  --head attevon-llc:ot/v080-explicit-cache-budget \
  --title "Add an explicit cache budget for the CUDA shape caches" \
  --body-file .claude/tmp/u1-pr-body.md

# 3. U2b, U3, U4: design issues, after G0 (texts above, ⟨Sx⟩ filled)
gh issue create --repo avencera/scriptrs --title "..." --body-file <file>
gh issue create --repo avencera/speakrs  --title "..." --body-file <file>
```

After each one, write the URL into the ledger row and into `engine/upstream/pins.toml`
(`upstream_pr`).
