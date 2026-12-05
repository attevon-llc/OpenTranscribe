# v0.8.0 survey: Rust Whisper with word-level timestamps, and a native Whisper on cudakit

Status: research, 2026-12-04. No code changed. This is the input to the `ot-whisper` decision in
`v080_cleanroom_engine_design.md` §5.7 and the ASR row of `v080_optimization_plan.md` §3.6–3.7.

Evidence tags: **[M]** measured here or in an earlier spike we ran · **[R]** read in the source at the
commit given in §10 · **[P]** published by the project · **[E]** our estimate.

## 0. Summary

1. **Nothing on the shelf meets the bar.** We need a Rust Whisper on CUDA with cross-request
   batching, a KV cache, beam search, large-v3/turbo/distil/fine-tune weights and
   alignment-head DTW word timestamps. No crate does all of that, and nothing is mature. The
   mature options are bindings: whisper-rs (whisper.cpp) and ct2rs (CTranslate2). The pure-Rust
   GPU ports are either framework examples (candle, burn), CPU or wgpu engines, or one-person
   projects with one commit.
2. **The closest match is `hayatree/mimizuku`** (Apache-2.0 OR MIT, 0.1.0, 2026-10-25, 1 star,
   1 commit) [R]. It is batched Whisper on cudarc with hand-written CUDA (567 lines, about 22
   kernels): a flash-attention encoder on `mma.sync`/`cp.async`, a CUDA graph per decode
   step, alignment-head capture and DTW token timestamps. It reports token-identical output to
   `transformers` on its reference clips. It does not do long-form, beam search, temperature
   fallback or prompts. Its value to us is a **working minimal kernel set and an algorithmic
   oracle**, not a dependency.
3. **The structural blueprint is scriptrs, not a Whisper repo.** scriptrs already has, on
   cudakit: Rust kernels compiled by cuda-oxide, fused tensor-core attention on sm_80,
   cuBLASLt `MatmulPlan` GEMMs, length-bucket encoder graphs and a **decode lane whose rows
   refill as they finish** (`src/cuda/batcher.rs`) [R]. Whisper is a shallower port than
   Parakeet: no rel-pos attention, no LSTM, a fixed 1500-frame encoder.
4. **Recommendation: write `ot-whisper` directly on cudakit, following scriptrs, with mimizuku
   as the kernel and parity reference.** Keep **ct2rs/CTranslate2 as the bridge, the CPU tier
   and the parity reference**, as both design docs already plan. Do **not** build on candle and
   swap its kernels out. Candle has its own CUDA stack, an upstream cudarc that cudakit tells
   applications not to load alongside its fork. It has no batched decode, no DTW and no
   attention fusion in its Whisper model, so almost nothing would survive the swap.
5. **Spike (3 weeks, go/no-go):** turbo and large-v3 in FP16, encoder plus batched greedy decode
   plus alignment-head DTW words, on VAD windows, on the 3080 Ti. Gates are in §8: token
   agreement with `transformers`, WER on AMI test-16 within 0.3 pp of faster-whisper, word
   Δstart on the Karpathy hand labels within 10 ms of faster-whisper's median, throughput at or
   above faster-whisper batched, and VRAM inside the clean-room design's §5.5 memory budget.
6. **Licence flags for the owner.**
   - **CrisperWhisper weights are non-commercial.** v1 is CC-BY-NC-4.0, and 2.0 is under the
     Nyra Non-Commercial Research License; only its inference code is MIT. They can only be
     operator-supplied variants for non-commercial use, never bundled.
   - **The MMS forced-aligner weights are CC-BY-NC-4.0.**
   - The two Rust CTC aligners we found have **no licence file**, so they are read-only
     references.

## 1. Method

- `gh search repos` with about 30 queries (whisper × rust/candle/burn/cuda/wgpu/ort/tch/cudarc,
  ctranslate2, faster-whisper, word timestamps, CTC/wav2vec2 alignment, speech recognition/asr
  in Rust).
- `gh search code`, Rust only, for `alignment_heads`, `median_filter dtw whisper`,
  `cross_attention dtw`, `WhisperDecoder kv_cache`, `large-v3-turbo`, `faster-whisper` and
  `CrisperWhisper`. This surfaced about 60 repositories that contain Whisper code. Most are
  apps that vendor whisper.cpp, candle or ONNX. The ones below are the engines.
- Web search for published Rust-vs-faster-whisper speed numbers. **None exist** for candle,
  burn, whisper-rs or ORT-from-Rust. The only published native comparisons are whisper.cpp
  against faster-whisper [P].
- Shallow clones (commits in §10) of speakrs, cudakit, scriptrs, dialogrs, mimizuku,
  franken_whisper, wavo, fast-whisper-burn, whisper-burn, ct2rs, ctc-aligner-rs, wav2vec2-rs,
  native-whisperx, ox-whisper, izwi, plus sparse checkouts of candle (Whisper model, example,
  kernels, flash-attn), kalosm/rwhisper, gst-plugins-rs (analytics/whisper) and mistral.rs
  (README: no Whisper). The clones were deleted at the end.
- Hugging Face API for the weight licences, revisions and `alignment_heads` (§6).

## 2. Inventory

