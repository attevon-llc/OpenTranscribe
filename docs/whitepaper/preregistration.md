# Pre-registration: the Rust engine paper's benchmark

Status: **draft, to be committed before the first timing window starts**. The commit hash of this
file is quoted in the paper's method section. Changes after the first timing window are appended
as dated amendments with a reason; nothing above the amendment log is edited.

Source of truth for design and rationale: `docs/design/v080_research_benchmark_plan.md`
(section 11.0 is the compressed schedule). This file fixes hypotheses, tests, margins and what
happens on a failed bar. It does not repeat the rationale.

## Systems under test

| ID | System | Pin |
|---|---|---|
| A | v0.7.0, faster-whisper plus PyTorch pyannote community-1 in process | `release/v0.7.0` at `b4df535d1`, image `fba117751168` (revision `14b9d1aec`) |
| B | v0.7.0 as shipped: faster-whisper plus the `diar-native` sidecar | same code and image as A, sidecar `davidamacey/diar-native@sha256:3ecee445ea45...` |
| B-fp16 | B with `WHISPER_COMPUTE_TYPE=float16` (precision ablation) | as B |
| C | v0.8.0 Rust engine | annotated tag `paper/v080-sut-<date>` (recorded in every run file) |

Each system's identity (commit, image ids and digests, effective environment, model hashes, driver,
CUDA and card) is written into every run file (`ot-paper-run/v1`). A run whose environment differs
from the table is refused by the driver (`expect_env`) and by the diarization provider check.

## Evaluation sets

| Set | Manifest | Rule | n |
|---|---|---|---|
| AMI-8 | `docs/benchmark-corpus/paper_tonight_ami8.json` | `parity_ami_test16.json` sorted by id, every other from index 0 | 8 meetings, 4.23 h |
| ICSI-4 | `docs/benchmark-corpus/paper_tonight_icsi4.json` | `parity_icsi_s8.json` sorted by id, every other from index 0 | 4 meetings, 3.65 h |
| Karpathy | `docs/benchmark-corpus/parity_karpathy.json` | acceptance row, never pooled, never tuned on | 1 recording, 1.11 h |
| T3 (timing) | `docs/benchmark-corpus/paper_timing_t3.json` | session a of IS1009 and ES2004 plus the shortest ICSI-4 recording | 3 recordings, 1.15 h |

B-fp16 is scored on AMI-8 and Karpathy only. The sets are fixed here; nothing is dropped after
scoring. A failed recording is a reported failure.

## Hypotheses

Pooled statistics are ratios of sums over recordings (errors over reference size), never means of
per-recording rates. The unit of independence is the recording.

| ID | Claim | Test | Bar |
|---|---|---|---|
| H1 | C is faster than B and than A on the same files, solo | hierarchical bootstrap (recordings, then passes) of the pooled wall-time ratio, 10,000 resamples | one-sided 95 % lower bound of B/C and of A/C above 1.0 |
| H2 | C keeps accuracy relative to B | two one-sided tests (90 % paired BCa bootstrap CI inside the margin) | margins below |
| H3 | C's peak per-process VRAM is below B's on every timing file | per-file comparison of the maximum over passes | below on all files |
| H5 | C's result hash is identical across passes of a recording | identity rate over all (recording, pass pair) | rate = 1.0 |
| H7 | per-stage time is reported, no bar | descriptive with CIs | none |

H2 margins (absolute differences C minus B on pooled rates), keys from
`docs/benchmark-corpus/parity_thresholds.json` where a row exists:

| Metric | Margin | Source |
|---|---|---|
| WER (repo normaliser) | 0.003 | `whisper.wer` |
| cpWER | 0.005 | plan section 1, H2 (no row in the thresholds file) |
| DER, collar 0.25, word-derived reference turns | 0.005 | `diar.der_collar_0.25` |
| DER, collar 0, word-derived reference turns | 0.005 | plan section 1, H2 |
| JER | 0.005 | `diar.jer` |

"Better" requires the 95 % CI wholly on the good side and a Holm-adjusted p below 0.05 from the
paired permutation test (exact for at most 12 recordings), family: the C minus B claims on the
pooled meetings (AMI-8 and ICSI-4 together). Word-derived reference turns are the primary DER
reference (owner decision O-10 of the plan); segment-RTTM DER is reported beside it.

RQ4 (one 12 GB and an emulated 8 GB card), RQ6 (concurrency), RQ8 (cold start), RQ9 (energy) and
RQ10 (voiceprints) are not measured in this run and no claim is made about them.

## Protocol

- Accuracy legs run on GPU 1 under the shared host lock, one pass over each set, scores written per
  set and dataset. References are rebuilt from the NAS and verified against their pinned sha256
  manifest before each leg; a drift fails the leg.
- Timing runs only in exclusive windows of at most 60 minutes on GPU 1, one system at a time: stack
  up, one untimed warm-up pass, two timed passes over T3 in a seeded random order (seed recorded),
  5 s between files, stack down. Window W1 runs C, B, A; window W2 runs B-fp16, B, C.
- A pass with any throttle reason, a preflight failure or a 1-minute load above 12 is **kept and
  flagged**; every timing statistic is reported with and without flagged passes. Nothing is
  discarded.
- Energy is device-level, sampled (power draw trapezoid), and labelled so. VRAM is the sum of
  per-process usage reported by `nvidia-smi --query-compute-apps`, sampled about every 0.3 s.

## What happens on a red

A failed bar is reported as failed and the claim is dropped; it is not re-worded, re-tested with a
different margin, or re-run until it passes. A re-run is allowed only for a defect in the tooling or
the host (a failed preflight, a wrong system), recorded as such with its reason.

## Amendment log

None yet.
