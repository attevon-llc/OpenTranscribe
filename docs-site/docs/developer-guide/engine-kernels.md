---
title: Engine kernels
description: How the v0.8.0 engine's own CUDA kernels are written, built into committed PTX and cubins, checked in CI, and rebuilt byte for byte.
---

# Engine kernels

The v0.8.0 engine (`engine/`) writes its own CUDA kernels only where no library does the job.
They are Rust, written with NVIDIA's [cuda-oxide](https://github.com/NVlabs/cuda-oxide), and
built **offline** by [cudakit-build](https://docs.rs/cudakit-build/0.3.0) into PTX plus
exact-architecture cubins. The artifacts are **committed** in generated `ot-ptx-<tier>` crates,
so building or running the engine needs no CUDA toolkit, no nightly compiler and no GPU. This
is the scheme speakrs and scriptrs use (cudakit's guide, "Kernel toolchain").

:::info[Who builds what]
Lanes write and commit kernel **source** only. PTX and cubins are produced in the pinned
builder image, by the coordinator, and committed as their own commit
(`chore(kernels): build the <area> kernels`). Nobody commits PTX or cubins built anywhere else:
`cargo xtask kernels check` would reject them, because every manifest records the toolchain.
:::

## Layout

| Path | What it is |
|---|---|
| `engine/kernels/rust-toolchain.toml` | The nightly cuda-oxide pins (`nightly-2026-08-28`), shared by every kernel crate below it |
| `engine/kernels/ot-engine-kernels/` | The engine project's kernel crate: its own `[workspace]` and `Cargo.lock`, one Cargo feature per **area** (`topk`), Apache-2.0 |
| `engine/kernels/manifest.toml` | Per area: `state` (`source-only` or `built`) and `entry_points` |
| `engine/kernels/manifests/<project>/<area>.manifest` | cudakit-build's record binding sources, pins, PTX and cubins by sha256 (written by `build`) |
| `engine/crates/ot-ptx-sm75`, `-sm80`, `-sm120` | Generated tier crates carrying `ptx/<area>.<tier>.ptx` and `<area>.<tier>.sm_XY.cubin` |
| `engine/crates/ot-engine-gpu/src/embedded.rs` | Generated embed module: which artifacts each `kernels-*` feature embeds |
| `engine/xtask/src/kernels/` | `cargo xtask kernels build \| build-cubins \| embeds \| check` |
| `engine/docker/Dockerfile.kernel-builder` | The pinned builder image |

An **area** is one PTX module. Each area ships an `sm75` baseline variant (Turing and newer)
and may add `sm80` or `sm120` variants when a measurement shows a win. Every variant gets cubins
for each exact capability at or above its tier: 75, 80, **86** (the RTX 3080 Ti this project
tunes on), 89, 90 and 120. At run time `ot-engine-gpu::runtime::OtRuntime` loads the exact
cubin for the device, or the PTX for the driver to JIT, and never substitutes silently.

The Whisper kernels (track WN) are their own project (`ot-whisper-kernels`, tier crates
`ot-whisper-ptx-*`) in the same directory and build with the same image and pins.

## The pins

| Pin | Value | Where it is written |
|---|---|---|
| cuda-oxide rev | `918bbde123671153b29a89542f1781f1c7494c14` | `engine/xtask/src/kernels/projects.rs` (`PINS`), each kernel crate's `cuda-device` dependency, the builder's `CUDA_OXIDE_REV` |
| nightly | `nightly-2026-08-28` | `PINS`, `engine/kernels/rust-toolchain.toml`, the builder's `CUDA_OXIDE_NIGHTLY` |
| ptxas | `Cuda compilation tools, release 13.0, V13.0.88` | `PINS`, the builder's `PTXAS_PIN` (asserted at image build) |
| max PTX ISA | 9.0 (what a CUDA 13.0 / R580 driver can JIT) | `PINS` |
| LLVM (`llc`) | `21.1.8` (exact apt version) | the builder's `LLVM_VERSION` |
| base image | `nvidia/cuda:13.0.1-devel-ubuntu24.04` by digest | the builder's `FROM` |

The pins are written out in full rather than taken from `cudakit_build::Pins::CURRENT`, so a
cudakit-build release never makes committed artifacts stale. Moving any pin is one commit that
changes it everywhere in the table and rebuilds every area.

## Rebuilding the artifacts

The builder needs no GPU: cuda-oxide and ptxas only compile. From the repository root:

```bash
# 1. The builder image (once per pin change; the probe build warms cuda-oxide's backend).
docker build -f engine/docker/Dockerfile.kernel-builder -t ot-kernel-builder:918bbde engine/docker

# 2. Build every area (or name areas: `... kernels build topk`). This writes the PTX, cubins,
#    per-area manifests and tier crates, flips the areas to `state = "built"`, regenerates the
#    embed module, and ends with the full check.
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:/src" -w /src/engine \
  -e CARGO_TARGET_DIR=/src/.claude/tmp/cargo-target/kernel-builder \
  ot-kernel-builder:918bbde cargo xtask kernels build

# 3. Byte-for-byte proof: rebuild the cubins from the committed PTX and compare.
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:/src" -w /src/engine \
  -e CARGO_TARGET_DIR=/src/.claude/tmp/cargo-target/kernel-builder \
  ot-kernel-builder:918bbde cargo xtask kernels check --rebuild

# 4. On the host: the workspace builds with the kernels on, and the gates pass.
(cd engine && cargo build -p ot-engine-gpu --features kernels && cargo xtask kernels check)
```

Commit everything step 2 changed: `engine/kernels/manifest.toml`,
`engine/kernels/manifests/`, `engine/crates/ot-ptx-*/` and
`engine/crates/ot-engine-gpu/src/embedded.rs`.

`build-cubins` rebuilds only the cubins from the committed PTX (no cuda-oxide), for a ptxas pin
move or a new cubin architecture.

## What `cargo xtask kernels check` proves

It reads files only, so it runs in CI (`engine.yml`) and as the `engine-kernels` pre-commit
hook (`scripts/engine-cargo-hook.sh kernels`):

- **cudakit-build's check** over every built area: source and PTX hashes, PTX header and ISA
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
  `engine/docker/Dockerfile` may turn that project's `kernels*` features on.

## Adding an area

1. Add the module and feature to the kernel crate (prefix every entry with the area name; the
   host looks kernels up by name), the `Area` to the project in `projects.rs`, and an
   `[[area]]` with `state = "source-only"` and its `entry_points` to `manifest.toml`.
2. Run `cargo xtask kernels embeds` and wire the area into `OtKernels` in
   `ot-engine-gpu/src/runtime.rs` with its host launcher and a host reference.
3. Type-check the device code with the pinned nightly if it is installed:
   `cd engine/kernels/ot-engine-kernels && cargo clippy --features <area> -- -D warnings`.
4. `cargo xtask kernels check` must pass. The build is a coordinator leg: list it as pending
   with the commands above.

## Top-k (`topk`)

The first area, the voiceprint matcher's last step (Wave 4's L4-G calls it on every live
match). Over a row-major `[q, n]` f32 score matrix already on the device, it returns per row
the `k` largest scores, ordered by score descending and ties by the lower index; NaN is never
selected, short rows are padded with `(u32::MAX, -inf)`, and returned scores keep the input's
bits. `topk_chunks` writes each 2048-score chunk's best `k`; `topk_merge` reduces a row's
chunks; each takes the next best by a block-wide maximum below the previous winner, so there is
no sort and no library call. `ot_engine_gpu::topk::topk_reference` implements the same contract
on the host and is the oracle of the GPU parity test (`tests/topk_gpu.rs`, run with
`OT_ENGINE_REQUIRE_GPU=1` and `CUDA_VISIBLE_DEVICES` set to a card other than GPU 0).