Columns: **Kind** is P (pure-Rust inference), B (bindings to C/C++) or A (app over someone
else's engine). Under "Word ts", **DTW** means cross-attention DTW over the alignment heads,
**tok** means token or timestamp-token times only, and "—" means none. Stars and last push are
from 2026-12-04.

| Project | Kind | Framework / GPU | Batch | KV cache | Beam | v3 / turbo | Word ts | Quant | Stream | Licence | Maturity |
|---|---|---|---|---|---|---|---|---|---|---|---|
| **hayatree/mimizuku** | P | cudarc + own `.cu` (flash attn mma.sync, CUDA graphs), sm_80+ | **Yes**, 32 clips | Yes, device counter, one graph replayed | No (greedy) | Yes / yes | **DTW** (`transformers` algorithm, CPU) | FP16 | No | Apache-2.0 OR MIT | 0.1.0, 1 commit, 1★, 2026-10 |
| huggingface/candle `candle-transformers::models::whisper` | P | candle CUDA (cudarc 0.19.10) + Metal/CPU; quantized GGUF variant | Model takes a batch dim; the example decodes batch 1 ("TODO: batch size greater than 1") | Yes (concat) | No (greedy + temperature fallback) | Yes / yes, distil v2/v3 | **tok** (timestamp tokens and rules); no DTW | f32/f16/bf16, GGUF q4–q8 | No | Apache-2.0 OR MIT | 21.5k★, very active; the Whisper model is about 800 lines, little changed |
| huggingface/candle `candle-flash-attn` | kernels | Dao flash-attn v2 sm80 (hdim 32–512, fp16/bf16, split-KV) built with nvcc + CUTLASS | n/a | n/a | n/a | n/a | n/a | n/a | n/a | crate MIT/Apache, kernels BSD-3 | Needs a CUDA toolkit at build time |
| jkawamoto/ctranslate2-rs (`ct2rs`) | B | CTranslate2 4.9.x (CUDA/cuDNN, oneDNN, MKL) | Yes (CT2 batches) | Yes (CT2) | Yes | Yes / yes | **DTW** via CT2 `align`; `generate_segments` adds word assembly (2026-07-31) | int8, int8_float16, fp16, bf16 | No | MIT (CT2 MIT) | 65★, 0.11.4–0.11.5, 100+ commits in 2026, one maintainer |
| tazz4843/whisper-rs | B | whisper.cpp / ggml (CUDA, Vulkan, Metal, CoreML) | No serving batch | Yes | Yes | Yes / yes | DTW token timestamps (experimental, off with flash-attn); faster-whisper-grade words not available | ggml q4–q8, f16 | Partial | Unlicense (whisper.cpp MIT) | 942★, **archived on GitHub 2025-07**, continues on Codeberg (0.16.0, 2026-03) |
| thewh1teagle/sherpa-rs | B | sherpa-onnx (ORT) | Limited | ORT | — | Yes | tok | int8 ONNX | Yes | MIT | 313★, **archived** |
| GStreamer/gst-plugins-rs `analytics/whisper` | P host / ONNX | ORT via `onnxtensorinference` | Per element | Yes (own `kv_cache.rs`) | No | Yes | **DTW** (`alignment.rs`, `timing.rs`) | ONNX | Yes (pipeline) | MPL-2.0 | Part of GStreamer, active 2026 |
| AdrianEddy/fast-whisper-burn | P | burn 0.21 + CubeCL (wgpu/Vulkan/Metal/**CUDA**), own fused CubeCL kernels | **Yes** (all VAD regions in one batch, beams × regions) | Yes | **Yes** | Yes / yes | tok (no alignment-head DTW found) | f32 / mixed f16 | No | MIT | 23★, 1 commit, 2026-11 |
| Gadersd/whisper-burn | P | burn (old), wgpu/tch | No | No | No | ≤ v2 | — | f32 | No | MIT | 357★, **stale since 2023-10** |
| Dicklesworthstone/franken_whisper | P | Own CPU kernels (FrankenTorch); GGML weights; WASM | No | Yes | No (greedy) | Yes / yes | **DTW** | int8 encoder (opt-in) | Yes | **MIT + "OpenAI/Anthropic rider" (not OSI)** | 98★, very active |
| vladkens/wavo | P | wgpu (Vulkan/Metal/DX12), tensor-core matmul on NVIDIA via Vulkan | No | Yes | Search module | turbo | tok ("start time for every token") | Q8_0 GGUF | No | MIT | 52★, active; 0.2 s per 11 s on an RTX 4060 laptop [P] |
| floneum/kalosm `rwhisper` | P | Moved from candle to own `fusor` (wgpu) | Windows of one file | Yes | No | Yes | DTW (median filter is a TODO stub) | GGUF | Yes | Apache-2.0 / MIT | 2.2k★ (umbrella), active |
| moritzbrantner/native-whisperx | A | candle Whisper + ONNX pyannote/Silero | No | candle | No | Yes | WhisperX-style alignment stack | candle | No | NOASSERTION (MIT/Apache files) | 2★, active; WhisperX parity harness worth reading |
| izwi-ai/izwi | A | candle 0.11.1 | Server | candle | — | turbo | not for Whisper | candle | Yes | Apache-2.0 | 492★ |
| huggingface/ratchet | P | WebGPU | No | Yes | No | ≤ v3 | — | q8 | No | MIT | 772★, quiet since 2026-09 |
| MIT-RLX/rlx-models `rlx-whisper` | P | rlx | ? | Yes | ? | ? | DTW (`alignment_heads.rs`) | ? | ? | **GPL-3.0** | 40★, not usable for us |
| ml-rust/boostr, makepad, XENO-CORPORATION/xeno-rt, AdaWorldAPI/oxiwhisper, sparkplugx1904/whisper.rs, lymar/trakktor, npatsakula/svod, kjarni-ai/kjarni, crabbuild/compass | P | Mostly CPU or own small runtimes | — | various | — | various | DTW in several (code search hits) | — | — | mixed | 0–176★; hobby or app-internal engines |
| eclipse005/moss-transcribe-diarize-rs | P | cudarc + own CUDA (Whisper **encoder** + Qwen3 decoder) | ? | Yes | ? | n/a | — | — | — | none | 1★ |
| aon-co-jp/open-cuda `open-cuda-whisper` | P | Own "CUDA alternative" | ? | Yes | ? | ? | ? | ? | ? | none | 1★ |
| whisper.cpp (C++, for reference) | — | ggml CUDA | Parallel beams only, no cross-request batch | Yes | Yes | Yes | DTW (experimental) | ggml | Yes | MIT | 55.9k★ |
| CTranslate2 / faster-whisper (Python, the baseline) | — | CT2 CUDA | Batched pipeline (VAD windows) | Yes | Yes | Yes | DTW + word heuristics | int8/fp16 | No | MIT | The v0.7.0 engine |

**Rust ports of faster-whisper specifically:** none. The only things that reproduce
faster-whisper's word logic in Rust are ct2rs `Whisper::generate_segments`, a partial port (it
caps durations at a median of 0.7 s and 2× the median; we found no punctuation merge), and the
apps that call CT2.

**Rust forced aligners (CTC / wav2vec2 / MMS):**

| Project | Runtime | Model | Licence | Note |
|---|---|---|---|---|
| eclipse005/ctc-aligner-rs | cudarc + precompiled PTX + cuBLAS; CPU gemm/rayon | `MahmoudAshraf/mms-300m-1130-forced-aligner` | **No licence file**; the model is **CC-BY-NC-4.0** | Port of `ctc-forced-aligner`; matches the Python per frame [P] |
| Djoe-Denne/wav2vec2-rs | candle or ORT; Viterbi on CPU/wgpu/CUDA, zero-copy ORT path | any wav2vec2 CTC | **No licence file** | Banded Viterbi O(T·S), confidence scoring |
| ultrasaurus/forced-alignment-rs | ? | ? | Apache-2.0 | 0★, early |
| xycld/lyric-align | ONNX | CTC | Apache-2.0 | lyrics-focused |
| eclipse005/ctc-forced-aligner-wgpu, qwen3-aligner-wgpu | wgpu | omniASR-CTC, Qwen3-ForcedAligner | Apache-2.0 | 1★ each |

None of them is a dependency candidate. A CTC aligner is also not needed for Whisper: the
alignment heads give faster-whisper-grade timing (40 ms median Δstart on our hand labels [M]).
CTC is worth revisiting only as an **optional refinement pass** for English, as CrisperWhisper's
`[align]` extra does. It would use a commercially licensed wav2vec2 checkpoint, not MMS.

## 3. Deep dives

### 3.1 mimizuku: the minimal correct kernel set

- **Shape.** About 3,300 lines of Rust, with cudarc as the only dependency. WAV, resampling,
  log-mel (DFT accumulated in f64 on the CPU), safetensors, JSON and BPE are all in-tree.
  `kernels/whisper.cu` has 22 kernels: `layernorm`, `add_layernorm` (residual fused with the
  next norm), `gelu_inplace`, `fill_bias`, `add_pos`, `im2col1/2` (conv stem as GEMM),
  `softmax_rows`, `enc_flash` (64×64 tiles, `mma.sync`, double-buffered `cp.async`, head
  dim 64), `embed`, `kv_write`, `self_attn`, `cross_scores` / `cross_pv` / `cross_combine`
  (split over the 1500 frames, with the alignment-head probabilities written on the way),
  `argmax_tok` (suppression plus done flags), `advance` (device position counter) and `gemv_*`
  for small-batch decoder projections. The GEMMs are cuBLAS.
- **Graphs.** Decoder kernels read the step position from device memory, so **one captured
  graph replays every step**. This is the same trick scriptrs uses.
- **Cross-attention K/V** for every decoder layer is computed once per clip after the encoder
  and laid out for sequential reads. They are the dominant memory traffic of a decode step.
- **Parity discipline.** It rounds to fp16 exactly where PyTorch does, so tokens are
  bit-comparable with `transformers`. It reports: identical tokens and token timestamps on
  large-v3 (ja + LID), turbo, small and tiny.en; 63/64 Japanese clips identical; 98% of
  1,663 word timings identical, maximum difference 0.06 s [P]. Its `scripts/hf_reference.py`
  plus `--ref` is a ready-made per-stage parity harness.
- **Gaps.** 30 s clips only, greedy only, no timestamp tokens, prompts or fallback, CLI only, no
  scheduler, and `transformers`' token-timestamp algorithm rather than faster-whisper's word
  heuristics. It was tested on GB10 (sm_121), and compiles PTX for `compute_80`.
- **Use:** read and port its kernels into cuda-oxide Rust or `.cu` tier crates (the licence
  allows it; keep its NOTICE). Use its reference harness for our parity tests.

### 3.2 candle-transformers Whisper (+ candle-kernels, candle-flash-attn)

- **The model** (`model.rs`, 400 lines) is a faithful port of `openai/whisper/model.py`: concat
  KV cache, unfused attention (matmul → softmax → matmul), HF safetensors names. A quantized
  GGUF twin exists. The example supports tiny…large-v3, **large-v3-turbo and distil-large-v2/v3**
  and timestamp-token rules. It decodes **batch 1** and has no beam search and no DTW.
- **candle-kernels** are generic elementwise, reduce, conv, indexing and GGUF matmul kernels.
  None is Whisper-specific or attention-fused.
- **candle-flash-attn** vendors Dao's flash-attention v2 sm80 kernels (hdim 64 included,
  BSD-3). They build with nvcc and CUTLASS, which **breaks the driver-only / no-toolkit build
  rule** that cudakit exists for. The Whisper model does not call them.
- **Why not "start from candle, replace hot kernels":**
  1. candle's `CudaDevice` owns its stream and allocator on upstream `cudarc` 0.19.10. cudakit
     re-exports its own fork (`cudakit-cudarc`, same crate name) and its README says not to
     load both, because each opens its own cuBLAS. Zero-copy hand-off of device buffers to
     speakrs/scriptrs would go through raw pointers across two allocators.
  2. Every piece that makes a serving engine is missing, and every hot op would be replaced:
     batched decode with row refill, graph capture, fused attention, split-K cross-attention
     with head capture, and device-side logit rules. What would remain is the weight-name map
     and the module structure, both of which mimizuku and the HF config already give.
  3. Candle is useful as a **CPU/Metal reference** and for reading the timestamp-rule code.
- Verdict: a reference, not a base.

### 3.3 ct2rs / CTranslate2: the bridge (already planned)

- ct2rs 0.11.x pins CTranslate2 as a submodule (`270f605`, 4.9.x) and exposes `Whisper::encode`
  through the generator, `generate`, `detect_language` and **`align(encoder_output,
  start_sequence, text_tokens, num_frames, median_filter_width)`**, which returns
  `(token_x, frame_x)` pairs and per-token probabilities [R `ct2rs-sys/src/sys/whisper.rs:442`].
  - **Correction to `v080_cleanroom_engine_design.md` §5.7.** It says ct2rs "does not
    document `align`" and plans to bind the four calls ourselves. `align` is public and
    documented in 0.11.x, so a custom `cxx` bridge is probably unnecessary. Spike S3 should
    check the pinned CT2 version, not the binding.
- `generate_segments` (2026-07-31) adds word grouping and a median-duration clamp. It is not
  the full faster-whisper `add_word_timestamps` (punctuation merge, sentence-boundary clipping,
  `hallucination_silence_threshold`), so the optimization plan's "port about 200 lines" for
  L2-B still stands.
- Batching: CT2's batches are whole `generate()` calls, so there is no row refill.
- Libraries: libcudart and cuDNN. This is why it ships as the `-ct2` image flavour in the
  design.

### 3.4 fast-whisper-burn (burn + CubeCL)

- This is the only pure-Rust project with **batched beam search** on GPU: regions × beams as
  one batch. It has temperature fallback on degenerate regions, Silero VAD, and fused CubeCL
  kernels (mixed-precision LayerNorm, softmax, single-query decode attention, LSTM).
- Its reported speed is relative only: ~6× from batched greedy on base.en, ~2× for beam [P].
- No alignment-head DTW was found. It brings burn/CubeCL's own CUDA runtime, so it has the
  same two-runtime problem as candle, and it has one commit.
- Useful ideas: region batching with per-region fallback, and fused QKV in the decoder.

### 3.5 Others worth one line each

- **franken_whisper**: an impressive CPU engine with DTW and a 2.99× whisper.cpp claim [P]. Its
  licence rider excludes named companies, so it is not OSI. Not usable.
- **wavo**: a good wgpu/Vulkan single-file engine (Whisper, Parakeet, GigaAM) with token
  times. No batching, no CUDA.
- **GStreamer analytics/whisper**: the cleanest MPL-2.0 Rust port of the DTW and timing logic
  (`alignment.rs`, `timing.rs`), over ORT.
- **whisper-rs**: maintained on Codeberg, slowly. It has no cross-request batching and
  whisper.cpp's DTW is experimental. Already rejected in the plan.

### 3.6 scriptrs: the blueprint we follow (not Whisper)

- `crates/scriptrs-cuda-kernels` is a standalone crate compiled offline by cuda-oxide
  (`NVlabs/cuda-oxide` rev `918bbde`, nightly-2026-08-28), one feature per **kernel area**
  (`attention`, `decode`, `encoder`, `quant`), each emitted as one PTX plus exact-arch cubins
  in tier crates (speakrs has `ptx-sm75`, `sm80` and `sm120`).
- `attention.rs` holds a fused, rel-pos, online-softmax attention on `mma_m16n8k16_f32_f16` +
  `ldmatrix` + `cp.async`, with **HEAD_DIM 128** and KEY_TILE 64. Whisper needs the same
  kernel **without rel-pos and with HEAD_DIM 64**, which is a simplification.
- `batcher.rs` holds encoder length buckets (Whisper does not need them: always 3000 mel
  frames to 1500 positions), power-of-two batch graphs, and a `DecodeLane` with `Admission` and
  refilling rows. **This is the continuous-batching decode lane that CT2 cannot provide.**
- cudakit gives `MatmulPlan` (cuBLASLt, FP16 operands, FP32 accumulate, fused bias/GELU,
  tuned and persisted algorithm), `MatmulCache`, `Gpu::capture` (graphs), `DeviceTensor` and a
  driver-only `Profile`. There is no cuFFT, so the log-mel DFT goes through a GEMM or our own
  kernel, as speakrs' `fbankdft` area does.

## 4. Weight variants the runtime must accept

| Model | Licence | Mel bins | Dec layers | `alignment_heads` (HF `generation_config.json`) | HF revision |
|---|---|---|---|---|---|
| openai/whisper-large-v3 | Apache-2.0 (HF card) | 128 | 32 | 10 heads in layers 7–25 | `06f233f` |
| openai/whisper-large-v3-turbo | MIT | 128 | 4 | `[[2,4],[2,11],[3,3],[3,6],[3,11],[3,14]]` | `41f01f3` |
| distil-whisper/distil-large-v3.5 (and v3) | MIT | 128 | 2 | all 20 heads of layer 1 | `728a769` |
| nyralabs/CrisperWhisper (v1) | **CC-BY-NC-4.0** | 128 | 32 | same list as large-v3 | `5a513ff` |
| nyralabs/CrisperWhisper2.0_large / _turbo | **Nyra Non-Commercial Research License** | 128 | 32 / 4 | own retrained lists (e.g. turbo `[[2,11],[1,1],[2,8],…]`, 10 heads) | `f4334f6` (large) |
| openai/whisper-small / base / tiny | MIT | 80 | 12 / 6 / 4 | per-model lists | — |

Consequences:

- `alignment_heads` is **data in the weight manifest**, read from `generation_config.json`,
  never a constant. The head count varies from 6 to 20.
- Mel bins (80 or 128) and decoder depth are runtime dimensions. Encoder width and heads are
  1280/20 for every large variant, and the head dim is 64 for every size.
- A "fine-tune loaded as a weight variant" works only if it keeps the architecture. That holds
  for CrisperWhisper and for most community fine-tunes in HF format.
- CrisperWhisper 2.0's quality claim (29.6 ms word-timing error [P]) comes from supervised heads
  plus optional CTC refinement. The heads come for free through the manifest; the refinement
  does not.
- **CrisperWhisper weights cannot ship in OpenTranscribe.** At most, an operator downloads them
  for a non-commercial deployment, with the licence shown in the catalogue.

## 5. What a Whisper on cudakit needs: kernel and component inventory

Assumptions: one engineer who already knows cudakit and cuda-oxide. Days are engineering days
including unit and parity tests [E]. **Source to borrow:** M = mimizuku (Apache/MIT),
S = scriptrs/speakrs (Apache-2.0), C = candle (Apache/MIT), F = Dao flash-attention via candle
(BSD-3), W = openai/whisper or faster-whisper (MIT), T = transformers (Apache-2.0). All are
compatible with AGPL-3.0 distribution; keep the NOTICEs.

| # | Component | Device / host | Notes for sm_86 (3080 Ti, 99 KB smem per block, mma.sync m16n8k16, no FP8) | Borrow | Days | In spike? |
|---|---|---|---|---|---|---|
| 1 | Weight export + loader | host | `xtask export-whisper`: HF safetensors → fused QKV (the K bias is absent in Whisper, so zero-fill), FP16, manifest with dims, mel bins, alignment heads, tokenizer and SHA-256; mmap and one upload per process (shared weights) | M `st.rs`/`model.rs`, S `stored.rs` | 3 | yes |
| 2 | Tokenizer, prompt builder | host | HF `tokenizers` crate on `tokenizer.json`; sot/lang/task/notimestamps; prompts and hotwords as faster-whisper builds them | W, M `tok.rs` | 1.5 | partial |
| 3 | Log-mel (80/128) | device | Hann 400 / hop 160 / power / mel / log10 / clamp max−8 / (x+4)/4. DFT as a cuBLASLt GEMM against a precomputed basis (no cuFFT in driver-only), then mel GEMM and a reduce kernel for the per-window max | S `fbankdft` pattern, W `audio.py` | 3 | yes |
| 4 | Conv stem | device | conv1d(k3) + GELU, conv1d(k3, s2) + GELU as im2col + `MatmulPlan`; add sinusoidal positions | M `im2col1/2`, `add_pos` | 1.5 | yes |
| 5 | LayerNorm, residual + LN fused | device | FP16 in, FP32 stats, FP16 out | S `encoder_layer_norm_f16`, M `add_layernorm` | 1 | yes |
| 6 | GELU | device | **Exact erf GELU.** cuBLASLt's GELU epilogue is the tanh approximation, so check parity before fusing; otherwise run a separate kernel | M `gelu_inplace` | 0.5 | yes |
| 7 | Encoder attention (non-causal, T = 1500, hdim 64, 20 heads) | device | Flash v2-style online softmax; 64-row Q tiles, double-buffered K/V via cp.async; about 26 KB smem at 64×64 tiles, comfortably inside sm_86 | S `attention_rel_pos_f16` minus rel-pos (HEAD_DIM 128 → 64), M `enc_flash`, F for tiling ideas | 5 | yes |
| 8 | Linear layers | device | `MatmulPlan` FP16×FP16→FP16 with FP32 accumulate and fused bias; `tune_matmul` per shape; GEMV path for decode at B ≤ 8 if cuBLASLt is slow there | cudakit, M `gemv_*` | 1.5 | yes |
| 9 | Cross-attention K/V precompute | device | One GEMM per decoder layer at window admission; layout `[layer][window][1500][2·1280]` for sequential reads | M | 1 | yes |
| 10 | Decoder embed + positions | device | Token + learned positions, position read from a device counter (graph-replayable) | M `embed` | 0.5 | yes |
| 11 | Decoder self-attention with KV cache | device | One query per row; per-row lengths; slot-indexed cache so a row refills without moving others; beams index a shared prefix | M `kv_write`, `self_attn`; S decode lane | 3 | yes (greedy) |
| 12 | Decoder cross-attention + alignment-head capture | device | Split-K over 1500 frames with a combine pass; writes softmaxed probabilities of the manifest's heads to an `[row][head][step][1500]` buffer only when capture is on | M `cross_scores/pv/combine` | 3 | yes |
| 13 | Logits + rules | device | Tied-embedding GEMM (51,866 × 1280); suppress_tokens, suppress_blank at step 0, no-speech prob at step 0, log-softmax, argmax / top-k per row; timestamp rules only if timestamp mode is kept (the batched pipeline runs `without_timestamps`) | M `argmax_tok`, C timestamp rules, W | 3 | greedy only |
| 14 | Greedy batched decode + graph per batch class | device + host | Graph per B ∈ {1, 2, 4, 8, 16, 32}; done flags on the device; check every N steps | M, S `STEPS_PER_CHECK` | 2 | yes |
| 15 | **Continuous-batching decode lane** | host + device | Rows = (window, beam); admission at step boundaries; cross K/V slot per window; live priority hook for the engine scheduler | S `batcher.rs` `DecodeLane` | 6 | no (fixed batches in the spike) |
| 16 | Beam search (default 5) | device top-k + host | Per-group log-softmax + top-k on the device; parent pointers and periodic cache compaction on the host; length penalty and patience as faster-whisper | W, fast-whisper-burn (idea) | 7 | no |
| 17 | Temperature fallback, compression ratio, avg-logprob, no-speech, repetition / no-repeat-ngram | host (+ device sampling) | Port of faster-whisper `generate_with_fallback`; re-queue only failed windows | W | 3 | no |
| 18 | Language ID | device + host | Encoder + one decoder step over the language tokens; LID for the Parakeet router | W, M (`--language auto`) | 1.5 | yes (cheap, already in M) |
| 19 | **Word timestamps** | device + host | Teacher-forced pass over `[sot…, notimestamps, text, eot]` with capture on (or capture during greedy when no fallback fired). On the device: softmax, z-norm over tokens, median filter w = 7, mean over heads. On the host: DTW on `tokens × frames`, then a port of faster-whisper `add_word_timestamps` (punctuation merge, median-duration clamp, sentence-boundary clipping) | W `timing.py`, faster-whisper `transcribe.py`, M `align.rs`, GStreamer `timing.rs` (MPL, read only) | 4 | yes |
| 20 | VAD-window pipeline | host | Silero (already in the engine) → windows ≤ 30 s → batches, the same as `BatchedInferencePipeline` | engine | 1 | yes (reuse spike harness) |
| 21 | Translate task | host | Task token only | W | 0.5 | no |
| 22 | INT8 weights (W8A16) for 4–6 GB cards | device | Optional; scriptrs' `quant` area has INT8/FP8; on sm_86 only INT8 is useful | S `quant.rs` | 6 | no |
| 23 | Tier crates (sm_75 / sm_80 / sm_86 cubins + PTX) | build | sm_75 has no `mma m16n8k16`/`cp.async`, so it needs a non-flash attention fallback, as speakrs keeps tiers; sm_86 cubin pinned for the dev card | cudakit-build | 2 | sm_80 PTX + sm_86 cubin only |
| 24 | Parity and benchmark harness | host + Python oracle | Stage-by-stage diff against `transformers` FP32/FP16 (M's harness); WER, word timing, RTF and VRAM against faster-whisper on the fixtures in §8 | M `hf_reference.py`, Wave 0 scorer | 4 | yes |

Totals [E]:

- **Spike scope** (rows 1–14 greedy, 18–20, 23–24 partial): ≈ 37 engineer-days of full work.
  The spike does about 15 of them by porting mimizuku's kernels rather than writing fresh
  ones, deferring tuning, and using fixed batches.
- **Production** (all rows except 22): ≈ 60–70 engineer-days. With INT8: ≈ 70–75. That is
  roughly **3–3.5 months for one engineer** after a successful spike, including the parity work.

Throughput sanity check [E]: a turbo encoder pass is about 2.3 TFLOP per 30 s window (635 M
encoder parameters × 2 × 1500, plus attention). At 30–35 TFLOP/s effective FP16 on a 3080 Ti
(GeForce Ampere runs FP16 tensor ops with FP32 accumulate at half rate), that is about
70 ms per window, a ceiling of about 400× RT for the encoder. Turbo's 4-layer decoder is
memory-bound on cross K/V (≈ 31 MB per window per step), so batching is what makes it cheap.
faster-whisper batched turbo measured about 105× on an A6000 [M, clean-room design §3.2]. Matching or
beating it is plausible; beating it by a wide margin on large-v3 (32 decoder layers) depends
on the decode lane.

## 6. Options compared

| Path | What it is | Pros | Cons | Verdict |
|---|---|---|---|---|
| A. candle base, swap hot kernels | candle-transformers Whisper + our kernels | Quick first output | Second CUDA stack (upstream cudarc, own allocator and streams) next to cudakit; batch, graph, fused attention, capture, logit rules and decode lane would all be rewritten; flash-attn needs a toolkit build | **No** |
| B. **Straight cudakit port** | `ot-whisper` + `ot-whisper-kernels` in the scriptrs pattern; port mimizuku's kernels; continuous-batching decode lane | One context, allocator and graph story with speakrs/scriptrs; zero-copy hand-off; driver-only image; row-refill batching CT2 cannot do; Whisper is about 22 kernels | 3–3.5 engineer-months to production; we own parity | **Yes, gated by the spike** |
| C. Bridge first (ct2rs) | CT2 Whisper inside the Rust engine | v0.7.0-identical output immediately; CPU int8 tier; parity reference | libcudart + cuDNN; no row refill; separate image flavour | **Yes, in parallel (already L2-B)**, and kept as the CPU tier and kill switch |
| D. Adopt mimizuku as a dependency | Use the crate | Works today for ≤ 30 s greedy | 1 commit, CLI only, own cudarc (not cudakit), no beam or fallback | No; port and credit instead |
| E. fast-whisper-burn | burn/CubeCL | Batched beam exists | Third runtime; no DTW; 1 commit | No |

**Recommendation: B, with C running in parallel.** Concretely:

1. Keep L2-B (ct2rs) as planned. Drop the custom `cxx` bridge, since `Whisper::align` is already
   public. Finish the faster-whisper word-assembly port on the host. **Write that port once and
   share it with path B**, because the host half of row 19 is identical.
2. Run the §8 spike on path B in parallel with Wave 2. On **go**, `ot-whisper` replaces CT2 as the
   GPU default once it passes the G2 Whisper rows; CT2 stays as `-ct2` / CPU. On **no-go**, CT2
   stays the GPU Whisper for v0.8.0. Native Whisper moves to the next release with the spike
   report as its plan. That is the optimization plan's current position, so nothing else moves.
3. Kernel language: follow the blueprint with **cuda-oxide Rust kernels** in an
   `ot-whisper-kernels` crate built by `cudakit-build`. To save days, the spike may compile
   mimizuku's `.cu` with nvcc to PTX offline and load it through `Runtime::load_embedded`;
   cudakit loads PTX by identity and does not care which compiler made it. The production lane
   translates to cuda-oxide only if the owner wants a single kernel toolchain. Record that
   choice in the spike report.

## 7. Risks

| Risk | Mitigation |
|---|---|
| FP16 drift changes tokens versus faster-whisper (CT2 FP16 is not PyTorch FP16) | Parity is judged by WER and word timing against faster-whisper, and token-exact only against `transformers` in the oracle tier. mimizuku shows rounding-point discipline reaches token identity |
| cuBLASLt picks different algorithms per batch shape, so tokens vary with batch neighbours | scriptrs documents this. Pin algorithms per shape (`MatmulCache` + tune file) and test determinism across batch sizes |
| Decode-step overhead dominates at small batch | One graph per batch class; GEMV kernels for B ≤ 8; measure in the spike |
| Word-timing heuristics differ subtly from faster-whisper | Port faster-whisper `add_word_timestamps` verbatim and diff word lists against faster-whisper on the same tokens (feed CT2 tokens into our DTW) |
| sm_75 (Turing) tier | Fallback attention without mma m16n8k16; out of spike scope; CT2 covers Turing meanwhile |
| Licences of fine-tunes | Catalogue entries carry the weight licence; NC weights are operator-download only (CrisperWhisper) |

## 8. Spike definition (≈ 3 weeks, one engineer, RTX 3080 Ti sm_86)

**Question:** can a cudakit-native Whisper reach faster-whisper's accuracy and word timing at
equal or better throughput within a bounded effort?

**Build (in a worktree; light checks only per the lane rules; GPU measurement in one coordinator
run):**

- Week 1:
  - Weight export for turbo and large-v3; a mimizuku-ported kernel set loaded through a cudakit
    `Runtime`; encoder end to end; LID.
  - Per-stage parity against `transformers` FP32/FP16 on `clip30.wav` and 20 VAD windows from AMI
    dev.
- Week 2:
  - Batched greedy decode with graph replay (B ∈ {1, 4, 8, 16}), suppression rules, no-speech
    probability.
  - VAD-window pipeline over whole files using the same Silero windows faster-whisper's
    batched pipeline produces (dump them from faster-whisper, so both engines decode identical
    windows).
- Week 3:
  - Alignment-head capture plus the shared faster-whisper word-assembly port.
  - Scoring runs; a spike report with go/no-go and the revised effort for rows 15–17.

**Fixtures:**

- Karpathy hand labels:
  `benchmark/diarization-boundary/karpathy/karpathy_kwSVtQ7dziU/reference.words.json`
  (14,758 words, ~66 min).
  - Word timing is scored on the full file and on the 10-minute clip (`karpathy_10m.wav`,
    2,282 words), which is where the 40 ms / 10 ms faster-whisper baseline was measured [M].
- AMI test-16, Full-corpus-ASR split (`/mnt/nas/datasets/speech/MANIFEST.tsv`): EN2002a–d,
  ES2004a–d, IS1009a–d, TS3003a–d, Mix-Headset.
  - WER uses `references/<id>.txt` with the Wave 0 normaliser and scorer.
  - Word timing uses NXT `words/*.words.xml` start/end times from
    `/mnt/nas/opentranscribe-benchmarks/ami/ami_public_manual_1.6.2/` (punctuation `<w punc>`
    dropped).

**Baselines, measured in the same run:** faster-whisper (the v0.7.0 CT2 version) batched,
`batch_size=8`, FP16, greedy (`beam_size=1`), `without_timestamps=True`,
`word_timestamps=True`, on the same windows; turbo and large-v3.

**Go criteria (all must hold):**

| Metric | Gate (turbo; large-v3 the same unless noted) |
|---|---|
| Token parity vs `transformers` FP16 greedy | Identical token sequences on ≥ 95% of the 20 oracle windows; every difference explained by FP16 ties |
| WER, AMI test-16 (greedy vs greedy) | ≤ faster-whisper WER + 0.3 pp absolute, pooled over the 16 meetings |
| WER, Karpathy | ≤ faster-whisper + 0.3 pp |
| Word Δstart, Karpathy 10 min | Median \|Δstart\| ≤ faster-whisper's median + 10 ms (baseline 40 ms raw); p90 ≤ faster-whisper p90 + 20 ms |
| Word Δend, Karpathy 10 min and AMI test-16 | Median \|Δend\| ≤ faster-whisper + 10 ms |
| Throughput (RTF⁻¹, audio s / wall s, model loaded, whole files, B = 8) | ≥ 1.0× faster-whisper batched on turbo; stretch 1.5×. large-v3 ≥ 0.9× |
| Peak VRAM (`nvidia-smi` process + cudakit pool), B = 8 | turbo ≤ 1.62 GB weights + 1.0 GB workspace (clean-room design §5.5); large-v3 at B = 4 fits in 12 GB alongside nothing else |
| Determinism | Same tokens for a window at B = 1 and B = 8 on ≥ 99% of windows |
| Effort signal | Spike done within 15 working days; revised estimate for rows 15–17 ≤ 25 days |

**No-go:**

- Token parity fails for unexplained reasons after week 2, or
- throughput is below 0.8× faster-whisper after week 3, or
- median word Δstart is more than 20 ms worse.

In any of these cases, CT2 stays the GPU Whisper for v0.8.0, and the report states what blocked
the native path.

**Not in the spike:** beam search, temperature fallback, prompts/hotwords, timestamp-token
mode, the continuous-refill decode lane, INT8, the sm_75 tier, live/streaming, distil and
CrisperWhisper. The manifest must load distil and CrisperWhisper; scoring them is out of scope.

## 9. Licences (summary)

| Item | Licence | Usable in AGPL-3.0 OpenTranscribe |
|---|---|---|
| cudakit, speakrs, scriptrs, dialogrs | Apache-2.0 | Yes |
| cuda-oxide | Apache-2.0 | Yes (build tool) |
| mimizuku | Apache-2.0 OR MIT | Yes, port with NOTICE |
| candle (+ candle-flash-attn) / Dao flash-attention kernels | Apache-2.0 OR MIT / BSD-3-Clause | Yes |
| ct2rs / CTranslate2 / faster-whisper | MIT / MIT / MIT | Yes |
| openai/whisper code; weights large-v3-turbo, small/base/tiny, distil | MIT | Yes |
| openai/whisper-large-v3 weights | Apache-2.0 (HF card) | Yes |
| whisper.cpp / whisper-rs | MIT / Unlicense | Yes (not chosen) |
| fast-whisper-burn, whisper-burn, wavo | MIT | Yes (not chosen) |
| GStreamer gst-plugins-rs | MPL-2.0 | File-level copyleft; read, don't copy |
| franken_whisper | MIT + rider restricting named parties | Not OSI; avoid |
| rlx-models | GPL-3.0 | Avoid |
| ctc-aligner-rs, wav2vec2-rs, security-union/whisper-candle, RustASR | No licence file | Read only |
| CrisperWhisper weights (v1 / 2.0) | CC-BY-NC-4.0 / Nyra NC Research | **Not bundled**; operator download for non-commercial use only |
| MMS forced aligner (`mms-300m-1130`) | CC-BY-NC-4.0 | **No** |

## 10. References

Repositories read (commit, commit date):

- avencera/cudakit `ba44686394c7a030f617b11e79a186a6844ff865` (2026-11-07):
  https://github.com/avencera/cudakit (`docs/guide.md`, `crates/cudakit/src/{matmul,graph,runtime}.rs`)
- avencera/speakrs `f359ab16a9c5f6fe4af423801c9f9a5bfd09c691` (2026-11-23):
  https://github.com/avencera/speakrs (`crates/speakrs-cuda-kernels`, `crates/speakrs-ptx-*`)
- avencera/scriptrs `859cea0ec49e8de73c8acf69007b2c39645c477a` (2026-11-23):
  https://github.com/avencera/scriptrs (`crates/scriptrs-cuda-kernels/src/attention.rs`,
  `src/cuda/batcher.rs`, `src/cuda/decoder.rs`)
- avencera/dialogrs `973829f3d5ea31e30c16086778ef598e33824a8e`
- hayatree/mimizuku `0a0aceddb2f4a9670388ca2eaa93d4a074f8365e` (2026-10-26):
  https://github.com/hayatree/mimizuku (`kernels/whisper.cu`, `src/model.rs`, `src/align.rs`,
  `scripts/hf_reference.py`)
- huggingface/candle `27c71477232e245c413d7f8d8ce8d466d97fe5a5` (2026-12-03):
  https://github.com/huggingface/candle (`candle-transformers/src/models/whisper`,
  `candle-examples/examples/whisper`, `candle-kernels/src`, `candle-flash-attn/kernels`)
- jkawamoto/ctranslate2-rs `5d42b019d7180bd757635e6b21e846e73f36d517` (2026-12-04), CTranslate2
  submodule `270f605ba80d3c4dc5a73e6a40351420b3deab25`:
  https://github.com/jkawamoto/ctranslate2-rs (`ct2rs-sys/src/sys/whisper.rs`, `ct2rs/src/whisper.rs`)
- AdrianEddy/fast-whisper-burn `adcd7e4f4a3c9a4c41328880dd2595dcf5c46916`:
  https://github.com/AdrianEddy/fast-whisper-burn
- Gadersd/whisper-burn `432ef86ec1cb9d57406b9fab4e2a13155b10d74b`:
  https://github.com/Gadersd/whisper-burn
- Dicklesworthstone/franken_whisper `456a65e542d8273f8e7440d11a4aa4677504acd7`:
  https://github.com/Dicklesworthstone/franken_whisper
- vladkens/wavo `cd89e8b97489cecfb6cd26ace4e845e8f96fbb3d`: https://github.com/vladkens/wavo
- floneum/kalosm `7a9ead2493b31ef670a35ed0507de1188006329e` (`models/rwhisper`):
  https://github.com/floneum/kalosm
- GStreamer/gst-plugins-rs `270a660baedc24d79a5c094b1a73e8d162875938`
  (`analytics/analytics/src/whisper`): https://github.com/GStreamer/gst-plugins-rs
- moritzbrantner/native-whisperx `62ddd18f7ae4d21a4d45fb90fca59c2c78a845d3`
- izwi-ai/izwi `bdceb1dbad7e32d76ce4c34533a312aeffc0670a`
- anatolykoptev/ox-whisper `a79c8d149f6ddf9953cb2c3f734ef84365eed5b8` (Parakeet via sherpa-onnx;
  no Whisper despite the name)
- eclipse005/ctc-aligner-rs `ff02c5d7e7d830474b7a8b5c5d50548284fd313b`;
  Djoe-Denne/wav2vec2-rs `62aec29d45926f4d8cb626550b80bcda58cbc301`
- EricLBuehler/mistral.rs `3de766de0d2742f8362eef532d76f2be354bf9aa` (README: no Whisper)

Upstream HEADs for reference (2026-12-04):

- ggml-org/whisper.cpp `197887742188b0ca0368e350b6815e57a80e1375`
- OpenNMT/CTranslate2 `270f605ba80d3c4dc5a73e6a40351420b3deab25` (v4.9.2)
- SYSTRAN/faster-whisper `6cb639e70786aea42b9233006ae60eaf07190bdb`
- NVlabs/cuda-oxide `03b79fa04f5cddc20ce5798e61949de764276b0b` (scriptrs pins `918bbde`)
- Dao-AILab/flash-attention `cee706055392ec091d41f43a03000dfd965e1709`
- tracel-ai/burn `1080df8580d81ff8ce8656e471139bfe1164b01e`
- nyrahealth/CrisperWhisper `9b9679a19018bcb64119a6ed867818fd930c6e9c`
- huggingface/ratchet `21ac3a5ff2cb424eb7ba6d5800da22c1519e19a2`

Other repositories from the inventory, not cloned:

- https://codeberg.org/tazz4843/whisper-rs (GitHub mirror archived 2025-07-30)
- https://github.com/thewh1teagle/sherpa-rs (archived)
- https://github.com/MIT-RLX/rlx-models, https://github.com/ml-rust/boostr,
  https://github.com/makepad/makepad, https://github.com/eclipse005/moss-transcribe-diarize-rs,
  https://github.com/QuintinShaw/openasr, https://github.com/xybrid-ai/xybrid

Weights (HF revisions in §4):

- https://huggingface.co/openai/whisper-large-v3-turbo
- https://huggingface.co/openai/whisper-large-v3
- https://huggingface.co/distil-whisper/distil-large-v3.5
- https://huggingface.co/nyralabs/CrisperWhisper
- https://huggingface.co/nyralabs/CrisperWhisper2.0_large
- https://huggingface.co/MahmoudAshraf/mms-300m-1130-forced-aligner

Published comparisons (no Rust engine is benchmarked in any of them):

- https://github.com/SYSTRAN/faster-whisper#benchmark
- https://www.x2q.net/post/whisper-backend-shootout/
- https://mobiusml.github.io/batched_whisper_blog/

Internal:

- `docs/design/v080_cleanroom_engine_design.md` §3.2 (ASR family options), §5.5 (memory budget), §5.7 (`ot-whisper`)

- `docs/design/v080_optimization_plan.md` §3.6–3.7
- `docs/design/v080_research_native_stt_stack.md` §2 (word timing: faster-whisper turbo 40 ms
  median Δstart, 10 ms after bias correction)
