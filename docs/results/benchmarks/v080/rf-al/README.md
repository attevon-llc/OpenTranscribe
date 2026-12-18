# RF-AL: wav2vec2 CTC forced alignment for word times (v0.8.0)

Plan: `docs/design/v080_alignment_flag_plan.md`. Branch `v080/rf-al-alignment-flag`.

## Result (2026-12-06): the setting stays OFF

Measured on GPU 1 (RTX 3080 Ti), baseline-3 through the engine, alignment off against
`--align-languages en`, two runs of each leg (the off pair and the on pair are byte-equal in words and
times). Numbers: `baseline3-alignment.json`; helpers: `scripts/bench/align_oracle/measure_alignment.py`,
`engine/crates/ot-engine-align/examples/align_bench.rs`. The host load average was 40 to 80 on 8 cores
(other work had priority; everything ran at nice 19), so wall times are inflated; the GPU stage
seconds are stable between runs.

### Accuracy: word-start error against the references (WER identical in every leg)

| File (refs) | Leg | median \|Δstart\| | p90 | bias | within 50 ms | within 100 ms | within 200 ms | bias-corrected median / within 100 ms |
|---|---|---|---|---|---|---|---|---|
| ES2004a (AMI) | Whisper DTW | 50 ms | 320 ms | -30 ms | 55.7 % | 74.3 % | 84.6 % | 40 ms / 76.5 % |
| | CTC on the card | 57 ms | 121 ms | +55 ms | 41.1 % | 85.5 % | 94.8 % | 20 ms / 92.4 % |
| | WhisperX 3.8.6, CPU | 57 ms | 126 ms | +55 ms | 39.4 % | 84.9 % | 94.4 % | 19 ms / 92.0 % |
| IS1009a (AMI) | Whisper DTW | 50 ms | 360 ms | -40 ms | 50.1 % | 69.4 % | 82.3 % | 50 ms / 73.7 % |
| | CTC on the card | 58 ms | 118 ms | +57 ms | 38.7 % | 85.9 % | 95.5 % | 21 ms / 93.1 % |
| | WhisperX 3.8.6, CPU | 60 ms | 129 ms | +59 ms | 36.5 % | 83.8 % | 94.2 % | 20 ms / 91.6 % |
| local dev recording (full) (hand labels) | Whisper DTW | 30 ms | 70 ms | -30 ms | 85.2 % | 92.0 % | 95.4 % | 10 ms / 92.7 % |
| | CTC on the card | 48 ms | 231 ms | +43 ms | 52.2 % | 75.8 % | 88.0 % | 35 ms / 81.3 % |
| | WhisperX 3.8.6, CPU | 49 ms | 234 ms | +45 ms | 51.4 % | 75.5 % | 87.9 % | 35 ms / 81.4 % |

WER errors: 698 / 735 / 548 in every leg (alignment never changes text). Word end error improves on
AMI (median 50 to 26 ms, 60 to 30 ms) and local dev clip (30 to 26 ms) but within-100 ms on local dev clip ends
fall from 98.8 % to 95.4 %. Device against reference: the CUDA FP16 head has relative L2 7.95e-3 against
the FP32 reference (above); on the 262 words of the host leg below the card and the host produced
identical word starts (ms-rounded). The card matches WhisperX's CPU alignment within about 2 points
everywhere, so the aligner is a faithful port; the differences from Whisper are the method's.

### Decision rule (plan section 8.3): OFF

| Criterion | ES2004a | IS1009a | local dev clip | Verdict |
|---|---|---|---|---|
| median \|Δstart\| falls at least 20 % on both AMI files | +14 % (worse) | +16 % (worse) | | miss |
| within 100 ms rises at least 5 points on both AMI files | +11.2 points | +16.6 points | | met |
| local dev clip within 100 ms regresses at most 1 point | | | -16.2 points | miss |
| `align` stage at most 5 % of the solo job wall | 12.0 % (20.9 % of the off leg) | 13.5 % (30.6 %) | 21.1 % (25.8 %) | miss |

