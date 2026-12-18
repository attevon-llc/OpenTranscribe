---
title: Engine kernel areas and checks
description: The Top-k, Whisper and shared encoder kernel areas, what the kernels check proves, how to add an area, and the FFmpeg the engine tests run against.
---

Part of [Engine kernels](./engine-kernels.md).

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

cuda-oxide gotchas and workarounds: see [cuda-oxide gotchas and workarounds](./cuda-oxide-gotchas.md).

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
