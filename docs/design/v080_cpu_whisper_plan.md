# v0.8.0 lane CPU-W: native Rust CPU Whisper

Status: plan, 2026-12-06. Lane CPU-W, branch `v080/cpu-w`; implemented by lane CPU-W2
(2026-12-07) on `ot-cpu` instead of `gemm` (§2.2 records why). Owner ruling **FD-3: no**
(`v080_rust_full_pipeline_plan.md` §10.1): "CPU Whisper moves off CTranslate2 onto a native Rust CPU
path inside v0.8.0 … GEMM through a maintained Rust BLAS crate, the same layer graph as
`ot-whisper`'s reference model. No C++ ML runtime remains." Row 1 of that plan's model table
("CPU/lite: CT2 int8 (D19, FD-3)") is superseded by this plan.

## 1. What exists, and what this lane adds

| Piece | Where | Reused as is? |
|---|---|---|
| FP32 host reference of the whole model (conv front end, encoder blocks, decoder step with KV cache, cross K/V, tied logits), `f64` between `f32` storage points | `engine/crates/ot-whisper/src/reference/{ops.rs,model/}` | **Yes: it is the CPU path's layer graph and weight store.** `HostModel` holds every tensor as `f32` in the device layout (`[outputs][inputs]`, tap-major convs); the CPU backend reads those same fields. No second weight loader. |
| Decode lane over a row stepper: refill, beams through the history table, the search on host arrays, the alignment replay and its capture | `lane/host/{mod.rs,search.rs,stepper.rs}` (`HostLane<S: RowStepper>`) | **Yes.** The CPU backend is a new `RowStepper`; search, refill, forced replay, alignment post-processing all stay in one copy. |
| Search semantics (CT2 4.8.4 / faster-whisper 1.2.1), quality rules, segments | `reference/search/`, `search/` | Yes, unchanged. |
| Word timing (DTW over captured heads) | `align/`, `reference/align.rs`, `ot-engine-asr/src/whisper/words.rs` | Yes, unchanged. |
| Log-mel features on the host | `reference/mel.rs`, `mel/device.rs::host_features` | Yes (measured in §6; replaced only if the RTF breakdown says so). |
| Engine selection | `ot-engine-asr/src/whisper/native/device.rs` (`NativeDevice::{Cuda, Host}`), `ot-engine-server/src/asr/load.rs` (`native.device = "cpu"` → `Host`) | Extended: a `Cpu { threads }` variant. |

The reference is exact and slow (scalar `f64` dot products, one row per step, a KV gather per
step). The lane adds **`ot_whisper::cpu`**: the same graph with its products on a maintained GEMM
crate, threads on a bounded rayon pool, rows of a step batched into one product, and `f32`
element-wise ops where the reference's `f64` costs whole seconds per window (GELU's `erf`,
softmax's `exp` over 1500 x 1500 encoder scores).

## 2. GEMM crate: comparison and choice

Requirements: `f32` GEMM with runtime ISA dispatch on x86-64 (AVX2+FMA, AVX-512) and aarch64
(NEON); strided operands (weights are `[outputs][inputs]`, so the product is `x · wᵀ` without a
transpose copy; attention reads per-head column slices); multithreading we can bound to the
engine's `[cpu]` budget; maintained; ideally already in `engine/Cargo.lock`.

| Crate (version) | ISA kernels | Threads | API | In the lock today | int8 |
|---|---|---|---|---|---|
| **`gemm` 0.19.0** (sarah-quinones / `sarah-ek/gemm`, MIT) | `gemm-f32/src/microkernel.rs`: FMA (AVX2) kernels by default, `avx512f` kernels behind the `x86-v4` feature, `neon` on aarch64; runtime dispatch through `pulp` 0.22 | `Parallelism::Rayon(n)`, `n = 0` meaning `rayon::current_num_threads()` (`gemm-common/src/gemm.rs:386-395`); the split runs `(0..n).into_par_iter()` (`gemm.rs:164-171`), i.e. **in the caller's rayon pool**, so `ThreadPool::install` bounds it | `unsafe fn gemm(m, n, k, dst, dst_cs, dst_rs, read_dst, lhs, lhs_cs, lhs_rs, rhs, rhs_cs, rhs_rs, alpha, beta, conj…, parallelism)`: arbitrary strides, so `x · wᵀ` and head slices need no copies | **yes**, via `candle-core` 0.11.1 (default features `std`, `rayon`, `f16`), with `rayon` 1.12.0 | none (f16/f32/f64/c32/c64) |
| `matrixmultiply` 0.3.11 (bluss, MIT/Apache) | `sgemm` microkernels for x86-64 (AVX/FMA, and AVX-512 new in 0.3.11, README "Recent Changes") and AArch64 NEON | feature `threading`: its own `thread-tree` pool, sized by the process-wide `MATMUL_NUM_THREADS` variable (README, 0.3.0: "Initial support is for up to 4 threads"), not a pool we can bound per model | `unsafe fn sgemm(m, k, n, alpha, a, rsa, csa, b, rsb, csb, beta, c, rsc, csc)`; safe through `ndarray::linalg::general_mat_mul` | **yes**, via `ndarray` 0.17.2 (RF-S2, speakrs) | none |
| `faer` (0.2x) | its own SIMD kernels (AVX2, AVX-512, NEON) | `Par::rayon(n)` | safe `faer::linalg::matmul::matmul(dst, accum, lhs, rhs, alpha, par)` on `MatRef`/`MatMut` views | **no**: a large new dependency tree for one function | none |

