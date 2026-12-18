# Native Whisper (`ot-whisper`) measurement results

Results of the kernel and pipeline legs of the native Whisper track (WN). This directory holds
committed leg summaries only; large oracle outputs stay out of git.

Numbers computed on AMI or ICSI carry this citation (CC BY 4.0): AMI Meeting Corpus (Carletta et al.,
2005) and ICSI Meeting Corpus (Janin et al., 2003), University of Edinburgh. The local dev recording
is an acceptance fixture: a gate reads it and nothing is tuned on it.

Hardware: all timed rows on GPU 1 (RTX 3080 Ti, 12 GB, sm_86), or GPU 2 (RTX A6000) when idle. GPU 0
is never used. Oracle pins: CTranslate2 4.8.4, faster-whisper 1.2.1, transformers 5.10.4, torch 2.11.0.

## What is here

```text
README.md            this file
K-<n>.json           kernel and stage parity of kernel leg n (+ K-<n>.stages-<model>.json)
P-<n>/               pipeline leg n: <model>/{fw,native}/{hyp-*,scores-*.json}, gate-<set>-<mode>.md,
                     sweep.json, determinism.json
fw/                  scores_<set>_<mode>.json: the faster-whisper baseline the gate rules read
floors.json          ot-parity-score/v1 holding fw_window_identity_n1, recorded at N1
GN.md                the gate table: every row of plan 3.2, pass or fail
oracle.sha256        sha256 manifest of the large oracle outputs kept outside git
```

Every threshold lives in `docs/results/benchmark-corpus/parity_thresholds.json`, keyed
`wn.<group>.<metric>` with family `whisper`; tools are under `scripts/bench/wn_oracle/`,
`scripts/bench/score_asr_parity.py` and `scripts/bench/parity_gate.py`.

## Solo against concurrent identity (contract BI-1), 2026-12-06

`solo-vs-concurrent-identity.json`: baseline-3 through `ot-engine serve`, GPU 1, `JobResult` segments
compared byte for byte.

| Build | ES2004a | IS1009a | local dev recording |
|---|---|---|---|
| `v080/rf-al-alignment-flag` (before the WL-B merge), two runs | differs: 2 words moved 20 ms | differs: text, 1129 words moved | identical |
| `integration/v080-w9` 00653a264, three runs | identical | identical | identical |

The earlier difference came from per-row-count cuBLASLt algorithm selection; the property is kept by
`engine/crates/ot-engine-asr/tests/native_concurrency_gpu.rs`.
