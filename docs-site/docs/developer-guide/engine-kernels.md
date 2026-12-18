---
title: Engine kernels
description: How the v0.7.0 engine's own CUDA kernels are written, built into committed PTX and cubins, checked in CI, and rebuilt byte for byte.
---

The v0.7.0 engine (`engine/`) writes its own CUDA kernels only where no library does the job.
They are Rust, written with NVIDIA's [cuda-oxide](https://github.com/NVIDIA/cuda-rust/tree/32b93c104dc6e6445a9884f8e16f4862f2da951f/cuda-oxide) (v0.5.0, in the `cuda-rust` repository), and
built **offline** by [cudakit-build](https://docs.rs/cudakit-build/0.3.0) into PTX plus
exact-architecture cubins. The artifacts are **committed** in generated per-tier crates (`ot-ptx-sm75`, `-sm80`, `-sm120`),
so building or running the engine needs no CUDA toolkit, no kernel toolchain and no GPU. This
is the scheme speakrs and scriptrs use (cudakit's guide, "Kernel toolchain").

:::info[Who builds what]
A kernel change commits **source** only. PTX and cubins are produced in the pinned
builder image, by a maintainer, and committed as their own commit
(`chore(kernels): build the <area> kernels`). Nobody commits PTX or cubins built anywhere else:
`cargo xtask kernels check` would reject them, because every manifest records the toolchain.
:::

## What the kernels bought, measured

Every figure here is **preliminary**: one or two passes on an RTX 3080 Ti (12 GB) on a host shared
with other work, not a timing-grade benchmark. The timing-grade comparison of the two pipelines is
still to run (the whitepaper's F3 slots). Recordings are AMI meetings (CC BY 4.0).

| What | Before | After | Source |
|---|---|---|---|
| Whole pipeline, same card, same two AMI meetings, Whisper large-v3-turbo, upload to finished transcript | Python pipeline (faster-whisper in INT8, then speaker detection): 25.6 s and 20.1 s, 41x and 42x real time | Engine (native Whisper in FP16, speakrs): 9.9 s and 9.5 s, 106x and 88x; WER 28.00 % and 27.49 % against 28.31 % and 27.39 % | `docs/results/benchmarks/v080/same-card-baseline.md` |
| Speech recognition stage alone, same runs | GPU transcription task 20.9 s and 16.7 s | ASR stage 3.1 s and 3.0 s (decoding and the CPU voice-activity scan add 3.7 s and 1.5 s) | as above |
| Decoder search kernels (`wsearch`): loads kept in flight, top-k merged per warp | `wsearch_logsoftmax_topk` 284.8 us per launch | 137.9 us; whole file 4.5 to 8 % faster; every word and token unchanged | `docs/results/benchmarks/v080/f2/README.md` (b) |
| INT8 encoder kernels (`wenc_q8_*`, opt-in) against FP16 | kernel time 2310 ms (IS1009a) | 1946 ms (-16 %); a whole engine job 12 % faster and about 450 MiB less GPU memory, at +0.18 points of WER on AMI dev | F2 (a); [Model precision](../features/model-precision.md) |
| Live voiceprint match (`topk` plus cuBLASLt) against the host search, one query, synthetic 256-dim rows | 2.7 ms at 10,000 profiles, 27.8 ms at 100,000 (median) | 0.070 ms and 0.131 ms: 39 and 213 times faster (31 to 213 times over batches of 1 to 128 queries, from 10,000 profiles up) | M-1 T10 run, 2026-12-08; `[live.voiceprint] device_index_above_profiles` in `engine/config/defaults.toml` |

How to read the first two rows: the gain is the whole engine (one process, audio decoded and log-mel
computed on the card, CUDA graphs, these kernels, speakrs in process), not the kernels alone, and
the Python pipeline ran Whisper in INT8 while the engine ran FP16, which works against the engine.
The cost of batch invariance (contract BI-1) has not been isolated: no run has timed the engine
with and without it.

Not measured yet: a kernels-only comparison on identical inputs (native Whisper against
faster-whisper's CTranslate2 kernels, the `wn.sweep.*` rows of
`docs/results/benchmark-corpus/parity_thresholds.json`), and the run time of the kernels after the move to
cuda-oxide v0.5.0 (registers and spills are in `docs/results/benchmarks/v080/oxide-v0.5.0-kernels.md`;
no kernel spills on either toolchain).

## Layout

| Path | What it is |
|---|---|
| `engine/kernels/rust-toolchain.toml` | The Rust toolchain cuda-oxide pins (stable `1.99.1` with `rust-src`, `rustc-dev`, `llvm-tools`), shared by every kernel crate below it |
| `engine/kernels/ot-engine-kernels/` | The engine project's kernel crate: its own `[workspace]` and `Cargo.lock`, one Cargo feature per **area** (`topk`), Apache-2.0 |
| `engine/kernels/manifest.toml` | Per area: `state` (`source-only` or `built`) and `entry_points` |
| `engine/kernels/manifests/<project>/<area>.manifest` | cudakit-build's record binding sources, pins, PTX and cubins by sha256 (written by `build`) |
| `engine/crates/ot-ptx-sm75`, `-sm80`, `-sm120` | Generated tier crates carrying `ptx/<area>.<tier>.ptx` and `<area>.<tier>.sm_XY.cubin` |
| `engine/crates/ot-engine-gpu/src/embedded.rs` | Generated embed module: which artifacts each `kernels-*` feature embeds |
| `engine/xtask/src/kernels/` | `cargo xtask kernels build \| build-cubins \| embeds \| check` |
| `engine/Dockerfile.kernel-builder` | The pinned builder image |

An **area** is one PTX module. Each area ships an `sm75` baseline variant (Turing and newer)
and may add `sm80` or `sm120` variants when a measurement shows a win. Every variant gets cubins
for each exact capability at or above its tier: 75, 80, **86** (the RTX 3080 Ti this project
tunes on), 89, 90 and 120. At run time `ot-engine-gpu::runtime::OtRuntime` loads the exact
cubin for the device, or the PTX for the driver to JIT, and never substitutes silently.

The Whisper kernels (track WN) are their own project, `whisper` (`ot-whisper-kernels`, tier
crates `ot-whisper-ptx-sm75` and `-sm80`, embedded by `ot-whisper`), in the same directory and
built with the same image and pins. See [Whisper kernels](#whisper-kernels-whisper-project) below.

## The pins

| Pin | Value | Where it is written |
|---|---|---|
| cuda-oxide rev | `32b93c104dc6e6445a9884f8e16f4862f2da951f` (the commit of tag `cuda-oxide/v0.5.0` in `https://github.com/NVIDIA/cuda-rust.git`; pin the commit, never the tag) | `engine/xtask/src/kernels/projects.rs` (`PINS`), each kernel crate's `cuda-device` dependency, the builder's `CUDA_OXIDE_REV`. The `cuda-device` rev must equal the installed `cargo-oxide` rev |
| kernel toolchain | `1.99.1` (stable; no nightly since cuda-oxide v0.5.0) | `PINS` (cudakit-build's field is still named `cuda_oxide_nightly`), `engine/kernels/rust-toolchain.toml`, the builder's `CUDA_OXIDE_TOOLCHAIN` |
| ptxas | `Cuda compilation tools, release 13.0, V13.0.88` | `PINS`, the builder's `PTXAS_PIN` (asserted at image build) |
| max PTX ISA | 9.0 (what a CUDA 13.0 / R580 driver can JIT) | `PINS` |
| LLVM (`llc`) | `21.1.8` (exact apt version) | the builder's `LLVM_VERSION` |
| base image | `nvidia/cuda:13.0.1-devel-ubuntu24.04` by digest | the builder's `FROM` |

The pins are written out in full rather than taken from `cudakit_build::Pins::CURRENT`, so a
cudakit-build release never makes committed artifacts stale. Moving any pin is one commit that
changes it everywhere in the table and rebuilds every area.

## Rebuilding the artifacts

The builder needs no GPU: cuda-oxide and ptxas only compile, and it needs no network either.
`scripts/engine/kernel-builder.sh` runs every build and check in the pinned image with
`--network none` and `cargo --offline --locked`, against crates fetched once by its `fetch`
step (`cargo fetch --locked` of `engine/Cargo.lock` and of each kernel crate's lock, into
`.claude/tmp/kernel-builder-cargo/`; see
[cargo fetch](https://doc.rust-lang.org/cargo/commands/cargo-fetch.html) and
[`net.offline`](https://doc.rust-lang.org/cargo/reference/config.html#netoffline)). From the
repository root:

```bash
# 1. The builder image (once per pin change; the probe build warms cuda-oxide's backend).
docker build -f engine/Dockerfile.kernel-builder -t ot-kernel-builder:32b93c1 engine

# 2. The one step with network: fetch the crates (again after any Cargo.lock change).
scripts/engine/kernel-builder.sh fetch

# 3. Build every area (or name areas: `... build --project ot-engine topk`). This writes the
#    PTX, cubins, per-area manifests and tier crates, flips the areas to `state = "built"`,
#    regenerates the embed module, and ends with the full check.
scripts/engine/kernel-builder.sh build

# 4. Byte-for-byte proof: rebuild the cubins from the committed PTX and compare.
scripts/engine/kernel-builder.sh check --rebuild

# 5. On the host: the workspace builds with the kernels on, and the gates pass.
(cd engine && cargo build -p ot-engine-gpu --features kernels && cargo xtask kernels check)
```

Commit everything step 3 changed: `engine/kernels/manifest.toml`,
`engine/kernels/manifests/`, `engine/crates/ot-ptx-sm75/`, `-sm80/` and `-sm120/` and
`engine/crates/ot-engine-gpu/src/embedded.rs`.

`build-cubins` rebuilds only the cubins from the committed PTX (no cuda-oxide), for a ptxas pin
move or a new cubin architecture.

## What `cargo xtask kernels check` proves

It reads files only, so it runs in CI (`engine.yml`) and as the `engine-kernels` pre-commit
hook (`scripts/engine/engine-cargo-hook.sh kernels`):

- **cudakit-build's check** over every built area (a project may mix built and source-only
  areas: cudakit-build sees only the built ones, on a staging copy of the kernel crate without
  the source-only areas' modules, so each area's source hash covers the shared files and its own
  module only, whatever state the other areas are in; editing a source-only area never stales a
  built one): source and PTX hashes, PTX header and ISA
  limit, entry points equal across an area's variants, the complete cubin matrix and hashes,
  the generated tier crates, and the feature and architecture masks of every embed.
- **Entry points:** each name in `manifest.toml` is a `#[kernel] pub fn` in the area's source
  and an `.entry` in every built PTX variant, and nothing else is. A test in `ot-engine-gpu`
  keeps the names the host looks up in that list.
- **The embed module** equals what the manifest generates (`cargo xtask kernels embeds`
  rewrites it). A source-only area embeds nothing, so the host code compiles with the
  features on before anything is built, and loading the area fails with a typed error.
- **The feature gate:** while any area of a project is `source-only`, no default build of a
  workspace crate, no dependency declaration and no `ENGINE_FEATURES` default of
  `engine/Dockerfile.prod` may turn that project's `kernels*` features on.

## Adding an area

1. Add the module and feature to the kernel crate (prefix every entry with the area name; the
   host looks kernels up by name), the `Area` to the project in `projects.rs`, and an
   `[[area]]` with `state = "source-only"` and its `entry_points` to `manifest.toml`.
2. Run `cargo xtask kernels embeds` and wire the area into `OtKernels` in
   `ot-engine-gpu/src/runtime.rs` with its host launcher and a host reference.
3. Type-check the device code with the pinned kernel toolchain (`1.99.1`) if it is installed:
   `cd engine/kernels/ot-engine-kernels && RUSTC_BOOTSTRAP=1 cargo clippy --features <area> -- -D warnings`.
   `RUSTC_BOOTSTRAP=1` is needed because the toolchain is a stable release and cuda-device's
   macros (and our `#![feature(f16)]`) use feature gates; `cargo oxide build` sets it itself.
4. `cargo xtask kernels check` must pass. The build runs separately in the builder image: note it
   as pending with the commands above.

## cuda-oxide gotchas and workarounds

Everything this repository has hit while writing kernels with cuda-oxide, with the commit that
handled it. "Generic" items apply to any cuda-oxide project; the status column says whether
cuda-oxide v0.5.0 (`32b93c1`) still needs the workaround. "Obsolete in v0.5.0" means the
compiler no longer forces it; OT keeps its code where the generated PTX is still correct, and a
change to drop it is a kernel change with its own parity run. Upstream references are commits of
`NVIDIA/cuda-rust`.

### Language and codegen

| # | Gotcha | Workaround in OT | Commit | Status at v0.5.0 |
|---|---|---|---|---|
| 1 | Generated intrinsics catalogued `sm_80`+ refuse to lower for the `sm75` tier (`rsqrt_approx_f32`, `v1:i0802`; also `sqrt_rn`, `rcp_rn`, `div_rn`, `ex2_approx`, `cvt_f16x2_f32`) | Declare libdevice `__nv_rsqrtf` in an `unsafe extern "C"` block; it inlines to the same `rsqrt.approx.f32`. Other sm75 code uses plain Rust arithmetic, `as f16` casts and warp shuffles | `28682d9a6` (`wenc.rs`, `ot-nn-kernels/src/common.rs`) | **Obsolete**: the 40 `scalar_math` intrinsics are admitted on `sm_75` (upstream `c5c6ce5f`) |
| 2 | cuda-oxide's `fma` intrinsic also asked for `sm_80` | `ptx_asm!("fma.rn.f32 ...")` with `options(register_only)`; the same commit uses `ptx_asm!` for `st/ld.relaxed.gpu.global.u64` | `6a3f6ad9f` (`nlstm.rs`) | **Obsolete**: the 64 `scalar_arithmetic` intrinsics (`add`, `mul`, `fma`, `div`, all roundings) are admitted on `sm_75` (upstream `928b8b18`). The relaxed loads and stores still need `ptx_asm!` |
| 3 | `mma.sync`, `ldmatrix` and `cp.async` are emitted only for `sm_80`+, yet cudakit-build requires an `sm75` variant of every area | The `sm75` variant's body is `cuda_device::debug::trap()`; the real body is behind the `tier-sm80` feature, and the host never loads the trapping variant | `1b014ec48` (wattn); `4a9327694`, `b7ce79b25` (nattn) | Still applies. v0.5.0 admits only the FP16 `m16n8k8` MMA on `sm_75` (upstream `a25a5857`); `m16n8k16`, `ldmatrix` and `cp.async` stay `sm_80` |
| 4 | A shared-memory pointer cannot cross a function boundary, a closure call or a struct field | Tile staging and block combines are `macro_rules!` (`stage_tile!`, `combine!`); raw pointers from `SharedArray::as_raw_mut_ptr(&raw mut X)` go only to `#[inline(always)]` helpers; long kernel bodies stay one function | `e3b92a6fe`, `1b014ec48`, `4a9327694`, `5578e964e`, `39044f7f9` | Probably relaxed, untested: v0.5.0 widens shared pointers stored through an address (upstream `3000394b`) and returns them across `.func` slots (`c6493434`) |
| 5 | Loops of fragment size stay rolled, so accumulators go to local memory | `seq-macro` (`=0.3.6`) unrolls them with literal indices; a constant guard `if index < HD / 16` keeps a generic head width in registers; `const _: () = assert!(...)` ties a literal `seq!` range to its constant. Spills are audited by "no `.local`" in the build commits | `1b014ec48`, `8efecd3ac`, `27c14f3cb`, `c2121e515` | Still applies. v0.5.0 has an unroll hint (`__unroll_config(const { __unroll_factor(N) })`, `#[unroll(never)]`, upstream `f8563500`); OT uses neither, so the marker's change of form does not touch OT |
| 6 | A libdevice call moves an area from the plain `llc` path to the libdevice link path | The one function that needs non-inlined libdevice (`__nv_erff`) lives in its own area, `wgelu`, so `wenc` keeps the plain path | `b9026a6fd` | Still applies |
| 7 | No Rust intrinsic for `erf` | Declare `__nv_erff` (and `__nv_log10f`); cuda-oxide resolves any declared `__nv_` symbol against libdevice. Only that function in that expression reproduces PyTorch's CUDA GELU (a correctly rounded `erf` differs on 331 of 65,536 FP16 inputs) | `b9026a6fd`, `fbd1bb2cc` | Possibly obsolete, untested: v0.5.0 lowers 120 `libm` exports to libdevice (upstream `9fcd57f5`). Any replacement must still pass the GELU table oracle |
| 8 | Every `&[T]` and `DisjointSlice<T>` parameter is two PTX parameters, a device pointer and a `u64` length | Host launchers push both; the kernel's parameter list is the launch ABI, hence `#[expect(clippy::too_many_arguments)]` rather than a struct | `1f5711de5` | Still applies |
| 9 | **New in v0.5.0:** `&[T]` parameters are read with `ld.global.nc` (the read-only path) | Never pass a buffer as `&[T]` that the same launch writes; written buffers are `DisjointSlice<T>` or raw pointers (as `nlstm_recurrence` does with its state words) | `339ab46cb` (checked at the move) | New constraint |
| 10 | **New in v0.5.0:** `SharedArray` indexing is bounds-checked and traps when out of range (upstream `16c7de6b`) | None needed: OT's indices are in range, and the move cut the PTX's `trap` count from 388 to 268. `#[kernel(unchecked_indexing)]` opts out, for a measured hot loop only | `339ab46cb` | New behaviour |
| 11 | **New in v0.5.0:** `f32::max` and `f32::min` lower to native `max.f32`/`min.f32` (upstream `ad3e1fc2`) | None needed: NaN handling is unchanged (the non-NaN operand wins); a `+0.0`/`-0.0` tie now returns `+0.0`. Row softmaxes, layer norms and top-k get it with no source change | `339ab46cb` | New behaviour |
| 12 | **New in v0.5.0:** libdevice bodies are reflected with `__CUDA_PREC_SQRT=1` and `__CUDA_PREC_DIV=1` before unrolling (upstream `015ff690`) | None needed; it is the likely reason the libdevice areas `wgelu` and `wmel` have about 10% smaller PTX. The GPU parity run of the move is the numerics check | `339ab46cb` | New behaviour |
| 13 | Two generic `#[device]` functions with the same name in different modules fail with "multiple functions ... normalize to @...". Found by OpenProcessor | OT has no `#[device]` functions (helpers are `#[inline(always)]`), so it never hit this | — | **Fixed** in v0.5.0 |
| 14 | `redux.sync` helps only integer reductions: `warp_reduce` emits it for full-warp `u32`/`i32` at `sm_80`+ (upstream `2ffc19b9`); the `f32` forms exist only on `sm_100a`/`sm_103a` | `f32` row reductions (softmax, layer norm) stay shuffle butterflies | — | Still applies |
| 15 | Dynamic shared memory above 48 KiB needs a host-side opt-in | `DynamicSharedArray` sized by `shared_bytes(warps)`; the launcher sets `CU_FUNC_ATTRIBUTE_MAX_DYNAMIC_SHARED_SIZE_BYTES` above 48 KiB. cuda-oxide prints an unconditional warning ("make sure the kernel launch config provides enough `shared_mem_bytes`") for every crate that uses it; there is nothing to fix | `1b014ec48`, `6a3f6ad9f` | Still applies |
| 16 | ptxas does not contract an explicit `_rn` libdevice op into an FMA | The INT8 passes use `__fmul_rn`, `__fadd_rn`, `__fdiv_rn`, `__float2int_rn` and `__int2float_rn` for bit-exact agreement with the host mirror | `42571def4` | Still applies |
| 17 | Rustdoc intra-doc links to a `#[kernel]` function do not resolve | Code spans instead of links | `c1e8dc200` | Still applies |
| 18 | `f16` needs `#![feature(f16)]`; FP16 tensors travel as `u16` bits | The feature gate in both crates | `30a64145e`, `8efecd3ac` | Still applies. On the stable 1.99.1 toolchain the gate works because `cargo oxide build` sets `RUSTC_BOOTSTRAP=1`; a plain `cargo clippy` of a kernel crate needs it set by hand (step 3 of "Adding an area") |
| 19 | A 16-byte load needs a 16-byte aligned element type: four adjacent words of a `&[u32]` stay four 32-bit loads | View the slice with `cuda_device::vector::as_vectors::<U32x4>` (it checks alignment and length once) and read whole `U32x4` quads; each is one `LDG.E.128`. The host refuses a view the kernel cannot read that way (`ot_whisper::kernels::launch::check_quads`) | W2 step 1 (`wdec/cross.rs`) | New in this repository at v0.5.0 |
| 20 | An `Option` (or any enum) whose payload is 16-byte aligned, such as `Option<[U32x4; 4]>`, fails PTX generation: "Enum Option uses a 128-bit discriminant" (cuda-oxide issue #306) | Keep the payload unconditional and carry the condition beside it (a row count of 0 stages nothing) | W2 step 1 (`wdec/cross.rs`) | Still applies at v0.5.0 |

### Build and toolchain

- cudakit-build wants each kernel crate to have its own `[workspace]` and `Cargo.lock`, and an
  area's source hash covers the crate directory, so there is one feature per area
  (`1f5711de5`). The crate's `Cargo.toml` and `lib.rs` are shared sources: adding an area
  rewrites every built area's `sources` line while its PTX stays byte-identical.
- PTX bytes depend on the exact `llc`; the builder pins LLVM 21.1.8 and warms cargo-oxide's
  backend with a probe build, and asserts ptxas V13.0.88 (`1f5711de5`). Builds run offline
  after one `fetch` (`8b23655d5`).
- A project that mixes built and source-only areas builds on a staging copy without the
  source-only modules, or the built areas go stale (`0c05b6605`); with one feature enabling the
  top tier, the embed cfg must be a plain `cfg(feature = ...)` (`b31b31f08`).
- **v0.5.0 move (`339ab46cb`):** cuda-oxide now lives in `NVIDIA/cuda-rust` (directory
  `cuda-oxide/`); pin the commit `32b93c1`, not the tag object. The kernel crate's `cuda-device`
  rev must equal the installed `cargo-oxide` rev. The toolchain is stable 1.99.1 (no nightly),
  and its backend loads only into that rustc. The new `cuda-device` adds `cuda-repr`,
  `oxide-tile-export` and their serde dependencies to the kernel crates' `Cargo.lock`, so run
  `scripts/engine/kernel-builder.sh fetch` once after the move. Every area built with no source change;
  registers and spills old against new are in
  `docs/results/benchmarks/v080/oxide-v0.5.0-kernels.md`.

### Found by OpenProcessor

Generic cuda-oxide v0.5.0 workarounds from OpenProcessor's kernel build. The commits are on
OpenProcessor's `int/v080` branch, not in this repository.

- A non-kernel helper that reads the thread index must be `#[device]`, or the build fails with
  "thread::index_1d only works inside #[kernel]/#[device]". A `#[device]` function cannot take an
  `impl Fn` parameter, so use a named generic `F: Fn(f32) -> f32`. Do not add `#[inline(always)]`
  beside `#[device]`: it already inlines, and the pair is a duplicate-attribute warning
  (`da98103c33`).
- A crate that embeds cubins cannot write `&include_bytes!(..)[..]` in a `static` (E0658:
  `core::ops::Index` is not `const`). Use `(arch, include_bytes!(..))` tuples, which rustfmt also
  keeps on one line, so formatting and the artifact check agree (`d68ae1117e`).
- FP32 and FP16 twins of one kernel can come from one macro body
  (`<kind>_entry!(name, in_t, out_t)`). Scope each macro with `cfg` to the areas that use it, or
  every other area warns of an unused macro or import (`6e98dbceea`, `621d98d03a`).
- An FP16 path with FP32 heads can report overflow from the device: the FP16/FP32 cast kernels
  set a flag word when a stored value is not finite, and the host reruns the batch in FP32 when it
  reads the flag after the launch. The flag covers the cast points only, not every FP16 step
  (`6e98dbceea`, `84dc4a1347`).
- `mma.m16n8k16`, `ldmatrix`, `cp.async` and flash attention built on v0.5.0 with no source
  change; the `sm75` variant stays a trap stub the host refuses (row 3 above) (`621d98d03a`).

## Top-k (`topk`)

The first area, the voiceprint matcher's last step (the live voiceprint match calls it on
every match). Over a row-major `[q, n]` f32 score matrix already on the device, it returns per row
the `k` largest scores, ordered by score descending and ties by the lower index; NaN is never
selected, short rows are padded with `(u32::MAX, -inf)`, and returned scores keep the input's
bits. `topk_chunks` writes each 2048-score chunk's best `k`; `topk_merge` reduces a row's
chunks; each takes the next best by a block-wide maximum below the previous winner, so there is
no sort and no library call. `ot_engine_gpu::topk::topk_reference` implements the same contract
on the host and is the oracle of the GPU parity test (`tests/topk_gpu.rs`, run with
`OT_ENGINE_REQUIRE_GPU=1` and `CUDA_VISIBLE_DEVICES` set to a card other than GPU 0).

## Whisper kernels (`whisper` project)

The native Whisper runtime's kernels (the native Whisper design notes) are one cudakit-build project, so they build, check and hand over on their own:

| Area | Tiers | Kernels | Lane |
|---|---|---|---|
| `wenc` | sm75 | `wenc_im2col1`, `wenc_im2col2` (tap-major), `wenc_add_pos`, `wenc_layernorm`, `wenc_add_layernorm`, `wenc_fill_bias` (the reference form of the bias: a linear layer adds it in cuBLASLt's `BIAS` epilogue when a device probe at its first use shows that bit for bit equal to this kernel plus a β = 1 product, and through this kernel otherwise; turbo's decoder qkv product keeps it on an RTX 3080 Ti; `ot-whisper` `cuda/bias_form.rs`), `wenc_xkv_pack`; `wenc_q8_rows`, `wenc_q8_dequant` (the INT8 passes of the W8A8 encoder, `src/wenc/q8.rs`) | LN-B1, QZ-W |
| `wgelu` | sm75 | `wgelu_erf`: PyTorch's FP32 expression with libdevice's `__nv_erff`, in its own area because a libdevice call changes how cuda-oxide links an area | LN-B1 |
| `wattn` | sm75 (traps), sm80 | `wattn_enc_flash_f16`: fused encoder attention on `mma.sync` and `cp.async`; the host drops the trapping sm75 variant (loading it is a typed error), and on a Turing card the encoder runs the unfused attention instead (`ot-whisper/src/cuda/unfused.rs`: cuBLAS score and value products) | LN-B1 |
| `wdec`, `wsearch`, `walign`, `wmel` | sm75 | decoder step, search, alignment and log-mel kernels | LN-B2..B4 |

Build and check them like the engine's, naming the project. Areas build one batch at a time;
the rest stay source-only and keep changing without breaking the build or the check:

```bash
scripts/engine/kernel-builder.sh fetch
scripts/engine/kernel-builder.sh build --project whisper wenc wgelu wattn
scripts/engine/kernel-builder.sh check --project whisper --rebuild
```

Every kernel has a host reference in `ot-whisper/src/reference/` and a kernel-leg case in
`ot_whisper::kernels::leg`, judged with its class in `ot-whisper/tests/kernel_tolerances.toml`.
The GELU's oracle is PyTorch's own CUDA table of all 65,536 FP16 inputs
(`scripts/bench/wn_oracle/oracle_gelu_table.py`), because no other `erff` reproduces it bit for bit.
On a card other than GPU 0:

```bash
CUDA_VISIBLE_DEVICES=1 OT_WHISPER_REQUIRE_GPU=1 \
  cargo test -p ot-whisper --features kernels --test kernels_gpu -- --nocapture
```

## Shared encoder kernels (`nn` project)

The native text and audio encoders of the full Rust pipeline (the Rust pipeline design notes) get their own project, `nn`
(`ot-nn-kernels`, tier crates `ot-nn-ptx-sm75` and `-sm80`, embedded by `ot-nn`). It holds only
what no Whisper area does; the encoders reuse `wenc`, `wgelu` and `wattn` from the Whisper
project's built PTX, through `ot_nn::kernels::NnKernels::Whisper` (one compiled copy).

| Area | Tiers | Kernels |
|---|---|---|
| `nembed` | sm75 | `nembed_ln`: word + token type + position rows summed in FP32 and layer-normalised (BERT, XLM-R position ids, DeBERTa-v2's masked rows); `nembed_ln_f32`: the same over FP32 tables and rows (the FP32 mode) |
| `nattn` | sm75 (traps), sm80 | `nattn_flash_lens_h64`, `nattn_flash_lens_h32`: `wattn`'s flash attention with a per-item key length and the scale as a parameter; `nattn_flash_relbias_h64`: the same at width 64 with MPNet's relative position bias (a `[heads][32]` table, T5-style buckets computed in-kernel); `nattn_deberta_rel`: DeBERTa-v2's c2p and p2c gather-add, mask and row softmax between the unfused path's strided-batched cuBLAS GEMMs (`ot_nn::kernels::deberta::DebertaUnfused`); `nattn_deberta_rel_f32`: the same with FP32 probabilities, between FP32 products (the FP32 mode) |
| `nconv` | sm75 | `nconv_im2col1d` (any kernel, stride, padding), `nconv_groupnorm_time` (`GroupNorm(C, C)` over each item's first `lens[g]` frames, zeros past them; each thread sums its frames in blocks of 16, see below), `nconv_grouped` (wav2vec2's grouped positional convolution; input frames past `lens[g]` read as zero, so a clip padded in a batch gets the output of the clip alone) |
| `npool` | sm75 | `npool_mean` (masked; summed in blocks of 16), `npool_cls_tanh`, `npool_l2norm` |
| `nhead` | sm75 | `nhead_sigmoid`, `nhead_softmax` (rows of at most 64 logits) |
| `nlstm` | sm75 | `nlstm_recurrence`: one cooperative, persistent launch per LSTM direction, hidden width a launch parameter (GLiNER's BiLSTM, 384), per-item lengths as `pack_padded_sequence`; `W_hh` staged in shared memory while it fits, read from global memory past that. `ot_nn::kernels::lstm::BiLstm` runs the layer: the input projection as one cuBLASLt plan for both directions, then the two recurrences, together on a side stream when both grids fit the device; `nlstm_recurrence_head`: the same recurrence for one item with Silero VAD's speech head fused in (warp 0 of block 0 reduces `sigmoid(Σ relu(h)·w + b)` from the FP32 hidden vector every block already loads, one FP32 probability per step instead of an FP16 `h`), the initial state in and the final state out so launches chain over a growing scan; `ot_nn::kernels::lstm::HeadRecurrence` launches it for `ot-engine-vad`'s GPU scan (`[vad] device = "cuda"`). Adding it left `nlstm_recurrence`'s SASS identical on every cubin architecture |
| `nspan` | sm75 | `nspan_first_subtoken`: rows of the encoder output picked by an index table (GLiNER's first sub-token per word and `<<ENT>>` row per label; zeros for -1); `nspan_markerv0`: `SpanMarkerV0`'s first `out_project` layer per span as `relu(A[s] + B[s + k] + bias)`, where `A` and `B` are the layer's two input halves applied once per word by cuBLASLt (the layer is linear in `[start ‖ end]`); `nspan_first_subtoken_f32`: the gather from the FP32 mode's encoder output, rounded once to FP16 |
| `nf32` | sm75 | The FP32 mode's layer glue in place of `wenc_add_layernorm` and `wgelu_erf`: `nf32_add_layernorm` (`x += dx`, then `dx = LayerNorm(x)`, FP32 statistics in two passes) and `nf32_gelu_erf` (libdevice `erff`). GLiNER-PII's DeBERTa backbone runs in this mode by default (`ot_encoder::program::Precision::Fp32`): FP32 weights, activations and cuBLAS/cuBLASLt products (TF32 off), which keeps its span probabilities within the plan's 2e-3 of gliner's FP32 model |

A long FP32 sum one thread makes over its own terms (a 20 s clip's first feature layer gives
`nconv_groupnorm_time` about 8,000 per thread) goes through `blocked::BlockedSum`: 16 terms into a
block sum, 16 block sums into a group sum, the group sums into the total, as OpenProcessor's
`04_kernel_lessons.md` ("What the blocked sums taught") measured. It keeps one thread per output, so
batch-invariant bits stay, and it needs no barrier. `blocked.rs` has no device intrinsics, so
`ot-nn/tests/kernel_numerics` includes the same file and its host emulations add in the device's
order; a hand value (2^24 followed by ones, which a sequential sum loses) and a float64 oracle of
the first-conv group norm at 63,999 frames pin it.

Each kernel has a host reference in `ot-nn/src/reference/`, checked against PyTorch CPU outputs
(`scripts/bench/encoder_oracle/kernel_refs.py`, fixtures in `ot-nn/tests/fixtures/kernel_refs/`);
planted defects in `ot-nn/tests/kernel_numerics/` must fail the committed tolerances
(`ot-nn/tests/kernel_tolerances.toml`) by at least twice. Build, then run the kernel leg on GPU 1
(never GPU 0):

```bash
scripts/engine/kernel-builder.sh build --project nn
scripts/engine/kernel-builder.sh check --project nn --rebuild
CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_NN_REQUIRE_GPU=1 \
  cargo test -p ot-nn --features kernels --test kernels_gpu -- --nocapture
# or, with a JSON report:
CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 \
  cargo run -p ot-nn --features kernels --bin ot-nn-bench -- kernels --all --report <file>.json
# time one BiLSTM layer (default: gliner-pii-base's input 768, hidden 384):
CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 \
  cargo run --release -p ot-nn --features kernels --bin ot-nn-bench -- lstm --batch 1 --steps 128
```

LSTM parity has its own oracle, `scripts/bench/encoder_oracle/lstm_refs.py` (fixtures in
`ot-nn/tests/fixtures/lstm_refs/`): `torch.nn.LSTM` over packed lengths as GLiNER runs it, at a
small width with stored weights and at width 384 with weights both sides draw from one integer
hash.

## The FFmpeg the engine tests run against

The media tests make their fixtures with `-f lavfi`, which the image's FFmpeg (the `engine`
profile of `backend/docker/ffmpeg.sh`) does not have. They run against its `test` profile: the
same pinned release and configure flags plus the lavfi device and the few encoders, muxers and
filters the fixtures name (never shipped). `scripts/engine/engine-test-ffmpeg.sh` builds it through the
image's own FFmpeg stage, once per version of `ffmpeg.sh`, and prints its path;
`scripts/engine/engine-cargo-hook.sh test` and CI export that as `OT_ENGINE_TEST_FFMPEG`.
Running a single test by hand: `OT_ENGINE_TEST_FFMPEG="$(scripts/engine/engine-test-ffmpeg.sh)" cargo test ...`. A host FFmpeg (even a 9.1 snapshot build such as `n9.1-12-g...`) is not the pin: the engine
refuses any version string but the exact release, and the real-ingest tests stop with a message naming this script.
The host's own ffmpeg is never used.

## The VAD

`ot-engine-vad` runs Silero v6 natively on the CPU: a port of scriptrs' Silero (Apache-2.0, named in
`NOTICE`), in safe Rust, with no ONNX Runtime and no runtime library to ship. The weights are read
from the model file faster-whisper 1.2.1 ships (`silero_vad_v6.onnx`) by decoding its protobuf, so
the probabilities are v0.7.0's; the file is checked against its sha256 at load, lives in the model
volume and is never committed (`ot-engine models pull --set vad` fetches it at the pinned commit). The other published v6 weights (`silero-vad` 6.2.x) differ in every
layer and are not used. The crate docs of `ot-engine-vad` give the decision; the parity target is
`scripts/bench/model_parity/run-model-parity.sh --model silero-vad`.

## Patched upstream crates

Where a patch to `scriptrs`, `speakrs` or `cudakit` is ready but not merged upstream, the engine
builds against the crates.io package plus the patch files committed under `upstream/patches/`,
never a published fork (project decision of 2026-12-05; the ledger is
`upstream/UPSTREAM_PRS.md`, the machine-readable pins `upstream/pins.toml`). `engine/Cargo.toml`
never names a path: the patched source is handed to Cargo as a `[patch.crates-io]` override at
build time.

- **The patched source** comes from `cargo xtask upstream vendor --registry-src <cargo registry
  src> --out <dir>`: for every ledger crate with patches it copies the crates.io package Cargo
  already fetched (at the version and checksum `Cargo.lock` pins; run `cargo fetch --locked`
  first) to `<dir>/<crate>`, checks each patch file against its `pins.toml` sha256, refuses an
  unlisted one, and applies them in ledger order with `git apply`. No clone and no host path.
  A crate that sits in a subdirectory of its repository (`package_dir`, such as cudakit's
  `crates/cudakit`) gets only the changes under that directory; the rest of the patch (a
  changelog, a guide) is upstream's and is not in the crates.io package.
  A crate at the repository root whose package leaves out other parts of the repository (the
  Python bindings and developer tools of scriptrs) lists them as `outside_package`; `vendor`
  skips the changes under them, and a patch that touches a path the package lacks and the ledger
  does not name still fails the vendor.
- **The image** (`engine/Dockerfile.prod`) does exactly that in its build stage, so a plain
  `docker build`, `scripts/engine/engine-image-build.sh` and compose's `build:` all build the patched crates reproducibly. A patched build runs `--offline`
  instead of `--locked` (a path patch drops the crate's registry source from `Cargo.lock`) and
  fails if any other lock entry moved.
- **Developing a patch.** A local clone (by default `../<crate>` beside this repository, the
  `local_clone` of `upstream/pins.toml` under `$OT_UPSTREAM_CLONES`; branch `ot/v080-<topic>`)
  replaces the committed patches for one image build:
  `ENGINE_PATCH_SCRIPTRS=../scriptrs scripts/engine/engine-image-build.sh` passes it as the
  named build context `scriptrs-src` (docker docs: "Named contexts", buildx `--build-context`),
  and the image label `org.opentranscribe.engine.patched-crates` records its branch and commit
  (`-dirty` with uncommitted changes); the label is empty for a build of the committed patches.
  Regenerate the patch file and its `pins.toml` sha256 before committing.
- **Local cargo builds** of a feature that needs a patched API (`parakeet`, so `cuda-rtx30` and
  `cuda`) vendor once and point the git-ignored `engine/.cargo/patches.local.toml` (included by
  `engine/.cargo/config.toml`) at the result:

  ```bash
  cargo fetch --locked
  cargo xtask upstream vendor --registry-src ~/.cargo/registry/src --out ../.claude/tmp/patched
  ```

  ```toml
  [patch.crates-io]
  scriptrs = { path = "<absolute path of the repository>/.claude/tmp/patched/scriptrs" }
  ```

  A path patch changes that crate's source in `Cargo.lock`, so do not use `--locked` while
  patched, and do not commit the lock file change. `cargo tree -i scriptrs` shows which source
  was used.
- **Loading the speakrs models** needs the patched speakrs too: U16 changes how a short
  window is embedded, and `ot-engine-diar` refuses a speakrs without it at load
  (`src/recipe.rs`), so the engine never reports the new voiceprint identity for vectors of the
  old space. The model tests and the bank producer therefore run through
  `cargo xtask patched <cargo args...>` (from `engine/`; `--scratch <dir>` moves the vendored
  crates, default `<repo>/.claude/tmp/engine-patched`), which
  vendors the patches, passes them as command-line `[patch]`es and restores `Cargo.lock`.
- **CI** builds and tests against crates.io with `--locked` and skips the features that need a
  patched API; the checker's `--online` mode proves that the patch files alone reproduce the
  branch from `upstream_commit`, and the image build proves they apply to the crates.io package.
