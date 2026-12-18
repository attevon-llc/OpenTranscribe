---
title: "cuda-oxide gotchas and workarounds"
description: "cuda-oxide gotchas and workarounds"
---

Part of [Engine kernels](./engine-kernels.md).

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
