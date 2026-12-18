# cuda-oxide v0.5.0 against 918bbde: registers, spills, shared memory and PTX size

Question: what does moving the kernel toolchain from cuda-oxide `918bbde` (nightly-2026-08-28) to
cuda-oxide v0.5.0 (`32b93c104dc6e6445a9884f8e16f4862f2da951f` of `NVIDIA/cuda-rust`, stable Rust
1.99.1) do to the compiled kernels, before the soak measures them?

## Method

- Old: the PTX committed at `8137041cd`, built by `ot-kernel-builder:918bbde`. New: the PTX of
  `339ab46cb`, built by `ot-kernel-builder:32b93c1` with `scripts/engine/kernel-builder.sh build` for all
  three projects (no kernel source changed).
- Both sets compiled with the same ptxas (CUDA 13.0.88, the pinned one):
  `ptxas -v -arch=<arch> <file>.ptx`, for `sm_86` (the RTX 3080 Ti) on every variant and for
  `sm_75` on every `sm75`-tier variant. The `sm80`-tier variants (`wattn.sm80`, `nattn.sm80`)
  are compiled for `sm_86` only. The `sm75` variants of `wattn` and `nattn` are trap stubs (their
  real bodies need `sm_80`), so their rows are not meaningful.
- Registers, spill stores and loads, stack frame and static shared memory per kernel, as ptxas
  reports them. Dynamic shared memory is a launch parameter and does not appear.
- Not measured here: run time. The soak measures it on the new toolchain.

## Result

- 118 kernel and architecture rows. **No spills on either toolchain.** Static shared memory is
  unchanged in every kernel.
- Registers: 80 rows unchanged, 22 fewer, **16 more**. PTX is smaller for 14 of 18 variants
  (up to -11.7%); `nconv`, `nembed`, `nlstm` and `topk` grew 0.5% to 2.1%.
- What changed in the code generated, counted over all 18 PTX files: `ld.global.nc` loads
  2 -> 529 (v0.5.0 reads `&[T]` parameters through the read-only path), `max.f32` 10 -> 447
  (`f32::max` and `f32::min` now lower to `max.f32`/`min.f32`), `trap` 388 -> 268, `fma.rn`
  1,410 -> 1,586. More loads kept in flight is the likely cause of most of the register growth.
  The `SharedArray` bounds checks v0.5.0 adds did not raise the trap count.

### Kernels whose registers grew

Warps per SM is the register limit on `sm_86` (65,536 registers, allocated per warp in units of
256, at most 48 warps); the real occupancy also depends on block size and shared memory.

| Kernel | Arch | Registers | Register-limited warps per SM | Watch in the soak |
|---|---|---|---|---|
| `wdec_gemv_2` | sm_86 | 72 -> 87 | 28 -> 23 | **yes**: decoder GEMV, every decode step |
| `wdec_gemv_2` | sm_75 | 79 -> 88 | 25 -> 23 (sm_75: at most 32 warps) | yes |
| `wsearch_beam_apply` | sm_86 | 56 -> 71 | 36 -> 28 | **yes**: beam search, every step |
| `wsearch_beam_apply` | sm_75 | 63 -> 71 | 32 -> 28 | yes |
| `wsearch_rules` | sm_86 | 48 -> 56 | 42 -> 36 | yes |
| `wdec_cross_pv` | sm_86 | 40 -> 48 | 48 -> 42 | yes |
| `walign_post` | sm_86 | 40 -> 45 | 48 -> 42 | minor (once per window) |
| `nconv_grouped` | sm_86 | 64 -> 68 | 32 -> 28 | minor (wav2vec2 positional conv) |
| `nattn_flash_relbias_h64` | sm_86 | 135 -> 137 | 15 -> 14 | minor |
| `wdec_gemv_1` | sm_86 | 82 -> 83 | 23 -> 23 | no |
| `wenc_q8_dequant` | sm_86 | 19 -> 22 | 48 -> 48 | no |
| `wgelu_erf` | sm_75 / sm_86 | 18 -> 20 / 19 -> 21 | 48 -> 48 | no |
| `nf32_gelu_erf` | sm_75 / sm_86 | 12 -> 13 | 48 -> 48 | no |
| `wsearch_token_prob` | sm_86 | 38 -> 40 | 48 -> 48 | no |

