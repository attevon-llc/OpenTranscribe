# RF-AL: wav2vec2 CTC forced alignment for word times (v0.8.0)

Plan: `docs/design/v080_alignment_flag_plan.md`. Branch `v080/rf-al-alignment-flag`.

## Status: the baseline-3 measurement is pending (GPU held)

The owner put the host in sharing mode on 2026-12-06 at 17:15 (OpenProcessor has CPU, RAM and GPU
priority): no GPU runs. The decisive measurement of the plan's section 8 (baseline-3 through the
engine, alignment off against on, word-start error against the parity references, `align` stage
cost) has therefore **not been run**, and the setting ships **off** (`engine.forced_alignment_languages`
empty), which is also what section 8.3 requires until a measurement shows a clear win.

What was measured before the hold, on GPU 1 (RTX 3080 Ti) and the CPU:

| Check | Result |
|---|---|
| CTC head, host FP32 vs `transformers` 5.10.4, `facebook/wav2vec2-base-960h`, three 5 s baseline-3 clips | frame logits rel_l2 2.6e-5 to 3.4e-5 (max \|Δ\| 4.0e-3 on logits of tens); every encoder stage to `layer10` within 2.7e-6, `layer11` 6.2e-5 to 8.3e-5 |
| CTC head, CUDA FP16 vs host on the same FP16 weights and vs `transformers` | rel_l2 7.95e-3 against both (FP16 activations through twelve layers); greedy CTC path differs on 2 of 747 frames (0.27 %) |
| Encoder cost on the card | three 5 s clips in 38 ms warm (about 400x real time, one clip per pass, debug host build) |
| Viterbi port vs `torchaudio.functional.forced_align` 2.11.0 | 64 seeded cases (20 at the tightest frame count, 22 with a non-zero blank), identical paths and spans |
| Server end to end (synthetic Whisper + tiny CTC model, host) | a listed language is re-timed, stamped `ctc-align:<model>`, timed as `align`; an unlisted one keeps Whisper's times |

## Pending wave run (exact commands)

Engine binary (release, the cuda-rtx30 backends without the patched Parakeet API):

```bash
cd engine
flock /mnt/nvm/repos/transcribe-app/.claude/tmp/ot-heavy.lock nice -n 19 env CARGO_BUILD_JOBS=1 \
  cargo build --release -p ot-engine-server \
  --features ot-engine-diar/cuda-rtx30,native-whisper,gender,ot-engine-diar/kernels
```

The alignment set: `ot-engine models pull --set align-en --models-dir <root>` then
`ot-engine models verify --set align-en --models-dir <root>` (the lane downloaded and hashed the
four files at the pinned revision; they match the manifest).

The two legs, same binary, GPU 1, each file solo and then concurrent:

```bash
scripts/wn_oracle/run-baseline3-engine.sh --gpu 1 --engine-bin <ot-engine> \
  --operator-file <operator.toml> --secret-file <secret> --grpc 127.0.0.1:18711 --out <runs>/off
scripts/wn_oracle/run-baseline3-engine.sh --gpu 1 --engine-bin <ot-engine> \
  --operator-file <operator.toml> --secret-file <secret> --grpc 127.0.0.1:18711 --out <runs>/on \
  --align-languages en
```

The operator file names the verified whisper-native, speakrs, VAD and gender sets, `[models.align.en]
dir`, `[scratch] root = "/mnt"` (the audio lives under `/mnt/nas` and the main checkout), loopback
binds and `[text] roles = []`. Compare `scores/asr_engine.json` of the two legs per recording
(`word_start_median_abs_s`, `word_start_p90_abs_s`, `pct_start_within_100ms`/`200ms`, the
bias-corrected pair, WER, which must be identical), the `align` entry of `engine_stage_s` against
the solo wall, and `peak_vram_mib`; apply the decision rule of plan section 8.3.
