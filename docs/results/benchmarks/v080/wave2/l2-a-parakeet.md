# L2-A: Parakeet through scriptrs, baseline-3 on the RTX 3080 Ti (2026-12-06)

What ran: `asr_file --backend parakeet-tdt-0_6b-v{3,2}` (engine commit of this branch, release
build, scriptrs 0.5.1 + the U1 cache-budget patch), on **GPU 1** (RTX 3080 Ti, PCI bus order),
through the model registry and a VRAM governor, on the three whole baseline-3 files. Scored with
`scripts/bench/score_asr_parity.py` against `benchmark/parity_refs/`, next to the v0.7.0 app run
(`benchmark/results/v080/baseline3/v070-app/scores/asr_b3_pooled.json`). Weights: the pinned
`avencera/parakeet-tdt-0.6b-v{3,2}-cuda` revisions of `engine/models/manifest.toml`
(sha256 checked against the Hub's LFS ids). Raw hypotheses and logs:
`benchmark/results/v080/baseline3/l2a-parakeet-v3/`, `l2a-parakeet-v2/`, `l2a-parakeet-v3-raw/`
(offset 0). Reproduce: `scripts/engine/fixtures/run_parakeet_baseline3.sh`.

**Every timing below ran on a shared host (1-minute load 25 to 47, `nice -n 19`, other lanes on
the CPU and on the same card).** They show the order of magnitude; the quiet-window numbers are M2's.

## Accuracy (WER, pooled and per file; lower is better)

| System | pooled | local dev clip | ES2004a | IS1009a |
|---|---|---|---|---|
| v0.7.0 Whisper large-v3-turbo (app) | 10.28 % | **4.78 %** | 28.31 % | 27.39 % |
| Parakeet v2, English (offset -40 ms) | **10.06 %** | 5.66 % | **21.42 %** | 27.74 % |
| Parakeet v3, 25 languages (offset -40 ms) | 12.04 % | 9.25 % | 18.86 % | **23.77 %** |

- **Parakeet writes fillers.** On local dev clip, v3 has 945 insertions of which `uh` 184, `um` 138,
  `like` 79; the local dev clip reference is not verbatim and AMI's is. Dropping `uh`/`um`/`hmm`
  from the hypothesis (a measurement, not shipped) gives local dev clip 6.69 %, pooled 10.53 %, and
  makes AMI worse (ES2004a 20.20 %). Whether Parakeet output is filtered of fillers is a product
  decision for L2-D/L2-K; the descriptor's `word_normaliser` is `none`.
- v2 beats v3 on English (pooled 10.06 % against 12.04 %) on these three files; v3 is the
  catalog default for its 25 languages.

## Word timing

| System | start bias | median abs start | p90 | start within 100 ms | within 200 ms |
|---|---|---|---|---|---|
| v0.7.0 Whisper | -30 ms | 40 ms | 130 ms | 88.2 % | 93.1 % |
| Parakeet v2 (-40 ms) | -2 ms | 58 ms | 180 ms | 74.3 % | **91.9 %** |
| Parakeet v3 (-40 ms) | -10 ms | 72 ms | 208 ms | 64.7 % | 89.3 % |

- Raw bias (offset 0): v3 +30 ms, v2 about +38 ms: the catalog's -40 ms (spike value) is right
  to within 10 ms; **left at -40 ms**, because baseline-3 is an acceptance set and never a tuning
  input ([W0 section 8.3]). A sweep of the offset on v3 from -20 to -60 ms moves nothing that
  matters (median 70 to 78 ms, within-200 ms 88.8 to 89.3 %).
- The grid is 80 ms, so median |delta| sits near 60 to 70 ms whatever the offset. The plan's
  line "median <= 80 ms and >= 90 % within 200 ms" holds for v2 (58 ms, 91.9 %) and v3 meets
  the median (72 ms) and misses the 90 % by 0.7 pp. The +-80 ms snap variant was not built (it
  needs segmentation posteriors; plan section 10.3).
- WSER is 1.0 in these tables because the hypotheses carry no speakers; compare WER and timing
  only.

## Speed and memory

| Run | audio | wall | RTF |
|---|---|---|---|
| v3, Silero VAD (CPU ORT) feeding the planner: ES2004a / IS1009a / local dev clip | 1049 / 839 / 3991 s | 3.8 / 3.2 / 15.3 s | 276 / 258 / 261 x |
| v2, same | | 3.7 / 3.0 / 12.8 s | 287 / 277 / 312 x |
| v3, energy VAD (GPU bound): local dev clip / ES2004a | 3991 / 1049 s | 6.3 / 3.5 s | 637 / 303 x |
| v3, three local dev clip jobs at once (energy VAD, one model) | 3 x 3991 s | 10.2 to 11.5 s | about 1100 x aggregate |

- Silero on the CPU is the bottleneck of the first rows (local dev clip: 14.6 s of the 15.3 s); the
  planner and Parakeet run behind it as the scan advances. Every wall includes the first slice's
  model load (about 2.2 s: 2.5 GB read, FP16 conversion, CUDA context).
- v0.7.0 reference: the whole GPU task (ASR, diarization, gender) took 76.5 / 20.9 / 16.7 s for
  local dev clip / ES2004a / IS1009a (52 / 50 / 50 x); the v0.7.0 ASR-only RTF is not isolated in that
  run.
- **VRAM:** the process peak above the card's idle level was 3774 MiB (4564 MiB used, 790 MiB
  before), with `cache_budget_mb = 1024` and `max_batch = 32`: the weights lease of 1200 MB
  plus 2580 MB of workspace in the profile. Three concurrent jobs peaked at 3662 MiB used in total
  (the card's other users differed between runs): not three copies of the 1.2 GB weights, so
  one model serves every job.
- **Head-of-line latency under load.** A 10 s clip started 2.5 s after three local dev clip jobs
  took 1.7 to 2.1 s (alone: 24 ms), for `max_slices_in_flight` 1 to 4 alike. The bound is not
  the in-flight slices; it looks like scriptrs' oldest-first CPU feature workers on a loaded,
  `nice 19` host. Not a valid fairness ratio: M2 measures it in a quiet window
  (`fairness.py`), with `scriptrs.feature_workers` as the first knob.

## Not done here

- No NeMo oracle: the numbers are against the hand labels, and the timing bias came from them.
- Language per window: scriptrs 0.5.1 returns none (U13), `WindowResult::language` is `None`.
- `ot_engine_parakeet_hard_seams_total` is `ParakeetBackend::hard_seams()`; the server registers
  the metric with L2-E.
