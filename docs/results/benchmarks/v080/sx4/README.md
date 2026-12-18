# SX-4 vendor speaker turns: rows measured without the engine (2026-12-06)

The speed experiments design notes. Tools: `scripts/bench/vendor_sim/` (`timeline.py`
simulates vendor timelines from reference turns, labels only, no audio; `score.py` scores). Bank read:
`d9afb5fdf1d8df9b` (reference turns), `5d5e9edd98fa7e30` (reference speakers), both pinned in
`docs/results/benchmark-corpus/speaker_bank.sha256`; `bank.py verify` passed before every read and nothing was
written to the bank. Our diarization for E-5 and E-6 is `36dbe535a96708b6` (v0.7.0 native, ES2004a and
IS1009a); our pipeline's words for E-6 are the v0.7.0 app run of baseline-3
(`benchmark/results/v080/baseline3/v070-app/hyp`). Per-participant rows stay in the git-ignored
`benchmark/results/v080/sx4/2026-12-06/`; the `*.score.json` here are aggregates. AMI is CC BY 4.0
(the local datasets README). Bars are the `sx4.*` rules of `parity_thresholds.json`.

## E-9: matching accuracy against seconds of speech

Reference turn vectors re-pooled (no model run) to about T seconds of a participant's clean speech, 20
seeded draws per query (5 on AMI); profiles enrolled from the participant's other meetings; top-1 over
all enrolled participants. Queries: participant-meetings with 40 s or more of clean speech.

| Set | Queries | T = 2 s | 5 s | 10 s | 20 s | 40 s | Smallest T with no loss against 40 s |
|---|---|---|---|---|---|---|---|
| `xs8` (8 meetings, 8 participants) | 620 | 0.9935 | 0.9984 | 1.0000 | 1.0000 | 1.0000 | **10 s** |
| `ami` (171 meetings, ~100 participants) | 3,240 | 0.9713 | 0.9877 | 0.9886 | 0.9892 | 0.9892 | 20 s (10 s is 0.06 pp below) |

HIGH-band share (cosine of at least 0.75 to the own profile) is the weaker number: `xs8` 0.78 at 2 s,
0.89 at 5 s, 0.98 at 10 s, 1.00 at 40 s; `ami` 0.71, 0.90, 0.97, 0.99. Mean own-profile cosine on `xs8`:
0.79, 0.84, 0.88, 0.91, 0.92. Reading: the provisional 10 s minimum holds. Below it top-1 is still above
97% but the match falls out of the HIGH band in a fifth to a third of the queries.

## E-10: short clips, with the clip's own frames in the feature normalisation (2026-12-08)

Voiceprints from short clips before and after the speaker model's feature normalisation was made to use
the clip's real frames instead of a padded window. RTX 3080 Ti; AMI test split (16 meetings, CC BY 4.0);
5 clips per speaker and length, 314 clips per length (309 to 310 with a centroid);
`scripts/bench/voiceprint-short-clip-eval.sh --mode cuda`. Top-1 is the share of clips whose nearest speaker
voiceprint (built from the whole meeting) is the right one; cosine is the clip's to its speaker's voiceprint.

| Clip | Mean cosine before | after | Top-1 before | after |
|---|---|---|---|---|
| 3 s | 0.024 | **0.704** | 0.338 | **0.943** |
| 5 s | 0.266 | **0.722** | 0.803 | **0.943** |
| 8 s | 0.645 | 0.693 | 0.876 | 0.866 (3 clips of 314) |
| 12 s | 0.744 | 0.746 | 0.873 | 0.876 |

Reading: the short-clip skew is gone at 3 s and 5 s and nothing regresses at 12 s; the 8 s difference is
within 3 clips.

## E-6: a vendor transcript assigned to our turns (reference words as the vendor's)

ES2004a and IS1009a, our turns from `36dbe535a96708b6`, the app's own `assign_speakers`.