The flag ships OFF. The picture behind the rule: CTC alignment removes Whisper's long tail on the AMI
files (p90 320 ms to 121 ms, 360 to 118) but places word starts about 55 ms late on every file
(wav2vec2's CTC spikes lag the acoustic onset), and the AMI median |Δstart| is that bias; with the bias
removed the AMI median falls 40 to 20 ms and 50 to 21 ms. On the hand-labelled local dev clip set Whisper's
own times are already good (92 % within 100 ms) and CTC loses 16 points there. A constant start offset
would turn the AMI result into a win, but picking one from these three files would tune on the
measurement set; it needs its own held-out reference and plan before the default changes.

### Speed

| File | Audio | Speech | `align` stage (card) | per audio hour | per speech hour | share of solo wall | WhisperX CPU (4 threads): wall / CPU s | Card vs WhisperX CPU (wall / CPU s) |
|---|---|---|---|---|---|---|---|---|
| ES2004a | 1049 s | 886 s | 2.20 s (2.43 s run 2) | 7.5 s | 8.9 s | 12 % | 207 s / 415 s | 94x / 189x |
| IS1009a | 839 s | 674 s | 1.82 s (1.86 s) | 7.8 s | 9.7 s | 13.5 % | 189 s / 343 s | 104x / 188x |
| local dev recording (full) | 3991 s | 3903 s | 10.43 s (12.20 s) | 9.4 s | 9.6 s | 21 % | 1979 s / 2100 s | 190x / 201x |

- The card aligns about 370 to 400 s of speech per second (the stage includes the CPU Viterbi and word
  assembly). WhisperX on the CPU needs about 1700 to 1940 CPU seconds per speech hour.
- The FP32 host reference (`align_bench`, one thread, a parity oracle rather than a serving path):
  605 CPU seconds (1004 s wall under load) for the first 173.7 s of speech of ES2004a, 3.5 CPU seconds
  per speech second, about 1300 times the card's cost; IS1009a in full did not finish in 3000 s. The
  host path is not usable at file scale.
- Whole-job solo wall (off, off2, on, on2): local dev recording (full) 40.4, 48.5, 49.5, 112.8 s; ES2004a 10.5, 6.2,
  18.3, 19.0 s; IS1009a 6.0, 5.7, 13.5, 29.9 s. The spread is the VAD and decode stages competing for
  CPU with other work on the host (the VAD stage of local dev recording (full) alone ran 14.6 s to 68.6 s across legs), so whole-job RTF with against
  without alignment is not resolvable here: all legs are 0.007 to 0.036 of real time; the `align` stage
  alone is 0.0019 to 0.0026 of the audio duration.
- Peak VRAM: the align model is 448 MiB resident (engine 3806 MiB without, 4254 MiB with); the run
  peak the runner samples (5858 MiB) is the same in all four legs.
- Chunking matters for the comparison: Whisper segments here run up to 92 s; the engine aligns 10 s
  chunks (16 chunks per 5 segments on the subset above; ES2004a 99 chunks with 2 fallbacks, IS1009a 78
  with none, local dev recording (full) 456 with none), WhisperX aligns whole segments.

### Other findings

- Setup: `--features cuda-rtx30` on `ot-engine-server` needs the patched scriptrs (README "Local cargo
  builds"). `cargo xtask upstream vendor --out` inside the repository leaves the patch unapplied, because
  its `git apply` treats the git-ignored output as part of the outer repository; the lane applied it with
  `patch -p1`. The feature list the lane first wrote down (diar `cuda-rtx30` plus `native-whisper` and `gender`) does not give the server a diarization
  backend (the engine stays 503); use `--features cuda-rtx30`.
- Both off runs show the concurrent ES2004a and IS1009a transcripts differing from their solo runs
  (IS1009a text differs, 1129 words moved); the on runs are identical solo against concurrent. Not
  caused by alignment; reported to the coordinator.

What was measured before the hold, on GPU 1 (RTX 3080 Ti) and the CPU:

| Check | Result |
|---|---|
| CTC head, host FP32 vs `transformers` 5.10.4, `facebook/wav2vec2-base-960h`, three 5 s baseline-3 clips | frame logits rel_l2 2.6e-5 to 3.4e-5 (max \|Δ\| 4.0e-3 on logits of tens); every encoder stage to `layer10` within 2.7e-6, `layer11` 6.2e-5 to 8.3e-5 |
| CTC head, CUDA FP16 vs host on the same FP16 weights and vs `transformers` | rel_l2 7.95e-3 against both (FP16 activations through twelve layers); greedy CTC path differs on 2 of 747 frames (0.27 %) |
| Encoder cost on the card | three 5 s clips in 38 ms warm (about 400x real time, one clip per pass, debug host build) |
| Viterbi port vs `torchaudio.functional.forced_align` 2.11.0 | 64 seeded cases (20 at the tightest frame count, 22 with a non-zero blank), identical paths and spans |
| Server end to end (synthetic Whisper + tiny CTC model, host) | a listed language is re-timed, stamped `ctc-align:<model>`, timed as `align`; an unlisted one keeps Whisper's times |

## How the numbers were produced (commands)

Engine binary (release; needs the patched scriptrs, see above):

```bash
cd engine
nice -n 19 env CARGO_BUILD_JOBS=1 \
  cargo build --release -p ot-engine-server \
  --features cuda-rtx30
```

The alignment set: `ot-engine models pull --set align-en --models-dir <root>` then
`ot-engine models verify --set align-en --models-dir <root>` (the lane downloaded and hashed the
four files at the pinned revision; they match the manifest).

The two legs, same binary, GPU 1, each file solo and then concurrent:

```bash
scripts/bench/wn_oracle/run-baseline3-engine.sh --gpu 1 --engine-bin <ot-engine> \
  --operator-file <operator.toml> --secret-file <secret> --grpc 127.0.0.1:18711 --out <runs>/off
scripts/bench/wn_oracle/run-baseline3-engine.sh --gpu 1 --engine-bin <ot-engine> \
  --operator-file <operator.toml> --secret-file <secret> --grpc 127.0.0.1:18711 --out <runs>/on \
  --align-languages en
```

The operator file names the verified whisper-native, speakrs, VAD and gender sets, `[models.align.en]
dir`, `[scratch] root = "/mnt"` (the audio lives on local storage), loopback
binds and `[text] roles = []`. Compare `scores/asr_engine.json` of the two legs per recording
(`word_start_median_abs_s`, `word_start_p90_abs_s`, `pct_start_within_100ms`/`200ms`, the
bias-corrected pair, WER, which must be identical), the `align` entry of `engine_stage_s` against
the solo wall, and `peak_vram_mib`; apply the decision rule of plan section 8.3.
