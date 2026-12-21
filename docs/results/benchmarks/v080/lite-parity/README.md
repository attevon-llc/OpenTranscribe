# Lite parity: do lite (CPU) voiceprints land in the GPU voiceprint space?

Status: **protocol and bars fixed 2026-12-20, before any run. No result yet.**

A lite install has no GPU: a cloud provider returns the speaker turns and the lite engine (the `cpu`
build) embeds the audio of those turns (`backend/app/services/speakers/voiceprint_extractor.py`). A
full install stores the GPU diarizer's centroids. Both write `speakers_v5` under one model identity
(`engine/crates/ot-engine-diar/src/recipe.rs`, checked by
`backend/app/services/opensearch_service/speaker_space.py`) from the same FP32 weights, so a library
built on a GPU system and switched to lite is matched with lite vectors against GPU profiles. Nothing
re-embeds on the switch. Not yet measured: that the CPU kernels give the GPU's vectors, and that
`Embed` over provider turns (mean of whole 10 s windows) gives the diarizer centroid's vector (mean of
per-chunk masked embeddings).

## Legs (set `xs8`: 8 AMI meetings, 8 participants who each speak in 4; CC BY 4.0)

| Leg | What | Device |
|---|---|---|
| A | speakrs diarization; the centroids a full install stores (`diar_bank export`) | GPU, FP32 |
| A2 | the engine's `EmbedStage` over the app's windows (`select_windows`) of A's turns | GPU, TF32 (card profile) |
| B | the same as A2 | CPU, FP32 (lite) |
| C | `EmbedStage` over simulated vendor turns: `clean`, `shift:+0.25`, `shift:-0.25`, `late_off:0.5`, `coarse:1.0` (seed 1) | CPU, FP32 (lite) |

A2, B and C run `diar_bank embed` (`engine/crates/ot-engine-diar/examples/diar_bank_embed/mod.rs`);
the vectors are speaker bank keys scored by `scripts/bench/speaker_bank/space.py`.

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

Pass = every L row passes. An L-3 or L-6 failure on a pair that also fails the control is
inconclusive (the corpus, not lite). L-2 failing while L-1 passes points at the pooling, which a full
install already mixes (the voiceprint upgrade writes `Embed` vectors), not at the CPU.

## Run and results

```bash
scripts/bench/lite_parity/run-lite-parity.sh --gpu <booked card> --models-dir <speakrs model dir>
```

`--dry-run` prints every step. Output, git-ignored, in `benchmark/results/v080/lite-parity/<date>/`:
`scores/<row>/*.score.json` (`ot-parity-score/v1`), `*.speakers.json` (per pair), `gate.md` per row
and `verdicts.tsv` (row, rule prefix, gate exit, scores file). Aggregates are copied here after the run.
