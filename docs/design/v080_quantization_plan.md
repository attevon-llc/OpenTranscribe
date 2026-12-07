# v0.8.0: model precision and quantization (lane QZ)

Status: **plan plus the measured cheap wins; QZ-W: INT8 encoder accurate and batch-invariant but not faster end to end, default stays f16 (§5.8)** (2026-12-06, branch `v080/qz-quantization`, cut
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
| Q3 | Encoder: **W8A8** (INT8 weights with per-output-channel scales, INT8 activations with a dynamic per-row scale, INT32 accumulation) through cuBLASLt IMMA. Decoder: **W8A16** weight-only dequant-in-GEMM, **deferred**: the decode-step GEMMs measured only 15 % of Whisper GPU time (§1.1). The turbo encoder is compute-bound at its FP16 roofline (measured ~56 TFLOP/s), and the decoder step is bound by memory traffic, so each half has its own scheme. | §5.2 |
| Q4 | OD-1 under INT8: products of INT8 by INT8 into INT32 are **exact**, so their result does not depend on the summation order, tile or split-K. W8A8 products are batch-invariant whatever algorithm cuBLASLt picks, provided the activation scale is per row (row-local). Weight-only W8A16 accumulates in FP32, so it must use one fixed kernel configuration per `(n, k)` that does not depend on `m` (WL-B's D4 rule, on our own kernel). | §5.4 |
| Q5 | Not worth quantizing: Parakeet (scriptrs' INT8 runs **slower** than its FP16, and FP8 needs sm_89+), Silero VAD (CPU, exact-equality gate), spaCy and PLDA (CPU, exact gates, tiny), the text encoders (already FP16, off the user's critical path). | §3 |

## 1. Where the time goes (why Whisper first)

The baseline-3 app run through the engine on GPU 1 (`benchmark/results/v080/baseline3/
v080-engine-app/facts.json`, `engine_stage_s`, 2026-12-06):

| file | wall s | asr | diarization | vad (CPU) | finalize | decode | other |
|---|---|---|---|---|---|---|---|
| karpathy_full (3991 s) | 63.0 | 41.5 | 14.7 | 5.2 | 4.7 | 1.8 | 2.9 |

ASR (native Whisper turbo, beam 5, FP16) is about 2/3 of the stage time, and diarization
(speakrs) is about 1/4. On the two AMI files, ASR is 3.0-3.1 s and diarization 2.1-2.6 s of a
~10 s wall.

### 1.1 Whisper GPU time by part (measured, this lane)

`nsys profile --trace cuda --cuda-graph-trace node` of `ot-whisper-bench transcribe --device
cuda --beam 5` on IS1009a (838.8 s, 24 encoder windows, the baseline-3 `fw/windows` of run
`33957b930`), GPU 1, shared load. Kernel time summed from the exported sqlite: cuBLASLt kernels
(`sm80_xmma_gemm_*`, `cutlass::Kernel2<*gemm*>`, `splitKreduce`) count as GEMM, kernels inside
captured graphs as the decode steps, and eager kernels as the encoder plus the per-window
decoder setup (the cross K/V projection, the prompt).

| part | GPU s | share |
|---|---|---|
| eager GEMM (encoder linears + cross K/V projection) | 0.807 | 34.5 % |
| eager encoder attention (`wattn_enc_flash_f16`) | 0.195 | 8.3 % |
| eager other (bias, LayerNorm, GELU, conv, mel) | 0.120 | 5.1 % |
| decode-step attention (`wdec_cross_pv` 0.27, `wdec_cross_scores` 0.16, `wdec_self_attn` 0.08, …) | 0.529 | 22.6 % |
| decode-step GEMM | 0.346 | 14.8 % |
| decode-step search (`wsearch_*`) | 0.265 | 11.3 % |
| decode-step other | 0.078 | 3.3 % |
| **total kernel time** | **2.341** | 100 % |

Readings:
- The encoder linears run 24 windows × ~1.9 TFLOP (32 layers ×
  2·1500·(4·1280² + 2·1280·5120)) ≈ 45 TFLOP in ~0.8 s, **≈ 56 TFLOP/s**. That is about 80-90 %
  of the RTX 3080 Ti's dense FP16-with-FP32-accumulate tensor peak. The encoder is at its FP16
  roofline: only a faster arithmetic (INT8 IMMA) moves it, not tuning.
- The decode-step **GEMMs are only 15 %**. The decoder's larger cost is cross-attention (19 %:
  reading every window's 1500 × 1280 cross K/V per step) and the search. Weight-only W8A16 on
  the decoder therefore has a small ceiling (§5.6 step 3).
- Kernel time (2.34 s) is about 78 % of the engine's ASR stage on the same file (3.0 s,
  `v080-engine-app/facts.json`). The bench's own wall (23.6 s) is dominated by its host f64
  log-mel reference, which the engine does not use.

Expected effect of INT8 [E, from these shares]: the W8A8 encoder at 2-2.5× effective on its
GEMMs saves ~0.4-0.5 s of 2.34 s (17-21 % of Whisper GPU time), **about 13-16 % of the ASR
stage and 4-5 % of a file's wall**. W8A16 on the decoder adds at most ~4 %. INT8 cross K/V
(halving the bytes the two cross kernels read) could add ~8-9 %, but those weights drive the
DTW word timing (§5.6 step 3b).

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
  (https://docs.nvidia.com/cuda/cublas/#cublasltmatmul). Checked against the docs of the
  library the engine links in §5.2.1 (QZ-W step 1).
- scriptrs 0.5.1 `Precision` docs (`src/models.rs:167-240`): measured INT8 and FP8 trade-offs
  for Parakeet.

| # | Model | Candidate | Expected wall-time gain | Accuracy risk | Bar (existing sets and gates) | Verdict |
|---|---|---|---|---|---|---|
| 1 | Whisper turbo | INT8: W8A8 encoder, W8A16 decoder (§5) | Largest in the pipeline. GA102 GeForce runs dense FP16 with FP32 accumulation at half the FP16-accumulate rate, and INT8 at 4× the FP32-accumulate rate; A6000-class cards run it at 2× (NVIDIA Ampere GA102 whitepaper, peak-throughput table). From the measured split (§1.1): the encoder GEMMs run at the FP16 roofline, so W8A8 there saves about 13-16 % of the ASR stage (4-5 % of file wall); W8A16 in the decoder adds at most ~4 %. v0.7.0 measured CT2 `int8_float16` at "~20 % faster" than `float16` (hardware_detection.py:220). | Low to medium. CT2 int8 Whisper is v0.7.0's production setting. Cross-attention alignment heads drive word timing, so timing is the row to watch. | Against the native FP16 runtime on the same windows: **WER Δ ≤ +0.1 pp** on each baseline-3 file and pooled; `wn.*` timing rows (word-start median ≤ +10 ms, p90 ≤ +20 ms); OD-1: `wn.determinism.*` = 1.0 and WL-B's engine baseline-3 solo-vs-concurrent identity = 1.0 | **Follow-up lane QZ-W (§5).** Not built here: new kernels plus a cudakit change |
| 2 | Parakeet v3/v2 | scriptrs `Int8` / `Fp8` | **Negative** on our cards: upstream measured `Int8` 25 % slower than FP16 one utterance at a time and 7 % slower at batch 16. `Fp8` needs sm_89+, and both dev cards are sm_86 | n/a | n/a | **Keep FP16** (already the fastest the crate offers on sm_86). Revisit FP8 on Ada/Blackwell profiles (L4) with `parakeet.*` rows |
| 3 | speakrs segmentation | `segmentation_math = tf32` | Part of 14.7 s diarization | Low. TF32 keeps a 10-bit mantissa, and the LSTM recurrence accumulates in FP32 | DER (collar 0.25) and JER Δ ≤ **+0.1 pp** per baseline-3 file (tighter than the +0.5 pp `diar.*` rows); RTTM identical run to run; speed gain > run-to-run spread | **Keep FP32.** Measured in §4.1: byte-identical output and no speed change on the served `cuda-rtx30` build |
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

Command (the S1 harness, the engine image's speakrs feature `cuda-rtx30`; embedding TF32 as
the profile sets it). Run twice per arm, alternating:

```bash
cargo build --release --locked -p spike-diar --features cuda-rtx30,stage-timings \
  --bin spike-speakrs-diarize            # tools/engine-spikes
CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 flock -s ~/host-coord/heavy.lock nice -n 19 \
  spike-speakrs-diarize --corpus-file baseline3.json --audio-dir <baseline-3 audio> \
  --out-dir <out> --mode cuda --math tf32 --seg-math fp32|tf32 --batch-files 1 \
  --models-dir <models root>/speakrs/67f963b6a1d94fcd4678948237b3cc8bd69bf1d8
```

| arm | run | baseline-3 wall s | × real time | karpathy inference s |
|---|---|---|---|---|
| seg FP32 | r1 | 12.33 | 476.9 | 5.97 |
| seg TF32 | r1 | 12.41 | 473.8 | 5.95 |
| seg FP32 | r2 | 12.41 | 473.7 | 6.01 |
| seg TF32 | r2 | 12.55 | 468.3 | 5.99 |

The RTTMs and speaker centroids of all three files are **byte-identical** across the two arms
and the two runs. On the driver-only `cuda-rtx30` kernels the engine image builds
(`engine/docker/Dockerfile`, `ENGINE_FEATURES=cuda-rtx30,cpu`), `segmentation_math = tf32`
changes neither the result nor the speed (Δ within the 1 % run-to-run spread). DER Δ = 0 and
JER Δ = 0 trivially. The bar's speed half fails.

**Verdict: keep `segmentation_math = "fp32"`.** A default flip that changes nothing measurable
on the served build would only add an untested path to the portable `cuda` build. The per-stage
split (`stage-timings`) is not filled on the `--batch-files 1` path of this build, so the
segmentation share of diarization stays unmeasured. That does not matter: precision does not
move it.

Already-recorded measurements this lane relies on, not re-run: S4 (embedding TF32 against FP32,
cosine min 0.9999975, DER unchanged, 333× → 475-498× real time; `rtx3080ti-12g.toml`), RF-E4
(GLiNER FP16 backbone 7 of 18,694 spans over 2e-3, max 2.92e-3; commit `98bf3860f`), scriptrs'
own Parakeet INT8/FP8/NVFP4 figures (`scriptrs-0.5.1/src/models.rs:167-240`).

## 5. Follow-up lane QZ-W: INT8 native Whisper

### 5.1 Scope

INT8 Whisper turbo (then large-v3) on the CUDA lane, behind a model setting, default-on only
once §5.5 passes. Host FP32 stays the oracle. CPU/lite stays CT2 int8 (D19).

### 5.2 Scheme

| Part | Products | Scheme | Why |
|---|---|---|---|
| Encoder, 32 layers | q/k/v (fused QKV), out, fc1, fc2 | **W8A8**: weight INT8 with an FP32 scale per output channel (CT2's per-row formula); activation INT8 with an FP32 scale per **row** (token), computed on the fly; cuBLASLt IMMA, INT32 out; dequant epilogue `y = acc · s_x[row] · s_w[col] + bias` rounded once to FP16 | Compute-bound at 1500 tokens per window. INT8 tensor-core rate is 2-4× FP16 with FP32 accumulation on Ampere |
| Decoder, 4 layers (deferred, §5.6 step 3) | self q/k/v/out, cross q/out, fc1, fc2 | **W8A16**: INT8 weight with a per-channel (or per-128-group) FP16 scale, dequantized in registers inside a skinny-GEMM kernel; FP16 activations; FP32 accumulation | `m` ≤ G·W = 40 rows, so each step's cost is reading the weights (WN plan §2.5: ~0.6 GB per step). Halving the weight bytes is the gain |
| Cross-attention K/V projection | once per window | W8A8 as the encoder | Encoder-side shape (1500 rows) |
| Conv front end, LayerNorm, attention QKᵀ/PV, softmax, GELU, tied embedding and logits | — | **FP16 / FP32 as today** | Small cost or accuracy-critical (logits feed the beam scores) |

Weight-only W8A16 is **not** used in the encoder: it saves bandwidth, not FLOPs. scriptrs'
dequantize-then-FP16 `Int8` is the measured counter-example: it is slower than FP16.

### 5.2.1 cuBLASLt INT8 facts, checked against NVIDIA's documentation (QZ-W step 1)

**Which library.** The engine image opens `libcublasLt.so.13` from NVIDIA's `nvidia-cublas`
wheel **13.10.0.20** (`engine/docker/Dockerfile`, stage 1b, pinned by sha256). The host
toolkit the parity runs use is CUDA **13.5.0** with the same cuBLAS **13.10.0.20**
(`/usr/local/cuda-13.5/version.json`). The documentation of that toolkit is "cuBLAS 13.5
documentation", https://docs.nvidia.com/cuda/cublas/index.html (read 2026-12-06). The
section numbers below are that page's.

| # | Fact (quoted or closely paraphrased) | Section | What it means for QZ-W |
|---|---|---|---|
| C1 | Table 1, "regular column- or row-major matrices": computeType `CUBLAS_COMPUTE_32I` or `CUBLAS_COMPUTE_32I_PEDANTIC`, scaleType `CUDA_R_32I`, Atype/Btype `CUDA_R_8I`, Ctype `CUDA_R_32I`: "Epilogue is not supported". The other INT8 row is scaleType `CUDA_R_32F` with Ctype `CUDA_R_8I`, also without epilogue. | 3.4.17 `cublasLtMatmul()` | The product is INT8 × INT8 → **INT32 with no bias and no fused dequantization**. The dequant + bias step is our own kernel (`wq8`), as §5.2 already assumed. INT8 output is not an option: it would requantize every output. |
| C2 | "To use IMMA kernels, one of the following sets of requirements, **with the first being the preferred one**, must be met: Using a regular data ordering: all matrix pointers must be 4-byte aligned (for even better performance, 16 instead of 4); leading dimensions of matrices A, B, C must be multiples of 4; only the "TN" format is supported, A must be transposed and B non-transposed; pointer mode `HOST`, `DEVICE` or `ALPHA_DEVICE_VECTOR_BETA_HOST`; dimensions m and k must be multiples of 4." No compute capability is named for this set. | 3.4.17 | Regular (row/column-major) ordering, the preferred set, works on sm_86 and on later cards. |
| C3 | The second set, "IMMA-specific data ordering on Ampere (compute capability 8.0) or Turing (7.5) (but not Hopper, 9.0, or later)": `CUBLASLT_ORDER_COL32` for A, C, D and `COL4_4R2_8C` or (Ampere) `COL32_2R_4R4` for B; "NT" only; "If scaleType `CUDA_R_32I` is used, the only supported values for alpha and beta are 0 or 1." Table 2: Ctype `CUDA_R_32I`, "Non-default epilogue not supported". | 3.4.17, `cublasLtOrder_t` | **Not used.** It needs a `cublasLtMatrixTransform` of every activation into COL32 per call, and it does not exist on sm_90+, so a profile for a later card would need a second path. |
| C4 | `cublasLtMatmulDescCreate(desc, computeType, scaleType)`; `CUBLASLT_MATMUL_DESC_SCALE_TYPE` "defines the data type of the scaling factors alpha and beta". | 3.4.27, `cublasLtMatmulDescAttributes_t` | With scaleType `CUDA_R_32I`, `alpha` and `beta` are host `int32_t`, not the FP32 scalars cudakit passes today. The patch passes `1`/`0` as `i32` and accepts only α ∈ {0, 1}, β ∈ {0, 1} (the only values C3 documents for this scale type). |
| C5 | Tensor Core Usage: best performance when `(lda·Atype) % 16 == 0`, `(ldb·Btype) % 16 == 0`, `(ldc·Ctype) % 16 == 0` and the pointers are 16-byte aligned. | 2.1.11 | cudakit already asks the heuristic for 16-byte alignment (`MATMUL_ALIGNMENT`); every encoder shape meets the byte rules (below). |
| C6 | "All cuBLAS API routines from a given toolkit version generate the same bit-wise results at every run when executed on GPUs with the same architecture and the same number of SMs." | 2.1.4 | Run-to-run identity holds per library version, as for FP16. Solo vs concurrent identity comes from §5.4 (exact INT32 sums), not from this sentence. |

**Mapping our products onto C2.** cudakit computes a row-major `c [m×n] = a [m×k] · bᵀ` (a
PyTorch `Linear`, `Matmul::linear`) as the column-major `cᵀ = op(b)ᵀ · op(a)ᵀ`, with the
weight `b` as cuBLAS's A and `CUBLAS_OP_T`, and the activations as cuBLAS's B and
`CUBLAS_OP_N` (`cudakit-0.3.0/src/matmul.rs:707-747`). That is exactly the "TN" format.
cuBLAS's m is our **outputs** and its k our **inputs**; our row count is cuBLAS's n, which C2
does not constrain. The turbo encoder's INT8 products:

| product | outputs (cuBLAS m) | inputs (cuBLAS k) | lda = ldb (INT8 bytes) | ldc (INT32 bytes) |
|---|---|---|---|---|
| fused QKV | 3840 | 1280 | 1280 | 15360 |
| out | 1280 | 1280 | 1280 | 5120 |
| fc1 | 5120 | 1280 | 1280 | 20480 |
| fc2 | 1280 | 5120 | 5120 | 5120 |
| cross K/V (per decoder layer) | 2560 | 1280 | 1280 | 10240 |

All are multiples of 4 (C2) and of 16 bytes (C5). The cudakit patch refuses an INT8 spec that
breaks C2 (non-TN, outputs or inputs not a multiple of 4, an epilogue, a non-INT32 output)
before cuBLASLt sees it.

**Consequences for the scheme.** (1) The epilogue is a separate `wq8` kernel reading INT32:
`y = round_f16(f32(acc) · s_x[row] · s_w[col] + bias[col])`. Today's FP16 path already moves 6 bytes per
output element (`wenc_fill_bias` writes the bias, the β = 1 product reads it and writes the
result); the INT8 path moves 10 (INT32 written, INT32 read, FP16 written), and the quantize
pass adds 3 bytes per input element (FP16 read, INT8 written). Over 32 turbo layers that is
about 3.5 GB more per window, ~4 ms at the 3080 Ti's 912 GB/s, against ~34 ms of FP16 GEMM
per window today (§1.1: 0.807 s / 24 windows). The
§5.6 step 1 smoke therefore times **IMMA plus both passes**, not IMMA alone. (2) Where a kernel
already writes the row (LayerNorm before QKV and fc1, GELU before fc2, the attention output
before `out`), the quantize pass can later be fused into it; the plain pass comes first so the
kernel leg has one reference. (3) Split-K reductions of an INT32 output are exact, so cudakit
allows every reduction scheme for `Output::I32`, as for FP32.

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

0. **Done by this lane** (§1.1): encoder GEMMs are 34.5 % of Whisper GPU time at ~56 TFLOP/s
   (at the FP16 roofline), decode-step GEMMs 14.8 %, decode-step attention 22.6 %. Re-run the
   same profile on the INT8 build to report the realised gain per part.
1. cudakit `Operands::I8` patch + a cuBLASLt IMMA smoke on the turbo encoder shapes
   (1500 × 1280 × 1280, 1500 × 5120 × 1280, 1500 × 1280 × 5120) with timing against FP16.
   **Stop here if IMMA is not ≥ 1.3× FP16 on these shapes on GPU 1**: the encoder half is then
   not worth it.
2. Export + upload + W8A8 encoder; kernel leg; baseline-3 vs FP16.
3. W8A16 decoder kernel: **deferred**. Step 0 measured decode-step GEMMs at 14.8 %, under the
   25 % this plan set as the threshold for writing that kernel.
   3b. Optional, after 2 passes: INT8 cross K/V (per-head scale, written by the eager cross
   projection; `wdec_cross_scores` / `wdec_cross_pv` read INT8 and dequantize in registers).
   It attacks the 19 % in cross-attention. It must pass the word-timing rows as well as WER,
   because the alignment heads' cross-attention weights feed DTW.
4. Config switch, gate rows, profile default per card class after §5.5.

### 5.7 QZ-W progress (2026-12-06) and the brief for step 2

**Done** (branch `v080/qz-w-int8-encoder`, cut from `integration/v080-w9`):

| Commit | What |
|---|---|
| `97b2dd4aa` | §5.2.1: the cuBLASLt INT8 facts, checked against the cuBLAS 13.5 docs (the library is 13.10.0.20) |
| `2f8e6f642` | `cargo xtask upstream vendor` handles a crate in a workspace subdirectory (`package_dir` in `pins.toml`; `git apply --include`) |
| `66a2a7c86` | U14: the cudakit patch (`Operands::I8`, `Output::I32`, INT32 scale type, IMMA spec checks) carried under `engine/upstream/patches/cudakit/`, in the Dockerfile and `engine-image-build.sh` |
| `2370a7f22` | `ot-whisper-bench products` times the encoder products as INT8 (feature `int8`) |

**Step 1 result: go.** `ot-whisper-bench products --model <wn-models>/turbo` with
`--features kernels,int8` against the vendored cudakit, GPU 1 (RTX 3080 Ti), shared lock, host
load ~130 (GPU idle; **indicative**). Milliseconds per launch with the key's one algorithm
(`InvariantPlans`, heuristic's first accepted, no tune file):

| product (n × k) | 1 window FP16 / INT8 | 8 windows FP16 / INT8 | speed-up at 8 | 16 windows FP16 / INT8 |
|---|---|---|---|---|
| QKV (3840 × 1280) | 0.278 / 0.112 | 1.878 / 0.672 | 2.79× | 3.389 / 1.338 |
| out (1280 × 1280) | 0.093 / 0.038 | 0.555 / 0.226 | 2.45× | 1.140 / 0.436 |
| fc1 (5120 × 1280) | 0.275 / 0.111 | 2.362 / 0.842 | 2.81× | 4.238 / 1.663 |
| fc2 (1280 × 5120) | 0.294 / 0.108 | 2.414 / 0.669 | 3.61× | 4.423 / 1.228 |
| cross K/V (2560 × 1280) | 0.136 / 0.072 | 1.059 / 0.427 | 2.48× | 2.157 / 0.838 |
| **encoder pass, all products** (32 layers, 4 cross K/V, the FP16 convolutions in both) | 30.9 / 12.4 | **237.2 / 81.0** | **2.93×** | 434.8 / 156.6 |

Every INT8 key took the same cuBLASLt algorithm (`algo 21 tile 24 stages 15 split-k 1`), and the
per-row-count best was within 2 % of it. The bar was ≥ 1.3×. Per window the products fall from
~29.6 ms to ~10.1 ms. The quantize and dequantize passes (§5.2.1: ~4 ms per window, not yet
measured) leave **~15 ms saved per window**, about 0.37 s of the 2.34 s of Whisper GPU time on
IS1009a (≈ 16 %), the top of §1.1's 13-16 % of the ASR stage.

Also found: cudakit's own `every_candidate_matches_the_reference_for_each_operand_type` fails at
`v0.3.0` on this card and library (an opaque word of `cublasLtMatmulAlgo_t` differs between
heuristic calls). It predates U14 and is recorded in the U14 text.

**Step 2 brief (the next agent starts here).** Build everything against the vendored cudakit
(`cargo fetch --locked && cargo xtask upstream vendor --registry-src ~/.cargo/registry/src --out
<repo>/.claude/tmp/<lane>/patched`, then `--config 'patch.crates-io.cudakit.path="…/patched/cudakit"'`
without `--locked`, and restore `engine/Cargo.lock` before any commit). Order:

1. **Feature and config.** `ot-whisper` feature `int8` (cudakit I8 code only), turned on by
   `ot-engine-server`'s `native-whisper` (the image always vendors). The hook's feature legs
   cannot lint it (no patch in a gate run, as for `parakeet`): lint it by hand with the patch
   and say so in each commit. `models.whisper-large-v3-turbo.native.weights = "f16" | "i8"`
   (`ot-engine-config/src/schema.rs`, `engine/config/defaults.toml`, default **f16**); an `i8`
   choice in a build without the feature is a config error at load, never a silent FP16 run.
2. **Export (deterministic, pinned).** `WeightDtype::I8` (serde `i8`) in `manifest.rs`; in
   `export/convert.rs` quantize the encoder linears (q/k/v fused as QKV, out, fc1, fc2) and the
   decoder's cross K/V projection from the FP32 view of the HF tensors: per output row
   `s_w = absmax / 127` (stored as `<name>.qscale`, F32), `q = clamp(rint(w · (127 / absmax)),
   -127, 127)` with ties to even (CT2's per-row symmetric rule, §3), an all-zero row stores
   `s_w = 0` and `q = 0`. Everything else stays F16. Same input → same bytes → the manifest's
   per-tensor sha256 pins it; the export directory gets the `-i8` suffix.
   `ot-whisper-bench export-whisper --dtype i8`, `ot-engine models export-whisper --dtype i8`.
3. **Kernels, area `wq8`** (`engine/kernels/ot-whisper-kernels/src/wq8.rs`,
   `scripts/kernel-builder.sh build --project whisper`): `wq8_quantize_rows` (one block per row:
   `absmax` by a max-reduction, which is order-independent; `inv = 127.0f / absmax`; `q =
   __float2int_rn(x · inv)` clamped; `s_x = absmax / 127.0f`), and `wq8_dequant_bias` (`y =
   f16_rn(__fadd_rn(__fmul_rn(__fmul_rn(__int2float_rn(acc), s_x[row]), s_w[col]), b[col]))`,
   explicit `_rn` intrinsics so no FMA contraction changes the bits). Host mirror in
   `ot_whisper::reference` with the same f32 operations in the same order; kernel-leg cases in
   `tests/kernel_numerics/` must be **bit-equal** to it (both are exact f32 sequences).
4. **`linear_w8a8`** in `cuda/gemm.rs`: quantize `x` into an i8 scratch plus `s_x`, the IMMA
   product through `InvariantPlans` (site `Encoder`, `Matmul::linear(rows, n, k,
   Operands::I8).with_output(Output::I32)`), dequantize into `y`. Scratch: INT32 output of fc1
   at 8 windows is 8·1500·5120·4 B = 246 MB; count it in `cuda/footprint.rs` (or run fc1 in row
   chunks of whole windows, which keeps the result bit-identical because each row is
   independent). Call sites in `cuda/encoder.rs` (`block`, `pack`); the convolutions stay FP16.
5. **OD-1 tests.** In `tests/batch_invariance_gpu.rs`: one window's `linear_w8a8` output at 1, 2,
   5 and 8 windows of rows is bit-equal; `wn.determinism.*` on the INT8 model.
6. **Accuracy** (§5.5): `scripts/wn_oracle/run-baseline3.sh --model turbo-i8` against `turbo` on
   the same commit; then add `qz.whisper_i8.wer_delta` (0.001),
   `qz.whisper_i8.word_start_median_delta_s` (0.010) and `qz.whisper_i8.identity` (1.0) to
   `docs/benchmark-corpus/parity_thresholds.json` with the measured values. If WER fails, §5.5
   item 6 (per-layer sensitivity, SmoothQuant).
7. **Speed** (§5.5 item 5): re-run the §1.1 nsys profile on both models; one exclusive-lock
   timing per `~/host-coord/README.md` if the gain is near the noise. Only then flip the default
   to `i8` in a separate commit with the numbers in its body.

Model/effort: opus/high for steps 0-1 and the kernel design, sonnet/medium for export and config.

### 5.8 QZ-W3: GPU results on GPU 1 (2026-12-07, branch `v080/qz-w-int8-encoder`)

Everything built against the patched cudakit (`--features kernels,int8`); `engine/Cargo.lock`
restored after each build. Model: `ot-whisper-bench export-whisper --dtype i8` of
`openai/whisper-large-v3-turbo` at `41f01f3fe` (990 MB against 1618 MB FP16).

| Check (§5.5) | Result |
|---|---|
| 1. Kernel leg, `kernels_gpu` | pass; `wenc_q8_rows` (two cases) and `wenc_q8_dequant` bit-equal to the host emulation (0 differing of 3.8 M, 15.4 M and 1.9 M elements) |
| 4. OD-1, `batch_invariance_gpu` with `int8` | 8 of 8 tests, 0 differing: INT8 products vs host emulation and across batches of 1, 2, 5, 8 (136 comparisons), INT8 encoder pass (24), plus the FP16 probes (products 2 x 8680, kernels 323, mel 62, encoder 24, lanes 128) |
| 2. Accuracy, baseline-3 (3 files, 19 350 reference words, beam 5, the same windows for both exports) | pooled WER 10.031 % FP16, 9.959 % INT8 (**-0.072 pp**); per file ES2004a 26.78 -> 26.74 %, IS1009a 27.34 -> 27.19 %, karpathy_full 4.732 -> 4.664 %. Word-start median 0.04 s and p90 0.14 s both ways; starts within 100 ms +0.010 pp, within 200 ms -0.04 pp. Bar: WER Delta <= +0.1 pp per file and pooled, median <= +10 ms, p90 <= +20 ms, within-200 ms >= -1 pp: **pass**, with margin. |
| Token identity FP16 vs INT8 | 137 of 215 windows (64 %) decode to the same tokens; the others differ in a few tokens and net out to fewer errors, not more. Not a gate (OD-1 is solo against concurrent, not INT8 against FP16) |

Gate rows `qz.whisper_i8.*` (`parity_thresholds.json`, deltas from `scripts/vad_source/regions.py
compare` of the two run directories, `parity_gate.py --family whisper --key-prefix
qz.whisper_i8.`): pooled WER <= +0.001, worst file <= +0.001, word-start median <= +0.010 s,
start-within-100 ms >= -0.01; the bounds are the plan's bars (§5.5) and the measured values sit
well inside them. The p90 and `identity` rows of §5.5 are not rows: the scorer's compare output
has no p90, and the identity bar is the `batch_invariance_gpu` int8 probes, which assert.

**Speed (§5.5 item 5): fails.** GPU kernel time falls, whole-file wall time rises.

| Measure (turbo, beam 5, IS1009a, nsys, 24 windows) | FP16 | INT8 |
|---|---|---|
| total kernel time | 2.327 s | 1.950 s (-16 %) |
| encoder GEMM side (FP16: the two cutlass/xmma encoder GEMM kernels; INT8: IMMA + `wenc_q8_dequant` + `wenc_q8_rows`) | 0.713 s (29.7 ms per window) | 0.420 s (17.5 ms per window) |

| Whole-file wall, the 3 baseline-3 files on identical windows, exclusive lock, GPU 1 | FP16 | INT8 |
|---|---|---|
| run 1 / run 2, total of the 3 files | 148.2 s / 145.9 s (RTF 0.0252 / 0.0248) | 168.4 s / 158.7 s (RTF 0.0286 / 0.0270) |
| karpathy_full, ES2004a, IS1009a (mean of 2) | 109.0, 21.5, 16.6 s | 122.1, 23.5, 18.0 s |

Whole-file RTF is **11 % worse** with INT8 although the GPU does less work: wall time on these files
is 7 to 8 times the kernel time, so the encoder's saved ~12 ms per window is below what the host side
adds. The INT8 path launches more kernels (11 268 `cuLaunchKernel` against 8 004 on IS1009a,
129 ms against 68 ms of API time) but that does not account for +10 % of wall. The cause was not
found; the next step is a host-side trace of the INT8 lane (per-product allocation of the INT32
scratch, the plan lookups for the I8 keys, stream synchronisation around the quantize pass), not more
accuracy work. Default stays **f16**; the `i8` setting stays opt-in and unprovisioned (the server CLI
`models export-whisper` has no `--dtype`, so a deployment cannot yet produce the export).

## 6. Other follow-ups

- **QZ-G** (low): GLiNER mixed precision, FP16 products with an FP32 residual stream and FP32
  disentangled attention. Files: `engine/crates/ot-encoder/src/program.rs` (a third
  `Precision::MixedF16F32`), `device/exec.rs`, `device/span/`. Bar: `mp.gliner-pii.*` unchanged.
- **Parakeet FP8** on sm_89+ profiles (`l4-24g`): scriptrs `low-precision` feature, `parakeet.*`
  rows. Not applicable to sm_86.
- **VAD speed** is not a precision task (SIMD/threads in `ot-engine-vad::silero`).
