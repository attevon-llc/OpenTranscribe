# Speaker bank scores (v0.8.0)

Aggregate numbers only: no vectors, labels or per-speaker rows. The bank, its keys and its scorers
are described in `scripts/bench/speaker_bank/CLAUDE.md`. AMI and ICSI are CC BY 4.0 (University of
Edinburgh).

| File | What it is |
|---|---|
| `scores_diar_b3_v070_{native,pyannote}.json` | row W-1: v0.7.0 diarization on set `b3` |
| `scores_cluster_b3_*.json`, `cluster_oracle_b3_*` | v0.7.0's complete-linkage rule on set `b3` |
| `scores_cluster_meetings_reference_complete.json` | row G-8: Re-cluster's rule over every AMI and ICSI participant |
| `scores_cluster_meetings_reference_nearest_centroid.json` | row G-8: the upload-time rule over the same speakers |

## Cross-file clustering at corpus scale (G-8, 2026-12-08)

Set `meetings` (171 AMI and 75 ICSI recordings): 1,166 speaker vectors of 248 participants, 212 of
whom appear in more than one recording. Vectors are WeSpeaker ResNet34 embeddings over the reference
turns (oracle segmentation), so this is an upper bound for what the app sees. CPU only. B-cubed per
Amigo et al. 2009, weighted by speech seconds in the speech columns.

**Re-cluster All (complete linkage)**

| Raw cosine | B3 P | B3 R | B3 F1 | B3 P (speech) | B3 R (speech) | B3 F1 (speech) | Over-merged | Over-split | Clusters |
|---|---|---|---|---|---|---|---|---|---|
| 0.60 | 0.995 | 0.960 | 0.977 | 0.995 | 0.992 | 0.994 | 5 | 15 | 267 |
| 0.65 | 0.995 | 0.948 | 0.971 | 0.995 | 0.991 | 0.993 | 5 | 18 | 272 |
| 0.70 | 0.995 | 0.920 | 0.956 | 0.995 | 0.979 | 0.987 | 5 | 22 | 281 |
| **0.75 (shipped)** | **0.997** | **0.864** | **0.925** | **0.996** | **0.925** | **0.959** | **4** | **30** | **300** |
| 0.80 | 0.997 | 0.830 | 0.906 | 0.996 | 0.908 | 0.950 | 4 | 39 | 326 |
| 0.85 | 0.997 | 0.725 | 0.839 | 0.996 | 0.792 | 0.883 | 4 | 63 | 388 |

**Upload-time placement (nearest centroid, catalogue order)**

| Raw cosine | B3 P | B3 R | B3 F1 | B3 F1 (speech) | Over-merged | Over-split |
|---|---|---|---|---|---|---|
| 0.70 | 0.994 | 0.963 | 0.978 | 0.994 | 6 | 17 |
| **0.75 (shipped)** | **0.995** | **0.955** | **0.975** | **0.994** | **5** | **20** |
| 0.80 | 0.995 | 0.933 | 0.963 | 0.990 | 5 | 28 |

Pending: the same scoring over the shipped producer's own per-speaker centroids (speakrs over its
own segmentation, GPU 1); the speakers page keeps its "under active development" notice until that
shows speech-weighted B3 F1 of at least 0.90 with B3 precision of at least 0.95 at 0.75.

## Gender (audio model, SX-1 leg SX-L1, 2026-12-06)

The engine's gender model under the app's window and vote policy, over the reference speakers of 24
recordings (116 speaker-recordings of 46 participants):

| | Speaker-recordings | Correct | Accuracy |
|---|---|---|---|
| Female | 44 | 39 | **0.886** |
| Male | 72 | 72 | 1.000 |
| All | 116 | 111 | 0.957 |

All five errors are women classed as men. Female accuracy is under 0.90, so the gender caveat stays.