None of these spills. If the soak shows the decode step slower, `#[launch_bounds]` (generic since
v0.5.0) on `wdec_gemv_2` and `wsearch_beam_apply` is the first thing to try.

## GPU parity on the new toolchain

One pass on GPU 1 (RTX 3080 Ti, `CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1`,
`OT_FORBIDDEN_GPUS=0,2`), at `339ab46cb`, through `scripts/lib/engine-patched-cargo.sh`. Every
leg passed, so the old toolchain was not re-run as a control.

| Leg | Command (in `engine/`) | Result |
|---|---|---|
| top-k | `OT_ENGINE_REQUIRE_GPU=1 cargo test -p ot-engine-gpu --features kernels --test topk_gpu` | 2 passed |
| voiceprint index | `OT_ENGINE_REQUIRE_GPU=1 cargo test -p ot-engine-gpu --features kernels,index --test index_gpu` | 3 passed |
| Whisper kernel legs | `OT_WHISPER_REQUIRE_GPU=1 cargo test -p ot-whisper --features kernels --test kernels_gpu` | 1 passed (every kernel against its host reference and tolerance class) |
| Whisper lanes | the same with `--test cuda_lane_gpu`, `device_input_gpu`, `batch_invariance_gpu`, `lane_capture_gpu` | 4, 3, 6 and 1 passed |
| nn kernel legs | `OT_NN_REQUIRE_GPU=1 cargo test -p ot-nn --features kernels --test kernels_gpu` | 1 passed |
| encoders against their oracles | `OT_ENCODER_REQUIRE_GPU=1 cargo test -p ot-encoder --features kernels --test device_gpu` (with `OT_ENCODER_REAL_DIR`, `OT_ENCODER_RELPOS_DIR`) | 9 passed |
| GLiNER-PII spans | `OT_ENCODER_REQUIRE_GPU=1 cargo test --release -p ot-encoder --features kernels --test span_gpu` (with `OT_GLINER_REFS_DIR`, `MODEL_PARITY_WORK`) | 3 passed |
| diarization gate | `scripts/test/run-diarization-gpu-tests.sh --gpu 1` (real_device, models_cuda, models_cpu) | 3, 6 and 8 passed |

## PTX size per variant

| Project | Variant | PTX bytes, old | PTX bytes, new | Change |
|---|---|---:|---:|---:|
| nn | `nattn.sm75` | 28,562 | 26,556 | -7.0% |
| nn | `nattn.sm80` | 236,649 | 225,275 | -4.8% |
| nn | `nconv.sm75` | 194,325 | 195,287 | +0.5% |
| nn | `nembed.sm75` | 34,744 | 35,206 | +1.3% |
| nn | `nf32.sm75` | 10,509 | 10,254 | -2.4% |
| nn | `nhead.sm75` | 6,068 | 5,361 | -11.7% |
| nn | `nlstm.sm75` | 41,255 | 41,641 | +0.9% |
| nn | `npool.sm75` | 11,125 | 10,800 | -2.9% |
| nn | `nspan.sm75` | 10,382 | 10,277 | -1.0% |
| ot-engine | `topk.sm75` | 15,350 | 15,669 | +2.1% |
| whisper | `walign.sm75` | 22,166 | 21,770 | -1.8% |
| whisper | `wattn.sm75` | 755 | 755 | +0.0% |
| whisper | `wattn.sm80` | 60,776 | 58,238 | -4.2% |
| whisper | `wdec.sm75` | 230,463 | 226,756 | -1.6% |
| whisper | `wenc.sm75` | 51,870 | 50,241 | -3.1% |
| whisper | `wgelu.sm75` | 4,683 | 4,190 | -10.5% |
| whisper | `wmel.sm75` | 28,177 | 25,367 | -10.0% |
| whisper | `wsearch.sm75` | 368,422 | 367,138 | -0.3% |

