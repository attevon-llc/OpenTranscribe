# Pre-registration: the Rust engine paper's benchmark

Status: **draft, to be committed before the first timing window starts**. The commit hash of this
file is quoted in the paper's method section. Changes after the first timing window are appended
as dated amendments with a reason; nothing above the amendment log is edited.

Source of truth for design and rationale: the research benchmark design notes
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
| AMI-8 | `docs/results/benchmark-corpus/paper_tonight_ami8.json` | `parity_ami_test16.json` sorted by id, every other from index 0 | 8 meetings, 4.23 h |
| ICSI-4 | `docs/results/benchmark-corpus/paper_tonight_icsi4.json` | `parity_icsi_s8.json` sorted by id, every other from index 0 | 4 meetings, 3.65 h |
| Karpathy | `docs/results/benchmark-corpus/parity_karpathy.json` | acceptance row, never pooled, never tuned on | 1 recording, 1.11 h |
| T3 (timing) | `docs/results/benchmark-corpus/paper_timing_t3.json` | session a of IS1009 and ES2004 plus the shortest ICSI-4 recording | 3 recordings, 1.15 h |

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
`docs/results/benchmark-corpus/parity_thresholds.json` where a row exists:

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

Amendments are dated and numbered. Each replaces the named part of the text above for every run
after its date; the text above is left as first written so the change stays visible. All three below
are made **before T-1**: on 2026-12-08 (UTC) no timing window or accuracy leg had run (no
`docs/results/benchmarks/v080/paper/` in any branch, no `benchmark/results/v080/paper/` in the main
checkout, no `paper/v080-sut-*` tag), so no result informed them.

### A-1 (2026-12-08): evaluation sets, the H2 family and the Karpathy recording

*Decision.* Owner decision O-2 ("yes, full AMI test + ICSI s8", plan status of 2026-12-07), with
option (b) of open item 1 chosen by the owner on 2026-12-08 (relayed by the coordinator): H2 is
tested on the **full AMI test split and ICSI s8** instead of AMI-8 and ICSI-4. The Karpathy recording is
removed from every set by the dataset licence audit (`docs/whitepaper/datasets.md`, owner rule of
2026-12-08: only datasets we can legally use).

*Reason.* AMI-8 and ICSI-4 existed only to fit the first run into one night (plan section 11.0).
The run was moved to after all v0.8.0 coding, so the one-night limit is gone, and n = 24 meetings
gives the bootstrap and the equivalence tests more power than n = 12. The Karpathy recording was
downloaded from YouTube, whose Terms forbid the download and non-personal use; no licence covers it.

*Replaces the "Evaluation sets" table with:*

| Set | Manifest | Rule | n |
|---|---|---|---|
| AMI test | `docs/results/benchmark-corpus/parity_ami_test16.json` | AMI Full-corpus-ASR test split, Mix-Headset | 16 meetings, 9.06 h |
| ICSI s8 | `docs/results/benchmark-corpus/parity_icsi_s8.json` | sorted by meeting id, every 9th | 8 meetings, 8.03 h |
| T3 (timing) | `docs/results/benchmark-corpus/paper_timing_t3.json` | IS1009a, ES2004a (AMI test) and Bro011 (ICSI s8); unchanged, every file is in the new sets | 3 recordings, 1.15 h |

*Consequences, all fixed here:*

- The H2 family is the C minus B claims on the pooled AMI test and ICSI s8 meetings (24 recordings).
  The paired permutation test behind a "better" claim is then **Monte Carlo** (scipy
  `permutation_test`, 10,000 within-pair label swaps, seed 20261206), not exact: scipy enumerates all
  2^n swaps only when that is at most the resample count, which holds up to 13 recordings.
- B-fp16 is scored on the AMI test set only.
- There is no Karpathy acceptance row. Word timing is reported on AMI test word times (NXT,
  forced-aligned), which are not hand-timed; the paper says so.
- AMI-8, ICSI-4 and their manifests are not used by any leg of this study. Results per corpus (AMI,
  ICSI) are reported beside the pooled family as descriptive rows.
- Margins, bars, the test procedure and the rule on a red are unchanged. H1, H3, H5 and H7 are
  unchanged (they run on T3).

