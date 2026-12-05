# v0.8.0 optimization, track WN: native Rust Whisper (`ot-whisper`)

- **Date:** 2026-12-05.
- **Parent plan:** `docs/design/v080_optimization_plan.md` ([MP]). Lane IDs `LN-*`, gate GN and
  decisions D1–D21 are defined there. This file is the detailed plan [MP §9 "Track WN"] asks for.
- **Owner rulings applied:** D14 (native is the target; the CTranslate2 bridge is a stepping
  stone), D16 (audio and log-mel stay on the GPU), D18 (kernels and upstream patches are
  Apache-2.0), D19/D20 (built for v0.8.0 as a priority track, well under 3 months; GN does not
  gate GA unless the owner says so).
- **Status:** executable briefs. Each lane section in §5 is meant to be handed to a fresh agent,
  which needs only this file plus the files it names.
- **This pass changed no code.** It read the design docs, the L0-H worktree (read-only) and the
  upstream sources at the commits in §12.
- **Evidence tags:** **[M]** measured by us · **[R]** read in source at the commit in §12 ·
  **[P]** published by the project · **[E]** our estimate.
- **Short references:** [MP] master plan · [W0] `v080_opt_wave0_baseline_and_gates_plan.md` ·
  [WS] `v080_rust_whisper_survey.md` · [CR] `v080_cleanroom_engine_design.md` · [RC]
  `v080_engine_plan_reconciliation.md` · [W1] `v080_opt_wave1_plan.md` · [W2]
  `v080_opt_wave2_plan.md`. [W1] and [W2] were being written on the same day; this plan uses
  their workspace map ([W1 §2.1]) and their Whisper seams ([W2 §2.4–2.6]) as read on 2026-12-05.

## 0. Summary

1. **Five milestones after the S11 spike:** N1 production kernels at spike parity · N2 serving
   decode (row-refill lane, beam 5, prompts, word timestamps) inside the engine · N3
   device-resident input, weight variants, temperature fallback, sm_86 tuning · **GN** the gate
   run · N5 bridge retirement and upstream hand-over. Exit criteria are in §4.
2. **16 lanes.** [MP]'s four WN lanes are kept as parents and split so they can run at once:
   LN-A (oracles and harness), LN-B1..B4 (kernels), LN-C1..C5 (runtime), LN-D (integration), LN-H
   (sm_86 tuning), LN-K (sm_75 fallback tier), LN-E (bridge retirement), LN-U (upstream), and the
   conditional LN-J (BF16 / INT8).
3. **Nothing waits for the S11 verdict except integration.** D14 keeps native Whisper as the
   target even on a no-go, so production work cannot be wasted by the verdict. LN-A and LN-C3
   start now. The kernel lanes start as soon as the engine and kernel workspaces exist (L1-A,
   L1-G first commits, §2.6).
4. **Critical path:** L1-A/L1-G scaffolds → LN-B1 (encoder kernels in cuda-oxide) → LN-C1
   (runtime core) → LN-C2 (decode lane with device-side beam search) → LN-D (engine integration,
   needs L2-B/L2-C from Wave 2) → GN run → LN-E.
5. **Timeline (T0 = 2026-12-05, the day S11 started):** N1 by 2027-01-09, N2 by 2027-01-30, N3
   by 2027-02-06, **GN target 2027-02-12 (10 weeks, about 2¼ months)**, bridge deleted one
   week later. The date we would commit to is 2027-02-26 (12 weeks). §9 says what moves it.
6. **The largest schedule risk is not the code.** Lanes may not run a GPU or a container, so a
   kernel author never sees its kernel run. The plan depends on short coordinator **kernel
   legs** three times a week (§3.4), on GPU 2 when it is idle, because the A6000 is sm_86 like
   the 3080 Ti. Fewer legs means a later GN, roughly day for day.
7. **Four findings change earlier documents** (§1, §10): the v0.7.0 batched pipeline has **no
   temperature fallback** and ignores `hallucination_silence_threshold`; faster-whisper pads
   **features**, not audio; CTranslate2's `align` is a teacher-forced pass with its own prompt;
   and LN-E as written deletes the GPU bridge while the `t4-16g` profile still needs it.

## 1. What was read, and what it changes