Benchmarks: `gemm` ships `benches/bench.rs` and faer publishes comparisons against OpenBLAS and
MKL (faer-rs README, "Benchmarks"); `matrixmultiply`'s README states its goal as clarity and
portability, "We are not reimplementing BLAS", with `examples/benchmarks.rs` as its benchmark.
We do not rely on anyone's numbers: §6 measures ours on this host.

**Choice: `gemm` 0.19.0**, `default-features = false, features = ["std", "rayon"]`, with
`rayon` 1.12.0 for the pool. Reasons: (1) it is already compiled into the engine (no new package
in `Cargo.lock`); (2) both have AVX2/AVX-512/NEON kernels, but `gemm`'s
threads come from the rayon pool the call runs in, so the `[cpu]` budget bounds them with one
`ThreadPool`, where `matrixmultiply`'s pool is sized by an environment variable for the whole
process and capped at four threads; (3) `rayon` is what the rest of the CPU tier (speakrs,
tokenizers) already runs on; (4) strided operands, so the `[outputs][inputs]` weights of `HostModel` are used in place.
The `x86-v4` (AVX-512) feature is **not** turned on in this lane: this host (Xeon E5-2680 v3,
Haswell) cannot run or measure it, and `pulp/x86-v4` pulls `bytemuck/avx512_simd`; turning it on
is a one-line follow-up for an AVX-512 measurement host (pending, §8).

The one `unsafe` call sits behind a safe wrapper (`cpu/gemm.rs`) that checks every slice length
against `m`, `n`, `k` and the strides before the call, with a `// SAFETY:` note, in the module
opt-in style `st.rs` already uses (`#[expect(unsafe_code, reason = …)]`).

