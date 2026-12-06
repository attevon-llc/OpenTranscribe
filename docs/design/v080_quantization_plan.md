# v0.8.0: model precision and quantization (lane QZ)

Status: **plan plus the measured cheap wins** (2026-12-06, branch `v080/qz-quantization`, cut
from `release/v0.8.0` at `748d2d78e`). Owner request: run the engine's models in FP16 or INT8
where that buys speed with very small accuracy loss, with basic testing, and keep owner decision
OD-1 (a window's result is bit-identical solo and concurrent, contract BI-1 of
`docs/design/v080_whisper_loader_and_batch_invariance_plan.md` §0 D3) in whatever precision
is chosen.

The lane changes defaults only where a switch already exists and the model's existing parity
tool passes. New INT8 kernels are a follow-up lane (§5), with the files named here. A fresh
agent can run §5 from this file alone.

## 0. Decisions in one screen

| # | Decision | Section |
|---|---|---|
| Q1 | Most of the engine **already runs reduced precision**: native Whisper, Parakeet, the six text encoders and the gender wav2vec2 are FP16 storage with FP32 accumulation on a card, and the speakrs embedding is TF32 with FP16 tiles. The FP32 holdouts are the speakrs **segmentation** (a switch exists; measured in §4), GLiNER's backbone (FP16 fails its bound, §3 row 10), and the CPU models (VAD, spaCy, PLDA), where precision is not the bottleneck. | §2, §3 |
| Q2 | The one large lever left is **INT8 for native Whisper**, which takes 60-70 % of the pipeline's stage time. v0.7.0 already shipped Whisper as CTranslate2 `int8_float16` (`backend/app/utils/hardware_detection.py:210-221`), and baseline-3 shows its WER within ±0.3 pp of the native FP16 runtime. So INT8 Whisper is accuracy-proven at the model level, but it needs new kernels (cudakit 0.3.0 has no INT8 operands, `cudakit-0.3.0/src/matmul.rs:47`). It is planned in §5 for a follow-up lane and **not** built here. | §5 |
| Q3 | Encoder: **W8A8** (INT8 weights with per-output-channel scales, INT8 activations with a dynamic per-row scale, INT32 accumulation) through cuBLASLt IMMA. Decoder: **W8A16** weight-only dequant-in-GEMM. The turbo encoder is compute-bound and the decoder step is bound by memory traffic (WN plan §2.5), so each half gets the scheme that attacks its own bottleneck. | §5.2 |
| Q4 | OD-1 under INT8: products of INT8 by INT8 into INT32 are **exact**, so their result does not depend on the summation order, tile or split-K. W8A8 products are batch-invariant whatever algorithm cuBLASLt picks, provided the activation scale is per row (row-local). Weight-only W8A16 accumulates in FP32, so it must use one fixed kernel configuration per `(n, k)` that does not depend on `m` (WL-B's D4 rule, on our own kernel). | §5.4 |
| Q5 | Not worth quantizing: Parakeet (scriptrs' INT8 runs **slower** than its FP16, and FP8 needs sm_89+), Silero VAD (CPU, exact-equality gate), spaCy and PLDA (CPU, exact gates, tiny), the text encoders (already FP16, off the user's critical path). | §3 |

## 1. Where the time goes (why Whisper first)

The baseline-3 app run through the engine on GPU 1 (`benchmark/results/v080/baseline3/
v080-engine-app/facts.json`, `engine_stage_s`, 2026-12-06):

| file | wall s | asr | diarization | vad (CPU) | finalize | decode | other |
|---|---|---|---|---|---|---|---|
| karpathy_full (3991 s) | 63.0 | 41.5 | 14.7 | 5.2 | 4.7 | 1.8 | 2.9 |

ASR (native Whisper turbo, beam 5, FP16) is about 2/3 of the stage time, and diarization
(speakrs) is about 1/4. Within Whisper turbo, the WN plan's cost model (§2.5,
`docs/design/v080_opt_wn_native_whisper_plan.md`) has the encoder GEMMs dominating:
about 2.3 TFLOP and ~70 ms per window, against ~1 ms per decode step at `G = 8`. The follow-up
lane measures the real encoder/decoder split first (§5.6 step 0), because it decides how much
of the INT8 gain lands.

