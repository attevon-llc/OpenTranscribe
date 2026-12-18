# SX-4 vendor speaker turns: rows measured without the engine (2026-12-06)

Tools: `scripts/bench/vendor_sim/` (`timeline.py` simulates vendor timelines from reference turns,
`score.py` scores). The bank keys are pinned in `docs/results/benchmark-corpus/speaker_bank.sha256`.
AMI is CC BY 4.0. Bars are the `sx4.*` rules of `parity_thresholds.json`. Aggregates only.

## E-9: matching accuracy against seconds of speech

Top-1 over all enrolled participants, reference turn vectors re-pooled to about T seconds, 20 seeded
draws per query (5 on AMI).

| Set | Queries | T = 2 s | 5 s | 10 s | 20 s | 40 s | Smallest T with no loss against 40 s |
|---|---|---|---|---|---|---|---|
| `xs8` (8 meetings, 8 participants) | 620 | 0.9935 | 0.9984 | 1.0000 | 1.0000 | 1.0000 | **10 s** |
| `ami` (171 meetings, ~100 participants) | 3,240 | 0.9713 | 0.9877 | 0.9886 | 0.9892 | 0.9892 | 20 s |

## E-10: short clips with the clip's own frames in the feature normalisation (2026-12-08)

RTX 3080 Ti; AMI test split (16 meetings); 314 clips per length.

| Clip | Mean cosine before | after | Top-1 before | after |
|---|---|---|---|---|
| 3 s | 0.024 | **0.704** | 0.338 | **0.943** |
| 5 s | 0.266 | **0.722** | 0.803 | **0.943** |
| 8 s | 0.645 | 0.693 | 0.876 | 0.866 |
| 12 s | 0.744 | 0.746 | 0.873 | 0.876 |

## E-6: a vendor transcript assigned to our turns

| Mode | All reference words WSER | cpWER | Like-for-like: ours | pipeline | Difference | Bar |
|---|---|---|---|---|---|---|
| word-timed | 0.1463 (4,600) | 0.2602 | 0.0443 | 0.0458 | **-0.0015** | +0.005, pass |
| cue-level | 0.1002 (4,160) | 0.2522 | 0.0329 | 0.0391 | **-0.0063** | +0.02, pass |

## E-5: the fallback after a flagged participant

| Hybrid DER | Full diarization DER | Difference | Bar |
|---|---|---|---|
| 0.1801 | 0.2785 | **-0.0983** | +0.02, pass |

## E-4 proxy: statistics on reference turn vectors (not the E-4 result)

| Set | AUC spread | AUC min_pair | AUC gap | Best TPR | at FPR | Misses |
|---|---|---|---|---|---|---|
| `xs8` | 0.969 | 0.945 | 0.919 | 0.875 | 0.0625 | 5 of 48 |
| `ami` | 0.959 | 0.962 | 0.941 | 0.798 | 0.0505 | 208 of 1,023 |

Pending: E-1 to E-4 (real), E-7, E-8 need the SX-L4 leg with engine embeddings.