| # | Fact | Where | Consequence for this plan |
|---|---|---|---|
| F1 | The L0-H worktree (`feat/w0-native-whisper-spike`) has no commit beyond `757110b8f` and no `tools/engine-spikes/` yet; its scratch holds clones of mimizuku, scriptrs and cudakit at the [WS §10] commits | worktree, 2026-12-05 | S11 is at day 0. Its schedule is 15 working days plus M0-N. This plan does not wait for it (§6) |
| F2 | mimizuku has **23** kernel entry points, not "about 22": `layernorm`, `add_layernorm`, `add_inplace`, `fill_bias`, `fill_bias_heads`, `gelu_inplace`, `add_pos`, `im2col1`, `im2col2`, `softmax_rows`, `enc_flash`, `embed`, `kv_write`, `self_attn`, `cross_scores`, `cross_pv`, `cross_combine`, `argmax_tok`, `advance`, `gemv_1/2/4/8` | `kernels/whisper.cu:66-567` [R] | The inventory in §2.4 maps every one |
| F3 | Only `enc_flash` uses tensor-core or `cp.async` instructions. Every decoder kernel is scalar FP32 with warp shuffles | `whisper.cu:209-302` vs `:304-567` [R] | Only the fused encoder attention needs the sm_80 tier. The decoder runs on sm_75 unchanged, so the T4 fallback (LN-K) is one unfused attention path, which mimizuku already has (`model.rs:565-606`) |
| F4 | `enc_flash` holds five 64 × 72-half tiles in **static** shared memory: 46,080 B per block, not the ~26 KB in [WS §5 row 7] | `whisper.cu:171-212` [R] | Still under the 48 KB static limit and sm_86's 99 KB per SM, but only two blocks fit per SM. Tile and warp counts are an LN-H tuning item |
| F5 | mimizuku decodes with one position counter for the whole batch (`ctr[0]`), checks `done` every 8 steps, and writes the alignment probabilities of every row at every step into `[B][maxT][heads][1500]` FP16 | `whisper.cu:304-495`, `transcribe.rs:124-139`, `model.rs:325` [R] | Row refill needs **per-row** positions. The capture buffer is 8 MB per row for turbo and 27 MB for distil (20 heads), so capture is a per-row switch, not always on |
| F6 | mimizuku computes the cross-attention K/V with a batched FP16 cuBLAS GEMM into a head-contiguous layout | `model.rs:614-624` [R] | cudakit's `MatmulPlan` is one product per plan and `SgemmBatched` is FP32 only. We run one plan per decoder layer and add a `wenc_xkv_pack` kernel (§2.4) |
| F7 | cudakit 0.3.0: `MatmulPlan` takes `Operands::F16` or `Bf16` with FP32 accumulation and a 16-bit output; its GELU epilogue is the **tanh** approximation; buffers must start on a 16-byte boundary; a tuned algorithm fixes the output bits and can be persisted keyed on device and cuBLASLt version; capture needs the stream to itself; `Options.tier` lowers the tier limit | `docs/guide.md` §5–6, `runtime.rs:16-22` [R] | Exact-erf GELU stays a kernel. Determinism comes from persisted algorithms. The sm_75 path can be tested on the 3080 Ti by lowering the tier |
| F8 | cudakit tiers are sm75, sm80, sm90, sm120. sm_86 is a **cubin architecture** of the sm80 tier (`[75, 80, 86, 89, 90, 120]`) | `tier.rs:40-49`, guide §3 [R] | "Flash attention for sm_86" means the sm80 PTX variant with a pinned sm_86 cubin, tuned on the 3080 Ti |
| F9 | cuda-oxide at the pinned rev has `mma_m16n8k16_f32_f16`, `mma_m16n8k16_f32_bf16`, `mma_m16n8k32_s32_s8`, `ldmatrix_x4(_trans)` and `cp_async_*`. It has **no `erf`**. Rust float methods lower to libdevice; `__nv_erff` links at codegen level but has no Rust intrinsic | `cuda-device/src/wmma.rs:254-484`, `cuda-oxide-codegen/tests/libdevice_linking.rs:311` [R] | BF16 attention is possible. Exact-erf GELU is the first toolchain risk and is settled in LN-B1's first commit (§5) |
| F10 | scriptrs' lane steps only the rows up to the last active one, rounded up to a power of two (`span`), captures one graph per span of `STEPS_PER_CHECK = 16` steps, and reads row state back through pinned staging at each check. Its fused attention is used only on shapes where it measured faster; an unfused path remains | `src/cuda/decoder.rs:26,905-1215`, `batcher.rs:247-281`, `encoder/attention.rs:19-118` [R] | The lane design in §2.2 follows this. Fused versus unfused is measured per batch size in LN-H, not assumed |
| F11 | scriptrs' INT8 is weight storage: int8 groups of 128 with a scale, dequantised to FP16 before an FP16 product. Upstream reports it saves 0.4–0.7 GB of a 7 GB peak, is not faster, and "only halves the download" | `src/cuda/quant.rs:33-50`, README:328-333 [R][P] | "INT8 where justified" is a conditional lane (LN-J) with a written justification gate |
| F12 | faster-whisper 1.2.1's **batched** pipeline decodes with `temperatures[0]` only, sets `hallucination_silence_threshold=None` and `condition_on_previous_text=False`, defaults to `without_timestamps=True`, and never applies the no-speech, log-prob or compression thresholds | `transcribe.py:174-252, 519-552` [R] | v0.7.0 has **no temperature fallback** and silently ignores the hallucination setting it passes (`backend/app/transcription/transcriber.py:421`). Parity rows run with fallback off; fallback is measured as its own row (§3.2, decision DN-4) |
| F13 | faster-whisper computes log-mel on the **un-padded** VAD chunk (waveform padded by 160 samples, last frame dropped, `max − 8` over the chunk's own frames) and then pads the **features** with 0.0 to 3000 frames | `feature_extractor.py:198-230`, `audio.py:117-129`, `transcribe.py:467-518` [R] | `transformers` pads the audio instead. The device log-mel needs both modes: `features_zero` for the pipeline, `audio_zero` for the oracle |
| F14 | CTranslate2 `align` runs a teacher-forced, full-sequence decoder pass over `start_sequence + <\|notimestamps\|> + text + <\|eot\|>`, then z-normalises over tokens, median-filters, averages the heads, moves to the CPU as FP32 and runs DTW per item cropped to `num_frames`. Word probabilities are a softmax over the text vocabulary only | `src/models/whisper.cc:386-580` at v4.9.2 [R] | The decode-time attention differs from the align pass whenever a prompt or hotwords are present. Word timing therefore uses a teacher-forced replay with CT2's prompt (§2.2 WN-7) and needs a `wsearch_token_prob` kernel |
| F15 | CTranslate2 Whisper turns "true FP16 GEMM" off in `encode`, `generate`, `align` and `detect_language` | `whisper.cc:84, 241, 471, 592` [R] | The baseline's arithmetic is FP16 storage with FP32 accumulation, the same as `MatmulPlan` F16. Parity is closer than "CT2 FP16 is not PyTorch FP16" suggested |
| F16 | CTranslate2 beam search: `round(beam × patience)` finished candidates end a batch item; the final score is `score / length^length_penalty`; early exit only when the length penalty is 0; only the first beam is expanded at step 0 | `src/decoding.cc:189-195, 355-357, 425-720` [R] | The beam port follows CT2, not `openai/whisper` or `transformers`, because the baseline is CT2 |
| F17 | The baseline pins are `ctranslate2==4.8.4`, `faster-whisper==1.2.1`, `transformers==5.10.4`, `torch==2.11.0`, `compute_type=float16`, `beam_size=5`, hotwords from the custom vocabulary | `backend/requirements-ci.txt:96-101`, `transcription/config.py:72-73`, `transcriber.py:403-420` [R] | The oracle scripts pin these versions. Beam 5 is the main path, not greedy |

## 2. Scope and fixed design

### 2.1 Scope

**In scope for GN:**

- Weight variants: large-v3, large-v3-turbo, distil-large-v3 / v3.5, small / base / tiny, and
  fine-tunes that keep the architecture (CrisperWhisper v1 and 2.0 as operator-supplied
  variants, D4). Dimensions, mel bins and alignment heads are manifest data [WS §4].
- Batched decode across requests through a row-refill lane, with the scheduler gate checked
  between step groups.
- Beam search (default 5, at most 8), greedy, sampling with temperature fallback, prompts and
  hotwords, suppression rules, repetition penalty, language ID, translate.
- Long-form:
  - the engine's VAD window planner (shared with the bridge), so both backends decode identical
    windows;
  - windows that stream from DevicePcm to the encoder in admission batches, with no whole-file
    feature tensor, and results put back in order by window index;
  - timestamp-token mode with segment splitting, for requests that set `without_timestamps=false`.
- `no_repeat_ngram_size`, although v0.7.0 never sets it (F17): LN-C3's reference implements
  it and `wsearch_rules` runs it as a lane-wide rule, so options accept it (LN-B4's decision,
  2026-12-05; it was listed as excluded here before).
- Word timestamps from the alignment heads, DTW, and the shared word-assembly module
  (`ot-engine-asr/src/whisper/words.rs`, L2-B).
- FP16 by default, an FP32 oracle mode, CUDA graphs for the encoder and the decode lane, fused
  attention on the sm80 tier with sm_86 cubins, device-resident input (D16).

**Decided by measurement, not assumed:** BF16 and INT8 (LN-J, §5.16).

**Not in v0.8.0, with the reason:**

- Sequential seek-based long-form with `condition_on_previous_text`. v0.7.0 never ran it (F12);
  it cannot batch the windows of one file; and it is the mode with hallucination loops.
- A native CPU Whisper (D19: CT2 int8 stays the CPU tier through v0.8.x).
- CTC refinement of word times [WS §2].

### 2.2 Decisions fixed here

| # | Decision | Why |
|---|---|---|
| WN-1 | **Production kernels are cuda-oxide Rust**, built by `cudakit-build`, whatever toolchain S11 used. If S11 built mimizuku's `.cu` with nvcc, that PTX is kept as a GPU oracle until N1 and then deleted | D18 hand-over needs avencera's toolchain; [MP §13] wants one kernel toolchain; a `.cu` oracle makes the translation checkable kernel by kernel |
| WN-2 | **Rounding discipline is mimizuku's.** A kernel rounds to FP16 exactly where PyTorch does (linear outputs, GELU, residual adds, decoder attention scores and probabilities). Encoder attention is fused like SDPA and agrees to accumulation order only | This is what made mimizuku token-identical to `transformers` [P]; it is also what CT2 does in effect (F15) |
| WN-3 | **Every value that changes between steps lives in device memory**, never in launch arguments: per-row position, group slot, prompt length, flags, beam width, temperature | One captured graph then replays every step and every mix of rows (mimizuku, scriptrs) |
| WN-4 | **The lane is `G` groups × `W` rows.** A group is one window; its `W` rows are its beams (or its `best_of` samples) and are adjacent. Refill happens per group. Greedy, LID and the alignment replay use `W = 1` | Cross-attention K/V is the dominant memory traffic of a step. Adjacent beams let one block read a window's K/V once for all `W` queries, instead of `W` times |
| WN-5 | **Beam search runs on the device.** Per-row log-softmax and top-`2W`, a per-group merge, and an apply kernel that writes tokens, scores, the history table and finished hypotheses. The host reads row state only at checks | A host round trip per step would forbid multi-step graphs and add a stream sync per step |
| WN-6 | **Beams share prefixes through a history table, with no cache copies.** KV and token slot `(row, position)` is written once, at that step. `hist[row][j]` names the physical row that holds the hypothesis' ancestor at position `j`; reordering copies one index row | Copying caches costs `rows × T × d × layers` per step. With the table no compaction is needed at all, which is simpler than [CR §5.7]'s "periodic compaction" |
| WN-7 | **Word timing = a teacher-forced replay of the decode graph** on `W = 1` rows with CT2's align prompt and capture on. When the decode prompt already equals that prompt (greedy or beam winner, no hotwords, no initial prompt) and capture was on, the replay is skipped only if LN-H measures a gain | F14. The replay needs no new kernels: the step leaves prompt positions unchanged, as mimizuku's `argmax_tok` does |
| WN-8 | **Log-mel has two padding modes** (F13) and runs FP32 with no TF32 | speakrs measured TF32 moving log-mel by up to 2.7 [CR §5.4] |
| WN-9 | **Determinism comes from persisted cuBLASLt algorithms** per shape, keyed on device name, cuBLASLt version and model, stored on the models volume and loaded before capture | cudakit guide §5; [WS §7] risk 2 |
| WN-10 | **`ot-whisper` is a standalone crate with its own bench binary.** It depends on cudakit and on no engine crate. It takes **token ids**, not text: the prompt builder, tokenizer and window planner are L2-B's ([W2 §2.6]) and are not rebuilt here. Pinned staging comes in through a small trait, and both the engine and the bench pass L1-G2a's pinned pool, so there is one implementation. The engine adapter is LN-D | N1–N3 can be measured before Waves 1–2 land their scheduler; it is also the shape avencera can take (§8) |
| WN-11 | **Whisper kernels are their own `cudakit_build::Project`**: crate `ot-whisper-kernels`, tier crates `ot-whisper-ptx-sm75` and `-sm80`, inside the `engine/kernels/` workspace L1-G creates | Files stay disjoint from L1-G's `cosine_topk` and L2-M's `ot-dsp`; the Project is the hand-over unit for §8. This refines [MP] LN-B's "whisper area" wording |
| WN-12 | **Encoder graphs are captured in layer segments** when a live session is open | A whole turbo encoder pass is about 70 ms per window [E], above the 40 ms live-open cap [MP §3.5]. Segments let the gate be checked inside one pass, which the bridge cannot do |

### 2.3 Crates and modules

```
engine/
  kernels/                                   standalone nightly workspace (L1-G)
    ot-whisper-kernels/                      cuda-oxide, Apache-2.0, one feature per area
      src/{lib,common}.rs
      src/wenc.rs  wattn.rs  wdec.rs  wsearch.rs  walign.rs  wmel.rs  (wquant.rs: LN-J)
  crates/
    ot-whisper-ptx-sm75/  ot-whisper-ptx-sm80/   generated tier crates (PTX + cubins)
    ot-whisper/                              the runtime (licence: decision DN-2)
      src/manifest.rs  export.rs  weights.rs  HF safetensors → our layout; mmap; one upload per process
      src/kernels.rs  kernels/{enc,dec,search,mel}.rs   KernelArea enum; launchers per area (the only `unsafe`)
      src/mel.rs                             device log-mel, both padding modes
      src/encoder.rs                         plans, graphs per batch class, layer segments
      src/xkv.rs                             cross K/V slots
      src/lane.rs  lane/{state,admit,check,graphs}.rs    G × W decode lane
      src/search/{options,finish,quality,fallback,segments}.rs   host side of decoding
      src/align.rs  dtw.rs                   replay, device post-process, host DTW
      src/lid.rs
      src/tune.rs                            persisted cuBLASLt algorithms
      src/reference/                         FP32 host reference of every kernel and the model
      src/lib.rs                             `WhisperModel`, `WhisperLane`, `Transcriber`
    ot-whisper-bench/                        bin: export-whisper | kernels | stages | transcribe | sweep | determinism
    ot-engine-asr/src/whisper/native.rs      engine adapter (LN-D); plan, prompt, words, post are L2-B's
  xtask/                                     `kernels build|check --project whisper`: the WHISPER Project const (WN-11)
  docker/Dockerfile.kernel-builder           the pinned builder the legs use (L1-A, L1-G)
scripts/wn_oracle/                           Python oracle scripts (PEP 723 pins) and leg runners
docs/benchmark-results/v080/wn/              committed leg summaries
```

Files stay under about 300 lines, split by concern as shown. `unsafe` is confined to the
launcher files and the graph captures, each with a `// SAFETY:` note.

### 2.4 Kernel inventory

Entry names carry the area prefix, because the host looks kernels up by name (scriptrs'
convention). **M** = mimizuku `kernels/whisper.cu` (line), **S** = scriptrs or speakrs kernel
crate, **CT2** = CTranslate2, **FW** = faster-whisper. "Tier" is the lowest PTX tier the area
builds for. GEMMs are cuBLASLt `MatmulPlan`s and are not kernels.

| # | Entry | Area · tier | What it does | Ported from | Lane |
|---|---|---|---|---|---|
| 1 | `wenc_im2col1` | wenc · sm75 | conv1 (k3, pad 1): `[B, n_mels, 3000]` → `[B·3000, 3·n_mels]` | M `im2col1` (122) | B1 |
| 2 | `wenc_im2col2` | wenc · sm75 | conv2 (k3, stride 2): `[B·3000, d]` → `[B·1500, 3d]` | M `im2col2` (132) | B1 |
| 3 | `wenc_gelu_erf` | wenc · sm75 | exact erf GELU in place, FP32 inside, rounded once | M `gelu_inplace` (108) | B1 |
| 4 | `wenc_add_pos` | wenc · sm75 | add the sinusoidal positions | M `add_pos` (116) | B1 |
| 5 | `wenc_layernorm` | wenc · sm75 | FP16 in, FP32 statistics, FP16 out | M `layernorm` (66); S `encoder_layer_norm_f16` | B1 |
| 6 | `wenc_add_layernorm` | wenc · sm75 | residual add fused with the next layer norm | M `add_layernorm` (72); S `encoder_layer_norm_pair_f16` | B1 |
| 7 | `wenc_fill_bias` | wenc · sm75 | writes the bias into the output so the GEMM accumulates with β = 1 and rounds once, as `addmm` | M `fill_bias` (94) | B1 |
| 8 | `wenc_softmax_rows` | wenc · sm75 | row softmax for the unfused attention path | M `softmax_rows` (142) | K |
| 9 | `wenc_xkv_pack` | wenc · sm75 | cross K/V of one decoder layer, GEMM output `[B·1500, 2d]` → slot layout `[slot][layer][k\|v][head][1500][64]` | new; replaces M `fill_bias_heads` (101) and the batched GEMM (F6) | B1 |
| 10 | `wattn_enc_flash_f16` | wattn · **sm80** | fused encoder self-attention, head dim 64, 64-key tiles, `cp.async` double buffering, `mma m16n8k16`, online softmax | M `enc_flash` (209); S `attention_rel_pos_f16` for the cuda-oxide idioms (`stage_rows!`, `b_address!`) | B1 |
| 11 | `wdec_embed` | wdec · sm75 | token + learned position, position read per row | M `embed` (304) | B2 |
| 12 | `wdec_kv_write` | wdec · sm75 | K and V of the current position into slot `(row, pos)` | M `kv_write` (310) | B2 |
| 13 | `wdec_self_attn` | wdec · sm75 | causal single-query attention over `hist[row][0..=pos]`, scores and probabilities rounded to FP16 | M `self_attn` (321) | B2 |
| 14 | `wdec_cross_scores` | wdec · sm75 | scores of up to `W` queries against one window's K, chunked over 1500 frames, per-chunk max and sum | M `cross_scores` (368), widened to `W` queries (WN-4) | B2 |
| 15 | `wdec_cross_pv` | wdec · sm75 | global softmax from the chunk statistics, P·V per chunk; writes alignment-head probabilities when the row's capture flag is set | M `cross_pv` (407) | B2 |
| 16 | `wdec_cross_combine` | wdec · sm75 | sums the chunks | M `cross_combine` (443) | B2 |
| 17 | `wdec_gemv_{1,2,4,8}` | wdec · sm75 | skinny GEMM for decode-sized row counts; kept only where LN-H measures it faster than a tuned plan | M `gemv_*` (497-567) | B2 |
| 18 | `wdec_advance` | wdec · sm75 | per-row position += 1 for active rows; step counter | M `advance` (495) | B2 |
| 19 | `wsearch_rules` | wsearch · sm75 | logit processors in CT2's order: suppressed tokens, blank suppression at the first sampled position, timestamp rules, repetition penalty, no-speech probability at the sot index, temperature | new; CT2 `whisper.cc:192-345, 742-860`; M `argmax_tok` for the suppression part | B4 |
| 20 | `wsearch_argmax` | wsearch · sm75 | greedy choice, ties to the lower id, finished rows emit eot | M `argmax_tok` (455) | B4 |
| 21 | `wsearch_logsoftmax_topk` | wsearch · sm75 | per row: log-softmax in FP32 and the top `2W` candidates | new; CT2 `decoding.cc:539-580` | B4 |
| 22 | `wsearch_beam_apply` | wsearch · sm75 | per group: merge `W × 2W` candidates with cumulative scores, record finished hypotheses (snapshot of the history row, score, length), apply patience, write tokens, scores, lengths and the new history rows | new; CT2 `decoding.cc:425-720` | B4 |
| 23 | `wsearch_sample` | wsearch · sm75 | Gumbel-max sampling with a counter-based generator keyed on (seed, window, row, step) | new | B4 |
| 24 | `wsearch_token_prob` | wsearch · sm75 | softmax over ids below eot, gathered at the forced next token (word probability) | new; CT2 `whisper.cc:494-502` | B4 |
| 25 | `walign_norm`, `walign_post` | walign · sm75 | renormalise each head over the cropped `num_frames` and z-normalise over tokens (`walign_norm`, one block per head and item); median filter width 7 with reflect padding and mean over heads, rows packed per item (`walign_post`, one block per row and item); FP16 out. Two kernels because the first needs every token of a head and the second every head of a token | new on the device; M `align.rs:8-62` and CT2 `whisper.cc:386-401` as references | B4 |
| 26 | `wmel_frames` | wmel · sm75 | DevicePcm pages + window list → Hann-windowed frames `[B·3000, 400]` FP32, reflect-padded as the reference STFT | new; S `fbank_frame_window` | B3 |
| 27 | `wmel_power_mel_log` | wmel · sm75 | power of the DFT GEMM output, sparse mel rows, `log10(max(·, 1e-10))` | new; S `fbank_power`, `fbank_mel_sparse` | B3 |
| 28 | `wmel_range` | wmel · sm75 | per-window max over the valid frames, clamp to max − 8, `(x + 4) / 4`, zero-fill or silence-fill the padding per mode, FP16 `[B, n_mels, 3000]` | new; FW `feature_extractor.py:226-228` | B3 |
| 29 | `wattn_enc_flash_bf16`, `wquant_dequant_i8` | wattn · sm80, wquant · sm75 | BF16 attention; INT8 weight dequantisation | S `quant_dequant_i8`; cuda-oxide `mma_m16n8k16_f32_bf16` | J (conditional) |

The DFT is one FP32 `MatmulPlan` against a precomputed `[402, 400]` cosine/sine basis. If its
accuracy fails the tolerance in §3.2, LN-B3 falls back to an in-kernel FFT in two-term FP32
expansions, as speakrs' `fbankdft_fft_mel_accurate` does (`fbankdft.rs:142`).

### 2.5 Memory and cost model (planning numbers [E], replaced by LN-H's measurements)

| Item | turbo (4 decoder layers) | large-v3 (32 decoder layers) | Derivation |
|---|---|---|---|
| Weights, FP16 | 1.62 GB | 3.10 GB | params × 2 B [CR §5.5] |
| Cross K/V per window | 30.7 MB | 245.8 MB | layers × 2 × 1500 × 1280 × 2 B |
| Self-attention KV per row at 448 positions | 9.2 MB | 73.4 MB | layers × 2 × 448 × 1280 × 2 B |
| Encoder transients per window | ≈ 58 MB | ≈ 58 MB | QKV 11.5 + MLP 15.4 + im2col 11.5 + conv 7.7 + three hidden 11.5 |
| Capture buffer per replay row | 8.1 MB (6 heads) | 13.4 MB (10 heads) | 448 × heads × 1500 × 2 B; distil 26.9 MB (20 heads) |
| Bytes read per decode step, `G` groups | 133 + 210 + 31·G MB | 133 + 1,680 + 246·G MB | tied embedding + decoder weights + K/V once per group (WN-4) |
| Workspace at `G = 8`, `W = 5` | 0.25 + 0.37 + 0.46 ≈ 1.1 GB | — | K/V + KV rows + encoder |
| Workspace at `G = 4`, `W = 5` | — | 0.98 + 1.47 + 0.23 ≈ 2.7 GB | fits 12 GB beside the 3.1 GB weights, as [CR §5.5] |

Reading: the turbo decode step is bound by memory traffic, about 0.6 GB per step at `G = 8`, so
about 1 ms on the 3080 Ti's ~900 GB/s. A 100-token window batch then costs about 100 ms for 8
windows against about 70 ms **per window** for the encoder (2.3 TFLOP at 30–35 TFLOP/s
[WS §5]). For turbo the encoder GEMMs dominate, so tuned plans matter more than the attention
kernel. For large-v3 the decoder dominates, so the group-shared K/V read (WN-4) and the step
count are what matter. Encoder attention itself is under 0.2 TFLOP per window; the fused kernel
earns its place by not materialising 90 MB of scores per window.

### 2.6 Prerequisites from other waves (the coordinator must pull these forward)

| Needed | From | By | Why |
|---|---|---|---|
| `engine/` workspace, toolchain pin, Rust hooks (`scripts/engine-cargo-hook.sh`), with **`ot-whisper`, `ot-whisper-bench`, `ot-whisper-ptx-sm75` and `-sm80` added to the empty crates L1-A creates** ([W1 §2.1]), and its layering test taught that `ot-whisper` depends on no internal crate | L1-A, first commit | week 1 | LN-A and LN-C3 put code in `engine/crates/`. If L1-A has merged without them, LN-A's first commit adds the two runtime crates and LN-B1's scaffold adds the two tier crates: one lane per addition, so the member list is never raced |
| `engine/kernels/` workspace, `engine/xtask kernels build\|check`, `engine/docker/Dockerfile.kernel-builder`, the hook policy for stale PTX hashes | L1-G, first commit | week 2 | every LN-B lane. L1-G's "lessons of S11" are already known from speakrs and scriptrs; it should not wait for the S11 report |
| Parity schemas and scorers | L0-B, L0-C | week 1 | LN-A writes `ot-parity-hyp/v1` and reads `parity_thresholds.json` |
| `words.rs` over the `Alignment` type, and its golden fixtures `ot-engine-asr/tests/fixtures/fw_words/` ([W2 §2.4, §2.6]) | L2-B, or lifted from S11 if S11 lands first [W0 §6A] | week 5 | LN-C4 |
| DevicePcm arena | L1-G2 | week 6 | LN-C5 ("first consumer is `ot-whisper`") |
| GPU executor, VRAM governor, batchers, graph registry, `gate.checkpoint()` | L2-C | week 6 | LN-C5, LN-D |
| `FrontEnd` registry for device features | L2-M | week 7 | LN-C5 registers the Whisper log-mel in it |
| `AsrBackend`, `WhisperRuntime`, the window planner, prompt builder and tokenizer, the job service | L2-0, L2-B, L2-E | week 6 | LN-D; GN's G2 rows run through the engine |
| Engine model manifest (`engine/config/models.gen.json`) and the licence-aware catalog | L2-H, L2-L | week 8 | LN-D variants |

If L1-A or L1-G has not started when a WN lane needs it, that WN lane's first commit creates
only the paths it owns (`engine/crates/ot-whisper*`, `engine/kernels/ot-whisper-kernels/`) and
the coordinator reconciles at merge. N1–N3 do not need Waves 1–2 beyond these scaffolds (WN-10).

## 3. Parity and measurement protocol (shared by every lane)

### 3.1 Oracles and fixtures

| Oracle | Runs on | Produces | Used for |
|---|---|---|---|
| **O-synth-T**: `transformers` 5.10.4 FP32 on a synthetic Whisper (random weights, fixed seed, d = 128, 2 heads, 2 + 2 layers, 80 mels, 1500 positions, a 2,048-entry vocabulary with Whisper's special-token layout including the 1,501 timestamp tokens; about 5 MB in FP32) | CPU | every stage's activations for one input, the encoder output for three more, greedy tokens and token timestamps for 8 inputs | CI: the host reference model against `transformers`, layer by layer |
| **O-synth-C**: the same model converted with `ct2-transformers-converter`, CTranslate2 4.8.4 FP32 | CPU | `generate` at greedy, beam 2/5/8, patience 1 and 2, repetition penalty, hotwords prompt, timestamp mode; `align` pairs and token probabilities; 8 inputs × 25 option sets = 200 cases (tokens and scores only) | CI: beam search, logit rules and alignment semantics against the baseline's own engine |
| **O-real-T**: `transformers` 5.10.4 FP16 on turbo, large-v3, distil-large-v3.5, small | GPU (coordinator) | features, every encoder layer input, encoder output, greedy tokens, token timestamps (mimizuku's `hf_reference.py` shape) for the oracle windows | stage parity and the token-identity gate |
| **O-real-F**: faster-whisper 1.2.1 on CT2 4.8.4, FP16 | GPU (coordinator) | the VAD windows, per-window tokens, scores, no-speech probability, words; greedy and beam 5; with and without hotwords | pipeline parity (WER, word timing, throughput), the baseline numbers |

Fixture sets:

- **O20**: S11's 20 AMI-dev windows plus `clip30.wav` [WS §8].
- **O200**: O20 + 100 more AMI-dev windows + every window of `karpathy_10m.wav` + 40 windows
  from the S9 multilingual LID set [W0 §6.2, §8.4]. The window list is committed as a manifest with
  audio sha256 and sample offsets.
- **AMI test-16** (Mix-Headset, 16 meetings, about 9 h) and **Karpathy** (66 min, 14,758
  hand-labelled words; and the 10-minute clip, 2,282 words) [WS §8].
- **Ladder** files [W0 §0.6] for RTF and host RSS.
- **Quiet set**: 20 windows of silence, music and noise cut from the corpus, for the fallback
  row.

Where things live: synthetic fixtures are committed under `engine/crates/ot-whisper/tests/fixtures/`
(about 10 MB in total). Real-model oracle outputs are large; they go to the main checkout's
git-ignored `benchmark/results/v080/wn/oracle/` with a committed sha256 manifest
(`docs/benchmark-results/v080/wn/oracle.sha256`). Torch is never installed in a lane: the
coordinator runs the oracle scripts once (step A-1 in §5.1) in a throwaway venv or the existing
backend image.

### 3.2 Metrics and gates

`fw` = faster-whisper on the same windows, same decode options, measured in the same leg.
"Baseline" = the Wave 0 v0.7.0 baseline through the app. All timed rows are on **GPU 1**.

| Metric | Definition | N1 (greedy, fixed batch) | N2 (beam 5, lane) | GN |
|---|---|---|---|---|
| Kernel parity | device output against the host reference per kernel, on random and adversarial inputs | every kernel inside its recorded tolerance (below) | same, new kernels | same |
| Stage parity | relative L2 and max-abs per stage against O-real-T (features, each encoder layer, encoder output) | reported; encoder output rel-L2 ≤ the `.cu` oracle's value × 2 | same | same |
| **Token identity, `transformers`** | share of windows whose whole token sequence equals O-real-T FP16 greedy; and pooled token edit rate | O20: ≥ 95% of windows, every difference explained as an FP16 tie [WS §8] | O200: ≥ 95% of windows and token edit rate ≤ 0.5% | same as N2, on turbo, large-v3, distil, small |
| Token identity, faster-whisper | same, against O-real-F at greedy and at beam 5 | recorded | recorded; **floor = the N1 value − 2 pp** | not below the floor |
| Search semantics | sequences and scores against O-synth-C | — | 100% of sequences equal at greedy; ≥ 99% at beam with scores within 1e-4; every difference explained as a tie | same |
| **WER, AMI test-16** | pooled, Wave 0 normaliser | ≤ fw + 0.3 pp (greedy) | ≤ fw + 0.3 pp (beam 5) | ≤ fw + 0.3 pp and ≤ baseline + 0.3 pp (G2) |
| **WER, Karpathy** | full file | ≤ fw + 0.3 pp | ≤ fw + 0.3 pp | same |
| **Word start error** | median and p90 of \|Δstart\| against hand labels, Karpathy 10-minute clip; also Karpathy full and AMI NXT | median ≤ fw + 10 ms; p90 ≤ fw + 20 ms | same | same; and median ≤ baseline + 10 ms, share within 200 ms ≥ baseline − 1 pp (G2) |
| **Word end error** | median \|Δend\|, Karpathy 10-minute clip and AMI test-16 | ≤ fw + 10 ms | same | same |
| Alignment on identical tokens | faster-whisper's tokens fed to our replay and word module; per-word start and end against faster-whisper's words | — | ≥ 95% of words within one 20 ms frame; median difference 0 | same |
| **RTF and throughput against batch size** | audio seconds ÷ wall seconds, model loaded, whole files; `G` ∈ {1, 2, 4, 8, 16} (32 for turbo greedy), greedy and beam 5; curve and knee recorded | at B = 8 greedy: turbo ≥ 1.0× fw (stretch 1.5×); large-v3 ≥ 0.9× | at 8 windows beam 5: turbo ≥ 1.0× fw; large-v3 ≥ 0.9× | same; solo RTF ≥ baseline; aggregate throughput at the best stable concurrency ≥ 2× baseline (G2) |
| **VRAM** | NVML process memory and the governor's own accounting, weights and workspace split, at each batch size | turbo ≤ 1.62 + 1.0 GB at B = 8 | turbo ≤ 1.62 + 1.2 GB at 8 windows beam 5; large-v3 fits 12 GB at 4 windows | inside the profile budget; back at the floor after 50 load/evict cycles |
| Determinism | same tokens for a window at `G = 1` and `G = 8`; and run to run | ≥ 99% of windows; run to run 100% | same, also across refill orders | same |
| Fallback row | WER with fallback on against off; hallucinated words on the quiet set; throughput cost | — | — | WER not worse; quiet-set words not more; cost recorded (DN-4 decides the default) |
| Transfers | H2D and D2H bytes per audio hour; pageable copies | recorded | recorded | H2D ≤ 121 MB; D2H ≤ 80 MB; pageable 0 [MP §3.11.1] |
| Live cap | longest launch group while a live session is open | — | recorded | ≤ the S6 cap (40 ms provisional) for both the encoder segments and the decode step group |

**Kernel tolerances.** Each kernel's tolerance is recorded in
`engine/crates/ot-whisper/tests/kernel_tolerances.toml` at the first kernel leg: the measured
agreement of the reference implementation with the oracle, times two. It is never loosened
without a written reason in the file. Provisional classes [E]: *exact* (im2col, pack, embed,
KV write, advance, argmax, beam apply, token gather: bit-equal); *one rounding* (GELU, add,
positions: at most 1 FP16 ulp on at most 0.01% of elements; GELU is checked over **all 65,536
FP16 inputs**); *accumulation order* (layer norms, decoder attention, GEMV, log-softmax: at
most 2 FP16 ulp); *fused* (encoder attention: relative L2 ≤ 2e-3 against the FP32 reference);
*front end* (log-mel: max-abs ≤ 1e-3 in the normalised domain against the FP64 reference).

**Scaled excess (K-1, 2026-12-05; revised after review).** The *accumulation order* class
judges each element against the magnitude of the terms it sums, computed per element from the
f64 reference (`reference::scale`): `Σ|x·w| + |b|` for a GEMV, `Σⱼ pⱼ|vⱼ|` for attention,
`(|x − μ| + |μ|)·rstd·|w| + |b|` for a layer norm (the `|μ|` term carries the mean's own
rounding into every output of a row far from zero). The measured figure is the *scaled excess*
(`parity::scaled_excess`): the error beyond one FP16 step of the expected value (the final
rounding's own flip), over that scale. Its limit is the comparison's `γ` in Higham's bound
(*Accuracy and Stability of Numerical Algorithms*, 2nd ed., §3.1: \|fl(xᵀy) − xᵀy\| ≤
γₙ\|x\|ᵀ\|y\|); the pass rule \|a − e\| ≤ ulp(e) + γ·scale has the shape of CUTLASS's
`relatively_equal` with a `nonzero_floor` and of `torch.testing.assert_close`'s `atol + rtol·|e|`,
with the absolute part tied to each element's own terms instead of a constant. The plain
`max_ulp = 2` of the first leg was mis-specified for a reduction: an output that cancels to near
zero carries its terms' absolute error, and its own fine FP16 steps counted that error in the
hundreds. A first revision scaled by the RMS of a row or head; review rejected it, because the
RMS stands in for each element's terms only on uniform synthetic data (one layer-norm channel of
weight 300 raises a row's RMS about fivefold and loosens every other channel by as much), and
because a check that forgives near-zero elements lets small systematic defects through.

The class therefore bounds three figures, each from the K-1 rows × 2: the scaled excess, the
relative L2 error and the share of differing elements. The class limits are the largest of the
class (γ 9e-5, relative L2 1.1e-4, 3.6% differing, all from the attention kernels); every
kernel sets its own, tighter, in `tests/kernel_tolerances.toml`:

| Kernel | K-1 rel L2 (worst row) | K-1 differing (worst row) | γ, host emulation | Limits: γ / rel L2 / differing |
|---|---|---|---|---|
| `wenc_layernorm` | 9.39e-6 | 1,130 / 1.92M | 2.37e-8 | 5e-8 / 1.9e-5 / 1.2e-3 |
| `wenc_add_layernorm` | 9.03e-6 | 1,126 / 1.92M | 2.53e-8 | 5.1e-8 / 1.9e-5 / 1.2e-3 |
| `wdec_self_attn` | 9.26e-6 | 62 / 19,200 | 4.50e-5 | 9e-5 / 1.9e-5 / 6.5e-3 |
| `wdec_cross_combine` | 5.19e-5 | 68 / 3,840 | 2.97e-5 | 6e-5 / 1.1e-4 / 3.6e-2 |
| `wdec_gemv_1` / `_2` / `_4` / `_8` | 2.60e-7 / 1.28e-7 / 2.70e-6 / 1.49e-5 | 3/5,120; 4/2,560; 8/12,297; 13/7,680 | 3.70e-9 (family) | 7.5e-9 and 2 × each row's figures |
| `wdec_cross_pv` | 4.24e-10 | 4 / 2.7M | judged at \|e\| | `max_ulp = 2`, 8.5e-10, 3e-6 |
| `walign_post`, `wsearch_token_prob` | 0 | 0 | judged at \|e\| | `max_ulp = 2`, class rel L2 and differing |

K-1 recorded no scaled excess, since the metric did not exist then: the γ limits are twice the
host emulation's, which matches the device bit for bit on the GEMVs and to the ulp on cross
attention and the layer norms (self attention differs only in which probabilities flip, the
device's `expf` being libdevice's). The next kernel leg prints the device's γ per row; a limit
below twice that is raised to it, with the row in the file. Softmax probabilities (`wdec_cross_pv`,
`walign_post`, `wsearch_token_prob`) are sums of positive terms with no cancellation, so each is
its own scale and the plain `max_ulp = 2` stays: a leak onto an exactly zero probability has
nothing to scale it and fails.

Planted defects in `tests/kernel_numerics` must exceed a limit by at least twice. On the
offset-60 layer norm: the unbiased variance (869×), epsilon 1e-3 (24×), rounding toward zero
(416×), 2⁻¹¹ added to every output (5.8e6×), FP16 subnormals flushed to zero (366×), the weights
of each pair swapped; with one channel of weight 300, the flush (366×) and the bias still fail.
In the decoder: the history table ignored (45,313×), position 0 skipped (7,432×), the last
partial cross chunk dropped (1,056×), the group index taken for its K/V slot (12,286×), and one
GEMV input at the first percentile of \|x\| (0.0094) dropped from every output (96,762×).

The eight K-1 rows on the old plain metric, with what the emulation finds:

| Row | K-1 device, plain | Host emulation, plain | Emulation γ | Worst element (emulation) | Cause |
|---|---|---|---|---|---|
| `wenc_layernorm` offset 60 | 8 ulp, 1,130 differ | 8, 1,142 | 2.37e-8 | 6.49e-5 | the mean in one FP32 word: ulp(60) = 3.8e-6, so \|δmean\| ≤ 1.9e-6, times rstd·w |
| `wenc_add_layernorm` offset 60 | 7, 1,126 | 8, 1,109 | 2.53e-8 | −1.17e-4 | same |
| `wdec_self_attn` W = 1 / 5 / 8 | 1 / 14 / 222 | 3 / 14 / 86 | 9.2e-7 / 4.5e-5 / 4.9e-6 | W = 8: 5.94e-5 at row 8, position 341, head 8, Σp\|v\| = 1.03 | one FP16 probability (or score) rounded the other way, both sides rounding at the same point |
| `wdec_cross_combine` W = 1 / 5 / 8 | 50 / 167 / 49 | 50 / 167 / 49 | 1.3e-5 / 1.7e-5 / 3.0e-5 | W = 5: −2.29e-5, Σp\|v\| ≈ 1 | same, over 1,500 frames |
| `wdec_gemv_2` [1280, 5120] | 5, 4 differ | 5, 4 (bit for bit) | 3.7e-9 | 4.59e-5, Σ\|xw\| ≈ 64 | FP32 accumulation order over 5,120 terms |

The layer norm is the formulation of mimizuku (`ln_row`, two passes) and of the baselines; the
emulation with the f64 mean rounded once to FP32 — the floor for any statistic held in one FP32
word, two-pass or PyTorch's Welford (`aten/src/ATen/native/cuda/layer_norm_kernel.cu`) — gives
the same 8 ulp, so the formulation is not the cause (the kernel's FP32 row sums of these FP16
values are exact, and its mean is that rounded mean). A corrected two-pass mean
(Chan, Golub and LeVeque 1983, adding Σ(x − mean)/n back) would take the plain figure to 1 ulp
at one extra block reduction; it is not adopted, because it changes nothing at the row's FP16
resolution and would depart from the baselines' arithmetic. The
decoder rows round at the reference's points (scores, probabilities, output; the split-K
partials stay FP32 to the one rounding in `wdec_cross_combine`) and use its softmax (max
subtraction, `exp`, divide); no indexing fault: a history table ignored, position 0 skipped, a
group's K/V slot mixed up and a partial chunk dropped are each planted and each fails.

**Thresholds have one home.** LN-A adds the rows above to
`docs/benchmark-corpus/parity_thresholds.json` under the key prefix `wn.` (family `whisper`),
read by `scripts/parity_gate.py`.

### 3.3 Who runs what

| Tier | What | Where | Who |
|---|---|---|---|
| P0 | unit tests, host reference against the committed synthetic oracles, hooks | CPU | every lane, on its own files |
| P1 | kernel parity (`ot-whisper-bench kernels`) | GPU, minutes | coordinator, **kernel leg** |
| P2 | stage parity and token identity (`stages`) | GPU, minutes | coordinator, kernel leg |
| P3 | pipeline scoring (`transcribe` → L0-B scorers → `parity_gate.py`) | GPU 1, hours | coordinator, **pipeline leg** |
| P4 | sweeps: RTF, throughput, VRAM, determinism | GPU 1 exclusive, hours | coordinator, pipeline leg |
| P5 | the G2 Whisper rows through the engine | `--fresh` stack on GPU 1 | coordinator, in the current wave sweep and at GN |

A WN lane's unit tests and hooks ride whichever wave sweep is current [MP §8.1]. Kernel and
pipeline legs are **measurement sessions**, like M0-N and M5, not test sweeps.

### 3.4 Legs and commands

```bash
# Kernel leg (K-n): build artifacts, then P1 + P2. GPU 1, or GPU 2 when nvidia-smi shows it idle.
# Never GPU 0. Runs from the release worktree after the lanes' branches are merged.
scripts/wn_oracle/run-kernel-leg.sh --gpu 1 --models turbo,large-v3 \
    --out docs/benchmark-results/v080/wn/K-<n>.json
#   1. in the engine/docker/Dockerfile.kernel-builder container: cargo xtask kernels build --project whisper
#      (PTX with the pinned cuda-oxide rev and nightly, cubins with the pinned ptxas), then check
#   2. cargo run --release -p ot-whisper-bench -- kernels --all --report <out>
#   3. cargo run --release -p ot-whisper-bench -- stages --model <dir> --oracle <dir> --set O200

# Pipeline leg (P-n): P3 + P4 on GPU 1 with nothing else on the card ([W0 §8.1] preconditions).
scripts/wn_oracle/run-pipeline-leg.sh --gpu 1 --models turbo,large-v3 --beam 1,5 \
    --sets ami-test16,karpathy,karpathy-10m,ladder --out docs/benchmark-results/v080/wn/P-<n>/
#   per model and beam: faster-whisper baseline on the dumped windows (once per leg), then
#   ot-whisper-bench transcribe --windows <fw_windows.json> --out hyp/  (ot-parity-hyp/v1)
#   scripts/score_asr_parity.py --hyp hyp/ --ref <refs> --out scores.json
#   scripts/parity_gate.py --scores scores.json --thresholds docs/benchmark-corpus/parity_thresholds.json \
#       --family whisper --report gate.md
#   ot-whisper-bench sweep --groups 1,2,4,8,16 --beam 1,5 --report sweep.json   (RTF, VRAM)
#   ot-whisper-bench determinism --groups 1,8 --set O200
```

- The coordinator commits the rebuilt PTX and cubins once per leg
  (`build(kernels): regenerate the Whisper kernel artifacts`). Lanes never commit artifacts.
- Reds from a leg go back to **one** lane as code work, with the leg's JSON attached.
- Cadence the timeline assumes: **three kernel legs a week** from week 2, and one pipeline leg at
  each of N1, N2, N3 and GN. A kernel leg is under 30 minutes of GPU time.
- Every wait in a leg script is bounded; the scripts refuse GPU 0 through L0-A's guard.

### 3.5 Results layout

```
docs/benchmark-results/v080/wn/
  README.md            citations (AMI CC BY 4.0), protocol, hardware, commits
  K-<n>.json           kernel and stage parity per leg
  P-<n>/{gate.md,scores.json,sweep.json,determinism.json}
  GN.md                the gate table with every row of §3.2, pass or fail
  oracle.sha256        manifest of the large oracle outputs kept outside git
```

### 3.6 Which lane owns which row

Every lane's "pending legs" are rows of §3.2. A lane is not done until its rows are green in a
leg, whatever its unit tests say.

| Lane | Rows of §3.2 it must turn green |
|---|---|
| LN-A | None of its own. It makes every row measurable: the oracles, the thresholds, the leg scripts |
| LN-B1 | Kernel parity (wenc, wattn); stage parity of every encoder layer and the encoder output against `transformers` |
| LN-B2 | Kernel parity (wdec); token identity against `transformers` FP16 greedy on O20, through LN-C1 |
| LN-B3 | Kernel parity (wmel); WER on AMI test-16 and Karpathy and the word start/end errors unchanged between host and device log-mel; H2D |
| LN-B4 | Kernel parity (wsearch, walign); search semantics against CTranslate2 on the GPU |
| LN-C1 | The whole N1 column: token identity (`transformers`, O20), WER on AMI test-16 and Karpathy against faster-whisper (greedy), word start and end error, RTF and throughput at batch 1–16, VRAM for turbo at B = 8, determinism at B = 1 and 8 |
| LN-C2 | Determinism across `G` and across refill orders; throughput against `G` at beam 5; VRAM at 8 windows beam 5; the live-cap row |
| LN-C3 | Search semantics (CPU); token identity against faster-whisper at beam 5 (recorded, then the floor); WER at beam 5 on AMI test-16 and Karpathy |
| LN-C4 | Alignment on identical tokens; word start error (median, p90) and word end error on Karpathy and AMI; D2H |
| LN-C5 | Transfers (H2D, D2H, pageable); VRAM back at the floor after 50 cycles; run-to-run determinism |
| LN-D | The G2 Whisper rows through the engine: WER and word timing against the Wave 0 baseline, solo RTF, aggregate throughput ≥ 2×; token identity for each catalog variant |
| LN-H | The RTF and throughput curves against batch size with their knees; the VRAM table per batch size; the 1.5× stretch |
| LN-K | Token identity with the tier forced to sm75 |
| LN-E | The GN rows stay green after the flip; image size and cold start |
| LN-J | WER ≤ FP16 + 0.2 pp, word timing ≤ FP16 + 10 ms, VRAM saved, on AMI test-16 and Karpathy |
| LN-U | None |

## 4. Milestones after the S11 spike

Dates are targets from T0 = 2026-12-05. §9 gives the committed dates and what moves them.

| Milestone | Target | What exists | Exit criteria (all must hold) |
|---|---|---|---|
| **N0** S11 verdict (input, [W0 §6A]) | 2026-12-31 | The spike crate, `spikes/S11.md`, the faster-whisper greedy baseline on the dumped windows | A go or no-go with numbers. **Either way this plan continues** (D14). A no-go redirects effort as in §4.1 |
| **N1** Production kernels at spike parity | 2027-01-09 | `ot-whisper-kernels` (wenc, wattn, wdec, the greedy part of wsearch) in cuda-oxide with sm75/sm80 tier crates and sm_86 cubins; `ot-whisper` with export, loader, encoder graphs, K/V slots, greedy decode on a step graph, LID, inline capture, host DTW and the word module; `ot-whisper-bench` | (1) every kernel inside its tolerance in a kernel leg; (2) the N1 column of §3.2 on turbo and large-v3 in pipeline leg P-1; (3) `cudakit-build check` green in CI with no GPU; (4) S11's throughput reproduced within 3% and its WER within 0.1 pp; (5) the GELU choice (LN-B1) recorded; (6) `tools/engine-spikes/whisper-native/` and any `.cu` oracle deleted in the same merge, with mimizuku's NOTICE kept beside the port |
| **N2** Serving decode, selectable in the engine | 2027-01-30 | The `G × W` lane with refill and the gate, device beam search, prompts and hotwords, the replay alignment, the sm_75 fallback path, `models.<id>.backend = "native"` | (1) the N2 column of §3.2 in P-2 (beam 5, 8 windows); (2) the search-semantics row against O-synth-C; (3) two jobs of different lengths interleave in one lane and each gets ordered results; (4) cancel reaches CANCELLED within 2 s; (5) the same job routes to native or ct2 by config only; (6) no launch group starts while the gate is closed (unit) |
| **N3** Device-resident input, variants, fallback, tuning | 2027-02-06 | Log-mel on the device from DevicePcm; governor leases; persisted algorithms; distil, small, base, tiny and CrisperWhisper manifests; temperature fallback; the tuned `rtx3080ti-12g` values | (1) H2D ≤ 121 MB and feature uploads = 0 per audio hour, standalone and through the engine; (2) token identity on O200 for distil-large-v3.5 and small; CrisperWhisper loads with its own heads and its row is recorded with no bound; (3) the fallback row; (4) run-to-run determinism 100% with persisted algorithms; (5) the VRAM rows, and the floor after 50 load/evict cycles; (6) the live-cap row; (7) `tuning.md` and the profile diff reviewed |
| **GN** the gate | 2027-02-12 | Everything above merged in `release/v0.8.0` | `docs/benchmark-results/v080/wn/GN.md`: every GN-column row of §3.2 passes on turbo and large-v3, **and** every G2 Whisper row [MP §8.2] passes through the engine on the `--fresh` stack against the Wave 0 baseline. DN-4 answered |
| **N5** Bridge retired, hand-over open | GN + 1 week | The driver-only image is the only GPU image | §7 steps 1–7 done; LN-U's proposals opened with owner approval; the LN-J decision recorded |

### 4.1 If S11 reports a no-go

| No-go cause [W0 §6A] | What changes here |
|---|---|
| Token parity fails for unexplained reasons | LN-B1/B2 kernel legs run the **FP32 oracle mode** first (FP32 operands, no FP16 rounding) against O-real-T FP32, to separate logic errors from rounding. The `.cu` build on the same inputs is the bisecting tool. N1 moves by one to two weeks |
| Throughput below 0.8× faster-whisper | LN-H items 1–3 (§5.12) move before N1's exit: persisted tuned plans, fused against unfused attention, GEMV against plans. The cost model in §2.5 says where to look first: encoder GEMMs for turbo, the decode step for large-v3 |
| Median word Δstart more than 20 ms worse | The likely cause is capture at decode time with a different prompt than CT2's align pass (F14). LN-C4's replay (WN-7) moves before N1 and the "alignment on identical tokens" row is the test |

## 5. Lane briefs

### 5.0 Rules for every WN lane

1. **Worktree, branch, target dir.** `git worktree add .claude/worktrees/<lane> -b
   v080/<lane>-<slug> release/v0.8.0`; `CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/<lane>`.
   Remove both when the lane merges.
2. **Light checks only.** CPU unit tests for the touched crates, new tests watched failing
   first, and hooks on touched files (`scripts/safe-precommit.sh run --files <paths>`; the Rust
   arms run through L1-A's `scripts/engine-cargo-hook.sh`). New dependencies are exact versions
   in `engine/Cargo.toml` `[workspace.dependencies]` ([W1 §0]). **No
   GPU, no container, no stack, no `cargo oxide build`.** Kernel sources are type-checked with
   the pinned nightly only if L1-G put it on the host. What needs a GPU is listed as "pending
   leg" and goes to the coordinator (§3.4).
3. **Docs before code.** Read the pages the brief lists for the pinned versions and cite them in
   a `Docs:` commit trailer. Custom code is justified against the library it does not use.
4. **Commits.** One per concern, conventional, ONE scope (`kernels`, `engine`, `bench`,
   `parity`). Never `--no-verify`. Lanes never commit PTX or cubins.
5. **Every kernel lands with three things:** a host reference in `ot-whisper/src/reference/`, a
   parity test that the kernel leg runs, and a caller. No kernel merges without a caller.
6. **Licence.** Files in `ot-whisper-kernels` and the tier crates carry
   `// SPDX-License-Identifier: Apache-2.0`. A ported kernel names its source in its doc
   comment. `engine/kernels/ot-whisper-kernels/NOTICE` reproduces mimizuku's NOTICE (which itself
   credits `transformers` and `openai/whisper`) and adds faster-whisper and CTranslate2 (MIT)
   for the logic ported from them.
7. **Rust rules** [MP §13]: no `unwrap` outside tests; `unsafe` only in the launcher files and the
   graph captures with `// SAFETY:`; bounded queues; no blocking call on an async worker.
8. **Report.** A lane ends with: commits, the pending-leg rows, and its cleanup line.

**Lane device state** (the contract between LN-B2, LN-B4, LN-C1 and LN-C2; `R = G × W` rows,
`T = max_target_positions` (448), `A` = replay rows):

| Buffer | Shape and type | Written by | Read by |
|---|---|---|---|
| `tok` | `[R][T]` i32 | admission (prompt), `wsearch_argmax` / `_beam_apply` / `_sample` | `wdec_embed`, `wsearch_token_prob`, host check |
| `pos`, `plen` | `[R]` i32 | admission, `wdec_advance` | every step kernel |
| `flags` | `[R]` u32: active, done, capture, timestamps, forced | admission, search kernels | every step kernel |
| `xslot` | `[G]` i32 | admission | cross-attention |
| `hist` | `[R][T]` i32 | `wdec_kv_write` (own row at `pos`), `wsearch_beam_apply` | `wdec_self_attn`, token walks |
| `kc`, `vc` | `[layers][R][T][d]` FP16 | `wdec_kv_write` | `wdec_self_attn` |
| `xkv` | `[slots][layers][2][heads][1500][64]` FP16 | `wenc_xkv_pack` | cross-attention |
| `score`, `len`, `nsp` | `[R]` f32, i32, f32 | search kernels, `wsearch_rules` | host check |
| `fin_score`, `fin_len`, `fin_hist` | `[G][F]`, `[G][F]`, `[G][F][T]`; `F = C + W − 1`, `C = round(W × patience)`; `fin_len = −1` marks an empty slot | `wsearch_beam_apply` | host check |
| `ctl` | `[G]` × 16 u32: width, temperature, repetition penalty, seed (2 words), step limit, length penalty, `C`, `num_hypotheses`, sot index, max initial timestamp, window, mode (beam, greedy, sample) | admission | `wsearch_*` |
| `gstate` | `[G]` × 8 u32: finished count, top-beam-finished, stored, status (running, done), phase (prompt, generating) | admission (zeroed), search kernels | search kernels, host check |
| `align`, `tprob` | `[A][T][heads][1500]` FP16, `[A][T]` f32 | `wdec_cross_pv`, `wsearch_token_prob` | `walign_post`, host |

Every buffer row starts on a 16-byte boundary (F7).

LN-C2 fixed these details on 2026-12-05 (the words are `ot_whisper::lane::state::{ctl, gstate}`;
the host reference of the search on these arrays is `ot-whisper/src/lane/host/search.rs`, built on
LN-C3's `beam_step` and `RowRule::decide`):

- A group's prompt is fed to its **first row only**; at the step that reads the prompt's last
  token, every row the group uses takes its first choice from that row's logits, and the other
  rows' `hist` point at the first row for the prompt positions.
- Up to `W` hypotheses finish in the step whose count reaches `C`, so the store holds
  `F = C + W − 1`. With a length penalty of 0 a window ends only on its top beam and more can
  finish: the lowest raw score (the latest among equals) then gives way to a better one, which
  keeps exactly what an unbounded list would return.
- A finished hypothesis is a snapshot of its parent's history row; one that ends only at the step
  limit also writes its last token at `(row0 + slot, pos + 1)`.

**Lane overview:**

| Lane | Parent in [MP] | Scope | Depends on | Earliest start | Agent | Days [E] |
|---|---|---|---|---|---|---|
| LN-A | (new) | Oracles, fixtures, comparison helpers, leg runners, thresholds | L0-B, L0-C, L1-A scaffold | now | sonnet / high | 4 |
| LN-B1 | LN-B | Kernel crate scaffold, GELU, encoder kernels, fused attention | L1-G scaffold | week 2 | opus / high | 7 |
| LN-B2 | LN-B | Decoder step kernels, history-indexed KV, group cross-attention | LN-B1 commit 1 | week 3 | opus / high | 7 |
| LN-B3 | LN-B | Device log-mel | LN-B1 commit 1 | week 3 | opus / high | 4 |
| LN-B4 | LN-B | Logit rules, beam search, sampling, alignment post-processing | LN-B1 commit 1, LN-C3 commit 2 | week 3 | opus / high | 7 |
| LN-C1 | LN-C | Export, loader, encoder graphs, K/V, greedy step graph, LID, bench | LN-A, LN-B1 commit 1 | week 2 | opus / high | 6 |
| LN-C2 | LN-C | Decode lane with refill, groups, graphs per span, gate, pipeline | LN-C1, LN-B2, LN-B4, LN-C3 | week 5 | opus / high | 7 |
| LN-C3 | LN-C | Search semantics reference, decode options, quality rules, fallback, segments | LN-A | now | opus / high | 5 |
| LN-C4 | LN-C | Replay alignment, DTW, adapter to the shared word module | LN-C1, LN-B4, `words.rs` | week 5 | opus / high | 5 |
| LN-C5 | LN-C | DevicePcm input, governor leases, persisted tuning, metrics | LN-B3, L1-G2, L2-C, L1-K | week 6 | opus / high | 5 |
| LN-D | LN-D | `AsrBackend` and `WhisperRuntime`, config, manifest variants, weight export at provisioning, LID routing | LN-C2, LN-C4, L2-B, L2-C, L2-H, L2-L | week 6 | sonnet / high | 5 |
| LN-H | (new) | sm_86 tuning, sweeps, profile values | N1 | week 5 | opus / high | 5 |
| LN-K | LN-B (deferred part) | sm_75 tier with unfused attention | LN-B1, LN-C1 | week 5 | opus / high | 3 |
| LN-E | LN-E | Bridge retirement from the GPU path | GN, LN-K, DN-3 | GN | sonnet / medium | 2 |
| LN-U | (new) | Upstream proposals and hand-over | N1 (proposals), GN (code) | week 2 | opus / medium | 3 |
| LN-J | (new, conditional) | BF16 and INT8 | N3, its justification gate | after N3 | opus / high | 6 |

Total about 81 lane-days against [WS §5]'s 60–70. The difference is the scope the survey did
not count: the harness, the device log-mel, the sm_75 tier and the hand-over.

### 5.1 LN-A: oracles, fixtures and the parity harness

- **Why.** Every other lane is judged against an oracle, and lanes may not install torch or run
  a GPU. The oracle outputs must exist as committed fixtures before the first kernel is written.
- **Read first (cite):** mimizuku `scripts/hf_reference.py` and `src/dev.rs` (what is saved per
  stage; relative L2 and max-abs); [W0 §3.0] schemas and `scripts/parity/`; faster-whisper
  `transcribe.py:254-620` and `vad.py` (how the batched pipeline builds windows and
  `chunks_metadata`); the `transformers` Whisper docs (`generate(return_token_timestamps=True)`,
  `WhisperFeatureExtractor`, `WhisperConfig`); the CTranslate2 docs for
  `ctranslate2.models.Whisper.generate` / `align` and `ct2-transformers-converter`; the uv docs
  on inline script metadata (PEP 723).
- **Builds:**
  - `scripts/wn_oracle/gen_synth_model.py`: the seeded synthetic Whisper of §3.1, saved as
    safetensors with `config.json`, `generation_config.json` (two alignment heads) and a
    tokenizer file.
  - `scripts/wn_oracle/oracle_synth_transformers.py`, `oracle_synth_ct2.py`,
    `oracle_real_transformers.py`, `oracle_real_faster_whisper.py`. Each carries its pins inline
    (F17), imports torch lazily so `--help` works anywhere, and writes safetensors or JSON with a
    sha256 manifest. `oracle_real_faster_whisper.py` also dumps the VAD windows both engines
    decode.
  - `scripts/wn_oracle/run-kernel-leg.sh`, `run-pipeline-leg.sh` (§3.4): `--help`, `--dry-run`,
    `--gpu`, GPU 0 refused through L0-A's guard, every wait bounded.
  - `engine/crates/ot-whisper/src/parity.rs`: FP16 ulp distance, relative L2, max-abs, token
    edit rate, the tolerance-file loader, a deterministic JSON report, and the
    `ot-parity-hyp/v1` writer.
  - `docs/benchmark-corpus/wn_oracle_windows.json` (O20, O200), the `wn.` rows of
    `parity_thresholds.json`, `docs/benchmark-results/v080/wn/README.md`.
- **Tests (red first):**
  - Rust `tests/parity_metrics.rs`: a planted 1-ulp difference fails the *exact* class and passes
    *one rounding*; token edit rate on known pairs; byte-identical report on two runs.
  - `backend/tests/unit/test_wn_oracle_scripts.py`: the inline pins equal
    `backend/requirements-ci.txt` (fails when the baseline moves without the oracles);
    `--help` runs without torch; the windows manifest validates; the leg scripts refuse GPU 0.
- **Coordinator step A-1 (after merge):** run the two synthetic oracles on CPU and commit the
  fixtures; run the two real-model oracles on GPU 1 in M0-N's window and store them outside git
  with the manifest.
- **Commands:**
  ```bash
  /mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_wn_oracle_scripts.py
  cargo test --locked --manifest-path engine/Cargo.toml -p ot-whisper --test parity_metrics
  scripts/wn_oracle/run-kernel-leg.sh --help && scripts/wn_oracle/run-pipeline-leg.sh --dry-run --gpu 1
  ```
- **Commits:** `feat(parity): add the native Whisper oracle scripts` · `feat(parity): add
  tolerance and comparison helpers for ot-whisper` · `feat(parity): add the WN leg runners and
  thresholds`.
- **Acceptance:** both red tests watched failing; `parity_gate.py --family whisper` reads the
  `wn.` keys on a fixture score file; A-1's fixtures committed.
- **Agent:** sonnet / high.

### 5.2 LN-B1: kernel crate, exact GELU, encoder kernels, fused attention

- **Why.** The critical path starts here. The encoder is most of turbo's time (§2.5), and the
  first cuda-oxide translation settles the toolchain questions for every later kernel.
- **Read first (cite):** cudakit `docs/guide.md` §3 and "Kernel toolchain", `docs/design.md`
  "Kernel areas and PTX tier crates"; scriptrs `crates/scriptrs-cuda-kernels/{Cargo.toml,
  rust-toolchain.toml,src/lib.rs,src/attention.rs,src/encoder.rs:77-260}`, `justfile:116-134`,
  `src/cuda/kernels.rs:55-100`; speakrs `crates/speakrs-cuda-kernels/Cargo.toml` (tier
  features); mimizuku `kernels/whisper.cu:1-302`, `src/model.rs:545-625`; the cuda-oxide book
  (`appendix/supported-features.md`, `compiler/lowering-pipeline.md` on libdevice) and
  `cuda-device/src/{wmma,async_copy,shared}.rs`; PyTorch docs for `nn.GELU` and
  `scaled_dot_product_attention`.
- **Builds, in this commit order:**
  1. **Scaffold** (merged the same day, so LN-B2..B4 branch from it): crate
     `ot-whisper-kernels` with one feature per area and `tier-sm80`; `common.rs` with the FP16
     helpers and block reductions (M `whisper.cu:17-47`); the `WHISPER` `Project` const in
     `engine/xtask` with every pin written out in full (cuda-oxide rev `918bbde…`,
     `nightly-2026-08-28`, L1-G's ptxas string, cubin arches `[75, 80, 86, 89, 90, 120]`); tier
     crate skeletons; NOTICE; `ot-whisper/src/kernels.rs` with the `KernelArea` enum (`wattn`
     declared as `AreaPtx::EMPTY.with(PtxTier::Sm80, …)`, as scriptrs does); and
     `entry_points.txt`.
  2. **Exact-erf GELU.** Try in this order and keep the first that passes the 65,536-input test
     in a kernel leg: (a) `__nv_erff` through libdevice, in its **own area** because libdevice
     moves an area from `llc` to the NVVM path (F9); (b) a device port of `erff` from the `libm`
     crate (MIT OR Apache-2.0); (c) a 65,536-entry FP16 table built on the host. The host
     reference is PyTorch's own table, committed by A-1 (128 KB).
  3. **Encoder kernels** 1–7 and 9 of §2.4, with launchers and host references
     (`reference/enc.rs`).
  4. **`wattn_enc_flash_f16`.** M's algorithm with scriptrs' idioms: `HEAD_DIM = 64`,
     `KEY_TILE = 64`, row pitch 72 halves, 16 query rows per warp, `expf` as M (the `ex2`
     variant is an LN-H option only if tokens do not change). Shared memory is **dynamic**, sized
     by a `shared_bytes(warps)` const fn (scriptrs `attention.rs:54-57`), so LN-H can vary the
     warp count.
- **Tests (lane, CPU, red first):**
  - references against O-synth-T: im2col + GEMM equals the conv output; layer norms; the
    attention reference equals the `transformers` layer output;
  - the tiled online-softmax reference equals the plain softmax within 1e-6, including the last
    tile (1500 mod 64 = 28 valid keys) and masked keys;
  - `entry_points.txt` equals the `#[kernel]` functions found by a source scan (red when a kernel
    is added without a listing); the `WHISPER` project table validates.
- **Pending legs:** P1 for kernels 1–7, 9, 10 against the references and, if S11 built the `.cu`
  with nvcc, against that PTX on the same inputs; P2 encoder stages on turbo and large-v3.
- **Commands:**
  ```bash
  cargo test --locked --manifest-path engine/Cargo.toml -p ot-whisper reference::enc
  (cd engine && cargo xtask kernels check --project whisper)
  scripts/safe-precommit.sh run --files engine/kernels/ot-whisper-kernels/** engine/crates/ot-whisper/src/{kernels.rs,reference/enc.rs}
  ```
- **Commits:** `feat(kernels): scaffold the Whisper kernel crate and tier crates` ·
  `feat(kernels): add exact-erf GELU for Whisper` · `feat(kernels): port the Whisper encoder
  kernels` · `feat(kernels): add fused FP16 encoder attention for the sm80 tier`.
- **Acceptance:** `check` green with no GPU; kernel-leg rows inside tolerance; encoder-output
  relative L2 against O-real-T no worse than twice the `.cu` oracle's; the GELU choice and the
  reason written in the crate docs.
- **Agent:** opus / high.

### 5.3 LN-B2: decoder step kernels

- **Why.** Row refill and beam search both need what mimizuku's decoder lacks: per-row
  positions, a history table and one K/V read per beam group (WN-3, WN-4, WN-6).
- **Read first (cite):** mimizuku `whisper.cu:304-567`, `model.rs:650-737`; scriptrs
  `crates/scriptrs-cuda-kernels/src/decode.rs:455-680` (how `decode_decide` reads per-row state)
  and `src/cuda/decoder.rs:905-1060`; cudakit guide §5 (small shapes and the heuristic); PyTorch
  `MultiheadAttention` for the rounding points.
- **Builds:** kernels 11–18 of §2.4 on the lane device state of §5.0, launchers, and
  `reference/dec.rs`.
  - `wdec_self_attn` reads K and V for position `j` from physical row `hist[row][j]`.
  - `wdec_cross_*` take one block per (group, head, chunk) with up to 8 queries held in shared
    memory, so a window's K and V are read once per step whatever `W` is.
  - Rows with `done` or without `active` are skipped, as M skips `done`.
- **Tests (lane, CPU, red first):**
  - the reference step against O-synth-T: logits at every greedy step within 1e-4;
  - step-by-step with the cache equals a full teacher-forced forward (property);
  - with a permuted `hist`, history-indexed attention equals attention over a physically
    reordered cache (property; this pins WN-6 before any GPU run);
  - `W` queries in one call equal `W` single-query calls; rows at different positions in one
    call equal separate calls.
- **Pending legs:** P1 for 11–18 with `W` ∈ {1, 5, 8}, mixed positions, permuted histories and
  done rows; P2 greedy token identity on O20 through LN-C1.
- **Commands:** `cargo test --locked --manifest-path engine/Cargo.toml -p ot-whisper reference::dec`;
  hooks on touched files.
- **Commits:** `feat(kernels): port the Whisper decoder step kernels` · `feat(kernels): index
  decoder self-attention through a history table` · `feat(kernels): read cross-attention K/V
  once per beam group` · `feat(kernels): add skinny GEMV kernels for decode`.
- **Acceptance:** the three property tests watched failing against a deliberately wrong
  reference (identity history, single query) and then green; kernel-leg rows inside tolerance.
- **Agent:** opus / high.

### 5.4 LN-B3: device log-mel (D16)

- **Why.** D16: audio crosses PCIe once and the features never do. `logmel_whisper` is assigned
  to this track by [MP] L2-M. It must reproduce faster-whisper's padding semantics (F13), or WER
  parity is lost at the first stage.
- **Read first (cite):** faster-whisper `feature_extractor.py` (whole file: `stft`, window,
  `get_mel_filters`, `__call__:198-230`) and `audio.py:117-129`; `openai/whisper` `audio.py`
  (`log_mel_spectrogram`); `transformers` `WhisperFeatureExtractor`; speakrs
  `crates/speakrs-cuda-kernels/src/{fbank.rs,fbankdft.rs}`; cudakit `tensor.rs:88`
  (`unfold_windows`) and guide §5; [CR §5.4]; [MP §3.11.1].
- **Builds:** kernels 26–28; `ot-whisper/src/mel.rs` with the DFT basis built on the host in f64
  and rounded once, the mel filterbank from the manifest as sparse rows, FP32 plans with TF32
  off, `PadMode::{FeaturesZero, AudioZero}`, and input as a page table of s16 PCM plus a window
  list; `reference/mel.rs` in f64. Until L1-G2 lands, the caller is `ot-whisper-bench transcribe
  --device-mel`, which uploads the windows' PCM as pages itself.
- **Tests (lane, CPU, red first):** the reference against faster-whisper's features for six
  short clips (max-abs ≤ 1e-5), in both padding modes, at 80 and 128 mel bins; a chunk shorter
  than one frame; a chunk of exactly 30 s; frame count after the dropped last frame. The
  `AudioZero` mode against `transformers` features.
- **Pending legs:** P1 for `wmel_*` (tolerance class *front end*; if the GEMM DFT misses it,
  switch to the in-kernel FFT of §2.4 and say so in the commit); at N3, WER and word timing
  unchanged between host and device log-mel, and the H2D row.
- **Commands:** `cargo test --locked --manifest-path engine/Cargo.toml -p ot-whisper reference::mel`.
- **Commits:** `feat(kernels): add the device log-mel kernels for Whisper` · `feat(engine):
  compute Whisper log-mel on the device in both padding modes`.
- **Acceptance:** a test fails when the per-window maximum is taken over padded frames (the
  F13 trap), then passes; kernel-leg rows inside tolerance.
- **Agent:** opus / high.

### 5.5 LN-B4: search and alignment kernels

- **Why.** Beam 5 is v0.7.0's default (F17), so the beam path is the main path. A host round
  trip per step would forbid multi-step graphs (WN-5).
- **Depends on** LN-C3's `reference/search.rs` (its commit 2), which is the semantic source of
  truth, already checked against CTranslate2 on CPU.
- **Read first (cite):** CTranslate2 `src/decoding.cc:1-720`, `src/models/whisper.cc:192-345,
  386-401, 494-502, 742-860` at the v4.8.4 tag (the baseline) and at `270f605`;
  `openai/whisper` `decoding.py` (`ApplyTimestampRules`, `SuppressBlank`) and `timing.py`
  (`median_filter`); mimizuku `whisper.cu:455-493`, `src/align.rs`; Salmon et al. 2011
  ("Parallel random numbers: as easy as 1, 2, 3") for the counter-based generator.
- **Builds:** kernels 19–25 of §2.4 with launchers and references.
  - `wsearch_logsoftmax_topk`: FP32 log-softmax over 51,866 logits and a block-wide top-16, ties
    to the lower id.
  - `wsearch_beam_apply`: one block per group. Step 0 expands only the first beam (F16).
    Finished candidates are recorded with a snapshot of their history row. A group is done when
    `C` candidates have finished or the length bound is reached.
  - `walign_post`: the median of 7 as a fixed sorting network.
- **Tests (lane, CPU, red first):** each reference against `reference/search.rs` on the
  O-synth-C cases; the sorting network on all 5,040 orderings of seven distinct values and on
  ties; `walign_post`'s reference against O-synth-C's alignment input so that the DTW path is
  equal; the sampler's reference is reproducible for a fixed key and changes with the step.
- **Pending legs:** P1 for 19–25; at N2 the search-semantics row on the GPU with the synthetic
  model.
- **Commands:** `cargo test --locked --manifest-path engine/Cargo.toml -p ot-whisper reference::search reference::align`.
- **Commits:** `feat(kernels): add Whisper logit rules and the greedy choice` ·
  `feat(kernels): add device beam search for Whisper` · `feat(kernels): add temperature
  sampling` · `feat(kernels): add alignment post-processing and token probabilities`.
- **Acceptance:** kernel-leg rows inside tolerance (*exact* for the apply kernel); the N2
  search-semantics row.
- **Agent:** opus / high.

### 5.6 LN-C1: runtime core

- **Why.** It turns kernels into a model: weights, plans, graphs and a step. It is also where N1
  is measured.
- **Read first (cite):** scriptrs `src/native/weights.rs`, `src/cuda/stored.rs`,
  `src/cuda/model.rs` (the runtime lock, `exclusive_device_work`), `src/cuda/lt.rs`,
  `src/cuda/encoder.rs` (enqueue then capture), `src/cuda/batcher.rs:148-245`; mimizuku
  `src/st.rs`, `src/model.rs:32-150, 212-260` (fused QKV with a zero K bias); cudakit guide
  §4–6; the `safetensors` and `memmap2` crate docs; the Hugging Face field
  reference for Whisper's `config.json` and `generation_config.json`.
- **Builds:**
  - `export.rs` (a library function) and `ot-whisper-bench export-whisper --model-dir <HF
    snapshot> --out <dir>`: fused QKV, conv weights in im2col order, FP16 with
    round-to-nearest-even, and the manifest (`ot-whisper-manifest/v1`: dimensions, mel bins,
    layers, vocabulary size, **alignment heads from `generation_config.json`**, suppression
    lists, special token ids, mel filterbank, source repository and revision, licence id, sha256
    per tensor). LN-D exposes the same function for provisioning; there is no second exporter.
  - `manifest.rs`, `weights.rs` (mmap, shapes and hashes checked before upload, one upload per
    process).
  - `encoder.rs`: plans through a `MatmulCache`, one eager run, then a graph per batch class
    {1, 2, 4, 8, 16}. Bias is added either by `wenc_fill_bias` with β = 1 or by the cuBLASLt bias
    epilogue: the kernel leg shows which is bit-equal to the reference, and the other is
    deleted.
  - `xkv.rs`; `lane/state.rs` and the step enqueue and capture for a fixed set of `W = 1` rows
    (LN-C2 extends this, it does not replace it); `lid.rs`; inline capture with the host DTW from
    LN-C4 or, until then, S11's.
  - `reference/model.rs`: the FP32 host model built from the kernel references.
  - `ot-whisper-bench kernels | stages | transcribe`. `transcribe` takes the windows **and the
    prompt token ids** that the faster-whisper oracle dumped, so the bench needs no prompt
    builder, and it decodes tokens to text with the `tokenizers` crate for the hypothesis file.
- **Tests (lane, CPU, red first):** export round trip on the synthetic model; a model whose
  `generation_config.json` lists different heads produces a different manifest (red against a
  hard-coded turbo list); the loader rejects a wrong shape and a wrong hash; the host reference
  model against O-synth-T at every stage, with 100% identical greedy tokens.
- **Pending legs:** kernel legs P1/P2; **P-1 decides N1**. After P-1 the coordinator applies the
  last commit below.
- **Commands:**
  ```bash
  cargo test --locked --manifest-path engine/Cargo.toml -p ot-whisper
  cargo run --manifest-path engine/Cargo.toml -p ot-whisper-bench -- export-whisper --help
  cargo run --manifest-path engine/Cargo.toml -p ot-whisper-bench -- --help
  ```
- **Commits:** `feat(engine): export Whisper weights with a manifest` · `feat(engine): load
  Whisper weights once per process` · `feat(engine): add the ot-whisper host reference model` ·
  `feat(engine): run the Whisper encoder as CUDA graphs` · `feat(engine): decode Whisper
  greedily on a step graph` · `feat(bench): add ot-whisper-bench kernels, stages and transcribe`
  · `chore(spikes): remove the native Whisper spike crate`.
- **Acceptance:** N1's exit criteria.
- **Agent:** opus / high.

### 5.7 LN-C2: the decode lane (continuous batching)

- **Why.** This is what CTranslate2 cannot do: a finished window's rows take the next window
  between steps, and the scheduler can stop between step groups ([MP §3.6], R20).
- **Read first (cite):** scriptrs `src/cuda/decoder.rs:895-1266` (`DecodeLane`, the host mirror,
  pinned staging, `admit`, `advance`, `check`), `src/cuda/batcher.rs`, `src/scheduler.rs`
  (requests to windows, results by index, `max_requests` backpressure), `src/cuda.rs:69-190`
  (`HostStaging`); cudakit guide §6 and "Threads"; [MP §3.5] and [MP §3.11.3] (preferred batch
  sizes equal the graph sizes; Triton `batcher.md` as cited there).
- **Builds:** `lane.rs` and `lane/{admit,check,graphs}.rs`, extending LN-C1's `lane/state.rs`.
  - `WhisperLane::new(model, groups, width, lease)`. The **span** is the number of groups up to
    the last active one, rounded up to a power of two; one graph per span holds
    `steps_per_check` steps (default 8, from config).
  - Admission only at a check boundary, as scriptrs: encode a batch class, pack K/V into free
    slots, write the groups' state through pinned staging.
  - `advance()`: launch as many graphs as the soonest possible finish allows, then check (pinned
    D2H of `flags`, `pos`, `score`, `fin_*`), retire finished groups and walk `fin_hist` for
    their tokens. A row past its step bound fails alone.
  - The gate: a small trait (`may_launch(estimated_ms) -> bool`) asked before every launch
    group, for decode graphs and for encoder layer segments (WN-12). LN-D maps it onto L2-C's
    `gate.checkpoint()`.
  - `Transcriber`: the standalone pipeline. Windows from any number of jobs enter a bounded
    queue, are admitted in preferred batch sizes in the order the caller supplies, and return in
    window order per job.
  - `ot-whisper-bench determinism`.
- **Tests (lane, CPU, red first).** The lane logic is generic over a small device trait, and the
  host reference model implements it, so these run without a GPU:
  - **refill does not change results:** for random arrival orders and group counts, each
    window's tokens equal its solo decode (property);
  - the span is the next power of two of the last active group; a retired slot is reused;
  - with the gate closed, nothing launches; with it open, launches resume where they stopped;
  - a row over its step bound fails and its neighbours finish;
  - results come back in window order per job; a full queue blocks the producer.
- **Pending legs:** the determinism rows; P-2.
- **Commands:** `cargo test --locked --manifest-path engine/Cargo.toml -p ot-whisper lane`.
- **Commits:** `feat(engine): add the Whisper decode lane with row refill` · `feat(engine):
  capture decode graphs per lane span` · `feat(engine): decode beam groups on the device` ·
  `feat(engine): check the scheduler gate between Whisper launch groups` · `feat(engine): add
  the standalone Whisper window pipeline`.
- **Acceptance:** the refill property test watched failing against a lane that shares one
  position counter (mimizuku's shape), then green; N2 criteria 3 and 6.
- **Agent:** opus / high.

### 5.8 LN-C3: search semantics, quality rules, fallback

- **Why.** The semantics must match the baseline's engine, CTranslate2, and they can be pinned
  on CPU today, before any kernel exists. LN-B4 then implements a specification, not a guess.
- **Read first (cite):** CTranslate2 `src/decoding.cc`, `src/models/whisper.cc` (`generate`, the
  logits processors) and `include/ctranslate2/models/whisper.h` (`WhisperOptions`) at v4.8.4;
  faster-whisper `transcribe.py:1060-1138` (`_split_segments_by_timestamps`), `:1438-1602`
  (`generate_with_fallback`, `get_prompt`), `:1923-1953`, and `tokenizer.py`; the `flate2` docs
  (which backend gives zlib's exact output length); the `tokenizers` decode API.
- **Builds:**
  - No prompt builder: `get_prompt` is ported once, by L2-B (`ot-engine-asr/src/whisper/prompt.rs`).
    This crate takes prompt token ids. Its tests use the prompts the oracles dumped.
  - `search/options.rs`: v0.7.0's option surface, validated, mapped from [W2 §2.4]'s
    `DecodeOptions` by LN-D. `prefix` and `condition_on_previous_text` are rejected with a
    clear error, never dropped silently (`no_repeat_ngram_size` is supported, section 2.1).
  - `search/finish.rs` (best finished hypothesis by `score / length^penalty`; `avg_logprob` as
    faster-whisper computes it at `:238-249`), `search/quality.rs` (compression ratio,
    no-speech rule; the caller supplies the token-to-text function), `search/fallback.rs` (which groups are re-admitted at which temperature,
    `best_of` sampling groups; **off by default**, F12), `search/segments.rs`.
  - `reference/search.rs`: the host reference of the logit rules, the beam step and the sampling
    choice, given logits.
- **Tests (lane, CPU, red first):** against O-synth-C through the host reference model:
  greedy 100% identical; beam 2, 5 and 8 and patience 2 at least 99% identical with scores
  within 1e-4 and every difference explained; repetition penalty; blank suppression; timestamp
  rules; a previous-text prompt with hotwords, from the dumped ids; compression ratio equal to
  Python's on 200 strings; a scripted quality sequence gives the expected re-admissions;
  `batched_default_matches_faster_whisper_no_fallback` pins F12; segment splitting against a
  faster-whisper fixture.
- **Commands:** `cargo test --locked --manifest-path engine/Cargo.toml -p ot-whisper search`.
- **Commits:** `feat(engine): add Whisper decode options and hypothesis selection` ·
  `feat(engine): add the Whisper search reference with CTranslate2's beam semantics` · `feat(engine): add decode
  quality rules and temperature fallback` · `feat(engine): split Whisper segments by timestamp
  tokens`.
- **Acceptance:** every O-synth-C row above; each test seen red first.
- **Agent:** opus / high.

### 5.9 LN-C4: alignment and word timestamps

- **Why.** Word timing is a GN gate, and F14 shows the baseline aligns with a separate pass and
  its own prompt.
- **Read first (cite):** CTranslate2 `src/models/whisper.cc:386-580` and its DTW source;
  faster-whisper `transcribe.py:1603-1809` (`add_word_timestamps`, `find_alignment`) and
  `:1954` (`merge_punctuations`), `tokenizer.py` (`split_to_word_tokens`); `openai/whisper`
  `timing.py`; mimizuku `src/align.rs`; [MP §3.11.1] (D2H budget);
  `backend/app/transcription/crisperwhisper_normalize.py`.
- **Builds:**
  - `align.rs`: the replay on `W = 1` rows with the forced sequence
    `sot sequence + no-timestamps + text + eot`, capture on, token probabilities on;
    `walign_post` with each item's `num_frames`; one pinned D2H of the FP16 matrix and the
    probabilities per window.
  - `dtw.rs`: the host DTW on the bounded CPU pool.
  - The result is L2-B's `Alignment { pairs, text_token_probs }` ([W2 §2.4]), so `words.rs`
    takes either backend unchanged. No second word-assembly path is written.
- **Tests (lane, CPU, red first):** DTW pairs equal O-synth-C's alignments; an `Alignment`
  built from the `fw_words` fixtures gives the bridge's golden words (L2-B's fixtures); a window
  with fewer than two frames gives an empty alignment, as CT2 4.8.1 and later; D2H bytes per
  window equal `(tokens + 1) × num_frames × 2`.
- **Pending legs:** the "alignment on identical tokens" row; the word-timing rows.
- **Commands:** `cargo test --locked --manifest-path engine/Cargo.toml -p ot-whisper align dtw`.
- **Commits:** `feat(engine): align Whisper tokens with a teacher-forced replay` ·
  `feat(engine): run alignment DTW on the host pool` · `feat(engine): feed native alignments to
  the shared word module`.
- **Acceptance:** ≥ 95% of words within one frame of faster-whisper's on identical tokens; D2H
  with Whisper ≤ 80 MB per audio hour.
- **Agent:** opus / high.

### 5.10 LN-C5: device input, residency, persisted tuning, metrics

- **Why.** D16 for Whisper, one VRAM accounting across models ([MP §3.3]), and reproducible
  output (WN-9).
- **Read first (cite):** [MP §3.3, §3.4, §3.11.1, §3.11.4]; [CR §5.4–5.5]; L1-G2's `pcm.rs`
  and L2-C's lease API as merged; cudakit guide §5 (persisting `MatmulAlgo`) and §6 (graph and
  buffer lifetimes).
- **Builds:**
  - `mel.rs` reads DevicePcm pages by window list and waits on the upload event, with no host
    sync; the encoder takes the device features. An adapter registers it as the Whisper kind in
    L2-M's `FrontEnd` registry ([W2 §2.6]), so the engine reaches every device front end one
    way. If that registry requires its kernels in the engine's dsp area, the `wmel` file moves
    there at merge unchanged.
  - Leases for weights, each lane `(G, W)`, each encoder batch class and the replay rows. On a
    refused lease or an allocation failure the lane takes a smaller `G` and retries once.
  - Load as a backfill job: mmap, upload, load or tune algorithms (`tune.rs`, file
    `<models volume>/engine/tune/<device>-<cuBLASLt version>-<manifest sha>.json`), one eager
    run, capture, a 5 s golden clip, then ready. Evict drops graphs before their buffers.
  - `ot_engine_model_*` metrics for each Whisper model; `h2d` / `d2h` bytes by kind.
- **Tests (lane, CPU, on the fake device traits of L1-G2 and L2-C; red first):** each PCM page
  uploaded once and feature uploads zero on the device path; a refused lease shrinks the lane;
  eviction order; a tune file with another cuBLASLt version is not reused; a failed load leaves
  no lease.
- **Pending legs:** N3 criteria 1, 4, 5.
- **Commands:** `cargo test --locked --manifest-path engine/Cargo.toml -p ot-whisper mel tune` and
  `-p ot-engine-gpu` for the lease tests; hooks on touched files.
- **Acceptance:** the stale-tune-file test and the single-upload test watched failing first; at
  N3, H2D ≤ 121 MB per audio hour with zero feature uploads, and identical tokens on two runs.
- **Commits:** `feat(engine): feed Whisper from the device PCM arena` · `feat(engine): lease
  Whisper memory from the VRAM governor` · `feat(engine): persist tuned GEMM algorithms per
  device` · `feat(engine): export Whisper model metrics`.
- **Agent:** opus / high.

### 5.11 LN-D: engine integration

- **Why.** GN's G2 rows run through the engine, and the bridge can only be retired when the same
  job runs on either backend by configuration.
- **Read first (cite):** [W2 §2.3–2.6] and L2-B's `ot-engine-asr/src/whisper/` as merged
  (`AsrBackend`, `WhisperRuntime`, `plan.rs`, `prompt.rs`, `words.rs`, `post.rs`); [MP §3.6]
  (LID step), [MP §3.11.4] (profile keys), [MP §4]; `backend/app/core/local_asr_catalog.py` and
  L2-H's generator of `engine/config/models.gen.json`; `backend/app/services/asr/CLAUDE.md`.
- **Builds:**
  - `ot-engine-asr/src/whisper/native.rs`: `AsrBackend` over `WhisperLane` (the decode lane is
    ours), and `WhisperRuntime` for the two steps generic code calls, `align` and
    `detect_language`, so L2-K's `LanguageIdentifier` and the align-to-words flow need no
    change. `encode` accepts `FeatureBatch::Device`.
  - `models.<id>.backend = "native" | "ct2"` honoured per model; batcher sizes equal the graph
    sizes; provenance (`asr_provider`, engine version, precision).
  - Manifest: `native` appended to `runtimes` for turbo, large-v3, distil-large-v3.5, small,
    base, tiny and CrisperWhisper (own heads from its export manifest, `word_normaliser =
    crisperwhisper`, tier `restricted`, licence shown). A native entry needs its own `source`
    (the Hugging Face safetensors repository and revision), so the schema gains a source per
    runtime; the change is made with L2-H, in its generator.
  - **Weights at provisioning (DN-7):** `ot-engine models export-whisper` calls
    `ot_whisper::export` on the pinned Hugging Face snapshot during the model download step and
    writes the exported layout with its manifest into the model cache. Operator-supplied
    fine-tunes take the same path.
  - The profile keys `graphs`, `steps_per_check`, `lane.groups`, `lane.width`.
- **Tests (lane, CPU, red first):** the same job routes to native or ct2 by config only; the
  golden `RawInferenceResult` contract test on a fake device; an unsupported option is rejected;
  the hosted-profile test still excludes CrisperWhisper; every shipped profile validates; an
  export whose source hash differs from the manifest pin is refused; L2-B's host features and
  the device log-mel reference agree on the fixtures (one cross-check, so the two ports of the
  feature extractor cannot drift).
- **Pending:** the G2 Whisper rows in the wave sweep; GN.
- **Commands:** `cargo test --locked --manifest-path engine/Cargo.toml -p ot-engine-asr whisper`;
  `cargo run --manifest-path engine/Cargo.toml -p ot-engine -- config check engine/config/profiles/rtx3080ti-12g.toml`;
  the backend catalog tests with `backend/venv/bin/pytest -v` on the touched test files.
- **Acceptance:** the routing test and the rejected-option test watched failing first; N2
  criterion 5; at GN, the G2 Whisper rows with `backend = "native"`.
- **Commits:** `feat(engine): add the native Whisper ASR backend` · `feat(engine): select the
  Whisper backend per model in config` · `feat(engine): list Whisper weight variants for the
  native backend` · `feat(engine): export Whisper weights at provisioning` · `feat(engine):
  route language ID to the resident native Whisper`.
- **Agent:** sonnet / high.

### 5.12 LN-H: tuning for sm_86

- **Why.** GN asks for ≥ 1.0× faster-whisper; the survey's stretch is 1.5×. The 3080 Ti has no
  tuned recipe for anything in this stack [CR §5.4].
- **Method.** Each item is an A/B in a pipeline leg. A change is accepted only if O200 token
  identity is unchanged, and its commit body carries the numbers.
- **Items, in expected order of gain:**
  1. Persisted tuned plans for every encoder shape and every decode span.
  2. Fused against unfused encoder attention per batch class (F10); flash warps per block
     (4 or 8) within sm_86's 99 KB per SM.
  3. Decode: GEMV kernels against tuned plans at spans ≤ 8; `steps_per_check` 4, 8, 16.
  4. Group K/V read against per-row read at beam 5 on large-v3.
  5. Replay against inline capture (WN-7).
  6. Encoder batch classes and lane `G` knees per model: the `rtx3080ti-12g` values and the
     VRAM table.
  7. Encoder segment length for the live cap (WN-12).
  8. Cubin against driver JIT at cold start.
- **Builds:** `ot-whisper-bench sweep`; `docs/benchmark-results/v080/wn/tuning.md`; the profile
  diff.
- **Tests:** the sweep report schema; the proposed profile validates with `ot-engine config
  check`.
- **Commands (coordinator, pipeline leg):** `ot-whisper-bench sweep --model <dir> --groups
  1,2,4,8,16 --beam 1,5 --report sweep.json`, once per candidate, on GPU 1 with nothing else on
  the card.
- **Acceptance:** at beam 5 and 8 windows, turbo ≥ 1.0× faster-whisper (stretch 1.5×) and
  large-v3 ≥ 0.9×; VRAM inside §2.5's budgets; every accepted change has its A/B in
  `tuning.md`; token identity on O200 unchanged from N1.
- **Commits:** `feat(bench): add the ot-whisper sweep` · one `perf(kernels): …` or
  `perf(engine): …` per accepted change · `docs(bench): record the Whisper sm_86 tuning`.
- **Agent:** opus / high.

### 5.13 LN-K: sm_75 fallback tier

- **Why.** [MP §3.11.4] keeps `t4-16g` on the bridge, and LN-E deletes the GPU bridge. Both
  cannot hold (DN-3). The gap is one unfused attention path (F3).
- **Read first (cite):** scriptrs `src/cuda/encoder/attention.rs:19-118` (`Unfused`); mimizuku
  `model.rs:565-606`; cudakit guide §2 (`extra_symbols`, `Gpu::blas`) and §3 (variants per
  tier).
- **Builds:** `Attention::{Fused, Unfused}` in `encoder.rs`. The unfused path is scores, then
  `wenc_softmax_rows`, then P·V, as batched FP16 products through `Gpu::blas` with the cuBLAS
  entry point listed in `extra_symbols` (what mimizuku does), or per-head plans if the lane
  finds that simpler and no slower. The sm75 tier crate; `t4-16g` moves to `backend = "native"`.
- **Tests (lane, CPU):** the unfused reference equals the fused reference within the *fused*
  tolerance; the profile validates.
- **Pending legs:** on the 3080 Ti with `Options.tier = Some(PtxTier::Sm75)`: the N2 token
  identity row. Throughput on a real T4 is measured in Wave 6.
- **Commands:** `cargo test --locked --manifest-path engine/Cargo.toml -p ot-whisper reference::enc`;
  in the leg, `ot-whisper-bench stages --tier sm75 --set O200`.
- **Acceptance:** the forced-tier leg meets the same token-identity gate as the sm80 tier; the
  sm75 variant builds its sm_75 cubin (ptxas rejects `mma m16n8k16` and `cp.async` for that
  target, so the artifact build is itself the check).
- **Commits:** `feat(kernels): add the unfused Whisper attention path for sm_75` ·
  `feat(engine): run Whisper on the sm_75 tier`.
- **Agent:** opus / high.

### 5.14 LN-E: bridge retirement from the GPU path

- **Why.** D14: the bridge must not become permanent.
- **Depends on:** GN green, LN-K merged, DN-3 answered.
- **Builds and steps:** §7, steps 1–7.
- **Tests:** `rg` finds no CT2 GPU path; a GPU profile with `backend = "ct2"` fails
  `config check` with a clear message; `docker-build-push.sh list-platforms` no longer lists
  the `-ct2` GPU flavour; tests of deleted code are deleted in the same commit; the CPU build
  still passes its CT2 tests.
- **Commands:** `rg -n 'ct2|ctranslate' engine/ scripts/docker-build-push.sh docker-compose*.yml`
  (reviewed hit by hit; only CPU paths remain); `./scripts/docker-build-push.sh list-platforms`;
  `cargo test --locked --manifest-path engine/Cargo.toml`; hooks on touched files.
- **Acceptance:** §7's seven steps recorded in the tracker; the GN rows re-run green on the
  flipped configuration before the delete commit merges.
- **Commits:** `feat(engine): make native Whisper the default on every GPU profile` ·
  `refactor(engine): remove the CTranslate2 GPU path` · `build(docker): drop the ct2 GPU image
  flavour` · `docs(engine): describe native Whisper as the GPU default`.
- **Agent:** sonnet / medium.

### 5.15 LN-U: upstream proposals and hand-over

- **Why.** D18. Also practical: the less we carry alone, the less we rebase.
- **Builds:** §8. The lane writes proposals and prepares branches; **every GitHub write is made
  by the coordinator with the owner's approval.**
- **Commits:** `docs(upstream): propose the Whisper kernel family and cudakit additions` and one
  row per proposal in `engine/upstream/UPSTREAM_PRS.md`.
- **Agent:** opus / medium.

### 5.16 LN-J (conditional): BF16 and INT8

- **Justification gate. The lane starts only if one of these is measured:**
  - **BF16:** an FP16 overflow (an inf or NaN activation, or a degenerate alignment row) on any
    fixture or any supported fine-tune; or BF16 plans measured faster on sm_86.
  - **INT8 (weights only, FP16 arithmetic):** the 4 GB budget run (#511, M5) cannot hold turbo
    in FP16, and Whisper small does not meet that tier's accuracy need.
- **What it would build:** `wattn_enc_flash_bf16` (cuda-oxide has `mma_m16n8k16_f32_bf16`), BF16
  operands in the plans, and BF16 variants of the rounding helpers; or `wquant_dequant_i8` with
  scriptrs' scheme (groups of 128, one scale each, dequantised to FP16 before the product) for
  the **encoder** weights only, because a decode step would pay the dequantisation at every
  step.
- **Honest expectation [P]:** scriptrs reports that its low-precision modes are not faster than
  FP16 and save 0.4–0.7 GB of 7 GB. For turbo, INT8 encoder weights would save about 0.6 GB.
  Activation quantisation (true INT8 tensor-core products) is not planned: it changes accuracy
  and needs calibration.
- **Parity:** BF16 and INT8 cannot be token-identical to `transformers` FP16. They are gated on
  WER (≤ FP16 + 0.2 pp) and word timing (median ≤ FP16 + 10 ms).
- **Agent:** opus / high.

## 6. Parallelisation

```mermaid
flowchart LR
  S11["L0-H: S11 spike"] -.->|".cu oracle, numbers"| N1
  A["LN-A oracles"] --> C3["LN-C3 search semantics"]
  A --> C1["LN-C1 runtime core"]
  G1["L1-A, L1-G scaffolds"] --> B1["LN-B1 encoder kernels"]
  B1 --> B2["LN-B2 decoder kernels"]
  B1 --> B3["LN-B3 log-mel"]
  B1 --> B4["LN-B4 search kernels"]
  C3 --> B4
  B1 --> C1
  B2 --> C1
  C1 --> N1(["N1"])
  N1 --> C2["LN-C2 decode lane"]
  B4 --> C2
  C3 --> C2
  N1 --> C4["LN-C4 alignment"]
  N1 --> H["LN-H tuning"]
  N1 --> K["LN-K sm_75"]
  B3 --> C5["LN-C5 device input"]
  W["L1-G2, L2-B, L2-C, L2-L"] --> C5
  W --> D["LN-D integration"]
  C2 --> D
  C4 --> D
  D --> N2(["N2"])
  C5 --> N3(["N3"])
  H --> N3
  N2 --> N3
  N3 --> GN(["GN"])
  K --> E["LN-E retirement"]
  GN --> E
  GN --> U["LN-U hand-over"]
```

**What runs at once:**

| Weeks | Dates | Lanes coding | Legs (coordinator) |
|---|---|---|---|
| 1 | Dec 7–11 | L0-H, **LN-A**, **LN-C3** | — |
| 2 | Dec 14–18 | L0-H, LN-C3, **LN-B1**, **LN-C1** (export, loader, reference model), LN-U (design issue) | A-1; K-1 (GELU, wenc) |
| 3–4 | Dec 21 – Jan 1 | L0-H ends, LN-B1, **LN-B2**, **LN-B3**, **LN-B4**, LN-C1 | K-2 … K-6; M0-N → **N0** |
| 5 | Jan 4–8 | LN-C1 ends, LN-B\* reds, **LN-C2**, **LN-C4**, **LN-H**, **LN-K** | K legs; P-1 → **N1** |
| 6–8 | Jan 11–29 | LN-C2, LN-C4, **LN-C5**, **LN-D**, LN-H, LN-K | K legs; P-2 → **N2** |
| 9 | Feb 1–5 | LN-C5, LN-H end; reds | P-3 → **N3** |
| 10 | Feb 8–12 | reds only | **GN run** |
| 11 | Feb 15–19 | **LN-E**, LN-U, LN-J decision | soak |

- **Peak: six lanes in weeks 3–4** (four kernel lanes, the runtime core and the spike). They
  touch disjoint files after LN-B1's scaffold commit:

  | Lane | Owns |
  |---|---|
  | LN-B1 | `ot-whisper-kernels/{Cargo.toml,src/lib.rs,src/common.rs,src/wenc.rs,src/wattn.rs}`, the `WHISPER` project const in `engine/xtask`, `ot-whisper/src/{kernels.rs,kernels/enc.rs,reference/enc.rs}` |
  | LN-B2 | `src/wdec.rs`, `ot-whisper/src/reference/dec.rs`, the `wdec` launchers in `kernels/dec.rs` |
  | LN-B3 | `src/wmel.rs`, `ot-whisper/src/{mel.rs,reference/mel.rs}` |
  | LN-B4 | `src/{wsearch.rs,walign.rs}`, `ot-whisper/src/reference/align.rs`, launchers in `kernels/search.rs` |
  | LN-C1 | `ot-whisper/src/{manifest,export,weights,encoder,xkv,lid}.rs`, `lane/state.rs`, `reference/model.rs`, `ot-whisper-bench/` |
  | LN-C3 | `ot-whisper/src/{search/,reference/search.rs}` |

  `kernels.rs` is split into per-area launcher files by LN-B1's scaffold so that the kernel
  lanes do not share a file. `entry_points.txt` and `ot-whisper/src/lib.rs` are the only shared
  files; the coordinator merges B1, B2, B3, B4 in that order and resolves those two.
- **Legs are serial.** Six lanes produce reds faster than one GPU window per day can return
  them. The three-legs-a-week assumption is the binding constraint in weeks 3–5 (DN-1).
- **Model and effort.** Kernels and the runtime are opus / high, as the tracker's policy says.
  LN-A and LN-D are sonnet / high, LN-E sonnet / medium. An independent review (opus / high, or
  fable / high clean-room) reads the whole track at N1 and at GN: it gets the code and the
  upstream sources, not the lanes' conclusions.

## 7. Bridge retirement at GN (LN-E)

**Preconditions:** `GN.md` green on turbo and large-v3; LN-K merged and its forced-tier row
green; DN-3 answered; the CPU/lite build still carries CTranslate2 (D19).

1. **Flip, by configuration only** (one commit). `backend = "native"` for every Whisper model in
   `rtx3080ti-12g`, `a6000-48g`, `l4-24g`, `a10g-24g` and `t4-16g`. The `-ct2` image is still
   built. The kill switch at this point is one config key.
2. **Soak.** One full wave sweep plus the next mixed-load run (M5 if it is within the week,
   otherwise a 24-hour mixed run on the `--fresh` stack). Pass = no failure attributed to the
   native backend, VRAM back at the floor, and the live budgets held where Wave 4 exists. A red
   flips the key back, goes to one lane, and the soak restarts.
3. **Delete** (LN-E's refactor commit):
   - the CTranslate2 **GPU** device path in `ot-engine-asr/src/whisper/` (the CPU path stays);
   - the CT2 allocator accounting in the governor and the S5 co-residency handling (R19 closes);
   - the "Whisper cap before dispatch" special case of the live-open cap [MP §3.5], replaced by
     the gate (R20 closes);
   - `backend = "ct2"` on a GPU profile becomes a validation error with a message that names the
     CPU profile.
4. **Images.** Remove the `-ct2` GPU flavour from `engine/docker/` and from
   `scripts/docker-build-push.sh` (`list-platforms` is the single home; do not copy the platform
   set anywhere). The driver-only image is the only GPU image. Record the image size and cold
   start (G5 rows). Keep the last pre-deletion `-ct2` tag in the registry until GA.
5. **Parity reference after deletion.** The baseline scores stay in
   `parity_thresholds.json`; the frozen oracles stay with their manifest; O-synth-C keeps the
   CTranslate2 semantics in CI with no CTranslate2 at test time. The CPU int8 backend remains a
   live cross-check.
6. **Docs and records.** The docs-site engine and model pages, `CHANGELOG.md`, the tracker, the
   issue comments, and [MP] §3.6, §3.11.4 (`t4-16g`) and §12 (R19, R20, R22 closed).
7. **Rollback after deletion.** Revert the LN-E merge commit (it is a `--no-ff` merge) and
   redeploy the kept `-ct2` tag. This is written in the release notes until GA.

**If GN is not green two weeks before G5** (D20): v0.8.0 ships the bridge on GPU with native
behind `backend = "native"`, and steps 1–7 run unchanged in v0.8.x.

## 8. Upstream contribution plan (Apache-2.0, D18)

**Rules.** Offer upstream first, never wait for acceptance. Only Apache-2.0 code is offered; no
AGPL file is copied into a proposal. NOTICEs travel with the code. Each proposal cites the
upstream code it touches and our measured need. Every write to a repository we do not own needs
the owner's approval and follows that project's contribution terms.

| Target | What | Shape | When |
|---|---|---|---|
| **avencera** (design question first) | Whether they want a Whisper family on cudakit, and as what: a new repository beside scriptrs, or a module of scriptrs | one design issue with the kernel inventory of §2.4 and the lane design of §2.2 | week 2, so their answer can still shape names and crate boundaries |
| **avencera** (code) | `ot-whisper-kernels` and its tier crates as one self-contained `cudakit_build::Project` (WN-11); and, if DN-2 is answered "Apache-2.0", the `ot-whisper` runtime with its bench, renamed to a neutral name | a repository or PR in the shape they chose; our engine then depends on the upstream crate at an exact pin, mirrored in `attevon-llc` like the other avencera crates (R1) | after GN |
| **avencera/cudakit** | (1) An FP16/BF16 strided-batched matmul plan, if `wenc_xkv_pack` or LN-K shows we needed it (F6). (2) The pinned `HostStaging` helper, which scriptrs has privately (`src/cuda.rs:88`) and we re-implement. (3) A guide section on decode lanes: step state read from device memory, multi-step graphs, per-span capture. (4) A note that the GELU epilogue is not `nn.GELU`'s exact form, with our exact kernel | small PRs with tests | after N1, when we know what we really needed |
| **avencera/scriptrs** | A shared fused-attention core with the head dimension (64 or 128) as a constant and the relative-position term optional, if LN-B1's kernel and theirs can share code | PR, only if it removes code on both sides | after N3 |
| **hayatree/mimizuku** | Credit in NOTICE. Report what we learn: sm_86 results, the per-row position and history-table generalisation, the group K/V read, anything that looks like a bug. Offer the cuda-oxide translation | issue, optional PR (their licence is MIT OR Apache-2.0) | after N1 |
| **NVlabs/cuda-oxide** | A float `erf` intrinsic (F9), and a minimal repro for any codegen problem found | issue or PR | when found |
| **SYSTRAN/faster-whisper** | A documentation issue: the batched pipeline uses only the first temperature and drops `hallucination_silence_threshold` (F12), if not already reported | issue | optional |

**Mechanics.** One row per proposal in `engine/upstream/UPSTREAM_PRS.md` (L1-I's file): target,
link, state, whether v0.8.0 works without it. SPDX headers and `cargo-about` output are checked
by L1-A's gates. If we ever carry a cudakit patch, L1-J's rule applies: the pin equals an
upstream tag plus exactly the listed patches, checked in CI. Nothing in this track needs an
upstream change to reach GN.

## 9. Timeline, what makes it slip, risks

| | Target | Committed (about 80% confidence [E]) |
|---|---|---|
| N0 S11 verdict | 2026-12-31 | 2027-01-08 |
| N1 | 2027-01-09 | 2027-01-16 |
| N2 | 2027-01-30 | 2027-02-12 |
| N3 | 2027-02-06 | 2027-02-19 |
| **GN** | **2027-02-12** (10 weeks from T0) | **2027-02-26** (12 weeks) |
| Bridge deleted | 2027-02-19 | 2027-03-05 |

The clean-room design estimated 10–14 weeks for this track, running beside its spike milestone
[CR §12], and the survey 3–3.5 months for one engineer after the spike [WS §5]. This plan aims
at the short end: 10–12 weeks from the day the spike started. The gain comes from three things:
production lanes start during the spike; up to six lanes code at once; and semantics are pinned
on CPU against CTranslate2 before kernels exist.

**What would make it slip, most likely first:**

| # | Cause | Effect | What limits it |
|---|---|---|---|
| S1 | **Fewer than three kernel legs a week.** Lanes cannot run a GPU; a kernel bug found on Friday and re-tested the next Thursday costs a week | day for day on N1 and N2 | Legs on GPU 2 when it is idle (same sm_86). The leg is one command and under 30 minutes. DN-1 |
| S2 | **Waves 1–2 are later than this track.** LN-C5 and LN-D need L1-G2, L2-B, L2-C and L2-L; GN's G2 rows need the engine's job path | GN = the G2 sweep infrastructure + 2 weeks, whatever N3's date | WN-10: N1–N3 are measured standalone, so only the last step waits. §2.6 lists what to pull forward |
| S3 | **S11 has one measurement window, at its end.** Three weeks of kernel code meet a GPU for the first time in M0-N | N0 later by one to two weeks; N1 is less affected because the cuda-oxide kernels get their own legs from week 2 | DN-6: three short S11 checkpoints (encoder, decode, words) |
| S4 | **cuda-oxide friction**: `erf`, static shared memory, generics over the head dimension, the nightly pin | days per item, on LN-B1 | Three GELU options ranked in §5.2; scriptrs' kernels show every other instruction we need; the `.cu` PTX is a working fallback for any single kernel, loaded by identity |
| S5 | **Token identity below the gate for reasons that are not ties** | one to two weeks | FP32 oracle mode; the `.cu` oracle to bisect; mimizuku reached identity with this rounding discipline [P] |
| S6 | **Device beam search does not match CTranslate2** on real models though it matches on the synthetic one | N2 by up to a week | The gate on real models is WER, not token identity; the floor on faster-whisper identity catches regressions |
| S7 | **Throughput below faster-whisper at beam 5 on large-v3** (the decoder is memory-bound, §2.5) | N3, GN | LN-H items 3–4; the gate there is 0.9× |
| S8 | **Holiday weeks** (weeks 3–4) with no coordinator legs or merges | up to two weeks on N0 and N1 | Front-load CPU-only work (LN-A, LN-C3, the references) into those weeks |
| S9 | **Scope added mid-track** (sequential long-form, CPU native, CTC refinement) | weeks each | §2.1 lists them as out of scope, with reasons |

**Risks not about schedule:**

| Risk | Mitigation |
|---|---|
| Output changes with batch neighbours because cuBLASLt picks algorithms per shape | Persisted algorithms per shape (WN-9); the determinism rows at N1, N2 and GN |
| VRAM on 12 GB with large-v3 at beam 5 | Leases per lane shape; `G = 4` default for large-v3; shrink and retry once |
| Licences of fine-tunes | The manifest carries the licence id; CrisperWhisper is never bundled and never offered on the hosted profile (D4) |
| A CUDA fault in a new kernel wedges the card | Kernel legs follow the root `CLAUDE.md` rules: no kill, stop the container; new kernels run first on GPU 2 when it is idle, never on GPU 0 |
| The spike's code leaks into production as a second path | N1 deletes `tools/engine-spikes/whisper-native/` in the same merge that proves parity |

## 10. Owner decisions and edits to other documents

**Decisions asked of the owner** (recommendation first):

| # | Question | Recommendation | Trade-off |
|---|---|---|---|
| DN-1 | Kernel legs: keep "lanes never touch a GPU" and have the coordinator run three short legs a week, or name one serial leg-runner agent allowed on GPU 2 when idle? | **Keep the rule, commit to the cadence.** Revisit if the cadence is missed two weeks running | A leg-runner shortens the loop but adds a second GPU user to schedule around |
| DN-2 | Licence of the `ot-whisper` runtime crate (not the kernels) | **Apache-2.0**, so it can be handed to avencera with the kernels; the engine adapter and `words.rs` stay AGPL-3.0 | D18 names only `engine/kernels/` and patches. AGPL keeps the runtime ours alone, and then only the kernels are useful upstream |
| DN-3 | `t4-16g` after LN-E | **LN-K before LN-E**: T4 runs native on the sm_75 tier; its speed is measured in Wave 6 | Keeping a CT2 GPU path for T4 alone contradicts D14 and keeps the `-ct2` image |
| DN-4 | Temperature fallback default | **Off for the parity rows** (v0.7.0 never had it, F12). Turn it on by default only if the GN fallback row shows WER not worse, fewer quiet-set hallucinations, and a throughput cost under 5% | On by default changes output against v0.7.0 on some files |
| DN-5 | Cut line for GA | Confirm D20: if GN is not green two weeks before G5, v0.8.0 ships the bridge on GPU | — |
| DN-6 | S11 measurement | **Three short checkpoints** inside the spike instead of one M0-N window | Three small GPU windows instead of one |
| DN-7 | Where native weights come from | **Export on the operator's machine at provisioning**, from the upstream Hugging Face safetensors pinned by revision and sha256. One path for stock models and fine-tunes, nothing redistributed, about a minute of CPU once | Publishing pre-exported weights (as avencera does for Parakeet) is faster to provision but adds hosting and a redistribution duty, and cannot cover operator-supplied fine-tunes |

**Edits other documents need** (not made by this pass):

| Document | Edit |
|---|---|
| [MP §9] "Track WN" | Replace the four-row table with the lane overview of §5.0; "Starts after S11" becomes "LN-A and LN-C3 start now; kernel lanes start with the L1-A/L1-G scaffolds". Lane count: WN 4 → 16 (1 conditional); total 65 → 77 |
| [MP §8.2] GN row | "Temperature fallback" is a measured row of its own, not part of the parity rows (F12); add the token-identity and determinism rows of §3.2 |
| [MP §3.11.4] | `t4-16g`: native on the sm_75 tier after LN-K (DN-3) |
| [MP §9] L1-G | Do not wait for the S11 report; its first commit is a prerequisite of LN-B1 |
| [MP §9] L2-B | `hallucination_silence_threshold` has no effect in the batched path being ported (F12); keep the option for the word module only if a caller can reach it |
| [WS §3.1, §5] | 23 kernels; `enc_flash` uses 46 KB of shared memory |
| [W0 §6A] | S11 checkpoints (DN-6); the spike's oracle script moves to `scripts/wn_oracle/` at N1 |
| [W1 §2.1] | Add `ot-whisper`, `ot-whisper-bench`, `ot-whisper-ptx-sm75`, `ot-whisper-ptx-sm80` to the crates L1-A creates and to its layering test; `engine/xtask kernels` takes `--project` |
| [W2 §2.5] | The model manifest needs a `source` per runtime (CT2 directory against Hugging Face safetensors) |
| [W2 §2.6] | "LN-C reuses prompt builder and tokenizer unchanged" is confirmed here (WN-10); add "`ot-whisper` takes token ids; segment splitting by timestamp tokens and temperature fallback are LN-C3's" |
| `v080_tracker.md` | A WN row per lane and per leg |

## 11. Standards and cleanup

| Standard | How it is checked here |
|---|---|
| Rust gates (fmt, clippy `-D warnings`, `missing_docs`, `cargo test --locked`, `cargo deny`) | L1-A's hooks on every WN crate |
| Kernels: built offline, artifacts committed, a host reference, a parity test, a caller | `cargo xtask kernels check --project whisper` in CI; the `entry_points.txt` test; the review question "who calls this kernel?" |
| Tests that can fail | every brief names its red-first test; `scripts/audit-tests.py` on the Python tests |
| Docs before hand-rolling | the "Read first" list and `Docs:` trailers; libraries used instead of own code: `safetensors`, `memmap2`, `flate2`, `tokenizers` (bench only), cuBLASLt through cudakit; L2-B's prompt builder, tokenizer, planner and word module instead of second copies |
| No two paths for one job | the spike crate deleted at N1; one bias path kept in LN-C1; one word module; the GPU bridge deleted at N5 |
| Configuration | lane and graph knobs are engine TOML (infrastructure); model choice and decode options stay DB-backed and per request |
| Efficiency budgets | the transfer rows of §3.2 under `wn.` and `eff.` keys |
| GPU rules | legs refuse GPU 0; nothing is killed; GPU 2 only when idle |
| Where files live | worktrees in `.claude/worktrees/`, cargo targets and scratch in `.claude/tmp/`, large oracles in the main checkout's git-ignored `benchmark/results/v080/wn/` |

**This planning pass** created this document only: no worktree, branch, container, commit or
GitHub write. Its reference clones lived in the git-ignored scratch `.claude/tmp/wn/`.

## 12. References

Read at these commits for this plan:

- hayatree/mimizuku `0a0aceddb2f4a9670388ca2eaa93d4a074f8365e` (2026-10-26): `kernels/whisper.cu`,
  `src/{model,transcribe,align,dev,gpu}.rs`, `scripts/hf_reference.py`, `NOTICE`, `README.md`.
  https://github.com/hayatree/mimizuku
- avencera/scriptrs `859cea0ec49e8de73c8acf69007b2c39645c477a` (2026-11-23, 0.5.1):
  `crates/scriptrs-cuda-kernels/`, `src/cuda/{batcher,decoder,kernels,quant}.rs`,
  `src/cuda/encoder/attention.rs`, `src/scheduler.rs`, `justfile`, `README.md`.
  https://github.com/avencera/scriptrs
- avencera/cudakit `ba44686394c7a030f617b11e79a186a6844ff865` (2026-11-07, 0.3.0):
  `docs/{guide,design}.md`, `crates/cudakit/src/{matmul,graph,runtime,tier,tensor,artifact}.rs`,
  `crates/cudakit-build/`. https://github.com/avencera/cudakit
- avencera/speakrs `f359ab16a9c5f6fe4af423801c9f9a5bfd09c691` (2026-11-23):
  `crates/speakrs-cuda-kernels/{Cargo.toml,src/fbank.rs,src/fbankdft.rs}`,
  `crates/speakrs-ptx-sm80/`. https://github.com/avencera/speakrs
- NVlabs/cuda-oxide `918bbde123671153b29a89542f1781f1c7494c14` (2026-10-01, the rev scriptrs
  and speakrs pin; nightly-2026-08-28): `cuda-oxide/crates/cuda-device/src/{wmma,convert}.rs`,
  `crates/cuda-oxide-codegen/tests/libdevice_linking.rs`, the book's
  `appendix/supported-features.md` and `compiler/lowering-pipeline.md`.
  https://github.com/NVlabs/cuda-oxide
- SYSTRAN/faster-whisper `6cb639e70786aea42b9233006ae60eaf07190bdb` (2026-11-12, version
  1.2.1): `faster_whisper/{transcribe,feature_extractor,audio,vad}.py`.
  https://github.com/SYSTRAN/faster-whisper
- OpenNMT/CTranslate2 `270f605ba80d3c4dc5a73e6a40351420b3deab25` (v4.9.2):
  `src/models/whisper.cc`, `src/decoding.cc`. The baseline runs 4.8.4; LN-B4 and LN-C3 read
  that tag. https://github.com/OpenNMT/CTranslate2
- Not re-read here, cited from [WS §10]: jkawamoto/ctranslate2-rs `5d42b01`, huggingface/candle
  `27c7147`, Dao-AILab/flash-attention `cee7060`. `openai/whisper` and `transformers` are cited
  by file; the lanes record the commit or tag they read in their `Docs:` trailers.

Internal: [MP] §3.3–3.7, §3.11, §8.2, §9, §11–13; [W0] §0, §3.0, §6A, §8; [WS] whole; [CR] §5.4,
§5.5, §5.7, §5.8, §12; [RC] §2.1, §2.6, §6; [W1] §0, §2.1 and [W2] §2.2–2.6 (drafts of
2026-12-05). Repository: `backend/requirements-ci.txt`,
`backend/app/transcription/{config,transcriber}.py`.
