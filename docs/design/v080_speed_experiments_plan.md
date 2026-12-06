# v0.8.0: speed experiments after parity (gender from the voiceprint, VAD from segmentation, voiceprint reuse, vendor speaker turns)

- **Date:** 2026-12-06. Planning pass only: no code, no build, no GPU run. A fresh agent can
  execute each lane in this file from the file plus the paths it names.
- **When this runs:** only after the Rust path matches v0.7.0 on baseline-3 (gate in §1.1). Until
  then nothing here starts except the CPU-only data lanes marked "may start now".
- **Rule for every experiment:** it ships behind a setting. The setting is **on by default only
  if the measurement shows it is as accurate as v0.7.0 or better**, within the tolerance each
  section states. A miss leaves the setting off, or the experiment is closed with its numbers.
- **Cited, not repeated:** [CR] `v080_cleanroom_engine_design.md` (§5.2 types, §5.6 VAD, §5.9
  diarization and Embed, §6 contract, §8 migration API, E8) · [FP]
  `v080_rust_full_pipeline_plan.md` (§3.1 rows 1, 4, 5, 6; §5 baseline-3; §7.0 lane rules) · [RC]
  `v080_rust_clustering_and_pull_in_plan.md` (§A.1 clustering map, §A.4 speaker bank, §A.5 rows
  W-*/X-*, legs BK-*) · [WE] `v080_opt_waveE_plan.md` (§1.4 window rule, LE-B fingerprint, GE-4)
  · [M0] `v080_open_issues_and_m0_schedule.md` (host rules §1) · [TR] `v080_tracker.md` (model and
  effort policy) · `scripts/speaker_bank/CLAUDE.md` · `backend/app/transcription/CLAUDE.md` ·
  `backend/app/services/CLAUDE.md` (pipeline plan #1224, privacy gates #1280).
- **Evidence tags:** **[M]** measured or inspected by this pass on this host · **[S]** read in
  source at the path given · **[W]** fetched from the web in this pass (URL in §10; pages were
  read through a summarising fetcher, so quotes are near-verbatim, and two PDFs were read as
  text) · **[E]** estimate · **[U]** not verified, with who verifies it.
- **Code state read:** worktree at `2e3f81696` (`release/v0.8.0` at wave 6); v0.7.0 code in the
  main checkout at `b4df535d1` (`release/v0.7.0`); speakrs at `f359ab1` (0.8.1); diar-native at
  `2da475c`. In-flight branches named where they matter: `v080/rf-g-diar-gender`,
  `v080/rf-v-silero`, `feat/v080-ln-d-native-asr`, `v080/int-f1`.

---

## 0. Summary

| # | Experiment | What changes | v0.7.0 cost it targets (Karpathy, 66.5 min, 83 s wall [M]) | Setting and first default | Pass bar in one line |
|---|---|---|---|---|---|
| **SX-1** | Gender from the voiceprint | A linear head on the 256-d speaker vector replaces the wav2vec2 pass | wav2vec2 gender inside the diarize request (cost per file not separated [U]); in v0.8.0: 0.19 GB VRAM and the wav2vec2 family of `ot-encoder`, whose three convolution kernels appear in no other row of [FP] §3.1 | `speaker_attribute.gender_source` = `audio` | No more wrong speakers than the current model on the same held-out speakers, calibration error ≤ 0.05, cluster scores unchanged |
| **SX-2** | VAD from diarization's segmentation | Whisper's windows are cut from segmentation-3.0's speech activity instead of a Silero pass, **only when the same job runs our diarization** | VAD 25.8 s, serial before ASR 43.1 s; diarization 41 s runs beside them [M] | `engine.vad_source` = `silero` | WER and insertions no worse than the Silero arm, word timing within 1 pp, wall time lower |
| **SX-3** | Voiceprints from diarization's own embeddings | Nothing new on the default path: v0.7.0 **already** stores the diarizer's centroids. The work is proving every voiceprint path is one space, and removing the remaining double computation | Zero on the default path [S]. A separate Embed pass remains after vendor turns, reassignment, repair and migration | `voiceprints.inline_source` = `centroid` (today's behaviour) | Same-speaker cosine across paths meets the bars of §4.5; every match decision identical on XS-8 |
| **SX-4** | Vendor speaker turns and external transcripts | A meeting bot's speaker timeline replaces our diarization; only Embed runs, with a measured fallback when one participant holds several voices | A full diarization pass (41 s on Karpathy) becomes a few embedding windows per participant [E] | `external_transcript.speaker_mode` = `diarize` | Matching accuracy equal to full diarization on clean timelines; mixed rooms detected ≥ 95% at ≤ 5% false triggers |

Findings of this pass that change the brief:

1. **SX-3's premise is half true.** v0.7.0's default path makes **no** `embed_window` call for
   voiceprints: `tasks/transcription/embeddings.py:68-142` matches the diarizer's centroids, and
   the baseline-3 run records `voiceprints provider=native` for all three files [S] [M]. The
   separate embedding calls that remain are listed in §4.2. The v0.8.0 engine keeps the same
   shape (`backend/app/engine_client/mapping.py:64`). What is **not** established is that the
   three ways a voiceprint is made give comparable vectors (§4.1), and v0.7.0's centroid and
   speakrs 0.8.1's centroid are pooled differently (§4.2). That is the experiment.
2. **SX-2's 25.8 s is a v0.7.0 number.** In the engine, Silero runs on the CPU while the file is
   still decoding ([CR] §5.6), so the saving has to be re-read from the engine's own stage
   timings before any code is written (step 0 of §3.7). The experiment may end there.
3. **Gender is an input to clustering.** A cross-gender join needs raw cosine 0.85 instead of
   0.75, and re-clustering evicts minority-gender members below 0.70
   (`services/clustering/thresholds.py:5-15`, `assignment.py:117-136`) [S]. A gender label that is
   a function of the same vector is no longer an independent second signal. Row G-8 gates on it.
4. **The vendor-turns path mostly exists.** `pipeline_plan` already plans "the vendor's speaker
   labels, then voiceprints on this server" (`detector: asr`, voiceprint step `embedding_stage`),
   and "voiceprints are never taken from a vendor" is a pinned owner decision
   (`backend/app/services/CLAUDE.md`, #1224) [S]. SX-4 adds a speaker *timeline* as an input, the
   multi-voice check and the import of meeting-bot artifacts. It does not build a second path.
5. **AMI's individual headset channels are not on this host.** `/mnt/nas/datasets/speech/ami/audio`
   holds only the 171 `Mix-Headset.wav` files [M]. SX-4's test therefore uses the mixed audio with
   the reference RTTM as the vendor timeline; the per-participant-stream variant needs eight
   more files fetched first (§5.4, owner decision XD-6).

---

## 1. Ground rules for all four

### 1.1 Sequencing gate

Nothing GPU-side starts until **all** of these hold on `release/v0.8.0`:

| Gate | Evidence |
|---|---|
| Native Whisper passes [FP] §3.1 row 1 on baseline-3 (per file: WER ≤ v0.7.0 + 0.3 pp, word starts within 100 ms ≥ v0.7.0 − 1 pp, wall ≤ v0.7.0) | `scripts/wn_oracle/run-baseline3.sh --gpu 1` summary |
| Engine diarization passes [RC] row W-2 (`der_collar_0.25` and `jer` within 0.005 of the v0.7.0 native row) | `scripts/parity_gate.py --family diar --key-prefix bank.b3.` |
| Speaker bank holds the `rust-speakrs` `chunk` key for set `b3` (leg BK-2) | `backend/venv/bin/python scripts/speaker_bank/bank.py verify` |

The v0.7.0 numbers every bar refers to are in
`/mnt/nvm/repos/transcribe-app/benchmark/results/v080/baseline3/v070-app/README.json` [M]:

| File | WER | cpWER | Word starts ≤ 100 ms | DER (collar 0.25, app output) | Wall |
|---|---|---|---|---|---|
| Karpathy full (3,991 s) | 0.0478 | 0.0665 | 0.919 | 0.053 | 83.4 s |
| AMI ES2004a (1,049 s) | 0.2831 | 0.3007 | 0.747 | 0.396 | 25.6 s |
| AMI IS1009a (839 s) | 0.2739 | 0.3303 | 0.683 | 0.379 | 20.1 s |
| Pooled | 0.1028 | 0.1252 | 0.882 | 0.151 | 129.1 s |

Karpathy stage timings (worker log): VAD 25.8 s, ASR 43.1 s (transcription total 68.8 s),
diarization sidecar 41.0 s concurrent, GPU total 71.3 s. The host was loaded (load average
25–45), so these are indicative, not quiet-host timings [M].

### 1.2 Standalone diarization and speaker identification (owner, binding)

Diarization and speaker identification stay runnable as a pass on audio alone, later and
independently of our ASR. A Teams call or a Recall.ai bot delivers a recording plus *their*
transcript; we still compute our own speaker turns, speaker-ID embeddings and voiceprints.
Embeddings never come from a vendor.

Invariants, each with the test that holds it:

| # | Invariant | How it is checked |
|---|---|---|
| I1 | A diarization-only job (`asr.family = EXTERNAL`, empty transcript) returns turns, centroids and, when requested, gender, with no ASR model loaded | `engine/crates/ot-engine-server/tests/diar_engine/job.rs` gains a case per experiment flag; the engine built without `jobs.asr` still passes |
| I2 | An `Embed` job on given windows returns vectors and, when requested, gender, with no diarization and no ASR | `tests/diar_engine/embed.rs` |
| I3 | **ASR never depends on diarization.** An ASR job with diarization off (or diarization by a vendor) uses Silero, whatever `engine.vad_source` says | SX-2 unit test on the job DAG: no edge from any diarization stage to ASR unless the request enables diarization on this engine; red test: force `segmentation` on an ASR-only job and expect `vad_source_used = silero` |
| I4 | **Diarization never depends on ASR.** With a vendor transcript, diarization uses its own segmentation; no Silero, no Whisper | Already true (§1.3); pinned by a layering test in `ot-engine-server/tests/layering.rs`: `ot-engine-diar` has no dependency on `ot-engine-asr` or `ot-engine-vad` |
| I5 | SX-1 works when only diarization ran, and when only Embed ran | I1 and I2 with `request_gender = true` and `gender.source = voiceprint` |
| I6 | Every voiceprint, from any path, is in one embedding space and carries the fingerprint the LE-B upgrade checks | §4.3; one writer check, one test per path |
| I7 | A segmentation failure does not fail ASR: the job falls back to Silero and records it | SX-2 engine test with the fake diarizer returning `DiarError` |

### 1.3 Which speech detector each stage uses today (verified in code)

| Stage | v0.7.0 | v0.8.0 engine | Evidence |
|---|---|---|---|
| ASR windows | faster-whisper 1.2.1 `BatchedInferencePipeline.transcribe(vad_filter=True, vad_parameters={threshold 0.5, min_silence_duration_ms 2000, min_speech_duration_ms 250, speech_pad_ms 400})`: Silero v6 (ONNX, CPU) inside faster-whisper | `ot-engine-vad`: Silero v6 on the CPU (ONNX Runtime at `2e3f81696`; native Rust on `v080/rf-v-silero`), regions by a port of `get_speech_timestamps`; the Whisper planner applies the 30 s rule | `backend/app/transcription/transcriber.py:401-415`, `config.py:101-105` [S]; `engine/crates/ot-engine-vad/src/{lib.rs,regions.rs}` [S] |
| Speech activity inside diarization | pyannote segmentation-3.0 (powerset) decoded per 10 s chunk, then the per-frame speaker count averaged over overlapping chunks. No Silero and no other VAD: `rg -i 'silero\|\bvad\b'` finds nothing in diar-native `crates/` or speakrs `src/` | The same, in speakrs 0.8.1 | speakrs `src/reconstruct.rs:310-345` (`aggregate_speaker_count`), `src/powerset.rs` [S] [M] |
| Gender clips | Sidecar: the diarizer's own segments, five longest, centre crop (`diar-core/src/gender.rs:160-225`). Python fallback: merged transcript segments | Port of the Python policy (`ot-engine-diar/src/gender.rs` on `v080/int-f1`) | [S] |
| Live endpointing | n/a | Silero regions ([CR] §5.6, Wave 4) | [S] |

So today the two models each detect speech for themselves, on the same audio, and neither
reads the other's result. SX-2 is the only experiment that changes this, and only in one
direction and one case (I3, I4).

### 1.4 Data and tooling that already exist (reuse, do not rebuild)

| Thing | Where | State on this host [M] |
|---|---|---|
| Baseline-3 audio and references | `docs/benchmark-corpus/parity_baseline3.json`; refs in `benchmark/parity_refs/{karpathy,ami}` (`ot-parity-ref/v1`: words with `start`, `end`, `speaker`; `turns_rttm`) | present |
| v0.7.0 app outputs | `benchmark/results/v080/baseline3/v070-app/{hyp,scores,ml_outputs,logs}` | present; `ml_outputs/speaker.json` holds gender and confidence for the 11 system speakers |
| Silero windows of the three files | `benchmark/results/v080/baseline3/ln-cuda-07d2ce29f-beam5/fw/windows/<id>/windows.json` (`ot-wn-file-windows/v1`; 163 / 28 / 24 windows; VAD options 0.5 / 160 ms / pad 400 / max 30 s) | present |
| Speaker bank, set `b3` | `benchmark/speaker_bank/sets/<key>/`: `36dbe535a96708b6` v070-native chunk, `7af9b7dc8fba0d96` v070-native speaker, `a0851d95e15795e9` v070-pyannote chunk (incl. `segmentation_u8 [chunks, 589, 3]`, `embeddings [chunks, 3, 256]`, `hard_clusters`, `chunk_start_s`), `802ad10cf472a6b7` v070-pyannote speaker, `d9afb5fdf1d8df9b` reference turn, `5d5e9edd98fa7e30` reference speaker | present for Karpathy, ES2004a, IS1009a only; `rust-speakrs` not exported yet |
| Scorers and gate | `scripts/score_asr_parity.py` (wer, cpwer, wser, word timing), `scripts/score_diar_parity.py` (DER two collars, JER), `scripts/parity_gate.py` + `docs/benchmark-corpus/parity_thresholds.json`, `scripts/export_hypotheses.py` | present |
| Baseline-3 loop | `scripts/wn_oracle/run-baseline3.sh` (faster-whisper and `ot-whisper` on the same windows), `scripts/wn_oracle/{wn_windows.py,wn_hyp_files.py,oracle_real_faster_whisper.py}`, `ot-whisper-bench transcribe --windows` | present |
| Gender oracle | `scripts/model_parity/oracle_gender.py` (the app's policy and model on the CPU, per-clip probabilities, AMI `sex` joined) | present |
| AMI and ICSI audio and references | `/mnt/nas/datasets/speech/{ami,icsi}`, `MANIFEST.tsv` (sha256, split) | AMI: mixed headset only. ICSI: `interaction.wav` |
| Speaker metadata | AMI `/mnt/nas/opentranscribe-benchmarks/ami/ami_public_manual_1.6.2/corpusResources/participants.xml`; ICSI `/mnt/nas/opentranscribe-benchmarks/icsi/ICSI_plus_NXT/ICSIplus/speakers.xml` | present (§2.4) |
| Python for offline study | `backend/venv/bin/python`: numpy 2.4.6, scipy 1.18.1, scikit-learn 1.9.1, safetensors 0.8.0 | present; **no installs, no new venv** |

### 1.5 Rules for every SX lane

[FP] §7.0 applies unchanged: worktree `.claude/worktrees/<lane>` on `v080/<lane>` cut from
`release/v0.8.0`; own `CARGO_TARGET_DIR`; light CPU checks only; red first; one concern per
commit; hooks on touched files (`scripts/safe-precommit.sh run --files <paths>`); no GPU, stack,
compose, integration or full suite; never `--no-verify`, never push. In addition:

1. **Bank first.** Every script that reads a vector runs
   `backend/venv/bin/python scripts/speaker_bank/bank.py verify` first and stops on exit 1. No
   lane computes an embedding; a missing key is a "pending leg" row. New vectors are new keys
   (`policy_version`, producer or segmentation changes the `key_id`); nothing is overwritten.
2. **Nothing from a dataset is committed.** Labels, vectors, hypotheses and per-speaker rows stay
   under the git-ignored `benchmark/`. Commits carry sha256 manifest lines, aggregate metrics and
   the trained head only. Karpathy is acceptance-only: never a training or tuning input.
3. **Docs before code.** Each brief lists the pages to read; each commit body ends with `Docs:`.
4. **Report** per [FP] §7.0 item 9, plus the bank keys read (by `key_id`).

---

## 2. SX-1: gender from the voiceprint

### 2.1 Hypothesis

A logistic regression on the L2-normalised 256-d WeSpeaker vector that diarization (or Embed)
already produced labels a speaker's gender at least as accurately as the wav2vec2 audio model,
on the same speakers, at microseconds of CPU and no VRAM. It also works where the audio model
cannot: on a stored voiceprint with no audio at hand.

### 2.2 What exists today

- **v0.7.0, default path:** the diar-native sidecar classifies inside `/diarize`
  (`gender-wav2vec2.onnx`, fp16, 189.5 MB): per speaker the five longest diarizer segments of at
  least 1 s, each centre-cropped to `DIAR_GENDER_MAX_SECONDS` (5 s), a confidence-weighted vote,
  `confidence = winning sum / clips` (`diar-core/src/gender.rs:160-225`) [S].
- **v0.7.0, Python fallback:** `prithivMLmods/Common-Voice-Gender-Detection` (wav2vec2-base,
  Apache-2.0; the card reports 0.9846 accuracy on 6,545 clips and names no training set [W20]),
  merged transcript segments, five longest, 20 s centre crop, the same vote
  (`services/speaker_attribute_service.py`, `tasks/speaker_attribute_task.py:267-300, 590-610`) [S].
- **v0.8.0 as planned:** the same model on `ot-encoder` ([FP] §3.1 row 6; lanes RF-E5, RF-G,
  RF-R3); `GenderClassifier` takes an audio clip (`ot-engine-diar/src/gender.rs:87` on
  `v080/int-f1`) [S]. [CR] §5.4's model table already lists "linear head on the 256-d
  embedding, or a port of the current classifier" and leaves it open (R11, D9).
- **On baseline-3** (system speaker → the reference participant it overlaps most, from the bank's
  `v070-native speaker` rows) the v0.7.0 labels are right for **10 of 11** system speakers. The
  miss is ES2004a `SPEAKER_02`: 6.7 s of speech, mapping purity 0.44, mapped to a male
  participant, labelled female at 0.888; one of its gender windows also failed in the sidecar
  (`logs/diar-native.log:5581`) [M]. One real speaker sits at 0.583 confidence.
- **Consumers of the label:** the speaker row (`predicted_gender`, `attribute_confidence`), the
  cross-gender clustering bars (finding 3), the LLM speaker-ID context for local providers, the
  privacy gates (`gender_allowed`, #1280) [S].

### 2.3 Prior art

- Speaker embeddings carry gender almost linearly. Raj et al. probe x-vectors with an MLP and
  report gender accuracy "close to 99%" (small, imbalanced set) [W1]. Noé et al. report a sex
  classifier at AUC 98.84% and 99.09% on VoxCeleb2 subsets from original x-vectors, falling to
  about chance only after adversarial removal [W2]. No WeSpeaker ResNet34 probe was found; this
  experiment is that probe.
- The audio-model alternative: Burkhardt et al. report at least 91.1% accuracy for three-class
  gender (female, male, child) with wav2vec2 and note the cross-domain model "has problems in
  predicting females" [W3]. Their public model is CC BY-NC-SA 4.0 [W4], so it is not a candidate.
- Calibration: scikit-learn's guide states logistic regression is "more likely to return well
  calibrated predictions by itself"; sigmoid (Platt) scaling suits small samples and isotonic
  needs about 1,000 or more and overfits below that [W5].
- Risks named in the literature: binary gender from voice is underspecified and can misgender
  (Sanchez et al.; read as a search summary only [W6]); children and atypical voices are weak
  spots [W3].

### 2.4 Data and labels (exact)

**Vectors: only the speaker bank's durable exports.** The trainer never calls a model.

| Role | Bank key (producer, kind) | Sets | State |
|---|---|---|---|
| Training and tuning | `reference`, `turn` (`d9afb5fdf1d8df9b`: one vector per reference turn ≥ 1 s from its clean spans) | `ami` | **pending leg SX-L0** (only `b3` is exported) |
| Cross-corpus test | `reference`, `turn` and `speaker` (`5d5e9edd98fa7e30`) | `icsi` | pending leg SX-L0 |
| Operating-point test | `rust-speakrs`, `speaker` (the engine's own centroids, each row carrying the participant it overlaps most, overlap seconds and purity) | `ami-test16`, `icsi-s8`, `b3` | pending BK-2 and its extension ([RC] leg C-2) |
| Old-engine comparison | `v070-native`, `speaker` (`7af9b7dc8fba0d96`) | `b3` | present |

**Labels.** Written once to the git-ignored
`benchmark/speaker_bank/labels/attributes/<dataset>.participants.jsonl` (`participant_id`, `sex`,
`source`, `source_sha256`) and pinned in `docs/benchmark-corpus/speaker_bank.sha256`:

- **AMI:** `participants.xml`, attribute `sex` (`F`/`M`): 189 rows, 123 M and 66 F [M]. The
  reference RTTMs name 190 participants (130 M, 60 F by the first letter of the global id); five
  role-suffixed ids in the RTTMs (`MTD009PM` style) have no XML row [M]. Rule: `sex` from the XML
  where the id has a row, else the first letter of the global id (AMI's own coding), and the
  builder lists which rule each participant used. The first letter and `sex` agree on every row
  this pass checked [M].
- **ICSI:** `speakers.xml`, attribute `gender` (`Male`/`Female`, two capitalisations): 61 speaker
  elements, 44 male and 16 female [M]. `xe902` has no gender and is excluded. 59 participants
  speak in the references (42 m, 16 f, 1 excluded) [M].
- **Karpathy:** two speakers, one male and one female, from the in-house fixture. Acceptance only.
- **Not used:** VoxCeleb1/2. The official pages state the metadata, audio and URLs "are no longer
  available from this website", and the metadata licence is CC BY-SA 4.0 [W7]; WeSpeaker ResNet34-LM
  was also trained on VoxCeleb, so its speakers are not held out for the embedder. Common Voice
  moved behind the Mozilla Data Collective (not verified further [U]). FLEURS has a per-utterance
  gender column and 101 language folders on this host but **no audio and no speaker ids**
  (`/mnt/nas/opentranscribe-benchmarks/multilingual/fleurs/data/*/{train,dev,test}.tsv`) [M]; it is
  the candidate multilingual test set if the owner approves fetching audio (XD-2).

**Split by speaker, never by turn.**

| Split | Participants | Use |
|---|---|---|
| AMI train | participants of train-split meetings: 108 M, 44 F, before removing the 3 participants who appear in more than one split [M] | fit; `GroupKFold` by participant for `C` |
| AMI dev | 13 M, 8 F | Platt scaling and the abstain threshold |
| AMI test | 8 M, 8 F; 63 speaker-meeting pairs | in-domain test |
| ICSI, all | 42 m, 16 f; 490 speaker-meeting pairs | cross-corpus test (the head never sees ICSI) |
| Baseline-3 | 10 reference speakers, 11 system speakers | acceptance; agreement with v0.7.0 |

A participant in more than one AMI split goes to the evaluation side. Each participant gets
equal total weight (sample weight 1 / its turn count) and classes are balanced
(`class_weight="balanced"`), because AMI is 68% male.

### 2.5 Method, vote and calibration

1. **Model.** `sklearn.linear_model.LogisticRegression` (L2, `lbfgs`) on unit-norm vectors.
   `C` from {0.01, 0.1, 1, 10} by participant-grouped 5-fold on AMI train. An MLP with one hidden
   layer of 64 is fitted only if the linear head misses a bar; it ships only if it beats the
   linear head on ICSI by more than one speaker-meeting pair in 100.
2. **Calibration.** Platt scaling on AMI dev (21 participants: sigmoid, not isotonic [W5]).
   Report ECE (10 equal-mass bins), Brier score and a reliability table on AMI test and ICSI.
3. **The vote per speaker.** One rule for every path:
   `z = w · v + b`, `p_male = σ(a·z + c)`, label = the larger side, `confidence = max(p, 1 − p)`,
   where `v` is the L2-normalised vector the path already has for the speaker: the diarizer's
   centroid, an `Embed` reply vector, or a stored voiceprint. `windows` in the reply is the
   centroid's `chunk_count` or the Embed item's `windows_used`.
   The study also scores the alternative, the clean-speech-weighted mean of per-turn logits, on
   the `turn` vectors. For a linear head the two differ only by the norm of the mean vector, so
   they are expected to agree; if they do not, the better one ships and this section is amended.
4. **Short speech.** Accuracy by speech seconds (turn vectors in buckets 1–2, 2–5, 5–10, > 10 s)
   for both models. If the head is worse than the audio model in a bucket, the head abstains
   below that many seconds (no label, as today when no clip is long enough).
5. **The current model on the same speakers.** `scripts/model_parity/oracle_gender.py` extended
   from B3 to the reference speakers of AMI test and `icsi-s8` (CPU, FP32, the app's own policy;
   about 600 clips of at most 20 s [E]). Baseline-3 labels and confidences come from
   `v070-app/ml_outputs/speaker.json`. Both are stored beside the bank and pinned.
6. **Clustering interplay.** With RC-1's `scripts/score_cluster_parity.py` ([RC] §A.5.2 X-3; a
   pending dependency) on `xs8` and `ami-test16`: the upload-time rule and the batch rule, once
   with the audio model's labels and once with the head's. Reported: B-cubed F, cluster count,
   and how many cross-gender guards fire.

### 2.6 Metrics and pass bars

Small test sets make percentages coarse (one AMI-test pair is 1.6 pp), so bars are counts.

| Row | Metric | Bar for "on by default" |
|---|---|---|
| G-1 | Wrong labels per speaker-meeting pair, reference vectors, AMI test (63) and ICSI (490) | head errors ≤ audio-model errors on each set |
| G-2 | The same on the engine's centroids, speakers with purity ≥ 0.8 and ≥ 10 s | head errors ≤ audio-model errors |
| G-3 | Per-class recall on ICSI and AMI test | each class within 2 pp of the audio model, or better |
| G-4 | Calibration | ECE ≤ 0.05 on AMI test + ICSI pooled, and ≤ the audio model's vote-confidence ECE |
| G-5 | Baseline-3 agreement with v0.7.0 | identical label on the 10 speakers v0.7.0 got right; any other difference listed with speech seconds and purity |
| G-6 | Short speech | no bucket where the head is worse and does not abstain |
| G-7 | Cost | ≤ 50 µs per speaker on the CPU [E], measured by a criterion bench; no GPU launch |
| G-8 | Clustering | B-cubed F on `xs8` and `ami-test16` not lower than with the audio model's labels |
| G-9 | Same-space guard | the head refuses a vector whose fingerprint (§4.3) differs from the one it was trained on |

A miss on G-1 to G-3 with the linear head and the MLP closes the experiment: the wav2vec2 port
stays the only source.

### 2.7 Licence of the head and how it ships

- **Inputs:** AMI and ICSI are CC BY 4.0 (`/mnt/nas/datasets/speech/README.md`, verified there
  against the official pages); `pyannote/wespeaker-voxceleb-resnet34-LM` is CC-BY-4.0 and
  `speaker-diarization-community-1` is CC-BY-4.0 [W8]. Neither model card says anything about
  heads trained on its outputs [W8]. This is a record of what the cards say, not legal advice.
- **Recommendation (XD-1):** release the head as **CC BY 4.0** with a card that credits AMI, ICSI,
  WeSpeaker and pyannote and states the split, the metrics and the limits (binary labels; adult
  meeting speech in English; not validated on children).
- **Artifact:** `engine/crates/ot-engine-diar/assets/gender_head_v1.safetensors` (weights `w`
  [256], `b`, Platt `a`, `c`; under 2 kB) and `gender_head_v1.json` (the card: training keys by
  `key_id`, label manifest sha256, the embedding fingerprint it is valid for, metrics, licence).
  Embedded with `include_bytes!`, so no provisioning step and no download.
- **Final fit:** after the bars pass with the split above, the shipped weights are refitted on
  AMI train + dev + test and ICSI with the chosen `C` (Karpathy excluded). The card reports the
  held-out numbers, which come from the split models.

### 2.8 Steps

| Step | Who | What | Command or file |
|---|---|---|---|
| 0 | lane `sx1-a` (may start now) | Attribute labels | `scripts/speaker_bank/attributes.py build` → `benchmark/speaker_bank/labels/attributes/`; `bank.py verify --write-manifest` prints the lines to commit |
| 1 | coordinator, leg **SX-L0** (GPU 1, shared lock) | Reference vectors for AMI and ICSI, once | `scripts/speaker_bank/run-bank.sh --gpu 1 --set ami --producers reference` then `--set icsi`; commit `docs(benchmark): pin the speaker bank reference keys for ami and icsi` |
| 2 | lane `sx1-a` | Train, calibrate, evaluate, export | `backend/venv/bin/python scripts/gender_head/head.py {train,evaluate,export}`; run output under `benchmark/results/v080/sx1/<date>/`; aggregates to `docs/benchmark-results/v080/sx1/<date>.{json,md}` |
| 3 | coordinator, leg **SX-L1** (CPU) | The audio model on the same speakers | `CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 backend/venv/bin/python -I scripts/model_parity/oracle_gender.py --set ami-test16,icsi-s8` (flag added by `sx1-a`) |
| 4 | lane `sx1-b` (after `v080/rf-g-diar-gender` is on `release/v0.8.0`) | Engine and app wiring | §2.11 brief |
| 5 | coordinator, leg **P-n** ([FP] §5.3) | Baseline-3 speakers through the engine with `gender.source = voiceprint`; the job results' `speaker_gender` against `v070-app/ml_outputs/speaker.json` | `scripts/model_parity/run-model-parity.sh --model gender --gpu 1` (the head added as a second target by `sx1-b`); row G-5 |
| 6 | coordinator | Decide the default from rows G-1 … G-9; record in `docs/design/v080_owner_decisions.md` | a one-line settings commit |

### 2.9 Setting and default

- App: `speaker_attribute.gender_source` (DB-backed system setting, coded default in
  `backend/app/core/constants.py`) = **`audio`** | `voiceprint`. Copy in all 12 locales.
- Engine: `[gender] source = "audio" | "voiceprint"` in the engine config and
  `DiarizationOptions.gender_source` / `EmbedRequest.gender_source` per call; feature name
  `speakers.gender_head`. Provenance records which source answered.
- If the bars pass, the default becomes `voiceprint` and the wav2vec2 model becomes optional
  (kept as `audio`); removing it is owner decision XD-3, not part of this experiment.

### 2.10 Risks

| Risk | Handling |
|---|---|
| The head and the clustering guard share one input, so the guard stops adding information | G-8; report how many guards fire with each source |
| Gender becomes computable from any stored voiceprint, with no audio | The head is called only behind `gender_allowed`; a purge of inferred gender is not undone by recomputation. `sx1-b` adds the head's call site to the gate tests of #1280 |
| A different embedding model or revision silently feeds the head | G-9: the head carries the fingerprint and refuses others |
| Training data is two meeting corpora, English, adults | Card states it; the audio model stays selectable; FLEURS test if XD-2 |
| Diarizer centroids of impure clusters (two voices) | G-2 reports by purity; below 10 s or below the abstain threshold no label is given |
| Label noise (metadata sex against perceived gender) | Counts are reported; nothing is relabelled |
| Math-mode drift (FP32 against TF32 embeddings) | Evaluate on both producers' keys; a linear head moves by the cosine drift (about 1e-3) |

### 2.11 Effort, model and lane briefs

| Lane | Model / effort | Depends on |
|---|---|---|
| `sx1-a` gender head study | sonnet / high | step 0 now; step 2 after SX-L0 |
| `sx1-b` engine and app wiring | sonnet / medium | `sx1-a` passed; rf-g merged |

**Brief `sx1-a` (paste):**

> Lane `sx1-a`, worktree `.claude/worktrees/sx1-a`, branch `v080/sx1-a-gender-head`, from
> `release/v0.8.0`. Rules: `docs/design/v080_rust_full_pipeline_plan.md` §7.0 and
> `docs/design/v080_speed_experiments_plan.md` §1.5. Read §2 of the latter first, then
> `scripts/speaker_bank/CLAUDE.md`, `scripts/speaker_bank/{keys.py,labels.py,store.py}`,
> `scripts/model_parity/oracle_gender.py`, the scikit-learn user guide pages for
> `LogisticRegression`, `GroupKFold` and probability calibration (1.9), and the safetensors
> format page.
> Build: (1) `scripts/speaker_bank/attributes.py` with `build` and `verify`: AMI `sex` and ICSI
> `gender` to `labels/attributes/<dataset>.participants.jsonl`, written once, never overwritten,
> the id-letter rule of §2.4, excluded participants listed. (2)
> `scripts/gender_head/head.py {train,evaluate,export}` reading only verified bank files through
> `store.py`: the split of §2.4, the model and calibration of §2.5, rows G-1 … G-6 as an
> `ot-parity-score/v1` document (`family: model`), the head as safetensors plus its JSON card.
> (3) `--set` on `oracle_gender.py`. (4) rules `sx1.*` in
> `docs/benchmark-corpus/parity_thresholds.json`.
> Tests, red first, CPU: a participant in two splits fails the split builder (red: split by
> turn); the trainer refuses when `bank.py verify` fails (red: reads an unpinned file); a head
> trained on six placeholder vectors round-trips through safetensors bit-equal; ECE of a
> perfectly calibrated toy set is 0 and of an overconfident one is positive (red: a metric that
> cannot fail); no pickle import. Use placeholder integer-valued vectors in committed fixtures.
> Do not run a GPU, do not compute embeddings, do not commit labels or vectors. Pending legs:
> SX-L0, SX-L1. Commits: `feat(scripts): export speaker attribute labels for the bank` ·
> `feat(scripts): train and score the voiceprint gender head` · `feat(parity): gate the gender
> head`.

**Brief `sx1-b` (paste):**

> Lane `sx1-b`, branch `v080/sx1-b-gender-head-engine`. Read §2.5, §2.7, §2.9 and §4.3 of
> `docs/design/v080_speed_experiments_plan.md`, `engine/crates/ot-engine-diar/src/{gender.rs,
> gender_model.rs,stage.rs,result.rs}`, `engine/proto/ot_engine/v1/engine.proto`,
> `backend/app/services/privacy/gates.py`, docs.rs/safetensors/0.8.0.
> Build: `ot-engine-diar/src/gender_head.rs` (load the embedded head, check the fingerprint,
> `classify(vector) -> Gender` in f64); a `gender.source` config value and the per-call proto
> field with feature `speakers.gender_head`; the diarization stage and the Embed stage call the
> head on the vector they already hold when the source is `voiceprint`; provenance names the
> source; the app setting `speaker_attribute.gender_source` with its admin control and 12
> locales; `scripts/gen-engine-proto.sh`.
> Tests, red first: the head's label and probability equal the Python export on the committed
> fixture to 1e-6 (red: weights read in the wrong order); a vector with another fingerprint is
> refused (red: accepted); a diarization-only job and an Embed job return gender with
> `voiceprint` and no audio model loaded (invariants I1, I2, I5); with `request_gender = false`
> the head is never called (red: called). A criterion bench for G-7.
> No GPU. Pending leg: P-n (gender). Commits: `feat(engine): classify speaker gender from the
> voiceprint` · `feat(speakers): add the gender source setting`.

---

## 3. SX-2: VAD from diarization's segmentation

### 3.1 Hypothesis

When a job runs our diarization, the speech activity that segmentation-3.0 already computes is
at least as good a basis for Whisper's windows as a separate Silero pass: equal or lower WER
and insertions, equal word timing, and less wall time because one detector pass is removed.

### 3.2 The rule that keeps the two passes independent (owner)

| Job | Speech detector for ASR | Speech detector for diarization |
|---|---|---|
| ASR + our diarization, `engine.vad_source = silero` (default) | Silero | segmentation-3.0 |
| ASR + our diarization, `engine.vad_source = segmentation` | segmentation-3.0's activity, shared from the diarization pass | segmentation-3.0 |
| ASR only (diarization off, or done by a vendor) | **Silero, always** | n/a |
| Diarization only (vendor transcript, or re-detect speakers) | n/a | **segmentation-3.0, always** |
| Live | Silero | online segmentation |

`segmentation` is therefore a request to *share* a result, never a dependency: the ASR stage
takes a list of speech regions and does not know who made it. The engine records
`vad_source_used` (`silero`, `segmentation`, or `silero_fallback` with the reason) in the
result's provenance. A segmentation failure falls back to Silero (I7).

### 3.3 Ordering and its latency cost or benefit

v0.7.0 on Karpathy [M]: `[VAD 25.8 s → ASR 43.1 s]` beside `[diarization 41.0 s]`; the critical
path is 68.8 s.

With shared activity the order is `segmentation (S) → ASR` beside
`embedding + clustering (41.0 − S)`, so the critical path is `max(S + 43.1, 41.0)` and the gain
is `25.8 − S` while `S < 25.8 s`. `S` is not known for this file [U]: speakrs reports stage
timings behind its `_metrics` feature (`InferenceStageTimings`,
`src/pipeline/types/data.rs`) [S].

Three things can remove the gain in the engine, and step 0 measures each before code:

1. Silero in the engine runs on the CPU pool while the file is still decoding ([CR] §5.6), so
   its critical-path cost may already be near zero.
2. Segmentation and Whisper share one GPU under one gate; ASR that waits for all of
   segmentation starts later than ASR that starts on the first Silero regions.
3. speakrs' `run_inference_only` returns segmentation and embeddings together
   (`src/pipeline.rs:121`); the split point is inside speakrs
   (`src/pipeline/concurrent.rs`), so starting ASR after segmentation alone needs either a
   speakrs change or a second call of the public `SegmentationModel::run`
   (`src/inference/segmentation/run.rs:76`) whose output is reused by the pipeline.

Go/no-go: the experiment continues past step 0 only if the what-if gain on Karpathy is at
least **5% of the engine's wall time** for that file, or if the offline region study (step 1)
shows a quality gain worth having on its own (missed speech lower by ≥ 1 pp of reference
words at equal or lower false-alarm time).

### 3.4 Prior art

- **WhisperX** cuts and merges with a pyannote VAD: segments longer than the model window are
  cut "at the point of minimum voice activation score", with the cut restricted to the second
  half of the window, and neighbours are merged up to τ = 30 s, which the authors find optimal.
  Against plain Whisper: TED-LIUM WER 10.5 → 9.7 and insertion rate 7.7 → 6.7; Kincaid46
  five-gram duplicates 131 → 75; AMI word-timing precision/recall 78.9/52.1 → 84.1/60.3.
  Batched decoding of sliding windows without VAD gives WER 78.78 [W9, read as text]. The
  authors attribute the hallucination drop to the VAD step; the table compares WhisperX with
  Whisper, not VAD on against off.
- **WhisperX's VAD today:** `vad_method` defaults to `"pyannote"`, with `vad_onset 0.500`,
  `vad_offset 0.363`, `chunk_size 30`; Silero is the alternative [W10]. The bundled checkpoint is
  the 17 MB pyannote **2.x** multilabel segmentation model, not segmentation-3.0 (issue #961, no
  maintainer answer [W11]). So "WhisperX uses pyannote VAD" is support for the idea, not a
  measurement of this model.
- **faster-whisper** (our v0.7.0 path): Silero v6 ONNX, 512-sample frames; `VadOptions`
  threshold 0.5, `min_silence_duration_ms 2000`, `speech_pad_ms 400`; an over-long region is
  split at its longest silence; the batched pipeline's own default is a 160 ms minimum silence
  with `max_speech_duration_s` = the chunk length; a caller's `clip_timestamps` skips VAD [W12].
- **pyannote segmentation-3.0:** 10 s chunks, seven powerset classes (non-speech, three
  speakers, three pairs), MIT; its VAD pipeline takes only `min_duration_on` and
  `min_duration_off`, because powerset needs no onset/offset threshold [W13] [W14].
- **pyannote against Silero as VAD:** on AMI, pyannote 2.0 false alarm 3.6 / miss 3.2 / total
  6.8% against Silero 9.4 / 1.7 / 11.0%; on DIHARD III 7.3% against 21.0% (from a search summary
  of arXiv 2104.04045 and 2209.11906; the tables were not read [W15] [U]). pyannote was tuned on
  those corpora's development sets. Silero's own table gives ROC-AUC 0.97 for v6 on its
  multi-domain set and does not include pyannote [W16]. A later study reports Silero on AMI
  headset at false alarm 3.3, miss 1.5, total 5.2% as printed [W17]. Direction: pyannote makes fewer false alarms, Silero misses
  less. That is why insertions and missed words are separate bars below.
- **VAD and hallucination:** Barański et al. report WER on non-speech-contaminated audio of 8.0
  with Silero VAD against 104.8 unprocessed [W18]. Koenecke et al. tie hallucinations to longer
  non-vocal stretches [W19].
- **community-1's own note:** exclusive diarization "simplifies the reconciliation between
  fine-grained speaker diarization timestamps and (sometimes not so precise) transcription
  timestamps" [W8]. Windows cut from the same activity as the turns make the two agree by
  construction.

### 3.5 Threshold mapping and window packing

- **Activity.** Frame step 16.875 ms, frame duration 61.9375 ms, 589 frames per 10 s chunk
  (speakrs `src/pipeline/config.rs:986-988`; bank tensor shape) [S] [M]. Powerset decoding gives
  hard per-chunk speaker activity; the per-frame score is the share of overlapping chunks in
  which any speaker is active (ten chunks cover a frame at the 1 s step). Diarization's own
  rule is "rounded mean speaker count ≥ 1" (`aggregate_speaker_count`).
- **Arms** (all computed from the same stored `segmentation_u8`):

  | Arm | Speech when | Regions built with |
  |---|---|---|
  | A0 | Silero v6, the app's options (threshold 0.5, min silence 2000 ms, min speech 250 ms, pad 400 ms) | the control: what the v0.7.0 app ran. Regions are written once by faster-whisper itself in leg SX-L2 (CPU), or from `scripts/engine_fixtures/record_silero_probs.py` |
  | A0′ | Silero v6, the batched pipeline's defaults (min silence 160 ms, min speech 0, pad 400 ms) | the control of `run-baseline3.sh`; its windows are already on disk (§1.4) |
  | A1 | diarization's rule (count ≥ 1) | pad 400 ms, min silence 2000 ms, min speech 250 ms (only the detector changes) |
  | A2 | share ≥ 0.5 to open, ≥ 0.363 to stay open (WhisperX's hysteresis on our score) | as A1 |
  | A3 | A1's detector | pad swept {0, 100, 200, 400} ms, min silence {160, 500, 2000} ms |

  Soft posteriors are not exposed by speakrs (`DecodedSegmentations` are decoded) and the bank
  stores the binarised tensor, so a posterior-based arm is out of scope unless A1–A3 miss.
- **Packing to ≤ 30 s.** Regions go through the planner that already exists for Silero
  (faster-whisper's `collect_chunks` rule, as `scripts/wn_oracle/wn_windows.py` reproduces it and
  as the engine's Whisper planner ports it), so packing is identical in every arm. A region
  longer than 30 s is split by two rules, both measured: faster-whisper's (the longest silence
  inside the region) and WhisperX's (the frame of minimum score between 15 s and 30 s).

### 3.6 Expected effect

| Quantity | Expectation | Why |
|---|---|---|
| WER | equal within 0.3 pp per file | the decoder and packing are unchanged |
| Insertions / hallucination | equal or lower | fewer false alarms than Silero on meetings [W15] |
| Deletions (missed speech) | the risk: equal or slightly higher | Silero misses less [W15]; pad compensates |
| Word timing | equal; window edges sit on the same grid as the turns | timing is from Whisper's alignment, not the VAD |
| Decoded audio seconds | lower on meetings with long silences, about equal on Karpathy | fewer false-alarm seconds |
| Speaker assignment | words outside any turn become rarer | windows and turns come from one activity track |

### 3.7 Steps

| Step | Who | What | Command or file |
|---|---|---|---|
| 0 | coordinator (no code) | Go/no-go timing: engine stage timings of a baseline-3 run (`StageTimings.seconds`: `decode`, `vad`, `asr`, `diarization`) and speakrs' segmentation share from one `_metrics` run of `cargo run -p ot-engine-diar --example diar_bank` | note in `docs/benchmark-results/v080/sx2/step0.md`; apply §3.3's rule |
| 1 | lane `sx2-a` (CPU, may start once BK-2 exists; before that on the `v070-pyannote` chunk key `a0851d95e15795e9`, same segmentation weights by sha256) | Offline region study: activity arms A1–A3 from `segmentation_u8` + `chunk_start_s`; Silero regions of A0′ from the existing window dumps (A0 joins after SX-L2); against the reference speech of `benchmark/parity_refs`. No audio is read | `backend/venv/bin/python scripts/vad_source/regions.py study --set b3 --key <chunk key> --silero-windows benchmark/results/v080/baseline3/<run>/fw/windows --refs benchmark/parity_refs --out benchmark/results/v080/sx2/<date>/regions.json` |
| 2 | lane `sx2-a` | Window files for the decode arms in `ot-wn-file-windows/v1`, and a `--speech-regions` input on the faster-whisper oracle (passed as `clip_timestamps`, which skips its VAD) | `scripts/vad_source/regions.py windows …`; `scripts/wn_oracle/oracle_real_faster_whisper.py hyp --speech-regions <file>` |
| 3 | coordinator, leg **SX-L2** (GPU 1; timing rows under the exclusive lock) | Decode each arm with the **same** decoder twice: faster-whisper 1.2.1 (isolates the VAD from the Rust port) and `ot-whisper`; score | `scripts/wn_oracle/run-baseline3.sh --gpu 1 --windows-from <arm dir> --out benchmark/results/v080/sx2/<date>/<arm>` (flag added by `sx2-a`), then `scripts/score_asr_parity.py --hyp <arm>/native --ref benchmark/parity_refs --out <arm>/scores.json` |
| 4 | lane `sx2-b` (only if step 3 passes on one arm) | Engine: the shared speech-activity input, the fallback rule, provenance | §3.11 brief |
| 5 | coordinator, legs **B3-n** then **SX-L2b** | End to end through the app and engine on a `--fresh` stack, both values of `engine.vad_source`: baseline-3 first, then `ami-test16` and `icsi-s8` (16 + 8 meetings) | `./opentr.sh start dev --fresh sx2 --port-offset <N> --gpu-device 1`; `backend/venv/bin/python scripts/benchmark_parallel.py --corpus-file docs/benchmark-corpus/parity_{karpathy,ami_test16,icsi_s8}.json --upload --sequential --batches 1 --gpu-id 1 --output <dir>` (the commands of `v070-app/README.json`); `scripts/export_hypotheses.py`; both scorers; `scripts/parity_gate.py --family whisper --key-prefix sx2.` |
| 6 | coordinator | Default decision from §3.8 | settings commit + `v080_owner_decisions.md` |

### 3.8 Metrics and pass bars

All bars compare the chosen arm with arm A0 **in the same run** (same decoder, same host
state), and with the v0.7.0 app numbers of §1.1. A0′ is decoded too, so the cost of the app's
2000 ms setting is visible and is not credited to the detector.

| Row | Metric (source) | Bar for "on by default" |
|---|---|---|
| V-1 | WER per file (`score_asr_parity.py`) | ≤ A0 + 0.3 pp on each of the three files, and pooled WER ≤ A0 |
| V-2 | Insertion rate = insertions / reference words (scorer counts; `sx2-a` adds them to the score document if absent) | ≤ A0 on each file |
| V-3 | Hallucination proxy: hypothesis words whose midpoint lies more than 1 s from any reference speech | ≤ A0 on each file |
| V-4 | Missed speech: reference words whose midpoint is outside every window | ≤ A0 + 0.2 pp of reference words |
| V-5 | Word timing: `pct_start_within_100ms`, `word_start_median_abs_s` | ≥ A0 − 1 pp; median ≤ A0 + 10 ms |
| V-6 | Speaker attribution: cpWER and WSER | ≤ A0 |
| V-7 | Wall time per file through the engine (exclusive lock) | < A0 on Karpathy and not higher on the two AMI files |
| V-8 | Against v0.7.0 | [FP] row 1's bars still hold |
| V-9 | AMI test-16 and ICSI s8 pooled | V-1, V-2, V-4 hold on each pooled set |
| V-10 | Independence | I3, I4, I7 tests green; a diarization-only and an ASR-only job produce byte-identical results with the flag on and off |

V-2 and V-4 are both required because the literature predicts they move in opposite directions.

### 3.9 Setting and default

- App: `engine.vad_source` (system setting) = **`silero`** | `segmentation`. The value is a
  preference; §3.2 decides what a job gets.
- Engine: `Vad.source` in the proto (`VAD_SOURCE_UNSPECIFIED` = Silero, `VAD_SOURCE_SILERO`,
  `VAD_SOURCE_SEGMENTATION`), feature `asr.vad_shared`. `Provenance.vad_source_used`.
- The user's VAD settings (`vad_threshold`, `vad_min_silence_ms`, `vad_min_speech_ms`,
  `vad_speech_pad_ms`) keep their meaning for Silero. With `segmentation`, threshold is unused
  (powerset) and the UI says so; the other three apply as measured.

### 3.10 Risks

| Risk | Handling |
|---|---|
| No time gain in the engine | Step 0 ends the experiment before code |
| Missed quiet or far-field speech | V-4; pad sweep; ICSI in V-9 |
| ASR waits for segmentation on long files | Windows are released as activity becomes final (a frame is final 10 s after it), not at the end of the file; measured in V-7 |
| A change in speakrs is needed to read segmentation before embeddings | Local branch of `/mnt/nvm/repos/speakrs`, no push, no PR, held PR text drafted ([RC] RC-3's rule); or the second-call route of §3.3 item 3 |
| More than three simultaneous speakers | Activity only needs "any speaker", which the powerset still gives |
| Music or noise that segmentation calls a speaker | V-3 on Karpathy's intro and on the AMI files; the multi-domain set is a later check [U] |
| Coupling creeps in later | I3 and I4 as layering tests; the ASR stage's input type is "speech regions", with no diarization type in its signature |

### 3.11 Effort, model and lane briefs

| Lane | Model / effort | Depends on |
|---|---|---|
| `sx2-a` offline study and arm windows | sonnet / high | a chunk key for `b3` |
| `sx2-b` engine sharing and fallback | opus / high (job DAG, scheduler ordering) | step 3 passed |

**Brief `sx2-a` (paste):**

> Lane `sx2-a`, branch `v080/sx2-a-vad-regions`. Rules: [FP] §7.0 and §1.5 of
> `docs/design/v080_speed_experiments_plan.md`; read its §3 first. Then read
> `scripts/wn_oracle/{wn_windows.py,wn_hyp_files.py,oracle_real_faster_whisper.py,
> run-baseline3.sh,baseline3.py}`, `scripts/speaker_bank/store.py`,
> `engine/crates/ot-engine-vad/src/regions.rs`, speakrs `src/reconstruct.rs:310-345` and
> `src/pipeline/types/layout.rs`, faster-whisper 1.2.1 `faster_whisper/vad.py` and
> `transcribe.py` (how `vad_parameters` and `clip_timestamps` reach the batched pipeline: confirm
> that a dict keeps the caller's `min_silence_duration_ms` and forces
> `max_speech_duration_s` to the chunk length), the WhisperX paper's "VAD Cut & Merge" section.
> Build `scripts/vad_source/regions.py` with `study` and `windows`: the frame score and arms of
> §3.5 from bank tensors (verify first), the region rules by calling faster-whisper's own
> functions where they exist (`collect_chunks`), the two over-length split rules, the metrics
> of rows V-3 and V-4 and detection miss/false-alarm time against the union of reference turns,
> output as `ot-parity-score/v1` plus `ot-wn-file-windows/v1`. Add `--speech-regions` to the
> oracle's `hyp` and `--windows-from` to `run-baseline3.sh`. Add insertion, deletion and
> substitution counts to `scripts/parity/report.py`'s per-recording output if they are not
> there, and rules `sx2.*` to `parity_thresholds.json`.
> Tests, red first, CPU: a chunk tensor with one active frame gives one region at the right
> time (red: off by the half-frame offset); arm A1 equals `speaker_count ≥ 1` on a hand-built
> case; a 70 s region is split under both rules into windows ≤ 30 s (red: a 31 s window);
> windows written by `windows` load in `wn_hyp_files`. No audio decoding, no GPU. Pending leg:
> SX-L2. Commits: `feat(scripts): derive speech regions from the diarization segmentation` ·
> `feat(scripts): decode baseline-3 on supplied speech regions` · `feat(parity): report edit
> counts and gate the VAD source`.

**Brief `sx2-b` (paste):**

> Lane `sx2-b`, branch `v080/sx2-b-vad-shared`. Read §1.2, §3.2, §3.3, §3.9 of
> `docs/design/v080_speed_experiments_plan.md`, `docs/design/v080_cleanroom_engine_design.md`
> §4.1, §5.6, §5.9, `engine/crates/ot-engine-core/src/dag.rs`,
> `ot-engine-diar/src/{speakrs_backend.rs,runner.rs,stage.rs}`,
> `ot-engine-vad/src/{regions.rs,scan.rs}`, the Whisper planner, speakrs
> `src/pipeline.rs:96-130`, `src/pipeline/concurrent.rs`, `src/inference/segmentation/run.rs`.
> Build: a `SpeechRegions` value (sample ranges plus an optional score track) as the ASR
> planner's only speech input; a source enum resolved per job by the table of §3.2; the
> diarization stage publishes its activity as soon as frames are final; fallback to Silero on a
> diarization error or timeout with `vad_source_used = silero_fallback`; the proto field,
> feature `asr.vad_shared`, provenance; the app setting and its copy in 12 locales.
> Tests, red first: I3 (flag on, diarization off → Silero; red: ASR waits for a stage that never
> runs), I4 (layering), I7 (fake diarizer error → fallback, job succeeds), ASR-only and
> diarization-only results byte-identical with the flag on and off, activity equal to the
> Python study on the committed fixture frames. If speakrs must change, work on a local branch
> of `/mnt/nvm/repos/speakrs`, no push. No GPU. Pending legs: B3-n, SX-L2b. Commits:
> `refactor(engine): give the Whisper planner speech regions from any source` · `feat(engine):
> share the diarization speech activity with ASR` · `feat(engine): add the VAD source setting`.

---

## 4. SX-3: voiceprints from diarization's own embeddings

### 4.1 Hypothesis

1. Whenever our diarization ran, the per-speaker centroid it already computed is the
   voiceprint. No separate embedding pass is needed, and none should run.
2. A centroid, an `Embed` vector over selected windows, and a vendor-turn vector of the same
   speaker are interchangeable for matching and clustering: one model, one revision, one
   normalisation, the raw 256-d space. This has to be measured, because the three are pooled
   differently.

### 4.2 What v0.7.0 does today (code paths)

| Path | When it runs | How the vector is made | Code [S] |
|---|---|---|---|
| **Inline (the default)** | our diarization ran in the transcription task | The diarizer's centroid, taken from the diarize reply. **No `embed_window` call.** Sidecar: VBx-responsibility-weighted mean of the clustering training rows (raw 256-d, clean-frame filtered), returned un-normalised and L2-normalised by the app | `tasks/transcription/embeddings.py:68-142` and `:411-471` (`_should_use_native_embeddings`: on unless `USE_NATIVE_SPEAKER_EMBEDDINGS=false` or the index is not 256-d); diar-native `crates/diar-core/src/lib.rs:131-133, 231-237`; `vendor/speakrs/src/pipeline/clustering.rs:127` |
| Voiceprint stage | turns came from a vendor or cloud detector, the post stage, or the inline path was refused | `WeSpeakerVoiceprintExtractor`: merge adjacent turns, the five longest stretches of at least 0.5 s, each through `/embed_window` (tiled to 10 s, short clips repeated), mean, L2 | `services/voiceprint_extractor.py`; `services/speaker_embedding_service.py:406-455`; `tasks/speaker_embedding_task.py:213` |
| Reassignment | a user moves segments between speakers | one embedding from the speaker's audio | `tasks/speaker_embedding_reassignment_task.py:373` |
| Repair and migration | maintenance | the same service | `tasks/embedding_consistency_repair.py:331`; `tasks/embedding_migration_v4.py:270, 417`; `tasks/combined_speaker_analysis_task.py:164` |
| Acoustic re-check (off by default) | boundary words | `embed_window` per disputed word | `transcription/engine/gpu_stages.py:334`, `split_stages.py:283` |

Baseline-3 confirms the first row: all three files record `voiceprints provider=native
(wespeaker-voxceleb-resnet34-LM, 256-d)`, and the sidecar log of the run holds `/diarize`
requests only, no `/embed_window` [M].

The v0.8.0 tree keeps the shape: the engine's centroids become `native_speaker_embeddings`
(`backend/app/engine_client/mapping.py:64`), and the after-the-fact path calls the engine's
`Embed` with the window rule of [WE] §1.4
(`backend/app/services/voiceprint_upgrade/embed_file.py:65-90`: group, merge, five longest of
at least 0.5 s) [S].

**Three poolings of one model exist, and two of them changed between versions:**

| Id | Pooling | Producer | Bank key |
|---|---|---|---|
| P-A | VBx-weighted mean of the training rows | v0.7.0 sidecar (speakrs 0.5.0, patched) | `7af9b7dc8fba0d96` (`v070-native`, `speaker`) |
| P-B | unweighted mean of every chunk embedding assigned to the cluster, then L2 | engine, speakrs 0.8.1 `speaker_centroids()` (`src/pipeline/types/speakers.rs:35-80`) | `rust-speakrs`, `speaker` (pending) |
| P-C | mean of unit window vectors over the five longest merged stretches | `Embed` ([WE] §1.4), also the Wave E upgrade of every existing library | `rust-embed`, `speaker` (new, §4.6) |

P-A and P-B embed with the speaker's own frames as the pooling mask and exclude overlap
(`embedding_exclude_overlap: true` in community-1's config, [RC] §A.1.1). P-C pools whole
windows, so another voice inside a window leaks in. After the Wave E upgrade a library holds
P-C vectors for old files and P-B vectors for new ones, so the comparison is not optional.

### 4.3 One embedding space for every voiceprint (binding)

| Requirement | Fact today | Guard |
|---|---|---|
| Same model and revision | `wespeaker-voxceleb-resnet34-LM` as shipped in `speaker-diarization-community-1@3533c8cf`; the bank keys name the weight file by sha256 | The fingerprint below |
| **Raw space, before PLDA** | PLDA appears only inside clustering: `plda.project(&embeddings.view(), 128)` makes 128-d features for the AHC start and VBx (speakrs `src/pipeline/clustering.rs:174, 197`). Both centroid functions read the raw 256-column embeddings (`clustering.rs:219-236`, `speakers.rs:35-80`). The bank shows it by shape: `plda_features [n, 128]` f64 against `centroids [k, 256]` f32 [S] [M] | A voiceprint writer refuses any vector that is not 256-d |
| Same normalisation | L2-normalised f32; the engine says so (`centroids_normalised`, `EmbedVector` "L2-normalised") | The writer refuses a norm outside 1 ± 1e-3 |
| Same fingerprint as the LE-B upgrade | `EmbedFingerprint {embedding_model, model_revision, math, engine_version}` (`backend/app/engine_client/embed.py:74-88`) is compared with `speakers_v5` `_meta` before any write; a mismatch pauses the run ([WE] §LE-B) | **Every** write path uses that one check: `Embed` replies (today), inline centroids from a job result, vendor-turn vectors. Whether the inline path checks it today is not verified [U: `sx3-b`] |
| Pooling is recorded, not compared | n/a | Stored with the vector as `pooling` = `diar_centroid` \| `embed_windows` \| `vendor_turns`; not part of the fingerprint, because the bars of §4.5 are what make poolings comparable |

The gender head of SX-1 binds to the same fingerprint (row G-9).

### 4.4 Prior art

- community-1 documents its exclusive diarization as the bridge to transcription timestamps
  and is CC-BY-4.0 [W8]; its recipe (AHC start, PLDA, VBx, centroid assignment) is in [RC] §A.1.
- In this repository: [CR] §5.9 and §8 state that inline centroids and `Embed` vectors are "the
  same quantity" and set E8's target at cosine ≥ 0.95 between a migrated vector and the inline
  centroid; [WE] GE-4 gates the upgrade on the p1 of that cosine over 20 files; Wave 1's E3 row
  gates `Embed` against the reference model at min cosine ≥ 0.999 on identical windows;
  `backend/app/transcription/CLAUDE.md` records a different-speaker mean cosine of 0.09. SX-3
  reuses those gates and adds the pooling and vendor-turn rows; it does not invent new ones.
- No published comparison of centroid pooling against window pooling for WeSpeaker was found
  in this pass [U].

### 4.5 Measurements and pass bars (against the v070-native bank keys)

All rows are numpy over bank files (verify first). "Mapped" means the system speaker and the
reference participant it overlaps most, from the row files. Bars marked provisional follow
[FP] §3.1's rule: the first run records the value, the bar is then fixed in
`parity_thresholds.json` with a written reason.

| Row | What | Inputs | Bar |
|---|---|---|---|
| S-1 | Same windows, engine `Embed` against the v0.7.0 model | Wave 1 row E3 (exists) | min cosine ≥ 0.999 |
| S-2 | Pooling alone: P-A against P-B recomputed from **the same** stored chunk embeddings | `a0851d95e15795e9` (`embeddings`, `hard_clusters`, `train_*`, `vbx_gamma`) | min cosine ≥ 0.98 for speakers with ≥ 30 s (provisional) |
| S-3 | Engine centroid against v0.7.0's, same file, mapped speaker | `rust-speakrs` speaker rows against `7af9b7dc8fba0d96`, set `b3` | min cosine ≥ 0.95 for speakers with ≥ 30 s and purity ≥ 0.7 (E8's figure) |
| S-4 | `Embed` vector against the centroid, same file and speaker, windows from the system's own turns | `rust-embed` (segmentation `system:<key>`) against `rust-speakrs` speaker, sets `b3` and `xs8` | p1 and min ≥ `ge.migrated_vs_inline_min` ([WE] GE-4; 0.95 until S4b sets it) |
| S-5 | Separation across paths | every pair of paths, every pair of speakers within `xs8` | every same-participant cosine above every different-participant cosine; the margin reported |
| S-6 | Decision parity | `xs8` (8 meetings, 8 participants, 32 pairs): enrol each participant from three meetings with path X, query the fourth with path Y, for X, Y in {P-B, P-C, reference speaker `5d5e9edd98fa7e30`}; P-A joins on ES2004a and IS1009a | top-1 identity and band (HIGH ≥ 0.75, MEDIUM ≥ 0.50, `core/constants.py:36-37`) identical for every X, Y; `\|Δ cosine\|` ≤ 0.03 |
| S-7 | Cross-file clustering | [RC] X-3 with P-B vectors and with P-C vectors | B-cubed F equal |
| S-8 | Guards | unit tests | a 128-d vector, a non-unit vector and a foreign fingerprint are each refused |
| S-9 | No second pass | engine and Python tests on an inline job | `stage_timings["embed"]` absent or 0 and no `Embed` call issued |

Reported, not gated: P-B variants computed offline from the same tensors (weight by clean
frames; drop slots under a clean-frame floor). A better variant is an owner decision (XD-9);
nothing about stored vectors changes in v0.8.0 without it.

### 4.6 What changes for cross-file matching and clustering

- **If S-2 … S-7 pass:** nothing in thresholds or rules. Profiles and clusters mix poolings
  freely. Each stored vector gains `pooling` and the fingerprint check; that is all.
- **If S-3 fails** (v0.7.0 and engine centroids differ beyond the bar): existing v4 vectors are
  not reused as they are; the Wave E re-embed already covers this (owner answer of 2026-12-05:
  "reuse v4 vectors if S4 shows same space, else re-embed").
- **If S-4 fails** (window pooling and centroid pooling differ): the setting below goes to
  `embed`, so every file is stored with P-C and the library stays one pooling, at the cost of
  one `Embed` pass per file (measured in SX-4 row E-7). The alternative, an `Embed` mode that
  pools with the diarizer's masks, is a later design.
- **New bank producer** `rust-embed` (kind `speaker`): identity = the engine's embedding model
  by sha256, segmentation `reference-rttm`, `system:<chunk key_id>` or `vendor-sim:<recipe>`
  (SX-4), policy `select: top5_longest_merged` ([WE] §1.4) with `window_rule: tile_to_10s`. A new
  policy is a new key; nothing is overwritten.

### 4.7 Steps

| Step | Who | What | Command or file |
|---|---|---|---|
| 0 | lane `sx3-a` (CPU, **may start now**: every input is on disk) | S-2 on `b3`; P-A against the `v070-pyannote` centroids (`802ad10cf472a6b7`); S-5 across the present keys | `backend/venv/bin/python scripts/speaker_bank/space.py compare --set b3 --a <key> --b <key> --out benchmark/results/v080/sx3/<date>/` |
| 1 | coordinator, leg BK-2 ([RC]) and its `xs8` extension | `rust-speakrs` chunk keys; speaker rows derived on the CPU | `scripts/speaker_bank/run-bank.sh --gpu 1 --set small --producers rust-speakrs --models-dir <speakrs model dir>` |
| 2 | coordinator, leg **SX-L3** | `rust-embed` keys for `b3` and `xs8` from reference turns and from the system's turns | `scripts/speaker_bank/run-bank.sh --gpu 1 --set small --producers rust-embed --segmentation reference-rttm,system:<key>` (producer added by `sx3-a`; it calls the engine's `Embed` through the existing client) |
| 3 | lane `sx3-a` | S-3 … S-7 | `space.py {compare,decisions}`; `scripts/score_cluster_parity.py` |
| 4 | lane `sx3-b` | Guards, fingerprint on the inline write, `pooling`, the setting, S-8 and S-9 | §4.10 brief |
| 5 | coordinator | Record the result; fix the provisional bars | `parity_thresholds.json`, `v080_owner_decisions.md` |

### 4.8 Setting and default

`voiceprints.inline_source` (system setting) = **`centroid`** | `embed`. `centroid` is what
v0.7.0 and the engine do today. `embed` exists only as the fallback of §4.6. Engine side: no
new field (`return_centroids` and `Embed` already exist).

### 4.9 Risks

| Risk | Handling |
|---|---|
| Short or impure clusters make centroids drift | Bars apply at ≥ 30 s and purity ≥ 0.7; shorter speakers are reported with the curve that sets SX-4's minimum speech |
| Only 10 speakers in `b3` | `xs8` (32 pairs) for S-4 … S-7; AMI test-16 if a row is borderline |
| v0.7.0 native vectors exist for `b3` only | P-A rows are limited to ES2004a, IS1009a and Karpathy unless BK-1 is extended while a v0.7.0 stack is up |
| A window with a second voice (P-C) | The Embed reply's `quality` is stored; SX-4's check uses it |
| A voiceprint written without the fingerprint check | S-8; the one writer function |

### 4.10 Effort, model and lane briefs

| Lane | Model / effort | Depends on |
|---|---|---|
| `sx3-a` space comparison, `rust-embed` producer | sonnet / high | step 0 now |
| `sx3-b` guards and setting | sonnet / high (voiceprint write path, privacy invariants) | `sx3-a` rows known |

**Brief `sx3-a` (paste):**

> Lane `sx3-a`, branch `v080/sx3-a-voiceprint-space`. Rules: [FP] §7.0 and §1.5 of
> `docs/design/v080_speed_experiments_plan.md`; read its §4 first. Then
> `scripts/speaker_bank/{CLAUDE.md,keys.py,store.py,exporter.py,producers/}`, speakrs
> `src/pipeline/types/speakers.rs:20-100` and `src/pipeline/clustering.rs:120-240`, diar-native
> `vendor/speakrs/src/pipeline/clustering.rs:100-140`,
> `backend/app/services/voiceprint_upgrade/embed_file.py`,
> `backend/app/engine_client/embed.py`, `docs/design/v080_opt_waveE_plan.md` §1.4 and GE-4.
> Build `scripts/speaker_bank/space.py` (`compare`: per-speaker cosine between two keys with the
> mapping from the row files, the P-A and P-B recomputation from chunk tensors, rows S-2, S-3,
> S-4, S-5; `decisions`: row S-6 with the app's two bands) writing `ot-parity-score/v1`; the
> `rust-embed` producer (windows by importing `select_windows`, vectors from the engine's
> `Embed` client, a new policy and key); rules `sx3.*` in `parity_thresholds.json`.
> Tests, red first, CPU: P-B recomputed from a hand-built chunk tensor equals the hand value
> (red: includes unassigned slots); a 128-d key is refused by `compare` (red: silently
> truncated); two identical keys score cosine 1 and identical decisions; a key whose
> fingerprint differs is refused. Placeholder vectors in fixtures. No GPU. Pending legs: BK-2,
> SX-L3. Commits: `feat(scripts): compare voiceprint keys of the speaker bank` · `feat(scripts):
> add the Embed producer to the speaker bank` · `feat(parity): gate voiceprint space equality`.

**Brief `sx3-b` (paste):**

> Lane `sx3-b`, branch `v080/sx3-b-voiceprint-guards`. Read §4.3, §4.6, §4.8 of
> `docs/design/v080_speed_experiments_plan.md`, `backend/app/services/CLAUDE.md` (privacy
> policy), `backend/app/tasks/transcription/{embeddings.py,finalize.py,postprocess.py}`,
> `backend/app/services/voiceprint_upgrade/embed_file.py` (`write_vectors`),
> `backend/app/engine_client/{mapping.py,embed.py}`, `engine/proto/ot_engine/v1/engine.proto`
> (`Provenance`, `Centroid`).
> Build: one function that every voiceprint write calls (dimension 256, unit norm, fingerprint
> equal to the index `_meta`), used by the inline centroid path as well as `write_vectors`; the
> job result's centroids carry the same fingerprint fields as an `Embed` reply (add to
> `Provenance` if absent, regenerate stubs); `pooling` stored with each vector; the
> `voiceprints.inline_source` setting.
> Tests, red first: row S-8's three refusals (red: each accepted); an inline job issues no
> `Embed` call (S-9; red: one issued); with `embed`, the inline centroids are not written and
> the Embed vectors are. Session-lifetime rule: no engine call inside a DB session
> (`scripts/audit-session-lifetime.py`). No GPU. Commits: `fix(speakers): check the voiceprint
> fingerprint on every write path` · `feat(speakers): record how a voiceprint was pooled`.

---

## 5. SX-4: vendor speaker turns and external transcripts

### 5.1 Hypothesis

1. When a meeting vendor delivers a speaker timeline (participant plus start and end), we can
   **skip our diarization**: use their turns as the segmentation, run only `Embed` on each
   participant's turns, and get voiceprints that match stored profiles as well as full
   diarization does, at a small fraction of the cost.
2. The cases where a vendor timeline is wrong (several people on one device, overlap given to
   the "active" speaker, late or early boundaries) can be **detected from the embeddings
   themselves**, and our own diarization then runs only for the participants that need it.
3. A vendor transcript (word-timed or cue-level) can be assigned to our own speaker turns with
   the assembly code we already have, with no forced aligner.

Embeddings, voiceprints, gender and matching are always ours. Vendor names are suggestions.

### 5.2 What vendors deliver (official documentation)

| | Recall.ai (Meeting Bot API) | Microsoft Teams (Graph) | Zoom (cloud recording) | Google Meet (REST v2) |
|---|---|---|---|---|
| Request | `POST /api/v1/bot/` with `meeting_url`, `bot_name`, `join_at`, `recording_config` {`transcript`, `audio_mixed_mp3`, `audio_mixed_raw`, `audio_separate_mp3`, `audio_separate_raw`, `video_mixed_mp4`, `participant_events`, `meeting_metadata`, `realtime_endpoints`, `retention`} [W31] | `callTranscript` and `callRecording` under `/users/{id}/onlineMeetings/{id}/…`; application permissions `OnlineMeetingTranscript.Read.All`, `OnlineMeetingRecording.Read.All`, plus an application access policy [W33] [W35] | recordings API | `conferenceRecords.transcripts.entries` |
| Recording | mixed video and audio artifacts [W28] | one mixed `video/mp4` per meeting [W35] | MP4 / M4A | recording in Drive (not read) |
| **Per-participant audio** | **Yes.** `audio_separate_mp3` after the call, `audio_separate_raw` in real time ("mono 16 bit signed little-endian PCM at 16khz"). Zoom, Teams and Google Meet; not Webex or GoTo. At most 16 concurrent streams. A participant can have several parts (a new part after an unmute) [W21] [W22] | **Not through the recordings API** (none on the page; an absence, not a statement). Only application-hosted real-time media bots (.NET on Windows) see per-speaker audio [W35] [W37] [W38] | `participant_audio_files`, returned only when "Record a separate audio file of each participant" is on [W42] | none documented on the page read |
| Transcript | JSON array; each item has `participant` {`id`, `name`, `is_host`, `platform`, `extra_data`, `email`} and `words[]` {`text`, `start_timestamp`, `end_timestamp`}, each timestamp `relative` (seconds since recording began) and `absolute` [W23]. Meeting-caption transcripts are **not** word-level [W24] | `text/vtt` with `<v Speaker Name>` voice tags, **cue-level**; `metadataContent` as one JSON object per line: `startDateTime`, `endDateTime`, `speakerName`, `spokenText`, `spokenLanguage` [W33] [W34] | VTT | entries {`participant`, `text`, `languageCode`, `startTime`, `endTime`}: entry-level [W43] |
| Speaker timeline | participant plus start and end at `media_shortcuts.participant_events.data.speaker_timeline_download_url`; real-time `participant_events.speech_on` / `speech_off` [W26] | only what the VTT voice tags imply | VTT speaker names | entry participant |
| Stated limits | "speech_on indicates that audio was emitted from the participant's tile, which can include but isn't limited to speech"; `speech_off` "may arrive after the participant has stopped talking"; events and words "do not have a one-to-one relationship" [W26]. Per-stream diarization "does not distinguish between multiple people speaking from the same audio stream" [W25] | A room without voice profiles is attributed "to the space (for example, Conference Room 1)" [W39]. An admin can turn speaker attribution off (403 `SpeakerAttributionNotAllowed`) [W33] | not read | not read |
| Names and identity | participant `name`; `email` only with the calendar integration, and it can be null or wrong [W27] | `speakerName`; attendance report `attendanceRecords` with `identity.displayName`, `emailAddress`, join and leave intervals [W40] | participant names | participant resource |
| Delivery | webhooks `<artifact>.<processing\|done\|failed\|deleted>`; wait for `bot.done`; presigned download URLs; retention `timed` or `forever` [W28] [W29] [W30] | change notifications on `communications/onlineMeetings/getAllTranscripts` and `getAllRecordings`; a transcript notification is sent only if the subscription predates the transcription [W36] | webhooks (not read) | not read |
| Cost and test access | Pay As You Go: "your first 5 hours of recording are free", then $0.50 per hour; transcription $0.15 per hour [W32]. **No sandbox and no published sample artifacts were found** on the pages read; the docs show schema examples only [U] | Teams transcript and recording APIs are no longer metered since 2025-08-25 [W41] | not read | not read |

Not verified [U]: the sample rate and time alignment of Recall's MP3 parts (the page does not
state them); the "unmixed audio, up to four speakers" claim for Teams media bots; Zoom's
`TIMELINE` file; anything about Webex.

**Prior art for the method.**

- Per-stream attribution is what Recall.ai calls perfect diarization: it "transcribes each
  audio stream separately" and cannot separate people who share a stream; its hybrid mode runs
  machine diarization inside a shared stream, after the call only [W25]. SX-4's checked mode is
  the same idea with our embeddings as the detector.
- Assigning words to speaker turns by temporal overlap is the common recipe: WhisperX's
  `assign_word_speakers` sums overlap per speaker and takes the largest, with an optional
  nearest-turn fill [W44]; NVIDIA NeMo matches ASR word timestamps to diarization with a word
  anchor position (from a search summary, not the page [W45] [U]). Our port of
  `speaker_assigner.py` in `ot-engine-assemble` is the same family plus boundary smoothing.
- Word times for a transcript that has none need a forced aligner (torchaudio's CTC API, whose
  tutorial says it was removed in 2.9; Montreal Forced Aligner) [W46] [W47]. Not adopted: §5.3.

### 5.3 Design: three modes on one path

The path is the one `pipeline_plan` already plans for a vendor's speakers (`detector: asr`, then
the voiceprint step `embedding_stage`); SX-4 adds the timeline as an input and the check.

| Mode (`external_transcript.speaker_mode`) | Speaker turns | Our GPU work | Use |
|---|---|---|---|
| `diarize` (**default**) | our full diarization; the vendor transcript is assigned to our turns | diarization | always correct; what §1.2 requires to stay possible |
| `vendor_turns` | the vendor's timeline, as given | `Embed` only | cheapest; trusted sources |
| `vendor_turns_checked` | the vendor's timeline, then the multi-voice check; our diarization only for flagged recordings | `Embed`, sometimes diarization | the candidate default for sources with a timeline, if §5.6 passes |

**The Embed job (vendor turns).** One `EmbedRequest` per recording (`engine.proto:696-760`):

- `source`: the recording (mixed audio), or one request per participant stream when the vendor
  gives separate audio.
- One **voiceprint item** per participant: `item_id` = an opaque id (never the vendor's name);
  `windows` = [WE] §1.4 applied to that participant's turns (`select_windows`: merge turns closer
  than 0.5 s, keep stretches of at least 0.5 s, the five longest). The engine tiles each window
  to 10 s, repeats short clips, pools and normalises; the reply carries `quality` (mean pairwise
  cosine of the windows) for free.
- Up to twelve **probe items** per participant, one window each, 2–10 s, spread evenly over the
  participant's talk time. They exist only for the multi-voice check, because the five longest
  stretches of a shared device can all be one person.
- `request_gender` with `gender.source = voiceprint` (SX-1), or the audio model on the same
  windows.

**Minimum speech per participant.** The engine skips a window under the model's minimum
(`SKIP_REASON_TOO_SHORT`). The app stores and matches a vendor-turn voiceprint only when the
selected windows hold at least **10 s** of that participant (provisional; set by the curve of
row E-9). Below that the participant keeps the vendor's name as a suggestion and has no
voiceprint (`insufficient_speech`).

**Vendor names seed profiles; they are never applied automatically.**

| Situation | What the user sees | What is stored |
|---|---|---|
| No profile matches the voiceprint | Suggestion "<vendor name> (from the meeting)" | `suggestion_source = "vendor_participant"`, the vendor's participant id; accepting it creates or links the profile and enrols the voiceprint |
| The voiceprint matches profile P and the vendor name equals P's name | The existing voice-match outcome, marked as agreeing with the meeting name | the existing voice-match fields plus the agreement flag |
| The voiceprint matches P and the vendor name differs | A conflict notice; the match is shown as a suggestion, not applied (XD-5) | both candidates |
| One vendor participant, several voices (§5.6) | The vendor label shown as a device; no name suggested for any voice | the flag |

This keeps the standing rule (`services/speaker_matching/CLAUDE.md`): a label comes from a human
or a voiceprint. A vendor name is treated like an LLM suggestion: surfaced, never applied. Emails
are not used to link users in this experiment.

**Assigning a vendor transcript to our turns (mode `diarize`, and after a fallback).**

- *Word-timed* (Recall with a transcription provider; any BYO provider): the request's
  `ExternalTranscript` goes through `ot-engine-assemble` exactly as our own words do: word against
  exclusive-segment overlap, nearest segment for a word in a gap, then boundary smoothing
  ([CR] §5.10). WhisperX does the same by largest temporal intersection [W44].
- *Cue-level* (Teams VTT, Meet entries, Recall meeting captions): each cue goes to the speaker
  with the largest overlap; a cue whose best speaker holds under 70% of it is split at our turn
  boundaries, its text divided by character count, and marked `timing: interpolated`. There is
  no forced aligner: that is a standing owner decision (#1224), and the aligner routes in the
  literature (torchaudio's CTC API, removed in 2.9; Montreal Forced Aligner) add a model and a
  licence [W46] [W47].
- *Vendor speaker to our speaker:* the overlap-seconds matrix between the vendor's labelled
  speech and our turns, solved with `scipy.optimize.linear_sum_assignment`; a vendor name
  becomes a suggestion on our speaker when the mapping's purity is at least 0.6.
- *Clock offset:* vendor times are relative to their recording start. A single offset in ± 5 s
  is estimated by maximising the overlap of vendor speech with our speech activity on a 100 ms
  grid, recorded in the result, and flagged above 2 s.

### 5.4 Test data without a vendor account

| Need | Source on this host | Note |
|---|---|---|
| Mixed meeting audio | `/mnt/nas/datasets/speech/ami/audio/{ES2004a,IS1009a}.Mix-Headset.wav` | CC BY 4.0 |
| A "vendor speaker timeline" | the reference RTTMs (`/mnt/nas/datasets/speech/ami/references/*.rttm`, via `benchmark/parity_refs/ami`) | participant ids stand in for vendor participants |
| A "vendor transcript" | `benchmark/parity_refs/ami/<id>.json` words (`w`, `start`, `end`, `speaker`); collapsed into cues for the cue-level case | 2,614 words in ES2004a [M] |
| Enrolment set | ES2004b–d and IS1009b–d (set `xs8`: the same 8 participants) | reference speaker vectors, key `5d5e9edd98fa7e30`, pending for `xs8` |
| Our full diarization | `rust-speakrs` keys (pending BK-2); v0.7.0's: `36dbe535a96708b6`, `7af9b7dc8fba0d96` | present for the two files |
| Per-participant streams | **not on this host**: only the mixed file per meeting [M]. AMI publishes individual headset channels | eight files for the two meetings, CC BY 4.0, to fetch if XD-6 |
| Real vendor artifacts | none published that this pass could find [U] | the free five hours make one real set possible (XD-7); it would live under the git-ignored `benchmark/vendor_samples/`, pinned by sha256, never committed |

**Perturbations are applied to labels only. No audio is generated** (owner rule). Seeded,
named recipes over the reference timeline:

| Recipe | Simulates | Rule |
|---|---|---|
| `clean` | an ideal timeline | reference turns |
| `shift:±0.25`, `±0.5`, `±1.0` | clock offset | every boundary moved by the amount |
| `late_off:0.5`, `1`, `2` | late `speech_off` [W26] | every end extended |
| `coarse:2` | cue-level granularity | same-participant turns closer than 2 s merged; turns under 0.5 s dropped |
| `active_only` | overlap given to the active speaker | in an overlap, the earlier speaker keeps the whole region |
| `join_late:60` | wrong join time | the first 60 s of one participant removed |
| `room:A+B` | two people on one device | two participants relabelled as one; all six pairs per meeting (one mixed-gender, one same-gender at least) |

### 5.5 Metrics and pass bars

| Row | What | Bar |
|---|---|---|
| E-1 | Cosine of the vendor-turn voiceprint (`clean`) to our full-diarization centroid of the same participant, and to v0.7.0's (`7af9b7dc8fba0d96`) | the bars of S-4 and S-3 |
| E-2 | Speaker matching on `xs8`: enrol from three meetings, query the fourth with vendor-turn vectors; top-1 participant and band | `clean`: no fewer correct than the same query with full-diarization centroids. `shift` up to ± 0.5 s, `late_off` up to 1 s, `coarse:2`, `active_only`: no fewer correct. Larger perturbations reported |
| E-3 | Gender from the head on vendor-turn vectors | equal to the labels for every participant with ≥ 10 s |
| E-4 | Multi-voice detection (§5.6) | ≥ 95% of `room` participants flagged at ≤ 5% of single participants flagged, on `xs8` (provisional) |
| E-5 | After the fallback: DER inside a flagged participant's region | ≤ full diarization's DER on the same region + 2 pp (`score_diar_parity.py`, the region as `scored_region`) |
| E-6 | Transcript assignment, mode `diarize`: the reference words as the vendor transcript, assigned to our turns; WER is 0 by construction, so cpWER and WSER measure attribution alone | word-timed: WSER ≤ our own pipeline's WSER on the file + 0.5 pp (v0.7.0 pooled WSER 0.0173 [M]); cue-level: reported, target ≤ + 2 pp |
| E-7 | Cost: engine stage timings of the vendor-turn job against a full diarization job, same file, exclusive lock | wall ≤ 15% of the diarization job on each baseline-3 file [E]; GPU milliseconds reported |
| E-8 | Per-participant streams (if XD-6): the stream's voiceprint against the mixed-audio one | reported; expected higher `quality` |
| E-9 | Matching accuracy against seconds of speech used (2, 5, 10, 20, 40 s; reference turn vectors re-pooled, no model run) | sets the minimum speech; the smallest amount with no loss against 40 s |
| E-10 | Standalone | invariants I1, I2, I5 with the vendor-turn request; no ASR and no diarization model loaded in `vendor_turns` |

### 5.6 Failure cases of vendor timelines, and the measured fallback

| Failure | Effect on a vendor-turn voiceprint | Detection | Fallback |
|---|---|---|---|
| Several people on one device | one participant, a mixture vector that matches nobody well or the loudest person | within-participant spread (below) | our diarization for that recording; the participant's region is re-split into our speakers |
| Overlap given to the active speaker | another voice inside some windows | lower `quality`; usually tolerated (E-2, `active_only`) | none unless flagged |
| Late `speech_off`, early `speech_on`, noise events | silence or noise inside windows | the engine's repeat-fill and the five-longest rule absorb some; E-2 measures | none; windows are trimmed to our speech activity when our diarization ran |
| Wrong join or leave time, a missing participant | a participant with too little speech, or speech with no participant | `insufficient_speech`; talk time not covered by any participant | uncovered speech above 5% of the recording triggers our diarization |
| The vendor's diarization is itself a model (machine diarization) | all of the above, at random | the same check | the same |

**The check.** For each participant, from the probe vectors (up to twelve unit vectors):

1. `spread` = 1 − mean pairwise cosine;
2. `min_pair` = the smallest pairwise cosine;
3. `gap` = after a spherical 2-means split, the mean within-cluster cosine minus the mean
   between-cluster cosine.

Leg SX-L4 records all three for every participant of every recipe; `sx4-a` draws the ROC for
each and for the voiceprint item's own `quality`. The statistic and threshold with the best
detection at 5% false triggers becomes the rule, if it meets E-4. A participant is flagged
only above the threshold **and** with at least four probe windows; fewer than four means
"cannot tell", which `vendor_turns_checked` treats as flagged.

**The fallback, kept simple.** A flagged recording gets one ordinary diarization-only job
(invariant I1; no new engine feature). Our turns inside the flagged participant's region
replace that participant; the other participants keep the vendor's turns. Restricting
diarization to the region is an optimisation for later, after E-5 says the simple form works.

### 5.7 Cost against a full diarization run

Full diarization of Karpathy at a 1 s step is 3,991 segmentation windows, up to three masked
embedding slots per window, and clustering: 41 s in the v0.7.0 sidecar on a loaded host [M].
The vendor-turn job for the same file is two participants × (five voiceprint windows + twelve
probes), each tiled to at most 60 ten-second tiles: tens to a few hundred embedding forwards,
no segmentation, no clustering [E]. Decode is the same in both. Row E-7 replaces this estimate
with engine timings.

### 5.8 Steps

| Step | Who | What | Command or file |
|---|---|---|---|
| 0 | lane `sx4-a` (CPU, **may start now**) | The timeline builder and recipes; the cue collapser; row E-9 from the present `turn` key on `b3` | `backend/venv/bin/python scripts/vendor_sim/timeline.py build --ref benchmark/parity_refs/ami/ES2004a.json --recipe room:FEE013+MEE014 --seed 1 --out benchmark/results/v080/sx4/<date>/timelines/` |
| 1 | coordinator, leg **SX-L4** (GPU 1, shared) | `Embed` for every recipe on `xs8` → `rust-embed` keys with segmentation `vendor-sim:<recipe>` (voiceprint and probe items); one diarization-only job per `room` recipe | `scripts/speaker_bank/run-bank.sh --gpu 1 --set xs8 --producers rust-embed --segmentation vendor-sim:<recipe file>` |
| 2 | lane `sx4-a` | Rows E-1 … E-6, E-9; the ROC and the chosen rule | `scripts/vendor_sim/score.py`; `scripts/score_diar_parity.py`; `scripts/score_asr_parity.py` |
| 3 | coordinator | Row E-7 under the exclusive lock | engine stage timings of both jobs |
| 4 | coordinator | Decide: is `vendor_turns_checked` allowed as a default for timeline sources? Open the product issue with these numbers | `gh issue create` with labels and the Roadmap project (`.github/CLAUDE.md`) |
| 5 | later lanes (their own plan, after step 4) | The import of meeting-bot artifacts (API, storage, UI, 12 locales), the `vendor_timeline` source in `pipeline_plan`, the suggestion source | not briefed here |

### 5.9 Setting and default

`external_transcript.speaker_mode` (per import source, system default) = **`diarize`** |
`vendor_turns` | `vendor_turns_checked`. Engine side: no new RPC; `Embed` items and the
diarization-only job exist. `pipeline_plan` gains the source `vendor_timeline`, pinned in
`tests/unit/test_pipeline_plan.py` like every other cell.

### 5.10 Risks

| Risk | Handling |
|---|---|
| Reference RTTMs are cleaner than any vendor timeline | The recipes; one real artifact set before the mode is a default (XD-7) |
| The check misses a same-gender, similar-voice pair on one device | E-4 lists misses by pair; `diarize` stays the default until it passes |
| AMI's mixed headset audio is cleaner than a meeting recording | Stated in the report; the real set covers it |
| Vendor names are personal data from a third party | Stored as suggestions under the existing privacy gates; never sent to a non-local LLM without the existing gate |
| A second, parallel pipeline grows | One plan cell, one voiceprint stage, one writer check (§4.3) |
| Cue splitting by character count puts words in the wrong turn | E-6 measures it; the cue-level case is marked `interpolated` |
| Separate streams change the audio the voiceprint is made from | E-8; the fingerprint is the same, `pooling` records `vendor_turns` |

### 5.11 Effort, model and lane brief

| Lane | Model / effort | Depends on |
|---|---|---|
| `sx4-a` simulator, scorer, detector study | sonnet / high | step 0 now; step 2 after SX-L4 and the `rust-embed` producer of `sx3-a` |

**Brief `sx4-a` (paste):**

> Lane `sx4-a`, branch `v080/sx4-a-vendor-turns`. Rules: [FP] §7.0 and §1.5 of
> `docs/design/v080_speed_experiments_plan.md`; read its §5 first. Then
> `scripts/parity/{schema.py,diar_metrics.py,region.py}`, `scripts/speaker_bank/{store.py,
> labels.py}`, `backend/app/services/voiceprint_upgrade/embed_file.py` (`select_windows`),
> `backend/app/services/pipeline_plan.py`, `engine/proto/ot_engine/v1/engine.proto`
> (`EmbedRequest`, `EmbedItem`, `EmbedVector`, `ExternalTranscript`), Recall.ai's "Speaker
> timeline", "Diarization" and "Download schemas" pages, Microsoft Graph `callTranscript`, the
> scipy page for `linear_sum_assignment`, the scikit-learn page for `roc_curve`.
> Build `scripts/vendor_sim/timeline.py` (`build`: reference RTTM → `ot-vendor-timeline/v1`
> with the seeded recipes of §5.4; `cues`: reference words → cue-level transcript; `items`: a
> timeline → voiceprint and probe windows per participant) and `scripts/vendor_sim/score.py`
> (rows E-1 … E-6 and E-9, the three spread statistics, the ROC, the vendor-to-our speaker
> assignment, the offset estimate) writing `ot-parity-score/v1`; register the schema id in
> `scripts/parity/schema.py`; rules `sx4.*` in `parity_thresholds.json`.
> Tests, red first, CPU: `room:A+B` leaves the union of speech unchanged and one participant
> fewer (red: turns dropped); `shift:+0.5` moves every boundary by 0.5 s and clamps at 0 and at
> the duration; probe windows never overlap another participant's turn under `clean`; the
> assignment on a hand-built matrix equals the known optimum; a planted two-voice set of
> placeholder vectors is flagged and a one-voice set is not (red: a threshold that flags
> nothing); the offset estimator recovers a planted 1.3 s shift. Labels only: generate no
> audio. No GPU. Pending leg: SX-L4. Commits: `feat(scripts): simulate vendor speaker
> timelines from reference turns` · `feat(scripts): score vendor-turn voiceprints and the
> multi-voice check` · `feat(parity): gate the vendor-turn path`.

---

## 6. Sequencing, legs and effort

### 6.1 Order

```text
now (CPU only, no gate):   sx1-a step 0 · sx3-a step 0 · sx4-a step 0 · sx2-a step 1 on a0851d95…
gate of §1.1 passes ─────► SX-2 step 0 (timing go/no-go, no code)
                           SX-L0 (reference keys ami, icsi) · BK-2 and extensions
                           sx1-a train/eval · SX-L1 ─► sx1-b ─► P-n (gender)
                           SX-L2 ─► (pass) sx2-b ─► B3-n, SX-L2b
                           SX-L3 ─► sx3-a rows ─► sx3-b
                           SX-L4 ─► sx4-a rows ─► product issue
```

SX-3 comes before SX-1's default and SX-4's default, because both rest on "one space".

### 6.2 Legs (coordinator only; GPU 1; never GPU 0; `~/host-coord/heavy.lock` per [M0] §1)

| Leg | After | What | Lock | Time [E] |
|---|---|---|---|---|
| SX-L0 | `sx1-a` step 0 | `reference` producer on `ami` and `icsi` (171.7 h of audio, once) | shared | 1–2 h |
| BK-2 + extension | [RC] | `rust-speakrs` chunk on `small`, then `ami-test16`, `icsi-s8` | shared | 10 + 40 min |
| SX-L1 | `sx1-a` | the audio gender model on the CPU for AMI test and `icsi-s8` speakers | shared | 20 min |
| SX-L2 | `sx2-a` | baseline-3 decode arms, two decoders | shared; exclusive for V-7 | 30 min |
| SX-L2b | `sx2-b` | engine A/B on `b3`, `ami-test16`, `icsi-s8` | shared | 60 min |
| SX-L3 | `sx3-a` | `rust-embed` keys, `b3` and `xs8` | shared | 15 min |
| SX-L4 | `sx4-a`, SX-L3 | vendor-sim `Embed` keys on `xs8`; diarization jobs for `room` recipes; E-7 | shared; exclusive for E-7 | 30 min |

Each leg runs `bank.py verify` before and after, commits only manifest lines
(`docs(benchmark): pin …`), and a red goes back to one lane with the leg's JSON.

### 6.3 Effort

| Lane | Model / effort | Size [E] |
|---|---|---|
| `sx1-a` | sonnet / high | 1 session |
| `sx1-b` | sonnet / medium | 1 session |
| `sx2-a` | sonnet / high | 1 session |
| `sx2-b` | opus / high | 1–2 sessions; only if SX-L2 passes |
| `sx3-a` | sonnet / high | 1 session |
| `sx3-b` | sonnet / high | 1 session |
| `sx4-a` | sonnet / high | 1–2 sessions |
| Phase-exit review of the four results | opus / high | one read of the score files and this plan's bars |

---

## 7. Owner decisions (recommendation first)

| Id | Question | Recommendation |
|---|---|---|
| XD-1 | Licence and home of the gender head | CC BY 4.0, embedded in the engine with a card crediting AMI, ICSI, WeSpeaker and pyannote |
| XD-2 | Fetch FLEURS audio for a multilingual gender test (metadata with gender is on the host, audio is not)? | Yes for a few languages, test only, after G-1 … G-4 pass |
| XD-3 | If SX-1 passes, keep the wav2vec2 model as the optional `audio` source? | Keep it for one release; then decide on removing its kernels and 0.19 GB |
| XD-4 | SX-2 with a quality gain but no time gain: worth it? | No. Close at step 0 unless the gain is ≥ 5% of wall time or missed speech falls by ≥ 1 pp |
| XD-5 | Vendor name and voice match disagree: apply the voice match anyway? | No: show both as suggestions |
| XD-6 | Fetch AMI's individual headset channels for ES2004a and IS1009a (eight files) to test per-participant streams? | Yes |
| XD-7 | Make one real Recall.ai artifact set with the free hours (needs an account: owner action)? | Yes, after the simulated test passes and before `vendor_turns_checked` is a default |
| XD-8 | Minimum speech for a vendor-turn voiceprint | 10 s until row E-9 sets it |
| XD-9 | Adopt a better centroid pooling if the offline rows show one? | Report only in v0.8.0; parity first |

**Owner answer (2026-12-06): all nine approved as recommended above.** XD-7 needs the owner to create the Recall.ai account when that step is reached.

None blocks the CPU steps marked "may start now".

---

## 8. Standards applied and how each is checked

| Standard | Applies to | Check |
|---|---|---|
| Docs before code; libraries before hand-rolling | every lane | `Docs:` trailer; scikit-learn for the head, calibration and ROC; scipy for assignment; faster-whisper's own `collect_chunks`; safetensors on both sides. The only hand-written metrics are ECE and the spread statistics, each with a red-first test |
| Python: ruff, ruff format, mypy, bandit | `scripts/**` | `scripts/safe-precommit.sh run --files <paths>`; no `# noqa`, no `Any` widening |
| Rust: workspace lints, `unsafe` only where already allowed | `engine/crates/**` | `scripts/engine-cargo-hook.sh fmt\|clippy\|test\|doc\|deny` |
| Contract generated from code | proto fields of SX-1, SX-2, SX-3 | `scripts/gen-engine-proto.sh`; the drift hook; new names in `FEATURES` |
| Thin handlers, settings DB-backed | the four settings | coded defaults in `core/constants.py`; no new `.env` variable |
| No DB session across slow work | `sx3-b` | `scripts/audit-session-lifetime.py` |
| Privacy gates per call | gender head, vendor names, every voiceprint write | the #1280 gate tests gain the new call sites; `assert_voiceprint_write_allowed` unchanged |
| i18n in 12 locales | every new setting label | `npm run check:i18n` through the `i18n-parity` hook |
| Tests that can fail | every lane | red first, named in each brief; `python3 scripts/audit-tests.py backend/tests` |
| One test sweep per wave | all | lanes run light checks; legs are the coordinator's |
| Nothing from a dataset in git | all | manifests and aggregates only; `test_speaker_bank_keys.py` (no pickle) |
| Files in their place | all | run output under `benchmark/results/v080/sx*/`, scratch under `.claude/tmp/`, worktrees under `.claude/worktrees/` |

---

## 9. Not verified in this pass

| Item | Who verifies |
|---|---|
| How long segmentation alone takes inside diarization (`S` of §3.3), and the engine's Silero critical-path cost | coordinator, SX-2 step 0 |
| That faster-whisper 1.2.1's batched pipeline keeps a caller's `min_silence_duration_ms` and forces `max_speech_duration_s` to the chunk length | `sx2-a` (reads the pinned source) |
| The AMI and DIHARD VAD figures for pyannote against Silero (from a search summary) | `sx2-a` reads the two papers' tables |
| Whether the inline centroid write checks the voiceprint fingerprint today | `sx3-b` |
| The sample rate and alignment of Recall.ai's separate MP3 parts; the Teams "unmixed, four speakers" claim; Zoom's timeline file | the product lanes after SX-4 step 4 |
| FLEURS' licence and fields from its dataset card (the fetch returned navigation only); Common Voice's current terms | `sx1-a`, only if XD-2 |
| The per-file cost of the sidecar's gender pass in v0.7.0 | not needed; the engine's stage timing replaces it |
| The names of AMI's individual headset files | the coordinator, if XD-6 |
| RC-1's `scripts/score_cluster_parity.py` is not in the tree at `2e3f81696` | rows G-8 and S-7 wait for it |

---

## 10. References

Repository and local sources are cited inline by path. Web sources fetched on 2026-12-06:

- [W1] Raj et al., "Probing the information encoded in x-vectors", https://arxiv.org/pdf/1909.06351
- [W2] Noé et al., "Adversarial disentanglement of speaker representation for attribute-driven privacy preservation", https://arxiv.org/html/2012.04454
- [W3] Burkhardt et al., "Speech-based Age and Gender Prediction with Transformers", https://arxiv.org/abs/2306.16962
- [W4] https://huggingface.co/audeering/wav2vec2-large-robust-24-ft-age-gender
- [W5] scikit-learn, "Probability calibration", https://scikit-learn.org/stable/modules/calibration.html
- [W6] Sanchez, Ross and Markl, "Beyond the binary", https://arxiv.org/abs/2409.13335 (search summary only)
- [W7] VoxCeleb, https://www.robots.ox.ac.uk/~vgg/data/voxceleb/vox1.html and https://www.robots.ox.ac.uk/~vgg/data/voxceleb/vox2.html
- [W8] https://huggingface.co/pyannote/wespeaker-voxceleb-resnet34-LM and https://huggingface.co/pyannote/speaker-diarization-community-1
- [W9] Bain et al., "WhisperX: Time-Accurate Speech Transcription of Long-Form Audio", https://arxiv.org/pdf/2303.00747 (read as text)
- [W10] https://raw.githubusercontent.com/m-bain/whisperX/main/whisperx/asr.py and https://raw.githubusercontent.com/m-bain/whisperX/main/whisperx/vads/silero.py
- [W11] https://github.com/m-bain/whisperX/issues/961
- [W12] https://raw.githubusercontent.com/SYSTRAN/faster-whisper/master/faster_whisper/vad.py (and `transcribe.py` beside it)
- [W13] https://huggingface.co/pyannote/segmentation-3.0
- [W14] Plaquet and Bredin, "Powerset multi-class cross entropy loss for neural speaker diarization", https://arxiv.org/abs/2310.13025
- [W15] Bredin and Laurent, https://arxiv.org/abs/2104.04045, and https://arxiv.org/html/2209.11906 (figures from a search summary)
- [W16] https://github.com/snakers4/silero-vad/wiki/Quality-Metrics and https://github.com/snakers4/silero-vad
- [W17] https://arxiv.org/html/2405.09142v1
- [W18] Barański et al., "Investigation of Whisper ASR hallucinations induced by non-speech audio", https://arxiv.org/html/2501.11378
- [W19] Koenecke et al., "Careless Whisper", https://arxiv.org/abs/2402.08021
- [W20] https://huggingface.co/prithivMLmods/Common-Voice-Gender-Detection
- [W21] https://docs.recall.ai/docs/how-to-get-separate-audio-per-participant-async
- [W22] https://docs.recall.ai/docs/how-to-get-separate-audio-per-participant-realtime.md
- [W23] https://docs.recall.ai/docs/download-schemas
- [W24] https://docs.recall.ai/docs/meeting-caption-transcription
- [W25] https://docs.recall.ai/docs/diarization
- [W26] https://docs.recall.ai/docs/speaker-timeline
- [W27] https://docs.recall.ai/docs/meeting-participant-emails.md
- [W28] https://docs.recall.ai/docs/recording-webhooks.md
- [W29] https://docs.recall.ai/docs/bot-status-change-events
- [W30] https://docs.recall.ai/docs/storage-and-playback.md
- [W31] https://docs.recall.ai/reference/bot_create (first 100,000 characters of the page)
- [W32] https://www.recall.ai/pricing
- [W33] https://learn.microsoft.com/en-us/graph/api/calltranscript-get
- [W34] https://learn.microsoft.com/en-us/graph/api/resources/calltranscript
- [W35] https://learn.microsoft.com/en-us/graph/api/callrecording-get
- [W36] https://learn.microsoft.com/en-us/graph/teams-changenotifications-callrecording-and-calltranscript
- [W37] https://learn.microsoft.com/en-us/microsoftteams/platform/bots/calls-and-meetings/requirements-considerations-application-hosted-media-bots
- [W38] https://learn.microsoft.com/en-us/microsoftteams/platform/bots/calls-and-meetings/real-time-media-concepts
- [W39] https://learn.microsoft.com/en-us/microsoftteams/rooms/voice-recognition
- [W40] https://learn.microsoft.com/en-us/graph/api/meetingattendancereport-get
- [W41] https://learn.microsoft.com/en-us/graph/metered-api-list
- [W42] https://developers.zoom.us/docs/api/meetings/ (first part of the page)
- [W43] https://developers.google.com/workspace/meet/api/reference/rest/v2/conferenceRecords.transcripts.entries
- [W44] https://github.com/m-bain/whisperX/blob/main/whisperx/diarize.py
- [W45] https://docs.nvidia.com/nemo-framework/user-guide/24.09/nemotoolkit/asr/speaker_diarization/intro.html (search summary only)
- [W46] https://docs.pytorch.org/audio/stable/tutorials/ctc_forced_alignment_api_tutorial.html
- [W47] https://montreal-forced-aligner.readthedocs.io/en/latest/first_steps/index.html

Dataset attribution (CC BY 4.0): audio and transcripts from the AMI Meeting Corpus (Carletta
et al., 2005) and the ICSI Meeting Corpus (Janin et al., 2003), University of Edinburgh;
reference transcripts and RTTMs reformatted from the NXT annotations
(`/mnt/nas/datasets/speech/README.md`).