## Per kernel

Registers, spill stores/loads (bytes), stack frame (bytes) and static shared memory (bytes), old -> new. **Flag**: `REG+` registers grew, `SPILL+` spills grew.

| Variant | Arch | Kernel | Registers | Spills (st/ld) | Stack frame | Shared | Flag |
|---|---|---|---|---|---|---|---|
| `nattn.sm75` | sm_75 | `nattn_deberta_rel` | 37 -> 35 | 0/0 | 0 | 4224 |  |
| `nattn.sm75` | sm_86 | `nattn_deberta_rel` | 39 -> 35 | 0/0 | 0 | 4224 |  |
| `nattn.sm75` | sm_75 | `nattn_deberta_rel_f32` | 38 -> 35 | 0/0 | 0 | 4224 |  |
| `nattn.sm75` | sm_86 | `nattn_deberta_rel_f32` | 37 -> 35 | 0/0 | 0 | 4224 |  |
| `nattn.sm75` | sm_75 | `nattn_flash_lens_h32` | 4 | 0/0 | 0 | 0 |  |
| `nattn.sm75` | sm_86 | `nattn_flash_lens_h32` | 4 | 0/0 | 0 | 0 |  |
| `nattn.sm75` | sm_75 | `nattn_flash_lens_h64` | 4 | 0/0 | 0 | 0 |  |
| `nattn.sm75` | sm_86 | `nattn_flash_lens_h64` | 4 | 0/0 | 0 | 0 |  |
| `nattn.sm75` | sm_75 | `nattn_flash_relbias_h64` | 4 | 0/0 | 0 | 0 |  |
| `nattn.sm75` | sm_86 | `nattn_flash_relbias_h64` | 4 | 0/0 | 0 | 0 |  |
| `nattn.sm80` | sm_86 | `nattn_deberta_rel` | 39 -> 35 | 0/0 | 0 | 4224 |  |
| `nattn.sm80` | sm_86 | `nattn_deberta_rel_f32` | 37 -> 35 | 0/0 | 0 | 4224 |  |
| `nattn.sm80` | sm_86 | `nattn_flash_lens_h32` | 96 | 0/0 | 0 | 0 |  |
| `nattn.sm80` | sm_86 | `nattn_flash_lens_h64` | 128 | 0/0 | 0 | 0 |  |
| `nattn.sm80` | sm_86 | `nattn_flash_relbias_h64` | 135 -> 137 | 0/0 | 0 | 0 | **REG+** |
| `nconv.sm75` | sm_75 | `nconv_grouped` | 76 | 0/0 | 0 | 41344 |  |
| `nconv.sm75` | sm_86 | `nconv_grouped` | 64 -> 68 | 0/0 | 0 | 41344 | **REG+** |
| `nconv.sm75` | sm_75 | `nconv_groupnorm_time` | 36 | 0/0 | 0 | 4096 |  |
| `nconv.sm75` | sm_86 | `nconv_groupnorm_time` | 33 | 0/0 | 0 | 4096 |  |
| `nconv.sm75` | sm_75 | `nconv_im2col1d` | 30 | 0/0 | 0 | 0 |  |
| `nconv.sm75` | sm_86 | `nconv_im2col1d` | 30 | 0/0 | 0 | 0 |  |
| `nembed.sm75` | sm_75 | `nembed_ln` | 46 -> 44 | 0/0 | 0 | 4224 |  |
| `nembed.sm75` | sm_86 | `nembed_ln` | 40 -> 33 | 0/0 | 0 | 4224 |  |
| `nembed.sm75` | sm_75 | `nembed_ln_f32` | 42 -> 36 | 0/0 | 0 | 4224 |  |
| `nembed.sm75` | sm_86 | `nembed_ln_f32` | 40 | 0/0 | 0 | 4224 |  |
| `nf32.sm75` | sm_75 | `nf32_add_layernorm` | 20 | 0/0 | 0 | 128 |  |
| `nf32.sm75` | sm_86 | `nf32_add_layernorm` | 21 | 0/0 | 0 | 128 |  |
| `nf32.sm75` | sm_75 | `nf32_gelu_erf` | 12 -> 13 | 0/0 | 0 | 0 | **REG+** |
| `nf32.sm75` | sm_86 | `nf32_gelu_erf` | 12 -> 13 | 0/0 | 0 | 0 | **REG+** |
| `nhead.sm75` | sm_75 | `nhead_sigmoid` | 15 | 0/0 | 0 | 0 |  |
| `nhead.sm75` | sm_86 | `nhead_sigmoid` | 15 | 0/0 | 0 | 0 |  |
| `nhead.sm75` | sm_75 | `nhead_softmax` | 17 | 0/0 | 0 | 0 |  |
| `nhead.sm75` | sm_86 | `nhead_softmax` | 18 | 0/0 | 0 | 0 |  |
| `nlstm.sm75` | sm_75 | `nlstm_recurrence` | 110 -> 108 | 0/0 | 0 | 0 |  |
| `nlstm.sm75` | sm_86 | `nlstm_recurrence` | 94 | 0/0 | 0 | 0 |  |
| `npool.sm75` | sm_75 | `npool_cls_tanh` | 16 | 0/0 | 0 | 0 |  |
| `npool.sm75` | sm_86 | `npool_cls_tanh` | 15 | 0/0 | 0 | 0 |  |
| `npool.sm75` | sm_75 | `npool_l2norm` | 18 | 0/0 | 0 | 128 |  |
| `npool.sm75` | sm_86 | `npool_l2norm` | 20 | 0/0 | 0 | 128 |  |
| `npool.sm75` | sm_75 | `npool_mean` | 19 | 0/0 | 0 | 0 |  |
| `npool.sm75` | sm_86 | `npool_mean` | 20 | 0/0 | 0 | 0 |  |
| `nspan.sm75` | sm_75 | `nspan_first_subtoken` | 14 | 0/0 | 0 | 0 |  |
| `nspan.sm75` | sm_86 | `nspan_first_subtoken` | 14 | 0/0 | 0 | 0 |  |
| `nspan.sm75` | sm_75 | `nspan_first_subtoken_f32` | 12 | 0/0 | 0 | 0 |  |
| `nspan.sm75` | sm_86 | `nspan_first_subtoken_f32` | 12 | 0/0 | 0 | 0 |  |
| `nspan.sm75` | sm_75 | `nspan_markerv0` | 18 | 0/0 | 0 | 0 |  |
| `nspan.sm75` | sm_86 | `nspan_markerv0` | 18 | 0/0 | 0 | 0 |  |
| `topk.sm75` | sm_75 | `topk_chunks` | 28 | 0/0 | 0 | 16448 |  |
| `topk.sm75` | sm_86 | `topk_chunks` | 30 -> 28 | 0/0 | 0 | 16448 |  |
| `topk.sm75` | sm_75 | `topk_merge` | 28 -> 26 | 0/0 | 0 | 64 |  |
| `topk.sm75` | sm_86 | `topk_merge` | 28 -> 26 | 0/0 | 0 | 64 |  |
| `walign.sm75` | sm_75 | `walign_norm` | 36 | 0/0 | 0 | 1792 |  |
| `walign.sm75` | sm_86 | `walign_norm` | 33 | 0/0 | 0 | 1792 |  |
| `walign.sm75` | sm_75 | `walign_post` | 59 -> 54 | 0/0 | 32 | 0 |  |
| `walign.sm75` | sm_86 | `walign_post` | 40 -> 45 | 0/0 | 32 | 0 | **REG+** |
| `wattn.sm75` | sm_75 | `wattn_enc_flash_f16` | 4 | 0/0 | 0 | 0 |  |
| `wattn.sm75` | sm_86 | `wattn_enc_flash_f16` | 4 | 0/0 | 0 | 0 |  |
| `wattn.sm80` | sm_86 | `wattn_enc_flash_f16` | 140 -> 132 | 0/0 | 0 | 0 |  |
| `wdec.sm75` | sm_75 | `wdec_advance` | 14 | 0/0 | 0 | 0 |  |
| `wdec.sm75` | sm_86 | `wdec_advance` | 13 | 0/0 | 0 | 0 |  |
| `wdec.sm75` | sm_75 | `wdec_cross_combine` | 16 | 0/0 | 0 | 0 |  |
| `wdec.sm75` | sm_86 | `wdec_cross_combine` | 16 | 0/0 | 0 | 0 |  |
| `wdec.sm75` | sm_75 | `wdec_cross_pv` | 64 | 0/0 | 0 -> 32 | 14720 |  |
| `wdec.sm75` | sm_86 | `wdec_cross_pv` | 40 -> 48 | 0/0 | 0 -> 32 | 14720 | **REG+** |
| `wdec.sm75` | sm_75 | `wdec_cross_scores` | 56 | 0/0 | 0 | 12544 |  |
| `wdec.sm75` | sm_86 | `wdec_cross_scores` | 43 | 0/0 | 0 | 12544 |  |
| `wdec.sm75` | sm_75 | `wdec_embed` | 21 | 0/0 | 0 | 0 |  |
| `wdec.sm75` | sm_86 | `wdec_embed` | 21 | 0/0 | 0 | 0 |  |
| `wdec.sm75` | sm_75 | `wdec_gemv_1` | 84 | 0/0 | 0 | 2048 |  |
| `wdec.sm75` | sm_86 | `wdec_gemv_1` | 82 -> 83 | 0/0 | 0 | 2048 | **REG+** |
| `wdec.sm75` | sm_75 | `wdec_gemv_2` | 79 -> 88 | 0/0 | 32 -> 0 | 4096 | **REG+** |
| `wdec.sm75` | sm_86 | `wdec_gemv_2` | 72 -> 87 | 0/0 | 32 -> 0 | 4096 | **REG+** |
| `wdec.sm75` | sm_75 | `wdec_gemv_4` | 78 | 0/0 | 64 | 8192 |  |
| `wdec.sm75` | sm_86 | `wdec_gemv_4` | 80 -> 79 | 0/0 | 64 | 8192 |  |
| `wdec.sm75` | sm_75 | `wdec_gemv_8` | 80 | 0/0 | 128 | 16384 |  |
| `wdec.sm75` | sm_86 | `wdec_gemv_8` | 80 | 0/0 | 128 | 16384 |  |
| `wdec.sm75` | sm_75 | `wdec_kv_write` | 24 | 0/0 | 0 | 0 |  |
| `wdec.sm75` | sm_86 | `wdec_kv_write` | 24 | 0/0 | 0 | 0 |  |
| `wdec.sm75` | sm_75 | `wdec_self_attn` | 31 -> 30 | 0/0 | 0 | 2432 |  |
| `wdec.sm75` | sm_86 | `wdec_self_attn` | 32 -> 31 | 0/0 | 0 | 2432 |  |
| `wenc.sm75` | sm_75 | `wenc_add_layernorm` | 22 | 0/0 | 0 | 128 |  |
| `wenc.sm75` | sm_86 | `wenc_add_layernorm` | 25 | 0/0 | 0 | 128 |  |
| `wenc.sm75` | sm_75 | `wenc_add_pos` | 22 | 0/0 | 0 | 0 |  |
| `wenc.sm75` | sm_86 | `wenc_add_pos` | 24 | 0/0 | 0 | 0 |  |
| `wenc.sm75` | sm_75 | `wenc_fill_bias` | 18 | 0/0 | 0 | 0 |  |
| `wenc.sm75` | sm_86 | `wenc_fill_bias` | 18 | 0/0 | 0 | 0 |  |
| `wenc.sm75` | sm_75 | `wenc_im2col1` | 30 | 0/0 | 0 | 0 |  |
| `wenc.sm75` | sm_86 | `wenc_im2col1` | 30 | 0/0 | 0 | 0 |  |
| `wenc.sm75` | sm_75 | `wenc_im2col2` | 30 | 0/0 | 0 | 0 |  |
| `wenc.sm75` | sm_86 | `wenc_im2col2` | 32 | 0/0 | 0 | 0 |  |
| `wenc.sm75` | sm_75 | `wenc_layernorm` | 20 | 0/0 | 0 | 128 |  |
| `wenc.sm75` | sm_86 | `wenc_layernorm` | 21 | 0/0 | 0 | 128 |  |
| `wenc.sm75` | sm_75 | `wenc_q8_dequant` | 20 -> 18 | 0/0 | 0 | 0 |  |
| `wenc.sm75` | sm_86 | `wenc_q8_dequant` | 19 -> 22 | 0/0 | 0 | 0 | **REG+** |
| `wenc.sm75` | sm_75 | `wenc_q8_rows` | 23 | 0/0 | 0 | 128 |  |
| `wenc.sm75` | sm_86 | `wenc_q8_rows` | 25 | 0/0 | 0 | 128 |  |
| `wenc.sm75` | sm_75 | `wenc_xkv_pack` | 26 | 0/0 | 0 | 0 |  |
| `wenc.sm75` | sm_86 | `wenc_xkv_pack` | 26 | 0/0 | 0 | 0 |  |
| `wgelu.sm75` | sm_75 | `wgelu_erf` | 18 -> 20 | 0/0 | 0 | 0 | **REG+** |
| `wgelu.sm75` | sm_86 | `wgelu_erf` | 19 -> 21 | 0/0 | 0 | 0 | **REG+** |
| `wmel.sm75` | sm_75 | `wmel_frames` | 26 | 0/0 | 0 | 0 |  |
| `wmel.sm75` | sm_86 | `wmel_frames` | 26 | 0/0 | 0 | 0 |  |
| `wmel.sm75` | sm_75 | `wmel_power_mel_log` | 25 -> 24 | 0/0 | 0 | 932 |  |
| `wmel.sm75` | sm_86 | `wmel_power_mel_log` | 25 | 0/0 | 0 | 932 |  |
| `wmel.sm75` | sm_75 | `wmel_range` | 20 | 0/0 | 0 | 128 |  |
| `wmel.sm75` | sm_86 | `wmel_range` | 20 -> 19 | 0/0 | 0 | 128 |  |
| `wsearch.sm75` | sm_75 | `wsearch_argmax` | 62 | 0/0 | 0 | 384 |  |
| `wsearch.sm75` | sm_86 | `wsearch_argmax` | 40 | 0/0 | 0 | 384 |  |
| `wsearch.sm75` | sm_75 | `wsearch_beam_apply` | 63 -> 71 | 0/0 | 736 | 14336 | **REG+** |
| `wsearch.sm75` | sm_86 | `wsearch_beam_apply` | 56 -> 71 | 0/0 | 736 | 14336 | **REG+** |
| `wsearch.sm75` | sm_75 | `wsearch_logsoftmax_topk` | 46 | 0/0 | 128 | 4224 |  |
| `wsearch.sm75` | sm_86 | `wsearch_logsoftmax_topk` | 40 | 0/0 | 128 | 4224 |  |
| `wsearch.sm75` | sm_75 | `wsearch_rules` | 64 | 0/0 | 0 | 3712 |  |
| `wsearch.sm75` | sm_86 | `wsearch_rules` | 48 -> 56 | 0/0 | 0 | 3712 | **REG+** |
| `wsearch.sm75` | sm_75 | `wsearch_sample` | 80 -> 64 | 0/0 | 16 -> 0 | 384 |  |
| `wsearch.sm75` | sm_86 | `wsearch_sample` | 64 | 0/0 | 16 -> 0 | 384 |  |
| `wsearch.sm75` | sm_75 | `wsearch_token_prob` | 43 | 0/0 | 0 | 128 |  |
| `wsearch.sm75` | sm_86 | `wsearch_token_prob` | 38 -> 40 | 0/0 | 0 | 128 | **REG+** |
