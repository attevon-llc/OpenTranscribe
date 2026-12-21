# Lite parity: do lite (CPU) voiceprints land in the GPU voiceprint space?

Status: **bars fixed 2026-12-20 before the run; run 2026-12-21 on an RTX 3080 Ti: every lite bar passes.**

A lite install (no GPU) embeds the audio of a cloud provider's speaker turns on the CPU engine; a full
install stores the GPU diarizer's centroids. Both write `speakers_v5` under one model identity
(`engine/crates/ot-engine-diar/src/recipe.rs`) from the same FP32 weights, and nothing re-embeds when
a GPU library switches to lite. This measures whether the two land in the same space.

## Legs (set `xs8`: 8 AMI meetings, 8 participants who each speak in 4; CC BY 4.0)

| Leg | What | Device |
|---|---|---|
| A | speakrs diarization; the centroids a full install stores (`diar_bank export`) | GPU, FP32 |
| A2 | the engine's `EmbedStage` over the app's windows (`select_windows`) of A's turns | GPU, TF32 (card profile) |
| B | the same as A2 | CPU, FP32 (lite) |
| C | `EmbedStage` over simulated vendor turns: `clean`, `shift:+0.25`, `shift:-0.25`, `late_off:0.5`, `coarse:1.0` (seed 1) | CPU, FP32 (lite) |

A2, B and C run `engine/crates/ot-engine-diar/examples/diar_bank_embed/mod.rs`; `scripts/bench/speaker_bank/space.py` scores them.

## Bars (`lite.*` in `docs/results/benchmark-corpus/parity_thresholds.json`)

Speakers with at least 30 s of speech; mapping purity at least 0.7 for separation and decisions.

| Row | Compared | Bar |
|---|---|---|
| L-1 | A2 against B, same system speaker | lowest cosine at least 0.999 |
| L-2 | A against B, same system speaker | lowest cosine at least 0.75 (the app's auto-accept band) |
| L-3 | A against B, different participants | highest cosine at most 0.7499 |
| L-4 | enrol from the other meetings with A or B, query with the other | 0 top-1 or band changes |
| L-5, L-6, L-7 | A against each C: as L-2, L-3, L-4 (participant pairing) | same bars |
| control | A against A, different participants | highest cosine at most 0.7499 |
| S-4 (context) | A against A2 | existing `sx3.s4` bar |

Pass = every L row passes; a different-participant failure that the control shares is inconclusive.

## Results (2026-12-21; 31 speakers of at least 30 s, 31 enrol-and-query decisions)

| Row | Measured | Bar | Result |
|---|---|---|---|
| L-1 CPU against GPU `Embed` | min cosine 1.000000 (every one of 36 speakers at least 0.999999) | 0.999 | pass |
| L-2 GPU centroid against CPU `Embed` | min 0.911, p1 0.914, mean 0.970 | 0.75 | pass |
| L-3 different participants | max 0.530 | 0.7499 | pass |
| L-4 decisions | 0 changes of 31 (own-profile cosine moves up to 0.081) | 0 | pass |
| L-5 vendor turns, same participant | min 0.911 to 0.922 over the five recipes | 0.75 | pass |
| L-6 vendor turns, different participants | max 0.606 (clean) to 0.707 (`late_off:0.5`) | 0.7499 | pass |
| L-7 vendor-turn decisions | 0 changes of 31 for each recipe | 0 | pass |
| control (GPU alone) | different-participant max 0.568 | 0.7499 | pass |
| S-4 (context) GPU centroid against GPU `Embed` | min 0.911 | 0.95 stand-in | fail |

The device changes nothing. The pooling (centroid against `Embed`) costs about 0.03 of cosine on
average, which is why S-4 misses its provisional 0.95; it is the same gap a full install already has
when the voiceprint upgrade writes `Embed` vectors. Not covered by the bars: speakers under 30 s
(lowest centroid-against-lite cosine 0.698 over all 36), and vendor turns that end late narrow the
gap between the lowest same-participant and highest different-participant cosine to below zero
(`late_off:0.5`: 0.572 against 0.707) without changing a decision. Keys: `docs/results/benchmark-corpus/speaker_bank_keys.json`.

Rerun: `scripts/bench/lite_parity/run-lite-parity.sh --gpu <booked card> --models-dir <speakrs model dir>`
(`--dry-run` prints every step). Per-pair detail stays in the git-ignored `benchmark/results/`.
