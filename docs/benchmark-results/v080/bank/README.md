# Speaker bank scores (v0.8.0)

Aggregate numbers only: no vectors, labels or per-speaker rows. The bank, its keys and its scorers
are described in `scripts/speaker_bank/CLAUDE.md`. AMI and ICSI are CC BY 4.0 (University of
Edinburgh); cite them as in `/mnt/nas/datasets/speech/README.md`.

| File | What it is |
|---|---|
| `scores_diar_b3_v070_{native,pyannote}.json` | row W-1: v0.7.0 diarization on set `b3` |
| `scores_cluster_b3_*.json`, `cluster_oracle_b3_*` | v0.7.0's complete-linkage rule on set `b3` (11 participants, none recurring) |
| `scores_cluster_meetings_reference_complete.json` | row G-8: Re-cluster's rule over every AMI and ICSI participant (below) |
| `scores_cluster_meetings_reference_nearest_centroid.json` | row G-8: the upload-time rule over the same speakers |

## Cross-file clustering at corpus scale (G-8, 2026-12-08)

Set `meetings` (all 171 AMI and 75 ICSI recordings; Karpathy is acceptance-only and left out):
**1,166 speaker vectors of 248 participants**, 212 of whom appear in more than one recording.
CPU only, nothing recomputed:

```bash
backend/venv/bin/python scripts/speaker_bank/space.py cluster --set meetings \
  --path 5d5e9edd98fa7e30 --rule complete --row G-8 \
  --thresholds 0.6,0.65,0.7,0.75,0.8,0.85 --out <dir>
# --rule nearest-centroid for the upload-time rule
```

The vectors are key `5d5e9edd98fa7e30`: one per reference speaker per recording, from the same
WeSpeaker ResNet34 weights the engine runs, over the **reference** turns (oracle segmentation).
The rule is the engine's `Embed.Cluster` (complete linkage on raw cosine, held to scipy by the
parity gate; restated in `speaker_bank/app_clustering.py`). B-cubed per Amigo et al. 2009,
weighted by speech seconds in the `_speech` columns (`scripts/parity/cluster_metrics.py`).
Over-merged = clusters holding two or more participants; over-split = participants spread
over two or more clusters.

**Re-cluster All (complete linkage)**

| Raw cosine | B³ P | B³ R | B³ F1 | B³ P (speech) | B³ R (speech) | B³ F1 (speech) | Over-merged | Over-split | Clusters |
|---|---|---|---|---|---|---|---|---|---|
| 0.60 | 0.995 | 0.960 | 0.977 | 0.995 | 0.992 | 0.994 | 5 | 15 | 267 |
| 0.65 | 0.995 | 0.948 | 0.971 | 0.995 | 0.991 | 0.993 | 5 | 18 | 272 |
| 0.70 | 0.995 | 0.920 | 0.956 | 0.995 | 0.979 | 0.987 | 5 | 22 | 281 |
| **0.75 (shipped)** | **0.997** | **0.864** | **0.925** | **0.996** | **0.925** | **0.959** | **4** | **30** | **300** |
| 0.80 | 0.997 | 0.830 | 0.906 | 0.996 | 0.908 | 0.950 | 4 | 39 | 326 |
| 0.85 | 0.997 | 0.725 | 0.839 | 0.996 | 0.792 | 0.883 | 4 | 63 | 388 |

**Upload-time placement (nearest centroid, catalogue order)**

| Raw cosine | B³ P | B³ R | B³ F1 | B³ F1 (speech) | Over-merged | Over-split |
|---|---|---|---|---|---|---|
| 0.70 | 0.994 | 0.963 | 0.978 | 0.994 | 6 | 17 |
| **0.75 (shipped)** | **0.995** | **0.955** | **0.975** | **0.994** | **5** | **20** |
| 0.80 | 0.995 | 0.933 | 0.963 | 0.990 | 5 | 28 |

Reading:

- At the shipped 0.75 the clustering almost never puts two people together (precision 0.997);
  what it gets wrong is splitting one person into several clusters, mostly ICSI regulars who
  speak in many meetings (me001, me011 and mn014 each end up in 6 clusters). Lowering the cut to
  0.70 or 0.65 recovers most of that recall at the same precision on this data.
- Three of the four over-merged clusters at 0.75 pair IB4001 speakers with IB4002 speakers in a
  rotated pattern (one pair crosses sex at cosine >= 0.75). That points to the corpus's
  speaker-to-participant mapping for those two meetings rather than to the voices, and has not
  been checked further. The fourth (an ICSI and an AMI participant) is a real error.
- The post-AHC phases change nothing here, by construction: the bank has no verified profiles
  (Phase 1 and 2.5 are empty) and no user corrections (no cannot-links), and gender eviction is
  inert at any cut of 0.70 or more, because complete linkage already keeps every member at least
  at the cut from every other, so its similarity to any members' unit-mean centroid is at least
  the cut, above the eviction bar of 0.70.
- **This is not the shipped producer.** The app stores the diarizer's own per-speaker centroids
  (speakrs, over its own segmentation), and the bank has no `rust-speakrs` key yet. These
  numbers measure the clustering rule over clean, oracle-segmented voiceprints: an upper bound
  for what the app sees.

### Pending: the shipped producer (GPU 1)

```bash
HOST_COORD_DIR=~/host-coord scripts/speaker_bank/run-bank.sh --gpu 1 --set meetings \
  --producers rust-speakrs \
  --models-dir /mnt/nvm/repos/transcribe-app/models/engine/speakrs/67f963b6a1d94fcd4678948237b3cc8bd69bf1d8
backend/venv/bin/python scripts/speaker_bank/space.py cluster --set meetings \
  --path <the new rust-speakrs key>:stored --rule complete --row G-8 \
  --thresholds 0.6,0.65,0.7,0.75,0.8,0.85 --out <dir>
```

The speakers page's "under active development" notice stays until that run shows, at 0.75,
speech-weighted B³ F1 of at least 0.90 with B³ precision of at least 0.95.

## Gender (audio model, SX-1 leg SX-L1, 2026-12-06)

The engine's gender model (`prithivMLmods/Common-Voice-Gender-Detection` at
`ebbf41293c8dbea45c5bb0de6e3ef77bf89cc2ee`) under the app's window and vote policy, through
the CPU oracle `scripts/model_parity/oracle_gender.py --set ami-test16,icsi-s8`, over the
reference speakers of 24 recordings: **116 speaker-recordings of 46 participants**. Scored by
`scripts/gender_head/evaluate.py` (`docs/benchmark-results/v080/sx1/2026-12-06.md`,
`*.audio_*` rows):

| | Speaker-recordings | Correct | Accuracy |
|---|---|---|---|
| Female | 44 | 39 | **0.886** |
| Male | 72 | 72 | 1.000 |
| All | 116 | 111 | 0.957 |

The policy never abstains (every speaker with a clip of at least 1 s gets a vote). All five
errors are women classed as men, four of them with vote confidence under 0.60 (the correct
votes have a median confidence of 0.999). Female accuracy is under 0.90, so the gender caveat
stays whatever the clustering result. The whole `meetings` set is the same command with
`--set meetings` (CPU, about two hours at 8 threads by the 116-speaker timing).