**Sharing with lane CPU-E (RF-E6, encoders on the CPU).** CPU-E runs in parallel from the same
base and needs the same product. Both lanes should land on the same crate and pin; the safe
wrapper starts in `ot-whisper/src/cpu/gemm.rs` and moves to one shared place when the two lanes
merge (coordinator's call; flagged in the report). No second wrapper is to be merged.

### 2.2 Revision (lane CPU-W2, 2026-12-07): `ot-cpu` replaces `gemm` 0.19.0

The coordinator moved every CPU model of the engine onto one GEMM and one pool: lane CPU-E's
`ot-cpu` (`matrixmultiply` 0.3.11's `sgemm` through `ndarray::linalg::general_mat_mul`, safe
strided views, `ot_cpu::Compute`'s rayon pool sized by the `[cpu]` budget). The CPU Whisper path
now runs on it: `Compute::linear` for every projection, `ot_cpu::gemm::{gemm_nt, gemm_nn}` for an
attention head's `q kᵀ` and `P v` on strided column views of the fused projections, and
`Compute::{collect, map_rows, map_in_place}` for heads, rows, layer norm and GELU. `gemm`, the
direct `rayon` dependency, the `unsafe` call and its padding workarounds are gone.

**Why `gemm` 0.19.0 failed the invariance rule (§3.3).** CPU-W's solo-vs-concurrent tests
differed at about 1e-7. The localizing tests, run on CPU-W's code, failed: the unit test
`128x128: row 0 of 3 changed at 1 threads` (103 of 128 outputs differ, up to 2.9e-6 relative), and
the stepper test `row 0: logits`. The cause is in `gemm-common` 0.19.0 `src/gemm.rs:260`: a
product of at most 256 output elements (`m * n <= 16 * 16`) whose operands are both contiguous
along the depth (`lhs_cs == 1 && rhs_rs == 1`, which `x · wᵀ` over `[outputs][inputs]` weights
is) takes the "horizontal" dot-product micro-kernels (`horizontal_dispatcher`, depth blocks of
1024 and a SIMD horizontal sum) instead of the blocked FMA kernel. On the synthetic model
(`d_model` 128) one or two rows of a decoder projection (CPU-W padded one row to two to avoid the
`gemv` path) are 256 elements, so a row stepped alone or in a pair took the horizontal kernel and
the same row among three or more took the blocked one: a different summation order, so different
low bits, which reached the beam scores and `no_speech_prob`. The hazard is shape-dependent, so
no padding rule removes it for every model size.

`matrixmultiply` has one path for every shape: depth blocks of a fixed `kc` (256 for `sgemm`,
`archparam_defaults.rs`), independent of `m` and `n`; an edge tile runs the same micro-kernel on a
zero-padded panel and is copied out (`gemm.rs` `masked_kernel`); with `alpha = 1` the full tile's
`fma(1, ab, c)` and the masked tile's `c + ab` round identically. So an output element is the same
sum whatever rows or columns share the call and however `Compute` splits them (`ot-cpu`'s
`tests/compute.rs`), and the two lane tests pass with no workaround.

### 2.1 int8 weight-only quantisation

v0.7.0's CPU tier runs faster-whisper `compute_type="int8"` (`backend/app/transcription/config.py`,
`for_cpu_lightweight`: base, beam 5, batch 4): CTranslate2 quantises each weight row with one scale
(per output channel) and the activations per row at run time, and multiplies in int8 with int32
accumulation. **None of `gemm`, `faer` or `matrixmultiply` has an integer product**, so int8 with
them would mean dequantising tiles into `f32` before the product: memory is saved, arithmetic is
not, and the packing step is not exposed by any of the three APIs (it would be a hand-written
kernel, which the standards forbid while a library does it).

The maintained library that does it is already in the tree: `candle-core` 0.11.1's
`quantized::k_quants::matmul((m, k, n), lhs: &[f32], rhs_t: &[BlockQ8_0], dst)`
(`candle-core/src/quantized/k_quants.rs:2421`): ggml's Q8_0 (blocks of 32 weights with an `f16`
scale, finer than CT2's per-row scale), activations quantised to Q8_0 per block, AVX2/NEON integer
dot products. It is a safe function over slices. **Decision: not in this lane.** FP32 first (the
owner's "same layer graph" and the parity oracle); Q8_0 for the decode-bound products (the
per-step projections and the logits, where weight bandwidth dominates) is a measured follow-up
taken only if §6's RTF misses the gate against faster-whisper int8. Its parity is then judged
like CT2's int8 is: by WER and word timing, never bitwise.

## 3. Design

### 3.1 `ot_whisper::cpu`

```text
engine/crates/ot-whisper/src/cpu/
  mod.rs       CpuModel { model: HostModel, compute: Arc<ot_cpu::Compute> }; docs
  attention.rs per-head attention on ot_cpu::gemm (gemm_nt for q kᵀ, gemm_nn for P v), strided
               column views of the fused projections, heads across the pool (§2.2)
  ops.rs       f32 element-wise ops the reference does in f64 where that costs seconds:
               GELU (libm::erff), row softmax (f32 exp), each tested against reference::ops
  encoder.rs   CpuModel::encode(features) -> CrossKv: conv1/conv2 by the reference's im2col +
               gemm, GELU, + positions, blocks (layer_norm from reference::ops on row chunks in
               parallel, fused QKV gemm, attention per head in parallel with gemm for QKᵀ and PV,
               out proj, MLP), final layer norm, then every decoder layer's cross K/V by gemm
  stepper.rs   CpuStepper: RowStepper over CpuModel with a [layer][row][pos][d] KV cache
               (the ModelStepper layout), batched `step_rows`
```

`CpuModel::new(model, compute)` takes the `HostModel` (the one loader) and an `Arc<ot_cpu::Compute>`;
`CpuModel::with_threads(model, threads)` builds the pool (docs:
<https://docs.rs/rayon/1.12.0/rayon/struct.ThreadPoolBuilder.html>). Every parallel pass runs in
that pool (`Compute` calls `ThreadPool::install`). The pool is built on the
device thread after `CpuBudget::lower_priority`, so its threads inherit the engine's niceness
(setpriority(2), NOTES; `ot-engine-server/src/cpu.rs`).

### 3.2 Batched decode steps: one trait method, both steppers

`HostLane::step_once` today calls `RowStepper::step` once per active row. A CPU step for `R` rows
must instead read each weight matrix once for all rows (the step is weight-bandwidth bound). The
trait gains

```rust
fn step_rows(&mut self, rows: &[RowStep<'_, Self::Window>]) -> Result<Vec<RowLogits>, LaneError>
```

with a default that loops over `step` / `step_capture` (so `ModelStepper`, the oracle, keeps its
exact arithmetic), and `HostLane::step_once` collects the active rows and calls it once. The CPU
stepper overrides it: embeddings + positions for all rows, then per layer one `layer_norm`, one
fused-QKV gemm over `R` rows, self-attention per row and head read through the history table (no
gather copy), one out-projection gemm, one cross-Q gemm, cross-attention per row against its
window's K/V, one cross-out gemm, the MLP as two gemms; final layer norm; one logits gemm
`[R][d] · embedᵀ`. Cross-attention probabilities are returned only for capture rows (alignment
replay), as `step_capture` does.

### 3.3 Batch and thread invariance (owner rule: bit-identical solo and concurrent)

A row's logits must not depend on which other rows share its step or on the thread count. Two
known hazards in `gemm` 0.19.0, read in its source: a one-row product takes the `gemv` path
(`gemm-common/src/gemm.rs:322-350`) with a different accumulation order from the blocked kernel;
and the depth blocking `kc` is chosen from `(m, n, k)` and the cache sizes (`cache.rs:514`,
`gemm.rs:352-366`). Threads split the output, never the depth, so the thread count should not
change a value. These are **checked, not assumed**: a test computes each row of a product alone,
inside every batch size 1..=40 and at 1, 2 and 4 threads, and requires identical bits. Where it
fails (expected: one row), the wrapper pads to the smallest invariant row count and the test
shows red first. The lane-level check runs the synthetic windows solo and together and requires
identical tokens, scores and alignments.

### 3.4 Engine wiring

- `ot-engine-asr`: `NativeDevice::Cpu { threads: NonZeroUsize }`; `device.rs` gains `cpu()`
  beside `host()`, building `HostLane<CpuStepper>` for decode and language detection; search
  arithmetic `Arithmetic::F32` (as `Host`); capabilities `cpu: true, cuda: false`.
  `NativeDevice::Host` stays the exact oracle for tests and checks (it does a different job: it
  is what the CPU path is judged against).
- `ot-engine-server`: `native.device = "cpu"` now selects `NativeDevice::Cpu` with
  `threads = CpuBudget::for_this_host(&cfg.cpu).cores` (the `[cpu]` budget of lane STD). A new
  server feature `whisper-cpu = ["dep:ot-whisper", "ot-engine-asr/native"]` builds the backend
  without CUDA kernels; `native-whisper` implies it and adds the kernels; the CPU-only image's
  `cpu` feature includes it, so `ENGINE_FEATURES=cpu` (`engine/docker/Dockerfile`) serves Whisper.
  GPU builds and `device = "cuda"` are unchanged. `config/defaults.toml`'s comment on
  `device = "cpu"` is rewritten (it says "the FP32 host reference … many times slower").
- Selection on a CPU-only host is explicit: `native.device = "cpu"` in the operator file (model
  tables cannot be set from the environment, `config/defaults.toml` header), which the lite
  overlay mounts when the engine joins it. A `cuda` device in a build without the Whisper kernels
  is refused at load with that instruction. An `auto` device is not added here.
- Model size on CPU: the engine section is `whisper-large-v3-turbo` today; v0.7.0's lite tier ran
  `base`. Descriptors and model sets for `tiny`/`base`/`small` (export from `openai/whisper-*`,
  pinned by revision and sha256 in `engine/models/manifest.toml`) are needed for the
  baseline-3 legs and are listed pending (§8); the backend itself reads its dims from the manifest
  and runs any size.

## 4. Order of work (one commit per concern, red first)

1. `docs(design)`: this plan.
2. `feat(engine)`: **CPU encoder**: `cpu/{mod,gemm,ops,encoder}.rs`, deps `gemm`, `rayon`. Red:
   the CPU encoder output against `HostModel::encode` on the synthetic inputs, and the gemm
   wrapper's invariance test (one row alone vs in batches, 1/2/4 threads).
3. `feat(engine)`: **CPU decoder step with KV cache**: `RowStepper::step_rows`, `HostLane` calls
   it, `CpuStepper`. Red: logits of every teacher-forced step against `HostModel::step`; greedy
   tokens of the eight O-synth-T inputs identical to the oracle's through `HostLane<CpuStepper>`;
   beam 5 identical to `HostLane<ModelStepper>`; solo vs concurrent identical.
4. `feat(engine)`: **engine wiring** (§3.4). Red: the native backend on `NativeDevice::Cpu` over
   the synthetic model returns the same segments and words as on `Host`
   (`ot-engine-asr/tests/native_host.rs` pattern); server unit test that `device = "cpu"` maps to
   `Cpu` with the budget's threads.
5. `test(engine)`: **CPU parity tests on small fixtures**: alignment matrices and word times from
   the CPU replay against the host lane's, within the tolerances of §5.
6. Measurement (§6), recorded in `docs/benchmark-results/v080/cpu-w/rtf.md`.

## 5. Parity rule and tolerances

| Level | Set | Compared with | Tolerance |
|---|---|---|---|
| Stage (lane) | O-synth-T inputs 1-8 (`tests/fixtures/synth`) | `HostModel` (FP32/f64 reference) | encoder output and every step's logits: relative L2 ≤ 2 x measured, capped at 1e-4 (the reference itself is held to 2e-4 against `transformers`); cross-attention probabilities likewise |
| Tokens (lane) | O-synth-T, greedy and beam 5 | the `transformers` greedy oracle; `HostLane<ModelStepper>` | **identical** tokens on all eight inputs |
| Invariance (lane) | products of every decode shape; synthetic windows solo vs together | itself | **bit-identical** |
| Alignment (lane) | synthetic replay | host lane | matrix rel L2 ≤ 1e-4; identical DTW path and word boundaries |
| Pipeline (wave) | baseline-3 (Karpathy full, ES2004a, IS1009a) with **tiny, base, small** and turbo | faster-whisper 1.2.1 `int8`, beam 5, same windows (v0.7.0 CPU tier) | WER ≤ fw-int8 + 0.3 pp; share of word starts within 100 ms ≥ fw-int8 − 1 pp (the row-1 gate of the full-pipeline plan) |
| Pipeline (wave) | same | `HostLane<ModelStepper>` (FP32 reference) on the first windows | ≥ 99% of windows with identical tokens; the rest listed |
| Speed (wave) | long file (Karpathy full) at the `[cpu.server]` budget on a quiet host | fw-int8 with `cpu_threads` equal | RTF recorded; the gate is "≤ v0.7.0 wall time"; a miss triggers §2.1's Q8_0 follow-up |

## 6. Measurement in the lane (sharing mode)

OpenProcessor has CPU priority: one short run, `nice -n 19`, under `ot-heavy.lock`, 1-2 threads.
Model: the exported turbo already on disk (`.claude/tmp/wn-models/turbo`, the configured engine
model; tiny/base/small are not exported on this host). Input: the first windows of a baseline-3
recording through `ot-whisper-bench transcribe --device cpu --limit-windows N`. Recorded: encoder
ms per window, decode ms per token-row, RTF, threads, CPU model, and the same windows' tokens
against the host reference.

## 7. Standards that apply and how they are checked

Rust rules (`~/.claude/rules/rust.md`): `cargo fmt`, `clippy -D warnings`, docs with `# Errors`,
`cargo-shear`, `cargo-deny` through `scripts/engine-cargo-hook.sh` on the touched crates; no
`unwrap`/`expect` outside tests; one `unsafe` call with a SAFETY note behind a safe wrapper;
exact version pins with a docs citation in `engine/Cargo.toml`; the bounded pool (§3.1); no
duplicate path (the reference keeps the oracle role, the CPU path reuses its weights, search, lane
and alignment). Tests red first; lane runs only the crates' targeted tests under the heavy lock.

## 8. Pending (wave runs and follow-ups)

- Baseline-3 parity, tiny/base/small/turbo, against faster-whisper int8 (needs the three exports
  and their model sets) and the long-file RTF on a quiet host.
- AVX-512 (`gemm/x86-v4`) and aarch64 NEON measurements on hosts that have them.
- Q8_0 decode products (§2.1), only if the RTF gate misses.
- Lite overlay setting `native.device = "cpu"` once the engine joins the lite compose stack.
- Merging the gemm wrapper with lane CPU-E's into one shared place: done by lane CPU-W2 (§2.2).
- One `Compute` for the whole server: today the Whisper CPU backend, the text encoders and the
  gender model each build a pool of the budget's size (`with_threads`); the server should build
  one and hand it to all three.
