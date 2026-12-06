# SX-2: speech regions from the diarization segmentation (2026-12-06)

Plan: `docs/design/v080_speed_experiments_plan.md` section 3. Baseline-3 (Karpathy full, ES2004a,
IS1009a), turbo, beam 5, decoded on GPU 1 by faster-whisper 1.2.1 and ot-whisper (CUDA FP16) on the
same windows. Region arms come from the v070-pyannote chunk key `a0851d95e15795e9`
(`scripts/vad_source/regions.py windows`); each `*.compare.json` is the arm minus A0 (Silero regions
supplied through the same path), ot-whisper side, gated with
`scripts/parity_gate.py --family whisper --key-prefix sx2.`.

| Arm | WER pooled | WER worst file | insertions worst file | missed speech | verdict |
|---|---|---|---|---|---|
| A1/fw (segmentation activity) | +0.30 pp | +1.06 pp | +0.40 pp | -0.35 pp | fails V-1..V-3 |
| A3 pad100/sil160 | +0.32 pp | +1.00 pp | +0.50 pp | -0.02 pp | fails V-1..V-3, V-5 |
| A0' (the app's default Silero path, control) | -0.26 pp | -0.09 pp | +0.15 pp | +0.08 pp | control |

Decision (plan 3.7 step 6): **Silero stays the speech detector.** Segmentation regions find slightly
more speech but let Whisper write more words where there is none; step 4 (`sx2-b`) does not run.

The offline region study (no decode) is in `benchmark/results/v080/sx2/20261206/regions.json`
(git-ignored); its pooled rows: missed words A0 0.45%, A1/fw 0.10%, A3 pad100/sil160 0.43%.

**V-6 (speaker attribution), measured.** The decoded words carry no speaker labels, so an earlier
version of these files scored cpWER and WSER 1.0 on both sides (a delta of 0, a vacuous pass). The
compare now assigns speakers to both sides' words with the app's own `assign_speakers` over the same
v0.7.0 app turns (`benchmark/results/v080/baseline3/v070-app/hyp`, `compare --turns-from`), so the
delta isolates the VAD change; without turns it omits the rows and lists them under `not_measured`,
and the gate refuses the file. The `*.compare.json` files here are the re-scored ones.

| Arm | cpWER pooled minus A0 | WSER pooled minus A0 | V-6 |
|---|---|---|---|
| A1/fw | +0.28 pp | +0.04 pp | fail |
| A3 pad100/sil160 | +0.49 pp | +0.05 pp | fail |
| A0' (control) | -0.26 pp | -0.01 pp | pass |

The V-6 failures agree with V-1: more words written, more of them attributed wrongly. The decision
above is unchanged.
