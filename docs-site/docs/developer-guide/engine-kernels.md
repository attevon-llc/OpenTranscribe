---
title: Engine kernels
description: How the v0.7.0 engine's own CUDA kernels are written, built into committed PTX and cubins, checked in CI, and rebuilt byte for byte.
---

# Engine kernels

The v0.7.0 engine (`engine/`) writes its own CUDA kernels only where no library does the job.
They are Rust, written with NVIDIA's [cuda-oxide](https://github.com/NVIDIA/cuda-rust/tree/32b93c104dc6e6445a9884f8e16f4862f2da951f/cuda-oxide) (v0.5.0, in the `cuda-rust` repository), and
built **offline** by [cudakit-build](https://docs.rs/cudakit-build/0.3.0) into PTX plus
exact-architecture cubins. The artifacts are **committed** in generated `ot-ptx-<tier>` crates,
so building or running the engine needs no CUDA toolkit, no kernel toolchain and no GPU. This
is the scheme speakrs and scriptrs use (cudakit's guide, "Kernel toolchain").

:::info[Who builds what]
A kernel change commits **source** only. PTX and cubins are produced in the pinned
builder image, by a maintainer, and committed as their own commit
(`chore(kernels): build the <area> kernels`). Nobody commits PTX or cubins built anywhere else:
`cargo xtask kernels check` would reject them, because every manifest records the toolchain.
:::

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
| `engine/docker/Dockerfile.kernel-builder` | The pinned builder image |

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
`scripts/kernel-builder.sh` runs every build and check in the pinned image with
`--network none` and `cargo --offline --locked`, against crates fetched once by its `fetch`
step (`cargo fetch --locked` of `engine/Cargo.lock` and of each kernel crate's lock, into
`.claude/tmp/kernel-builder-cargo/`; see
[cargo fetch](https://doc.rust-lang.org/cargo/commands/cargo-fetch.html) and
[`net.offline`](https://doc.rust-lang.org/cargo/reference/config.html#netoffline)). From the
repository root:

```bash
# 1. The builder image (once per pin change; the probe build warms cuda-oxide's backend).
docker build -f engine/docker/Dockerfile.kernel-builder -t ot-kernel-builder:32b93c1 engine/docker

# 2. The one step with network: fetch the crates (again after any Cargo.lock change).
scripts/kernel-builder.sh fetch

# 3. Build every area (or name areas: `... build --project ot-engine topk`). This writes the
#    PTX, cubins, per-area manifests and tier crates, flips the areas to `state = "built"`,
#    regenerates the embed module, and ends with the full check.
scripts/kernel-builder.sh build

# 4. Byte-for-byte proof: rebuild the cubins from the committed PTX and compare.
scripts/kernel-builder.sh check --rebuild

# 5. On the host: the workspace builds with the kernels on, and the gates pass.
(cd engine && cargo build -p ot-engine-gpu --features kernels && cargo xtask kernels check)
```

Commit everything step 3 changed: `engine/kernels/manifest.toml`,
`engine/kernels/manifests/`, `engine/crates/ot-ptx-*/` and
`engine/crates/ot-engine-gpu/src/embedded.rs`.

`build-cubins` rebuilds only the cubins from the committed PTX (no cuda-oxide), for a ptxas pin
move or a new cubin architecture.

## What `cargo xtask kernels check` proves

It reads files only, so it runs in CI (`engine.yml`) and as the `engine-kernels` pre-commit
hook (`scripts/engine-cargo-hook.sh kernels`):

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
  `engine/docker/Dockerfile` may turn that project's `kernels*` features on.

## Adding an area

1. Add the module and feature to the kernel crate (prefix every entry with the area name; the
   host looks kernels up by name), the `Area` to the project in `projects.rs`, and an
   `[[area]]` with `state = "source-only"` and its `entry_points` to `manifest.toml`.
2. Run `cargo xtask kernels embeds` and wire the area into `OtKernels` in
   `ot-engine-gpu/src/runtime.rs` with its host launcher and a host reference.
3. Type-check the device code with the pinned kernel toolchain (`1.99.1`) if it is installed:
   `cd engine/kernels/ot-engine-kernels && cargo clippy --features <area> -- -D warnings`.
4. `cargo xtask kernels check` must pass. The build runs separately in the builder image: note it
   as pending with the commands above.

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
| `wenc` | sm75 | `wenc_im2col1`, `wenc_im2col2` (tap-major), `wenc_add_pos`, `wenc_layernorm`, `wenc_add_layernorm`, `wenc_fill_bias`, `wenc_xkv_pack`; `wenc_q8_rows`, `wenc_q8_dequant` (the INT8 passes of the W8A8 encoder, `src/wenc/q8.rs`) | LN-B1, QZ-W |
| `wgelu` | sm75 | `wgelu_erf`: PyTorch's FP32 expression with libdevice's `__nv_erff`, in its own area because a libdevice call changes how cuda-oxide links an area | LN-B1 |
| `wattn` | sm75 (traps), sm80 | `wattn_enc_flash_f16`: fused encoder attention on `mma.sync` and `cp.async`; the host drops the trapping sm75 variant, so a Turing card fails to load it with a typed error | LN-B1 |
| `wdec`, `wsearch`, `walign`, `wmel` | sm75 | decoder step, search, alignment and log-mel kernels | LN-B2..B4 |

Build and check them like the engine's, naming the project. Areas build one batch at a time;
the rest stay source-only and keep changing without breaking the build or the check:

```bash
scripts/kernel-builder.sh fetch
scripts/kernel-builder.sh build --project whisper wenc wgelu wattn
scripts/kernel-builder.sh check --project whisper --rebuild
```

Every kernel has a host reference in `ot-whisper/src/reference/` and a kernel-leg case in
`ot_whisper::kernels::leg`, judged with its class in `ot-whisper/tests/kernel_tolerances.toml`.
The GELU's oracle is PyTorch's own CUDA table of all 65,536 FP16 inputs
(`scripts/wn_oracle/oracle_gelu_table.py`), because no other `erff` reproduces it bit for bit.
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
| `nconv` | sm75 | `nconv_im2col1d` (any kernel, stride, padding), `nconv_groupnorm_time` (`GroupNorm(C, C)` over time), `nconv_grouped` (wav2vec2's grouped positional convolution) |
| `npool` | sm75 | `npool_mean` (masked), `npool_cls_tanh`, `npool_l2norm` |
| `nhead` | sm75 | `nhead_sigmoid`, `nhead_softmax` (rows of at most 64 logits) |
| `nlstm` | sm75 | `nlstm_recurrence`: one cooperative, persistent launch per LSTM direction, hidden width a launch parameter (GLiNER's BiLSTM, 384), per-item lengths as `pack_padded_sequence`; `W_hh` staged in shared memory while it fits, read from global memory past that. `ot_nn::kernels::lstm::BiLstm` runs the layer: the input projection as one cuBLASLt plan for both directions, then the two recurrences, together on a side stream when both grids fit the device |
| `nspan` | sm75 | `nspan_first_subtoken`: rows of the encoder output picked by an index table (GLiNER's first sub-token per word and `<<ENT>>` row per label; zeros for -1); `nspan_markerv0`: `SpanMarkerV0`'s first `out_project` layer per span as `relu(A[s] + B[s + k] + bias)`, where `A` and `B` are the layer's two input halves applied once per word by cuBLASLt (the layer is linear in `[start ‖ end]`); `nspan_first_subtoken_f32`: the gather from the FP32 mode's encoder output, rounded once to FP16 |
| `nf32` | sm75 | The FP32 mode's layer glue in place of `wenc_add_layernorm` and `wgelu_erf`: `nf32_add_layernorm` (`x += dx`, then `dx = LayerNorm(x)`, FP32 statistics in two passes) and `nf32_gelu_erf` (libdevice `erff`). GLiNER-PII's DeBERTa backbone runs in this mode by default (`ot_encoder::program::Precision::Fp32`): FP32 weights, activations and cuBLAS/cuBLASLt products (TF32 off), which keeps its span probabilities within the plan's 2e-3 of gliner's FP32 model |

Each kernel has a host reference in `ot-nn/src/reference/`, checked against PyTorch CPU outputs
(`scripts/encoder_oracle/kernel_refs.py`, fixtures in `ot-nn/tests/fixtures/kernel_refs/`);
planted defects in `ot-nn/tests/kernel_numerics/` must fail the committed tolerances
(`ot-nn/tests/kernel_tolerances.toml`) by at least twice. Build, then run the kernel leg on GPU 1
(never GPU 0):

```bash
scripts/kernel-builder.sh build --project nn
scripts/kernel-builder.sh check --project nn --rebuild
CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_NN_REQUIRE_GPU=1 \
  cargo test -p ot-nn --features kernels --test kernels_gpu -- --nocapture
# or, with a JSON report:
CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 \
  cargo run -p ot-nn --features kernels --bin ot-nn-bench -- kernels --all --report <file>.json
# time one BiLSTM layer (default: gliner-pii-base's input 768, hidden 384):
CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 \
  cargo run --release -p ot-nn --features kernels --bin ot-nn-bench -- lstm --batch 1 --steps 128
```

LSTM parity has its own oracle, `scripts/encoder_oracle/lstm_refs.py` (fixtures in
`ot-nn/tests/fixtures/lstm_refs/`): `torch.nn.LSTM` over packed lengths as GLiNER runs it, at a
small width with stored weights and at width 384 with weights both sides draw from one integer
hash.