| Mode | All reference words WSER | cpWER | Like-for-like (words the pipeline matched): ours | pipeline | Difference | Bar |
|---|---|---|---|---|---|---|
| word-timed | 0.1463 (4,600) | 0.2602 | 0.0443 (3,363) | 0.0458 | **-0.0015** | +0.005, pass |
| cue-level (70% rule, character-interpolated times) | 0.1002 (4,160) | 0.2522 | 0.0329 (3,195) | 0.0391 | **-0.0063** | +0.02, pass |

The plan's wording (WSER against our pipeline's 0.0173) compares different word sets: the pipeline's ASR
leaves out 1,237 of the 4,600 reference words (back-channels inside overlap, mostly) that a platform
transcript holds, and those carry 524 of the 673 attribution errors (all-words WSER 0.135 and 0.162 per
meeting). Re-assigning the pipeline's own words by plain overlap reproduces its WSER on its own turns
(0.0321 and 0.0636) and gives 0.0326 and 0.0615 on ours, so the assignment is the same function and the
difference is the word set. The bar is therefore read on the common
words; the all-words figure is the cost a real vendor transcript carries. Cue-level WER (0.157) is not an
attribution error: interpolated words of overlapping speakers sort in a different order from the reference
reading order.

## E-5: the fallback after a flagged participant

All 12 `room:A+B` recipes (6 pairs of each of ES2004a and IS1009a). Vendor turns elsewhere, our turns in
the flagged region, DER inside that region at the 0.25 collar (5,415 s of reference speech):

| Hybrid DER | Full diarization DER | Difference | Bar |
|---|---|---|---|
| 0.1801 | 0.2785 | **-0.0983** | +0.02, pass |

The hybrid is better because the unflagged participants keep the (perfect, simulated) vendor turns; the
number says the simple form of the fallback loses nothing inside the region.

## Clock offset and vendor-to-our assignment (v0.7.0 turns)

The offset estimator (100 ms grid, +-5 s) recovers a planted shift exactly: `shift:+0.5` gives -0.5 s and
`shift:-0.5` gives +0.5 s on both meetings; `clean` and `active_only` give 0.0; `late_off:1` gives -0.3 s
(ES2004a) and -0.9 s (IS1009a) because extending every end moves the speech centre of mass. None is flagged
(limit 2 s). Mapping vendor participants to v0.7.0 speakers (`linear_sum_assignment`) on the `clean`
timeline: purity 0.56 to 0.82 on ES2004a and 0.36 to 0.88 on IS1009a; FIO084 (0.36) is split across
several v0.7.0 speakers, so a vendor name would not be suggested for it (limit 0.6).

## E-4 before the engine: the statistics on reference turn vectors (a proxy, not the E-4 result)

Probes are up to 12 turns of 2 s or more of clean speech; a shared device is every pair of participants
of a recording (`xs8`: 48 devices and 32 single participants; `ami`: 1,023 and 673); the voiceprint
`quality` does not exist for turns.

| Set | AUC spread | AUC min_pair | AUC gap | Best (spread), threshold on the other recordings: TPR | at FPR | Misses |
|---|---|---|---|---|---|---|
| `xs8` | 0.969 | 0.945 | 0.919 | 0.875 | 0.0625 | 5 of 48, 4 same-sex pairs |
| `ami` | 0.959 | 0.962 | 0.941 | 0.798 | 0.0505 | 208 of 1,023, 159 same-sex pairs |

The statistics separate one voice from two (AUC 0.92 to 0.97) but at 5% false triggers the rate is 80 to
88%, short of the 95% bar, and the misses are mostly same-sex pairs. The real E-4 uses engine embeddings
of 2 to 10 s windows and the voiceprint `quality`; whether it clears the bar is read after SX-L4.

## Pending

E-1, E-2, E-3, E-4 (real), E-7, E-8 need leg SX-L4; E-3 also needs a trained gender head. The leg is
`scripts/bench/speaker_bank/bank.py export --set xs8 --producers rust-embed --segmentation vendor-sim:<slug>
--vendor-items-dir <tree>` (plus the `--embed-*` options of the SX-3 leg) inside the backend container,
once per recipe slug, after `scripts/bench/vendor_sim/timeline.py build` and `items`; then the `score.py`
commands in its header.
