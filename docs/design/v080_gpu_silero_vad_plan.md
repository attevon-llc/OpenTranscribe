# GPU Silero VAD (serving plan item C13): design, blocked on one kernel change

Date: 2026-12-12. Status: **built, GPU validation pending** (branch `perf/gpu-silero`). K1 and K3
are one new entry, `nlstm_recurrence_head` (`engine/kernels/ot-nn-kernels/src/nlstm/head.rs`),
built and checked byte for byte; `nlstm_recurrence` is untouched (its SASS is identical on every
cubin architecture). The host side is `ot_engine_vad::silero::SileroCuda` behind `[vad] device`,
default `"cpu"`. P1 to P5 (section 6) have not run: the probe P1 is
`ot-engine-vad`'s `silero::probe` test, P2 is `ot-nn-bench lstm-head`. The CPU-side changes it
builds on (the STFT as a real FFT, the VAD's own normal-priority threads, the per-scan busy and
CPU seconds) were merged first (`perf/gpu-vad`).

As built, three details differ from the text below: the bias `b_ih + b_hh` is added by the
input-gate product's epilogue, so the new entry takes no gate bias and adds `(x·W_ihᵀ + b) +
h·W_hhᵀ`, the CPU port's order; live sessions keep scanning on the CPU (a 30 ms push is cheaper
there than a device round trip), only batch scans use the card; and K1 and K3 are one entry
point, for one item and the forward direction.

## 1. Why this design

- Silero v6 per 576-sample window: STFT 264 k multiply-adds (now a real FFT, a few percent of
  that), four convolutions 284 k, LSTM input gates 66 k, LSTM recurrent product 66 k
  (`engine/crates/ot-engine-vad/src/silero.rs`, module docs).
- Everything before the LSTM is stateless per window. It batches into dense products over a whole
  file.
- The recurrence is one strictly ordered chain per file. It cannot be split: segments started from
  a reset state, even with 16 s of warm-up, flip hundreds of 0.5 decisions per AMI meeting
  (`examples/vad_segments.rs`; the research note found the same with 32.8 s).
- The accuracy contract is the existing one: per-frame |dp| <= 1e-4 against faster-whisper 1.2.1,
  no 0.5 flip outside a 1e-4 tie band, identical speech regions
  (`docs/results/benchmark-corpus/parity_thresholds.json`, `mp.silero-vad.*`). Rounding-size changes pass
  it (the FFT moved probabilities by at most 1.0e-5 and flipped none of 125,967 frames). Changes of
  about 1e-3 do not (research note, section 6.3).

## 2. The blocker: `nlstm_recurrence` writes FP16

- `engine/kernels/ot-nn-kernels/src/nlstm.rs`, "Numerics": the hidden state is exchanged in FP32,
  but the output `h` is rounded once to FP16.
- Silero's head reads `ReLU(h)` (128 values) into one logit. FP16 rounding is a relative error of
  up to 2^-11 (4.9e-4) per value. Summed over 128 weighted terms it moves the logit by about 1e-3,
  and the probability by up to about 2.5e-4. That is over the 1e-4 bar, in the range where the
  research note saw frames flip. This is a reasoned estimate; probe P1 below measures it.
- So the unchanged kernel fails the parity contract. A kernel change is needed.

## 3. The kernel change (for the kernel lane, after W2)

Option K1 is preferred. Both keep every existing caller (GLiNER) byte-identical, since they are
new entry points or new flags.

- **K1: fused speech head, FP32 out.** A new entry point `nlstm_recurrence_head` (or a flag on
  the existing one):
  - The kernel already gives every block the whole FP32 hidden vector of step `s` while it
    computes step `s + 1`.
  - Block 0 computes `sigmoid(sum_k relu(h_s[k]) * w[k] + b)` from that vector and writes one FP32
    probability per step.
  - That adds no synchronisation. The output is 4 bytes per frame (450 KB per audio hour), not
    256 bytes.
- **K2: FP32 hidden output.** Write `h` as FP32 (an `out_f32` flag) and run the head as a cuBLASLt
  product (`[frames, 128] x [128, 1]`) plus a host sigmoid. This is simpler, but there are two more
  steps and 64x the output traffic.
- **K3 (needed for growing scans): initial state in, final state out.** Today the initial `h` and
  `c` are zero. A scan that follows the decoder pushes 2048-frame blocks, so each launch must
  continue the previous one's state. Without K3 the GPU path can only scan a finished recording
  in one launch.
- Bars for the kernel lane: an f64 oracle of the fused head; byte-identical GLiNER outputs
  (existing `kernels_gpu` legs); the planted-defect suites still fail by at least 2x; then
  `scripts/engine/kernel-builder.sh check --rebuild`.

## 4. Host side (no kernel; the lane after K1)

All products are FP32 operands with FP32 compute (`Operands::F32(Math::Fp32)`, never TF32), so
the error stays rounding-sized.

| Step | How | Where it runs |
|---|---|---|
| Frames to windows (64-sample context + 512) | host copy, as today | CPU |
| STFT magnitude | Hann-windowed real FFT (`silero/stft.rs`), as today: about 1.5 µs per frame. A GPU STFT would need one more elementwise kernel, `sqrt(re^2 + im^2)`, which no existing area has. That saves too little to justify a kernel. | CPU |
| conv0 to conv3 | each convolution as one dense per-window product: 4 steps x 129 -> 4 x 128, 512 -> 2 x 64, 128 -> 64, 64 -> 128. The dense matrices are built at load from the tap weights, with structural zeros where padding falls. cuBLASLt `Epilogue::ReluBias` (cudakit 0.3.0 `Matmul::linear(..).with_epilogue`) | GPU |
| LSTM input gates | `[rows, 128] x [512, 128]^T`, `Epilogue::Bias` with `b_ih + b_hh`, in the packed unit-major gate order `nlstm` reads | GPU |
| Recurrence + head | `nlstm_recurrence_head` (K1), batch = 1 item per file, 32 blocks (hidden 128 / `UNITS` 4) | GPU |

- **Fixed rows per product.** A push runs as chunks of exactly 2048 rows, the last zero-padded. So
  every product has one shape and one cuBLASLt algorithm. A row's sum then never depends on how
  many rows share the call.
- **Device memory.** Weights 1.65 MB. Activations `[2048, 516 + 512 + 128 + 64 + 128 + 512]` FP32
  is about 15 MB. The gates for one launch over a whole file are 2 KB per frame (230 MB per audio
  hour), so a long file runs as K3 chunks. Lease about 64 MiB per model through
  `governor.lease_fixed`, beside cuBLASLt's workspace.
- **Runtime.** `ot_nn::kernels::NnRuntime` (the `ot-nn` profile already allows cuBLASLt). There is
  one device model per engine, serialised by a mutex. GPU work is a few milliseconds per audio
  hour, so contention is negligible.
- **Setting.** `[vad] device = "cpu" | "cuda"` in `ot-engine-config`'s `VadConfig`, default
  `"cpu"`. The CPU port stays the reference and the path for every host without a card. No new
  environment variable.

## 5. Expected effect (unmeasured)

- CPU per audio hour today (FFT build, measured on this host at load 37 to 45): one thread scans
  ES2004a (1049 s) in 1.19 to 1.44 s, so about 4 to 5 CPU-s per audio hour.
- With the GPU path the CPU keeps the windowing and the FFT, about 0.1 to 0.2 CPU-s per audio hour.
  The saving is about 4 CPU-s per audio hour (about 95 %).
- Wall per file: about 32.8 k recurrence steps for ES2004a. At an unmeasured 1 to 3 µs per
  cooperative step that is 35 to 100 ms, against about 0.5 s for the CPU recurrence. It no longer
  depends on host load.

## 6. Pending GPU-wave items (GPU 1 only; the scripts refuse GPU 0)

- **P1, FP16-output probe (needs no kernel change):** compute the CPU encoder's gates for ES2004a,
  IS1009a and EN2002a, then run the unchanged `nlstm` (forward direction, batch 1), the head on
  the host from the FP16 `h`, and compare with the CPU port. Report max |dp|, 0.5 flips and region
  equality. This confirms or refutes section 2 before the kernel lane starts.
- **P2, per-step timing:** the same launch timed at 32,793 steps (ES2004a), via `ot-nn-bench`.
  Under about 10 µs per step the GPU recurrence beats the CPU's compute; at any speed it removes the
  CPU wait.
- **P3, parity on the real weights:** `scripts/bench/model_parity/run-model-parity.sh --model silero-vad
  --gpu 1` with `[vad] device = "cuda"`. The `mp.silero-vad.*` bars are not widened.
- **P4, task metrics:** WER and DER through `scripts/paper_bench/` and `scripts/bench/run_report.py` on
  AMI dev/test16 and ICSI s8, gated by `scripts/bench/parity_gate.py` (`wn.*`, `diar.*`).
- **P5, speed:** `scripts/bench/stack-app-runs.py` plus `soak-monitor`, one file and four at once, on GPU
  1. Read `ot_engine_vad_busy_seconds`, `ot_engine_vad_cpu_seconds` and the job's `vad` stage.

## 7. Recognition overlapping the scan (built, CPU side)

Independent of the GPU path above, and exact. Job wall goes from VAD + ASR to about
max(VAD, ASR) on the installed Whisper model.

- **Where.** The scan plans the Whisper windows after every block (`VadScan::step`, one block of
  2048 frames per call; `PlanFeed` in `ot-engine-server/src/asr/vad.rs`). The recogniser hands each
  window to the backend as the planner gives it out (`recognise/stream.rs`) through an open job
  (`AsrBackend::open`, `OpenJob::add`, then `OpenJob::seal` with the last windows).
- **Native Whisper.** A window decodes as soon as it is added: its audio, the job's prompt and
  search, and its own duration are all it needs. Its words reach the file's timeline through
  every speech chunk of the file and the file's length, so the delivery thread times the window
  (DTW, word timing, carried in decode order) and holds it until the seal places the file
  (`whisper/native/layout.rs`, `segments.rs`, `deliver/build.rs`). Held windows keep their
  words, not their alignment matrices. A request with `hallucination_silence_threshold` is still
  submitted whole: the rule reads the file's length before the next window can be timed.
- **Language identification (decision).** Detection reads its probes from the first only until
  they fill 30 s (`detect_language`), so `LanguageIdentifier::probes_read` tells the recogniser
  how many leading windows it needs, and detection runs as soon as those are final, on exactly
  the probes it would read from the whole plan. Usually that is the first one or two windows.
  The verify probes spread over the recording that can overturn a route to Parakeet, and the
  Parakeet and on-demand planners, need the whole plan, so those routes wait for the scan as
  before. Chosen over "LID waits for the scan" because the answer is the same by construction
  and an undecided-language job would otherwise get no overlap at all.
- **Failures.** A VAD error is the job's error whenever it happens: an error from recognition
  while the scan runs drops the open job (its windows are abandoned) and the scan's own error, if
  it fails, wins. Cancellation and a dropped job future abandon the open job the same way.
  Windows are checked in order and handed over once; the seal carries the count, and a missing
  result fails the job.
- **Proof.** `recognise/stream_tests.rs`: with a scan of five slow blocks, the first window reaches
  the model before the last block (the whole-scan path submits after it), and the windows, their
  order and the transcript equal the whole-scan path. `tests/native_host.rs`: an open job fed one
  window at a time equals one submission, byte for byte, on the CPU reference lane.
- **Pending measurement (app level, GPU 1):** `scripts/bench/stack-app-runs.py` at the host's normal
  load, one file and four at once; read `ot_engine_vad_busy_seconds`, `ot_engine_vad_cpu_seconds`,
  the `vad scan` log line and job wall time against the branch before this change.
