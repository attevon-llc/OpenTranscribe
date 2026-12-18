# SX-3 voiceprint space: step 0 on the speaker bank (2026-12-06)

Set `b3` (local dev clip, ES2004a, IS1009a), v0.7.0 keys only, numpy over the pinned bank files; nothing
recomputed. Bars are `sx3.*` in `docs/results/benchmark-corpus/parity_thresholds.json`
(`parity_gate.py --family voiceprint --key-prefix sx3.s2.`). Speakers of at least 30 s only; the
speaker rows (participants, seconds) stay in the git-ignored `benchmark/results/v080/sx3/2026-12-06/`.

| Row | Compared | n | Min cosine | Bar | Result |
|---|---|---|---|---|---|
| check | stored centroid against P-A recomputed from `gamma` and the training rows (`a0851d95e15795e9`) | 9 | 1.000000 | equal | recomputation is exact |
| S-2 | P-A against P-B (speakrs `speaker_centroids`) from the same stored chunk embeddings | 9 | 0.7605 (p1 0.7622, mean 0.9226) | 0.98 | **FAIL** |
| S-2 variant | P-A against P-B dropping slots under 20% clean frames (pyannote's training filter) | 9 | 0.9991 | reported | |
| S-2 variant | P-A against P-B weighted by clean frames | 9 | 0.9958 | reported | |
| P-A paths | `7af9b7dc8fba0d96` (v070-native) against `802ad10cf472a6b7` (v070-pyannote), mapped speaker | 9 | 0.9945 (all 10 pairs: 0.9945) | 0.95 (E8) | pass |
| S-5 | same-participant against different-participant cosine, every pair of 6 paths (28 path pairs) | 2205 | margin 0.3341 (smallest over path pairs) | > 0 | pass |

Reading. P-A and P-B are the same quantity when P-B is restricted to slots with real clean speech
(0.999); they differ when P-B takes every assigned slot, mostly short or overlapped ones
(IS1009a SPEAKER_01 0.76, ES2004a SPEAKER_01 0.78, ES2004a SPEAKER_00 0.87). The unweighted P-B here
uses the fork's stored `hard_clusters`; speakrs' own `mark_inactive_speakers` may drop some of those
slots, so the engine's real P-B is S-3 on `rust-speakrs` (pending BK-2). S-5 in `b3` has no
same-participant pair across recordings (the three files share no participant): the same-participant
cosines are the same speaker in the same file across paths, and the real separation test is `xs8`.
Not run: S-3, S-4 (need `rust-speakrs`, `rust-embed`), S-6 and S-7 (need `xs8`), S-8, S-9 (`sx3-b`).
