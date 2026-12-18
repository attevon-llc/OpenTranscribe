# Native Whisper (`ot-whisper`) measurement results

Results of the kernel and pipeline legs of the native Whisper track (WN). Design and gates:
the native Whisper design notes. This directory holds committed leg
summaries only; large oracle outputs stay out of git (see "Oracle outputs").

## Citation

Numbers computed on AMI or ICSI audio or references carry this citation (CC BY 4.0,
https://creativecommons.org/licenses/by/4.0/): AMI Meeting Corpus (Carletta et al., 2005) and ICSI
Meeting Corpus (Janin et al., 2003), University of Edinburgh; full references in
the local datasets README. The local dev recording is an acceptance fixture: a gate reads it
and nothing is tuned on it.

## What is here

```text
README.md            this file
K-<n>.json           kernel and stage parity of kernel leg n (+ K-<n>.stages-<model>.json)
P-<n>/               pipeline leg n: <model>/{fw,native}/{hyp-*,scores-*.json}, gate-<set>-<mode>.md,
                     sweep.json, determinism.json
fw/                  scores_<set>_<mode>.json: the faster-whisper baseline the gate rules read
floors.json          ot-parity-score/v1 holding fw_window_identity_n1, recorded at N1
GN.md                the gate table: every row of plan 3.2, pass or fail (written at GN)
oracle.sha256        sha256 manifest of the large oracle outputs kept outside git
```

## The tools, and which step runs them

| Step | Tool | Runs on |
|---|---|---|
| Synthetic oracles (CI fixtures) | `scripts/bench/wn_oracle/gen_synth_model.py`, `oracle_synth_transformers.py`, `oracle_synth_ct2.py` | CPU, minutes |
| Oracle windows | `scripts/bench/wn_oracle/make_windows_manifest.py` writes `docs/results/benchmark-corpus/wn_oracle_windows.json` | CPU |
| Real-model oracles | `oracle_real_transformers.py`, `oracle_real_faster_whisper.py dump/windows/hyp` | GPU leg, never GPU 0 |
| Kernel leg | `scripts/bench/wn_oracle/run-kernel-leg.sh` | coordinator |
| Pipeline leg | `scripts/bench/wn_oracle/run-pipeline-leg.sh` | coordinator, a card with nothing else on it |
| Scoring | `scripts/bench/score_asr_parity.py` over `ot-parity-hyp/v1` and `ot-parity-ref/v1` | CPU |
| Gating | `scripts/bench/parity_gate.py --family whisper --key-prefix wn.<group>.` | CPU |

Rust side: `ot-whisper::parity` (FP16 ulp, relative L2, max-abs, token edit rate, tolerance classes,
`ot-parity-score/v1` and `ot-parity-hyp/v1` writers) and `ot-whisper-bench`.

## How a row is gated

Every threshold has one home, `docs/results/benchmark-corpus/parity_thresholds.json`. Native Whisper rows are
keyed `wn.<group>.<metric>` with family `whisper`; the leg gates one group at a time with
`--key-prefix`. Without a prefix `--family whisper` still means the v0.7.0 baseline rows
(`whisper.*`).

| Group | Plan row | Produced by |
|---|---|---|
| `wn.<set>.<greedy\|beam5>.*` for `ami_test16`, `local dev set`, `local dev clip (10 min)` | WER, word start and end error against faster-whisper | `score_asr_parity.py` over the native and faster-whisper hypotheses of the same windows; baseline `fw/scores_<set>_<mode>.json`, refreshed by the pipeline leg just before each gate |
| `wn.token_tf.o20`, `wn.token_tf.o200` | token identity against `transformers` | `ot-whisper-bench stages`, via `ScoreReport::add_token_agreement` |
| `wn.token_fw.o200.<mode>` | token identity against faster-whisper; floor = N1 value - 2 pp | same; baseline `floors.json#fw_window_identity_n1`, written once at N1 |
| `wn.search.*` | search semantics against CTranslate2 (`O-synth-C`) | LN-C3's tests or the bench |
| `wn.kernels.*` | kernels outside their recorded tolerance | `ot-whisper-bench kernels` |
| `wn.align_identical.*` | alignment on identical tokens | LN-C4 |
| `wn.sweep.<model>.<mode>.*` | RTF ratio against faster-whisper at 8 windows | `ot-whisper-bench sweep` |
| `wn.vram.*`, `wn.determinism.*`, `wn.transfers.*`, `wn.fallback.*`, `wn.live_cap.*` | VRAM, determinism, transfers, fallback and live-cap rows | `ot-whisper-bench sweep`, `determinism`, and the engine rows |

Rows of plan 3.2 that are recorded and not gated here: the stage-parity relative L2 against the
`.cu` oracle (K-n.json), the RTF and throughput curves with their knees (`sweep.json`), the
fallback throughput cost (DN-4 reads it) and the `G2` rows through the engine (`whisper.*` rows of
the v0.7.0 baseline family). A missing metric, a missing baseline or a `null` value is an input
error (exit 2) in the gate, never a pass.

## Oracle outputs

Real-model oracle outputs are large and are written to the main checkout's git-ignored
`benchmark/results/v080/wn/oracle/` with a `MANIFEST.sha256` each; the coordinator concatenates
those into `oracle.sha256` here. Synthetic oracle fixtures (about 17 MB) are committed under
`engine/crates/ot-whisper/tests/fixtures/synth/`.

## Hardware and reproducibility

All timed rows are on GPU 1 (RTX 3080 Ti, 12 GB, sm_86), or on GPU 2 (RTX A6000, also sm_86) when
`nvidia-smi` shows it idle. GPU 0 is never used. Oracle pins are the baseline's
(`backend/requirements-ci.txt`: CTranslate2 4.8.4, faster-whisper 1.2.1, transformers 5.10.4, torch
2.11.0); a test fails if they drift. Each leg's JSON records the commit it ran at.

## Solo against concurrent identity (contract BI-1), measured end to end

`solo-vs-concurrent-identity.json`: baseline-3 through `ot-engine serve` (`engine_baseline3.py`'s
identity, the `JobResult` segments compared byte for byte), GPU 1, 2026-12-06.

| Build | ES2004a | IS1009a | local dev recording (full) |
|---|---|---|---|
| `v080/rf-al-alignment-flag` (base 748d2d78e, before the WL-B merge b088f2572), two runs | differs: 2 words moved 20 ms, token probabilities in the third decimal | differs: text, 1129 words moved | identical |
| `integration/v080-w9` 00653a264, three runs (one of the AMI pair alone) | identical | identical | identical |

The RF-AL finding (its alignment-off legs differed, `docs/results/benchmarks/v080/rf-al/README.md`
on that branch) came from its base: it predates WL-B, so every Whisper product still took
cuBLASLt's heuristic algorithm per row count, and a window's logits depended on how many rows its
batch had (cuBLAS "Results reproducibility", <https://docs.nvidia.com/cuda/cublas/index.html>).
Its alignment-on pair being identical was the timing of that run, not alignment.
`engine/crates/ot-engine-asr/tests/native_concurrency_gpu.rs` keeps the property at the backend:
a job alone and beside two other jobs, with the one-page DevicePcm arena forcing some windows onto
the host-featurised path; it fails on 748d2d78e (token probabilities differ in the last bits) and
passes on 00653a264.