## 2. Inventory: every engine model, its precision today, and its gate

Precision sources: `engine/config/defaults.toml`, `engine/config/profiles/rtx3080ti-12g.toml`,
`ot_encoder::program::Precision` (`engine/crates/ot-encoder/src/program.rs:33`),
`ot_whisper::manifest::WeightDtype` (`engine/crates/ot-whisper/src/manifest.rs:181`),
`ot_engine_diar::load::Math` (`engine/crates/ot-engine-diar/src/load.rs:65`), speakrs'
`CudaMath` (`speakrs-0.8.1/src/inference/cuda/math.rs`), scriptrs' `Precision`
(`scriptrs-0.5.1/src/models.rs:167`), and `GLINER_PRECISION`
(`engine/crates/ot-engine-text/src/native/placement.rs:31`).

| # | Model | Runs on | Precision today (card) | Switch that exists | Parity tool and gate rows |
|---|---|---|---|---|---|
| 1 | Whisper large-v3-turbo (native `ot-whisper`) | card | FP16 weights and activations, FP32 accumulation (cuBLASLt `Operands::F16`); FP32 logits; host = FP32 oracle | `export --dtype f16\|f32` (f32 is the host oracle only) | `scripts/wn_oracle/run-baseline3.sh`, `run-baseline3-engine.sh`; `wn.*` rows (WER +0.3 pp, word-start median +10 ms, p90 +20 ms, determinism 1.0) |
| 2 | Parakeet TDT 0.6B v3 / v2 (scriptrs 0.5.1) | card | `Precision::Fp16` (Conformer linears FP16, the rest TF32) | scriptrs `Fp16\|Tf32\|Fp32`; `Int8\|Fp8\|Nvfp4` behind its `low-precision` feature | `parakeet.*` rows (WER Δ 0) |
| 3 | speakrs segmentation-3.0 (LSTM + SincNet) | card | **FP32** (`segmentation_math = "fp32"`) | `models.speakrs-community1.segmentation_math` fp32\|tf32 | `scripts/score_diar_parity.py` with `parity_gate.py --family diar` (`diar.der_collar_0.25`, `diar.jer`: +0.5 pp) |
| 4 | speakrs WeSpeaker ResNet34 embedding | card | TF32 with FP16 tiles on stride-1 trunk layers (profile row S4) | `embedding_math` fp32\|tf32 | S4 cosine ≥ 0.999 to FP32 (`spike-embed-drift --mode s4`); `bank.b3.*`, `cluster.b3.*` |
| 5 | PLDA + VBx clustering | CPU | f64/f32 host maths | none | `cluster.b3.*` (Δ 0) |
| 6 | Gender wav2vec2-base (`ot-encoder`) | card | FP16 storage, FP32 accumulation (`GenderDevice::Cuda` → `WeightDtype::F16`) | host FP32 | `mp.gender.*` (labels 0 mismatches, prob Δ ≤ 2e-3) |
| 7 | Silero VAD v6 (`ot-engine-vad`) | CPU | FP32, safe Rust | none | `mp.silero-vad.*` (Δ ≤ 1e-4, `equal` 1) |
| 8 | MiniLM-L6 embedder (`ot-encoder`) | card | FP16 / FP32 accumulation | `text.device` cuda\|cpu (cpu = FP32) | `mp.embed-minilm-l6.*` (min cosine ≥ 0.9999, neighbours 0) |
| 9 | Rerankers en / multi | card | FP16 / FP32 accumulation | as row 8 | `mp.rerank-*` (score Δ ≤ 0.02, order 0) |
| 10 | GLiNER-PII DeBERTa backbone + span head | card | **FP32** backbone (`Precision::Fp32`), FP16 span head | `GLINER_PRECISION` (code constant); `OT_GLINER_PRECISION=fp16` in `tests/gliner_parity` | `mp.gliner-pii.*` (score Δ ≤ 2e-3, spans 0) |
| 11 | Toxicity en / multi | card | FP16 / FP32 accumulation | as row 8 | `mp.toxicity-*` (Δ ≤ 2e-3, flags 0) |
| 12 | spaCy en_core_web_sm (`ot-spacy`) and Presidio port | CPU | FP32 thinc-equivalent | none | `mp.spacy-nlp.equal` 1, `mp.presidio-*` (Δ ≤ 1e-9) |