### A-2 (2026-12-08): the v0.7.0 pin restated as what the driver runs

*Decision and reason.* The driver has no path that starts the published image `fba117751168`; it
builds a development image from `b4df535d1` in the system's own worktree (as the baseline-3 v0.7.0
run did). Rather than pre-register a pin the tooling cannot honour, systems A, B and B-fp16 are
pinned as: **"development build of `release/v0.7.0` at `b4df535d1`, whose ML path is identical to
revision `14b9d1aec` of the published image `fba117751168`; the built image id and digest are recorded
in every run file"**. A later driver change that runs the published image would be a new amendment
before T-1, not after.

### A-3 (2026-12-08): energy measurement

*Decision and reason.* The "Protocol" bullet says energy is the trapezoid of sampled power. The
approved NVML binding (O-7) is now pinned (`nvidia-ml-py==13.615.71` in
`backend/requirements-dev.txt`) and installed in the shared venv, and the sampler
(`scripts/bench/bench_parallel/gpu_telemetry.py`) reads the device's cumulative energy counter
(`nvmlDeviceGetTotalEnergyConsumption`). Energy is therefore **the difference of the device energy
counter over the window**, falling back to the sampled-power trapezoid only when the counter is
missing; each run file's `energy_method` says which. Energy stays device-level, never per process.
Per-process VRAM is unchanged: `nvidia-smi --query-compute-apps`, about every 0.3 s. No hypothesis
uses energy (RQ9 is not measured).

## Open items before T-1 (opened 2026-12-07, updated 2026-12-08; no hypothesis, margin or bar is changed)

Found while bringing the paper to the v0.8.0 code (lane PAPER). Each is decided by the coordinator or
the owner and written into this file **before** the first timing window; until then this file stays a
draft and its hash is not quoted. The paper lists them in its deviations section.

### Closed on 2026-12-08 (lane PAPER2)

1. **Evaluation sets.** Option (b): the H2 family is the full AMI test split and ICSI s8. Amendment A-1,
   which also removes the Karpathy recording (licence audit, `docs/whitepaper/datasets.md`).
2. **v0.7.0 pin.** Restated as the development build of `b4df535d1` that the driver runs, image id
   recorded in every run file. Amendment A-2.
3. **Parakeet arm C-pk** (O-9). No hypothesis is added: if it runs, its results are exploratory and
   labelled so. Adding one later is a further amendment before T-1, never after.
4. **"v0.8.0 as shipped".** Fact, recorded: v0.8.0 routes confidently identified English audio to
   Parakeet by default (`engine/crates/ot-engine-server/src/asr/family.rs`, row 4). System C pins
   Whisper so A, B and C share the ASR model, and the paper never calls C "v0.8.0 as shipped" for
   English (its deviations section says so).
5. **Live and playback measurements** (first-word latency, concurrent live sessions, playback
   transcode) are descriptive results with no hypothesis; nothing here claims more than the measured
   values.
6. **Sampling.** `nvidia-ml-py` 13.615.71 is pinned and installed; energy is the device energy
   counter (amendment A-3). Per-process VRAM stays sampled through `nvidia-smi` at about 0.3 s, as
   "Protocol" states.

### Still open

7. **Blockers** in `docs/whitepaper/RUNBOOK.md` section 1: B-3 (no engine freeze: the tag
   `paper/v080-sut-<date>` that pins system C needs the first green integration wave, O-6), B-4
   (engine image lacks `libcublas.so.13`; every window that starts C), B-5 (Parakeet staging; C-pk and
   W3/W4 only), B-6 (speakrs lease; the 8 GB legs only), B-8 (the driver's defaults and the full
   programme's T8 still name the excluded Karpathy recording; T8 windows and any leg run without
   `--set`). B-3, B-4 and this file's final status block T-1; the others block only the windows the
   runbook names. None changes a hypothesis.
8. **Karpathy replacement in T8** (full programme only; T3 and the H2 family are unaffected): a
   licensed two-speaker recording (`datasets.md`, "Replacement") or T8 reduced to 7 files, decided by
   amendment before W7.
9. **Final status.** When 7 and 8 are closed, the coordinator commits this file as final; that commit
   hash is the one the paper's method section quotes.
