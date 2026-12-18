# The Python pipeline and the engine on the same card (preliminary, not timing-grade)

The one comparison so far of the two pipelines on the same card, the same recordings and the same
Whisper model, end to end through the application. It is the source of the "same card" speed rows in
`CHANGELOG.md`, the v0.7.0 release post and `docs-site/docs/developer-guide/engine-kernels.md`.

**Conditions, read before quoting anything.** GPU 1 (RTX 3080 Ti 12 GB, PCI `00000000:04:00.0`),
shared host (other projects' builds ran), one pass per system, no exclusive window, no preflight.
Each file was uploaded like a user and timed by the same benchmark client from the upload to the
finished transcript. These are not evidence for any pre-registered hypothesis
(`docs/whitepaper/preregistration.md`); the timing-grade comparison is the paper's F3 slots.

| | Python pipeline (v0.6.x line) | Engine (pre-release build) |
|---|---|---|
| Date | 2026-12-05 | 2026-12-06 |
| Code | `release/v0.7.0` at `b4df535d1` (same ML path as the published Python image `fba117751168`) | `fix/v080-engine-build` at `ca8d7a483` |
| Recognition | faster-whisper 1.2.1 large-v3-turbo on CTranslate2, `compute_type=int8_float16` (picked automatically on this card), batch 8, beam 5 | native Whisper large-v3-turbo, FP16 weights, the engine's kernels and cuBLASLt, beam 5 |
| Speaker detection | `diar-native` sidecar 0.3.3 (speakrs) | speakrs community-1 in the engine |
| Other load on the card | none recorded | a Python worker held about 1.5 GB (`reserved_external_mb = 2048`) |

Recordings: AMI ES2004a (1049.4 s) and IS1009a (838.8 s), Mix-Headset, AMI Meeting Corpus
(Carletta et al., 2005), University of Edinburgh, CC BY 4.0.

| Recording | Python: wall | Python: x real time | Engine: wall | Engine: x real time | Speed-up |
|---|---|---|---|---|---|
| ES2004a | 25.6 s | 41x | 9.9 s | 106x | 2.6x |
| IS1009a | 20.1 s | 42x | 9.5 s | 88x | 2.1x |

Stage times: the Python pipeline's GPU transcription task took 20.9 s (ES2004a) and 16.7 s
(IS1009a); the engine's ASR stage took 3.1 s and 3.0 s, its audio decoding 0.8 s and 0.4 s, and its
voice-activity detection 2.9 s and 1.1 s (CPU).

Accuracy of the same runs (repository normaliser, the application's output scored against the AMI
references):

| Recording | WER, Python | WER, engine | DER collar 0.25, Python | DER collar 0.25, engine |
|---|---|---|---|---|
| ES2004a | 28.31 % | 28.00 % | 0.3961 | 0.3928 |
| IS1009a | 27.39 % | 27.49 % | 0.3788 | 0.3664 |

What this does and does not show:

- The gain is the whole engine (one process, decoding on the card, CUDA graphs, the kernels,
  speakrs in process), not the kernels alone.
- The precisions differ: the Python pipeline ran Whisper in INT8 (`int8_float16`), the engine in
  FP16. INT8 is the faster of the two on the engine (`docs/results/benchmarks/v080/f2/README.md`), so
  the precision difference works against the engine here, not for it.
- Two recordings of 14 and 17 minutes, one pass each: a direction and a size, not a ratio to quote
  to two digits.

Raw data (main checkout, git-ignored): `benchmark/results/v080/baseline3/v070-app/` (README.json,
`runs/ami/benchmark_files_20261205_232728.csv`) and `benchmark/results/v080/baseline3/v080-engine-app/`
(README.json, facts.json, comparison.md).