## 3. Per-model verdict, expected gain and parity bar

Reference pages for the techniques below:
- CTranslate2, "Quantization" (https://opennmt.net/CTranslate2/quantization.html): INT8 weights
  scaled **per row**, symmetric, `scale[i] = 127 / max(abs(W[i,:]))`; only the embedding and
  linear layers are quantized, the rest runs in the float type the suffix names
  (`int8_float16`).
- TensorRT-LLM, "Numerical precision", weight-only INT8/INT4 (W8A16/W4A16) with per-channel
  scales on CUTLASS mixed-input (fpA_intB) GEMMs
  (https://nvidia.github.io/TensorRT-LLM/reference/precision.html).
- Dettmers et al., "LLM.int8()" (arXiv 2208.07339): activation outlier features, which emerge
  at scale (≈ 6.7B parameters), are kept in FP16 by a mixed decomposition. Xiao et al.,
  "SmoothQuant" (arXiv 2211.10438): fold the activation scale into the weights. Both are the
  remedy if a Whisper layer's per-row activation scale proves too coarse (§5.5).
- ONNX Runtime, "Quantize ONNX models"
  (https://onnxruntime.ai/docs/performance/model-optimizations/quantization.html): dynamic vs
  static activation quantization, and the recommendation of per-channel weight scales for
  transformer models.
- cuBLAS, cuBLASLt `cublasLtMatmul` IMMA kernels: `CUDA_R_8I` operands, `CUBLAS_COMPUTE_32I`,
  regular (TN) ordering or the COL32 orders on Turing/Ampere
  (https://docs.nvidia.com/cuda/cublas/#cublasltmatmul). §5.6 step 1 confirms the exact layout
  rules against the cuBLAS version the engine image links before any kernel is written.
- scriptrs 0.5.1 `Precision` docs (`src/models.rs:167-240`): measured INT8 and FP8 trade-offs
  for Parakeet.

| # | Model | Candidate | Expected wall-time gain | Accuracy risk | Bar (existing sets and gates) | Verdict |
|---|---|---|---|---|---|---|
| 1 | Whisper turbo | INT8: W8A8 encoder, W8A16 decoder (§5) | Largest in the pipeline. GA102 GeForce runs dense FP16 with FP32 accumulation at half the FP16-accumulate rate, and INT8 at 4× the FP32-accumulate rate; A6000-class cards run it at 2× (NVIDIA Ampere GA102 whitepaper, peak-throughput table). Planning estimate [E]: encoder 1.4-2×, decoder step 1.3-1.6×, about −20 to −35 % of ASR time. v0.7.0 measured CT2 `int8_float16` at "~20 % faster" than `float16` (hardware_detection.py:220). | Low to medium. CT2 int8 Whisper is v0.7.0's production setting. Cross-attention alignment heads drive word timing, so timing is the row to watch. | Against the native FP16 runtime on the same windows: **WER Δ ≤ +0.1 pp** on each baseline-3 file and pooled; `wn.*` timing rows (word-start median ≤ +10 ms, p90 ≤ +20 ms); OD-1: `wn.determinism.*` = 1.0 and WL-B's engine baseline-3 solo-vs-concurrent identity = 1.0 | **Follow-up lane QZ-W (§5).** Not built here: new kernels plus a cudakit change |
| 2 | Parakeet v3/v2 | scriptrs `Int8` / `Fp8` | **Negative** on our cards: upstream measured `Int8` 25 % slower than FP16 one utterance at a time and 7 % slower at batch 16. `Fp8` needs sm_89+, and both dev cards are sm_86 | n/a | n/a | **Keep FP16** (already the fastest the crate offers on sm_86). Revisit FP8 on Ada/Blackwell profiles (L4) with `parakeet.*` rows |
| 3 | speakrs segmentation | `segmentation_math = tf32` | Part of 14.7 s diarization. The split is measured in §4 | Low. TF32 keeps a 10-bit mantissa, and the LSTM recurrence accumulates in FP32 | DER (collar 0.25) and JER Δ ≤ **+0.1 pp** per baseline-3 file (tighter than the +0.5 pp `diar.*` rows); RTTM identical run to run; speed gain > run-to-run spread | **Measured in §4** |
| 4 | speakrs embedding | already TF32+FP16 tiles | (taken by S4: 333× → 475-498× RT) | measured: cosine min 0.9999975 vs FP32 | S4 | Keep |
| 5 | PLDA / VBx | none | CPU, milliseconds | exact `cluster.b3.*` gate | — | Keep |
| 6 | Gender wav2vec2 | already FP16 | — | `mp.gender.*` passes at FP16 | — | Keep. INT8 not worth it: one forward per speaker |
| 7 | Silero VAD | INT8 | 5.2 s of CPU per hour of audio is scalar safe-Rust time. Precision is not the lever there (SIMD and threads are) | Exact-equality gate (`equal` 1, Δ ≤ 1e-4); faster-whisper windows depend on it | — | **Keep FP32.** Speed is a separate, non-precision follow-up |
| 8-9, 11 | MiniLM, rerankers, toxicity | already FP16. INT8 or FP16 accumulation would be next | Small. These run after the transcript (backfill) or per chat query, off the upload-to-transcript path | `min_cosine ≥ 0.9999` on embeddings is tighter than INT8 typically gives | existing `mp.*` rows | Keep FP16 |
| 10 | GLiNER-PII | mixed: FP16 GEMMs with FP32 disentangled-attention scores, softmax, LayerNorm and residual stream | Backfill PII pass. FP32 costs roughly 2× FP16 on the backbone | FP16 measured 7 of 18,694 spans over 2e-3 (max 2.92e-3, commit 98bf3860f) | `mp.gliner-pii.*` unchanged (2e-3, spans 0) | **Keep FP32.** A mixed scheme is a code change in `ot-encoder` (new FP16-GEMM/FP32-residual program mode). Listed as follow-up QZ-G; low priority |
| 12 | spaCy / Presidio | none | CPU | exact gates | — | Keep |

## 4. Measured cheap wins (step 2 of the lane)

Hardware and conditions: GPU 1 (RTX 3080 Ti, `CUDA_DEVICE_ORDER=PCI_BUS_ID
CUDA_VISIBLE_DEVICES=1`), under `flock -s ~/host-coord/heavy.lock nice -n 19`, with the wave-8
test stack resident on the same card and a 1-minute host load around 30. **Timings are
indicative**, not quiet-window numbers. DER and RTTM identity do not depend on load.

### 4.1 speakrs segmentation FP32 → TF32

_Pending: filled by this lane's measurement commit._

## 5. Follow-up lane QZ-W: INT8 native Whisper

### 5.1 Scope

INT8 Whisper turbo (then large-v3) on the CUDA lane, behind a model setting, default-on only
once §5.5 passes. Host FP32 stays the oracle. CPU/lite stays CT2 int8 (D19).

### 5.2 Scheme

| Part | Products | Scheme | Why |
|---|---|---|---|
| Encoder, 32 layers | q/k/v (fused QKV), out, fc1, fc2 | **W8A8**: weight INT8 with an FP32 scale per output channel (CT2's per-row formula); activation INT8 with an FP32 scale per **row** (token), computed on the fly; cuBLASLt IMMA, INT32 out; dequant epilogue `y = acc · s_x[row] · s_w[col] + bias` rounded once to FP16 | Compute-bound at 1500 tokens per window. INT8 tensor-core rate is 2-4× FP16 with FP32 accumulation on Ampere |
| Decoder, 4 layers | self q/k/v/out, cross q/out, fc1, fc2 | **W8A16**: INT8 weight with a per-channel (or per-128-group) FP16 scale, dequantized in registers inside a skinny-GEMM kernel; FP16 activations; FP32 accumulation | `m` ≤ G·W = 40 rows, so each step's cost is reading the weights (WN plan §2.5: ~0.6 GB per step). Halving the weight bytes is the gain |
| Cross-attention K/V projection | once per window | W8A8 as the encoder | Encoder-side shape (1500 rows) |
| Conv front end, LayerNorm, attention QKᵀ/PV, softmax, GELU, tied embedding and logits | — | **FP16 / FP32 as today** | Small cost or accuracy-critical (logits feed the beam scores) |

Weight-only W8A16 is **not** used in the encoder: it saves bandwidth, not FLOPs. scriptrs'
dequantize-then-FP16 `Int8` is the measured counter-example: it is slower than FP16.

### 5.3 Files (follow-up lane)

- `engine/crates/ot-whisper/src/manifest.rs`: `WeightDtype::I8` (INT8 linears + FP16 rest), with
  serde name `i8`; the manifest's tensor table gains the `.qscale` entries.
- `engine/crates/ot-whisper/src/export/convert.rs`, `export/mod.rs`: quantize at export,
  symmetric per output channel. Store `<name>.weight` as I8 and `<name>.qscale` as F32. The
  sha256 per tensor is as today. `ot-whisper-bench export-whisper --dtype i8`.
- `engine/crates/ot-whisper/src/cuda/weights.rs`: upload I8 weights and scales.
- `engine/crates/ot-whisper/src/cuda/gemm.rs`: `linear_w8a8` (quantize-rows kernel → IMMA →
  dequant epilogue kernel) and `linear_w8a16` (our skinny kernel). Each is keyed in WL-B's
  `cuda/invariant.rs` `ProductKey` with its own `operands` string, so FP16 and INT8 plans never
  share a tune entry. **Merge WL-B first; this lane edits files WL-B changed.**
- `engine/crates/ot-whisper/src/cuda/encoder.rs`, `cuda/decoder.rs`: call sites by layer.
- New kernel area `wq8` in `engine/kernels/ot-whisper-kernels/` (row absmax + quantize, fused
  with the preceding LayerNorm/GELU output where the kernel already writes the row; dequant +
  bias epilogue; the W8A16 skinny GEMM with a fixed tile per `(n, k)`). Build with
  `scripts/kernel-builder.sh build --project whisper`, and add kernel-leg cases to
  `engine/crates/ot-whisper/tests/kernel_numerics/` with tolerances in `kernel_tolerances.toml`.
- cudakit 0.3.0: add `Operands::I8` (`CUDA_R_8I`, `CUBLAS_COMPUTE_32I`, `Output::I32`) as an
  upstream proposal (`engine/upstream/UPSTREAM_PRS.md`). Until it merges, carry a patch under
  `engine/upstream/patches/` per the ruled patch policy (D6a/D16). If the patch is refused,
  fall back to our own IMMA kernel in `wq8` (CUTLASS's Ampere INT8 `mma.sync.m16n8k32` tile as
  the reference).
- `engine/crates/ot-engine-config/src/schema.rs` + `engine/config/defaults.toml`:
  `models.whisper-large-v3-turbo.native.weights = "f16" | "i8"`. The export directory gains a
  `-i8` suffix so both can be provisioned.
- `engine/crates/ot-engine-server/src/models/export.rs`: `export-whisper --dtype`.

### 5.4 OD-1 (bit identity solo vs concurrent)

- W8A8: INT32 accumulation of INT8 products is exact, so any tile, stage count or split-K gives
  the same accumulator (overflow is impossible at k ≤ 5120: 127² · 5120 < 2³¹). The per-row
  activation scale reads only its own row, and the epilogue is elementwise. So the product is
  batch-invariant **by construction**, stronger than WL-B's fixed-algorithm rule. The kernels
  still go through WL-B's per-key plan, so a tune change is visible.
- W8A16: FP32 accumulation, so the kernel's tile and split are fixed per `(n, k)` and never
  depend on `m` (the reduction order of an output element is a function of `k` only). It
  carries a probe in WL-B's `tests/batch_invariance_gpu.rs` (same row computed at m = 1, 2, 5,
  8, 40, bit-equal).
- Gates: `wn.determinism.g1_vs_g8_identity` and `run_to_run_identity` at 1.0 on the INT8
  model, and WL-B's engine baseline-3 solo-vs-concurrent identity row.

### 5.5 Acceptance bar (all on the existing sets)

1. Kernel leg: `wq8` cases within tolerance of the host reference that does the same INT8
   rounding (the reference gains an `i8` emulation in `ot_whisper::reference`).
2. `scripts/wn_oracle/run-baseline3.sh --model turbo-i8` against the FP16 run of the same
   commit: **WER Δ ≤ +0.1 pp** per file and pooled; word-start median Δ ≤ +10 ms and
   p90 ≤ +20 ms (the `wn.*` rows); `pct_start_within_200ms` ≥ FP16 − 1 pp.
3. AMI test-16 and Karpathy-10m greedy and beam-5 rows (`wn.ami_test16.*`,
   `wn.karpathy_10m.*`) pass against `wn/fw`.
4. OD-1 rows of §5.4 at 1.0.
5. Speed: pooled baseline-3 RTF better than FP16 by more than the run-to-run spread, in the
   quiet window.
6. If 2 fails on a few layers: per-layer sensitivity (quantize one layer type at a time), keep
   the failing ones FP16, or apply SmoothQuant's scale migration before giving up (LLM.int8 /
   SmoothQuant pages, §3).

New gate rows (added by QZ-W, family whisper): `qz.whisper_i8.wer_delta` (bound 0.001),
`qz.whisper_i8.word_start_median_delta_s` (bound 0.010), `qz.whisper_i8.identity` (bound 1.0).

### 5.6 Steps

0. Measure the split: `nsys profile` of `ot-whisper-bench transcribe --device cuda` over the
   Karpathy 10-minute set. Sum kernel time by site (encoder GEMM, decoder GEMM, attention,
   other). Record it in §1. This tells whether W8A16 for the decoder is worth its kernel.
1. cudakit `Operands::I8` patch + a cuBLASLt IMMA smoke on the turbo encoder shapes
   (1500 × 1280 × 1280, 1500 × 5120 × 1280, 1500 × 1280 × 5120) with timing against FP16.
   **Stop here if IMMA is not ≥ 1.3× FP16 on these shapes on GPU 1**: the encoder half is then
   not worth it.
2. Export + upload + W8A8 encoder; kernel leg; baseline-3 vs FP16.
3. W8A16 decoder kernel (only if step 0 shows the decoder ≥ 25 % of Whisper GPU time).
4. Config switch, gate rows, profile default per card class after §5.5.

Model/effort: opus/high for steps 0-1 and the kernel design, sonnet/medium for export and config.

## 6. Other follow-ups

- **QZ-G** (low): GLiNER mixed precision, FP16 products with an FP32 residual stream and FP32
  disentangled attention. Files: `engine/crates/ot-encoder/src/program.rs` (a third
  `Precision::MixedF16F32`), `device/exec.rs`, `device/span/`. Bar: `mp.gliner-pii.*` unchanged.
- **Parakeet FP8** on sm_89+ profiles (`l4-24g`): scriptrs `low-precision` feature, `parakeet.*`
  rows. Not applicable to sm_86.
- **VAD speed** is not a precision task (SIMD/threads in `ot-engine-vad::silero`).
