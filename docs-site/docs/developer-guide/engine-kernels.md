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
built with the same image and pins. See [Whisper kernels](./engine-kernel-areas.md#whisper-kernels-whisper-project) below.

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

Areas (`topk`, `whisper`, `nn`), the check and adding an area: [Engine kernel areas and checks](./engine-kernel-areas.md).
