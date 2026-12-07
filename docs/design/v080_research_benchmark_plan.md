# v0.8.0: research benchmark and paper plan (the Rust engine paper)

Status: **plan only, nothing implemented or measured by this pass** (2026-12-06, branch
`v080/paper-benchmark-plan`, cut from `integration/v080-w9` at `4d59b0080`). Owner request
(2026-12-06): an academically strong paper on OpenTranscribe end to end, comparing three systems
with rigorous numbers. This file is the single home of that measurement programme. A fresh
agent with no conversation memory executes it from this file: §11 lists the legs in order, §12
the tooling lanes, §14 the decisions the owner still has to make.

**Execution amendment (owner, 2026-12-06): the first run is COMPRESSED into one night.** §11.0
is the schedule that is executed; §11.1-§11.3 stay as the full programme (what a later,
larger run would do) and are marked as such. Where §11.0 and an older section disagree, §11.0
wins. Sample sizes and the timing set below are therefore smaller than §3 and §3.1 describe; the
paper states the compressed design (§11.0.5) as its limitation, not the full one.

**When it runs (coordinator, 2026-12-06, supersedes "one night" and "tonight" wherever they
appear below):** the benchmark runs only after all v0.8.0 coding is finished. Until then the
tooling (`scripts/paper_benchmark.py`, PT-1..PT-7) is proven on a small selection, accuracy only,
with no timing claim and no window booked. The schedule of §11.0 is unchanged; only its start
moves.

**Status 2026-12-07 (lane PAPER, `v080/paper` from `integration/v080-w9` at `8314ed28f`).**
- Owner answers to §14: O-1 as recommended (image `fba117751168` / revision `14b9d1aec`, stack from
  `b4df535d1`); O-2 yes, full AMI test + ICSI s8; O-3 13 exclusive one-hour windows; O-6 freeze at the
  first green wave; O-7 `nvidia-ml-py` as a dev dependency, yes; O-9 Parakeet as an optional fourth arm;
  O-10 word-derived DER references primary. O-4, O-5, O-8 open.
- Built: PT-1 (`scripts/paper_benchmark.py`, `scripts/paper_bench/`), PT-2 (`bench_identity.py`
  extended identity), PT-3 (sampler through `nvidia-smi` plus the NVML energy counter; `nvidia-ml-py`
  pinned in `requirements-dev.txt`), PT-4 options `--normalizer whisper` (pinned spelling map),
  `--tcpwer-collar` and `--ref-turns words`, PT-5 (`paper_tonight_ami8`, `paper_tonight_icsi4`,
  `paper_timing_t3`, `paper_timing_t8`), PT-6 draft,
  PT-7 skeleton and `build.sh` (no `references.bib`, no docs-site page).
- Not started: no freeze tag (Wave 9 red), no leg run, no window booked.
- The paper draft now describes v0.8.0 as built; the procedure, the blockers (B-1..B-7) and the gaps
  (G-1..G-9) are in `docs/whitepaper/RUNBOOK.md`; decisions still needed before T-1 are in
  `docs/whitepaper/preregistration.md` "Open items before T-1".

Sources read for this plan (read them again before changing it):
`docs/design/v080_optimization_plan.md` (§1, §8.2 gates, §9 Wave 5),
`docs/design/v080_quantization_plan.md` (precision table, §1.1 Whisper GPU split),
`docs/design/v080_whisper_loader_and_batch_invariance_plan.md` (contract BI-1, §0 D3/D4),
`docs/design/v080_speed_experiments_plan.md` (SX-1..SX-4), `docs/design/v080_open_issues_and_m0_schedule.md`
(M0 phases), `docs/benchmark-results/v080/*`, the main checkout's
`benchmark/results/v080/baseline3/{v070-app,v080-engine-app}/` (`README.json`, `facts.json`,
`comparison.md`), `scripts/wn_oracle/*.sh` and `scripts/bench_parallel/` help texts,
`scripts/parity/*`, `scripts/score_*_parity.py`, `scripts/export_hypotheses.py`,
`scripts/bench_identity.py`, `engine/models/manifest.toml`, `engine/config/{defaults.toml,profiles/}`,
`~/host-coord/README.md`, `/mnt/nas/datasets/speech/README.md`.

---

## 0. Decisions in one screen

| # | Decision | Section |
|---|---|---|
| P1 | Three **systems under test** (SUT), each pinned by commit, image digest and model sha256: **A** v0.7.0 Python pipeline with in-process PyTorch pyannote community-1 (`ENGINE_DIARIZER_BACKEND=pyannote`) + faster-whisper; **B** v0.7.0 as configured by default, faster-whisper + the speakrs-based `diar-native` 0.3.3 sidecar; **C** the v0.8.0 Rust engine (`ot-engine`: native Whisper FP16 + speakrs + Silero VAD + gender, in one process). Plus one **ablation** B-fp16 (B with `WHISPER_COMPUTE_TYPE=float16`) so precision is not a hidden confounder. | §2 |
| P2 | **Accuracy and timing are separate legs.** Accuracy (deterministic outputs, load-independent) runs under the **shared** host lock over the full evaluation sets. Timing runs only in **exclusive ≤ 60-minute windows** booked with OpenProcessor, on a pre-registered 8-recording timing set. | §5, §6 |
| P3 | Evaluation sets: **AMI test split (16 meetings, 9.06 h)** and **ICSI s8 (8 meetings, 8.03 h)** for accuracy; **Karpathy full** as acceptance only (never tuned on, reported in its own row); **Earnings-21** only if the owner approves fetching its audio. No third-party audio or text enters git: sha256 manifests only. | §3 |
| P4 | Metrics come from **the repo's scorers** (`score_asr_parity.py`, `score_diar_parity.py`, `score_cluster_parity.py`) built on meeteval 0.4.3 and pyannote.metrics 4.2.0. Two scorer options are added, not new scorers: a Whisper-normaliser mode and a word-derived reference-turn mode (§4.3), because the current AMI DER (~0.39-0.42) is dominated by segment-level references and is not comparable with published numbers. | §4 |
| P5 | Statistics: **bootstrap over recordings** (scipy `stats.bootstrap`, paired, pooled ratio-of-sums), **equivalence tests (TOST)** for every parity claim with margins taken from the pre-existing `parity_thresholds.json`, one-sided superiority tests for speed, **Holm** correction across the claim family. Hypotheses and bars are **pre-registered** in a committed file before the first timing window. | §5.4, §7 |
| P6 | Memory claims: per-process peak VRAM by NVML for every system; the 8 GB tier is the engine under `gpu.vram_budget_mb` set to an 8 GB card's usable memory, **labelled "emulated"** in every table and figure, with an NVML check that the process never exceeded the cap. | §5.6, §8 |
| P7 | The paper lives in **`docs/whitepaper/`** (LaTeX + built PDF + `references.bib`, numbers in a generated `numbers.tex`, figures generated by script), with a docs-site page, a **peer-review pass** by a fresh opus reviewer, and the **pre-review edition frozen** in `docs/whitepaper/baseline-<date>/`. | §9, §10 |
| P8 | **First run compressed to one night (§11.0)**: 4 h of shared GPU-1 time for accuracy, two 60-minute exclusive windows for timing. Full programme: **~6 h of shared GPU-1 time** (accuracy, determinism, pilot) and **13 exclusive one-hour windows** on GPU 1 (+4 windows if OpenProcessor lends GPU 2, +~4 h shared if Earnings-21 is approved). | §11.3 |

---

## 1. Research questions and the claims the paper may make

Each question names the measurement that answers it and the claim form allowed. A claim not
listed here is not made. "Pre-registered" means the hypothesis, its test and its bar are
committed in `docs/whitepaper/preregistration.md` (lane PT-6) **before** leg T-1 starts, and its
commit hash is quoted in the paper.

| RQ | Question | Measured by | Claim form (pre-registered bar) |
|---|---|---|---|
| RQ1 Speed | How much faster is C than B and A on the same files, solo? | Legs T-A/T-B/T-C: wall time per file on timing set T, 6 timed passes per system across 2 windows | **H1:** ratio of pooled wall time B/C and A/C, one-sided 95 % bootstrap lower bound > 1.0. Report the ratio with its two-sided 95 % CI |
| RQ2 Accuracy | Does C keep (or improve) accuracy? | Legs A-A/A-B/A-C over AMI test-16, ICSI s8, Karpathy | **H2 (equivalence):** C − B within ±margin for WER (±0.003), cpWER (±0.005), DER collar 0.25 (±0.005), DER collar 0 (±0.005), JER (±0.005), word-start median (±0.010 s), by TOST at α = 0.05 (90 % paired-bootstrap CI inside the margin). If the CI lies wholly below 0, the claim becomes "better", by a one-sided test, Holm-adjusted. Margins are the `whisper.*`/`diar.*`/`wn.*` rows of `docs/benchmark-corpus/parity_thresholds.json`, fixed before this plan, quoted with their keys |
| RQ3 Memory | What does each system hold on the card? | NVML per-process samples in every T and A leg | Descriptive: peak and floor per process and stage, max over passes. **H3:** C's peak per-process VRAM < B's summed worker + sidecar peak on every file of T |
| RQ4 One consumer GPU | Does C run the whole pipeline (ASR, diarization, gender, voiceprints, text backfill models) on one 12 GB card and on an 8 GB budget with dynamic load/evict? | Leg M-1 (correctness, shared) and M-2 (timing, exclusive) | **H4:** under the emulated 8 GB cap every file of T completes, peak per-process VRAM ≤ cap, every model that loads also evicts and reloads correctly (engine metrics), and the transcript hash equals the 12 GB run's. Throughput at 8 GB vs 12 GB reported with CI, no bar |
| RQ5 Determinism and batch invariance | Is a file's result independent of its batch neighbours and of concurrency? | Result hashes from every T, C and A leg; `ot-whisper-bench determinism`; `engine_baseline3.py` identity | **H5:** for C, the canonical transcript hash of every recording is identical across all passes, windows and concurrency levels 1/4/8 (identity rate = 1.0, contract BI-1). For A and B the identity rate is measured and reported, not assumed |
| RQ6 Concurrency | How does aggregate throughput scale with concurrent files? | Legs C-A/C-B/C-C at concurrency 1, 4, 8 | **H6:** C's aggregate audio-seconds per second at c = 8 ≥ 2.0 × its c = 1 (the optimization plan §8.2 G2 target); per-file fairness (shortest file's RTF at c = 8 / solo) reported |
| RQ7 Latency per stage | Where does the time go, per stage, end to end? | Engine `StageTimings` (`engine_stage_s`) and the app's `file_pipeline_timing` (`pipeline_timing_s`) for every timed pass | Descriptive with CIs: time to transcript ready, user-perceived, fully indexed; per-stage seconds on a common stage taxonomy (§4.5) |
| RQ8 Cold start | What does the first file cost? | Leg K | **H8:** C cold start (process start → `/healthz` ready) ≤ 30 s with a warm model cache (G5 target), with and without a warm CUDA kernel cache |
| RQ9 Energy (optional) | Joules per audio hour | NVML energy counter in every T leg | Descriptive only, device-level, labelled as such |
| RQ10 Voiceprints (optional) | Are C's voiceprints as useful for cross-meeting identity as v0.7.0's? | `score_cluster_parity.py` on AMI test-16 (each series' four sessions share participants) | Equivalence on B-cubed F1 (margin set in the pre-registration, ±0.02 proposed) |

Claims the paper must **not** make: speed on hardware not measured; any number from a shared-load
run presented as a timing result; 8 GB claims without the word "emulated"; absolute WER/DER
comparisons with published numbers unless computed with the comparable normaliser and reference
(§4.3); anything about live transcription (Wave 4, separate work).

---

## 2. Systems under test, exactly reproducible

### 2.1 The three systems and the ablation

| ID | What it is | Code | Images (pin by image id; record `RepoDigests` when pushed) | Config |
|---|---|---|---|---|
| **A** | v0.7.0 Python pipeline, PyTorch diarization: faster-whisper 1.2.1 (CTranslate2) large-v3-turbo + pyannote.audio community-1 in-process (owner's GPU fork, pinned commit in `backend/requirements.txt`) | release/v0.7.0 checkout (see 2.2) | `davidamacey/opentranscribe-backend:v0.7.0` `sha256:fba117751168aebb…` (OCI label revision `14b9d1aec`) | `ENGINE_DIARIZER_BACKEND=pyannote`, `docker-compose.diar-native*.yml` **not** loaded (no sidecar on the card), else coded defaults |
| **B** | v0.7.0 default: same Whisper, diarization by the `diar-native` sidecar (`diar-server` 0.3.3, speakrs-based) | same | backend as A; `davidamacey/diar-native@sha256:3ecee445ea45…` (image id `0e347f75164d`, `/usr/local/bin/diar-server` sha256 `12b2daf3…`) | `ENGINE_DIARIZER_BACKEND=native`, overlays as `benchmark/results/v080/baseline3/v070-app/README.json` `stack.overlays` |
| **B-fp16** (ablation) | B with Whisper in FP16 instead of the auto-picked `int8_float16` | same | same | B + `WHISPER_COMPUTE_TYPE=float16` |
| **C** | v0.8.0 engine: `ot-engine` serving native Whisper large-v3-turbo FP16 (CUDA graphs, device log-mel, batch-invariant GEMMs), speakrs community-1, Silero VAD v6, gender wav2vec2, voiceprints, lazy text models | the **paper freeze commit** (2.3) | `opentranscribe-engine:<freeze>` and `opentranscribe-backend:<freeze>`, built with `./opentr.sh build` from the freeze worktree (record image ids) | `engine/config/profiles/rtx3080ti-12g.toml` + operator file; `config_effective.toml` captured per leg |

Why these four: A vs B isolates the diarization runtime (same ASR). B vs B-fp16 isolates Whisper
precision. B-fp16 vs C isolates the runtime and orchestration at equal precision. B vs C is the
"as shipped vs as shipped" headline. v0.7.0 ships Whisper as CTranslate2 `int8_float16` on
Turing and later cards (`backend/app/utils/hardware_detection.py` `_detect_optimal_compute_type`).
C runs FP16 with FP32 accumulation (`docs/design/v080_quantization_plan.md` §2 row 1). Without
B-fp16 a reviewer would rightly say the comparison mixes precision with runtime.

Optional arm **C-pk** (Parakeet TDT 0.6B v3 through the engine, the "Auto (speed)" family): run
in the accuracy legs and one timing window only if the owner wants the paper to cover both ASR
families (§14 O-9). It is not one of the three headline systems.

### 2.2 The v0.7.0 commit: a discrepancy to settle first

The brief names `a213e319d` as the v0.7.0 baseline commit. Checked on 2026-12-06:

- `a213e319d` ("chore(merge): bring in Wave 0 ASR spike harness (L0-E)") is on the **v0.8.0**
  line (`release/v0.8.0`, `integration/v080-w9`). It is **not** an ancestor of
  `release/v0.7.0` (`git merge-base --is-ancestor a213e319d b4df535d1` fails).
- The published `v0.7.0` backend image carries OCI revision **`14b9d1aec`**, an ancestor of both.
- The existing baseline-3 v0.7.0 run used **`b4df535d1`** (release/v0.7.0 head: `14b9d1aec`'s
  ML path plus six frontend ffmpeg.wasm backports). `git diff 14b9d1aec b4df535d1` over
  `backend/app/transcription`, `backend/app/tasks/transcription`, `backend/requirements*.txt` and
  `hardware_detection.py` is **empty**.
- `a213e319d` differs from `14b9d1aec` in cloud-ASR provider code (not used here) and in
  **where the `@stage_timing.stage("finalize")` decorator sits** in
  `backend/app/tasks/transcription/finalize.py`, which changes what the v0.7.0 "finalize" stage
  time covers. A per-stage comparison taken from `a213e319d` and one from `b4df535d1` are therefore
  not the same measurement.

Recommendation (owner decision O-1): pin the systems to the **published image
`fba117751168` (revision `14b9d1aec`)**, run its stack from a worktree at **`b4df535d1`**
(identical ML path; matches the existing baseline-3 numbers), and cite both hashes. Until the
combined v0.7.0 + v0.8.0 release creates a tag, the paper calls it "v0.7.0 (release candidate,
`release/v0.7.0` at `b4df535d1`)". If the owner keeps `a213e319d`, the stage-taxonomy table (§4.5)
must say which function the finalize timer wraps.

The v0.7.0 stacks need the v0.7.0 tree's own `opentr.sh` and overlays (the integration tree
deleted the `diar-native` overlay). Worktree: `git worktree add
/mnt/nvm/repos/transcribe-app/.claude/worktrees/paper-v070 b4df535d1` (detached), stack
`./opentr.sh start dev --fresh paper070 --port-offset 710 --gpu-device 1` from that worktree (A:
without the diar-native overlay flags; B: as the baseline-3 README shows). Never the live stack.

### 2.3 The v0.8.0 engine freeze

The engine keeps getting faster (decoder work, QZ-W INT8 Whisper are next). The paper measures
**one frozen commit**:

1. After the current integration wave (W9) is green and merged, the coordinator creates an
   annotated tag `paper/v080-sut-<YYYYMMDD>` on that merge commit (`git tag -a`, local only, never
   pushed without the owner's word).
2. Every C leg runs from a worktree at that tag
   (`.claude/worktrees/paper-v080`), stack `./opentr.sh start dev --fresh paper080
   --port-offset 720 --gpu-device 1` (engine is in the default stack per owner decision 9 of
   2026-12-06; add `--with-engine` if the freeze predates that).
3. A speed change that lands after the freeze is reported, if at all, as a dated **addendum row**
   re-running only legs T-C and C-C on a second tag. It never silently replaces frozen numbers.

### 2.4 Model revisions and precision (record, do not retype)

The paper's model table is **generated** from `engine/models/manifest.toml` at the freeze tag
(script `scripts/paper_bench/` `manifest` subcommand, PT-1), never hand-typed. At this plan's base
commit the relevant sets are:

| Set | Repository @ revision | Precision in C (card) | Same weights in A/B? |
|---|---|---|---|
| `diar` | `avencera/speakrs-models@67f963b6a1d94fcd4678948237b3cc8bd69bf1d8` (segmentation-3.0, WeSpeaker ResNet34 multimask tail, PLDA), CC-BY-4.0 | segmentation FP32, embedding TF32 + FP16 tiles, PLDA/VBx f64/f32 on host | Converted from the same pyannote community-1 weights. A uses `pyannote/speaker-diarization-community-1` through the fork; record its HF revision from the A container's cache (`huggingface-cli scan-cache` inside the container) |
| `whisper-large-v3-turbo-native` | `openai/whisper-large-v3-turbo@41f01f3fe87f28c78e2fbf8b568835947dd65ed9`, MIT | FP16 storage and activations, FP32 accumulation, FP32 logits | A/B run the CTranslate2 conversion (`int8_float16`); record the CT2 model directory's sha256 manifest from the v0.7.0 model cache |
| `vad` | `SYSTRAN/faster-whisper@65882eee9f5cdbeeb2d877f1131d48cf241b327d` (Silero v6 asset), MIT | CPU FP32 | Same asset family; record |
| `gender` | `prithivMLmods/Common-Voice-Gender-Detection@ebbf41293c8dbea45c5bb0de6e3ef77bf89cc2ee`, Apache-2.0 | FP16 / FP32 acc. | Same model |
| text sets (`embed-minilm-l6`, `rerank-*`, `toxicity-*`, `gliner-pii`, `spacy`) | as in the manifest | §2 table of the quantization plan | Only for RQ4 (load/evict under the cap) and RQ7 "fully indexed" |
| `parakeet-tdt-0_6b-v3` | `avencera/parakeet-tdt-0.6b-v3-cuda@01ffcdb65d1e0087f4f12bbe87f5413f9b429626`, CC-BY-4.0 | FP16 | Only for optional C-pk |

The precision column is copied into the paper from `docs/design/v080_quantization_plan.md` §2 at
the freeze tag (and re-checked against `config_effective.toml` of the leg).

### 2.5 What every result file records (identity)

`scripts/bench_identity.py` already records commit, GPU name and PCI bus id. PT-2 extends it
(not a new tool) with: driver and CUDA UMD versions, GPU UUID, VBIOS, power limit, application
clocks, `numa_node` of the card, CPU model, core and socket count, kernel, Docker version, CPU
frequency governor, `/proc/loadavg` at start and end, a copy of `~/host-coord/heavy.lock.owner`
and `overlap.owner` at start, every image id and digest of the stack (`docker compose images`),
the freeze tag, `config_effective.toml` sha256, and `pip freeze` / `cargo tree` hashes of the
containers. Host at plan time: dual Xeon E5-2680 v3 (2 × 12 cores, 48 threads), 503 GB RAM,
driver 620.70.10, CUDA UMD 13.5, kernel 6.8.0-151, Docker 29.10.1, governor `schedutil`,
GPU 1 = RTX 3080 Ti 12 GB at PCI `00000000:04:00.0`, NUMA node 0.

---

## 3. Datasets, licences, splits

| Set | Manifest (committed) | Audio | Use | Licence and citation |
|---|---|---|---|---|
| AMI test (16 meetings, 9.06 h, 3-4 speakers) | `docs/benchmark-corpus/parity_ami_test16.json` | `/mnt/nas/datasets/speech/ami/audio/*.Mix-Headset.wav` | Accuracy (all systems), RQ10 clustering, 3 recordings in timing set T | CC BY 4.0. Carletta et al. 2005. Split: AMI Full-corpus-ASR test. Do not use the OpenSLR mirror (older non-commercial licence) |
| ICSI s8 (8 meetings, 8.03 h, 6-7 speakers) | `docs/benchmark-corpus/parity_icsi_s8.json` (rule: sorted by meeting id, every 9th) | `/mnt/nas/datasets/speech/icsi/audio/*.interaction.wav` | Accuracy; 3 recordings in T; out-of-domain check for the diarization models (§6) | CC BY 4.0. Janin et al. 2003 |
| Karpathy full (66.5 min, 2 speakers) | `docs/benchmark-corpus/parity_karpathy.json`, refs `parity_refs_karpathy.sha256` | main checkout `benchmark/diarization-boundary/karpathy/karpathy_kwSVtQ7dziU/` | **Acceptance only**, in T; hand-labelled word times make it the word-timing anchor. Reported in its own row, never pooled with AMI/ICSI, never tuned on | Third-party recording: publish only metrics, never audio, text or derived transcripts |
| Earnings-21 (44 calls, ~39 h) | to be added: `parity_earnings21.json` (PT-5) | **not fetched**: the NAS copy has transcripts and RTTMs only, no media | Optional accuracy leg A-E (WER, cpWER, DER) if O-5 approves | Transcripts CC BY-SA 4.0 (`earnings21/LICENSE.md`); check the audio's own terms before fetching. Del Rio et al. 2021 |
| Duration ladder / seed videos | `parity_ladder.json`, `corpus.json` | main checkout `benchmark/test_audio/` | **Not used in the paper**: third-party media with unclear redistribution and no references | — |

Rules:
- Reference word files are built by `scripts/parity/build_word_refs.py` and verified against the
  committed `docs/benchmark-corpus/parity_refs.sha256` before every leg (the script exits 1 on any
  drift). No reference text, transcript or audio goes into git; result directories under
  `docs/benchmark-results/` hold only scores, statistics and run facts.
- The evaluation sets are fixed by this plan **before** any paper leg runs. Nothing is dropped
  after scoring; a failed recording is a reported failure, not an exclusion.
- Every figure and table built on AMI/ICSI carries the attribution line of
  `/mnt/nas/datasets/speech/README.md` and states the changes (references re-formatted from NXT).

### 3.1 Timing set T (pre-registered, 8 recordings, 4.92 h)

`karpathy_full` (3991 s, 2 spk), `ES2004a` (1049 s), `IS1009a` (839 s), `EN2002a` (2143 s),
`TS3003a` (1506 s) from AMI test (session "a" of every series; ES2004a and IS1009a are also
baseline-3), and `Bro011` (2268 s), `Bmr013` (2907 s), `Bdb001` (3022 s) from ICSI s8 (one meeting
of each of the three meeting types). Selected by that rule, written here before any timing, so no
recording is chosen for how it times. PT-5 commits it as `docs/benchmark-corpus/paper_timing_t8.json`
(same schema as the parity manifests, pointing at the existing entries).

---

## 4. Metrics: exact definitions and tools

All scores are `ot-parity-score/v1` documents (`scripts/parity/report.py`): **pooled** over words,
errors or seconds (never a mean of per-recording rates), each metric with `value` and `n`, both
sides cropped to the reference's scored region clipped to the hypothesis duration
(`scripts/parity/region.py`). Same inputs give byte-identical files.

### 4.1 ASR (`scripts/score_asr_parity.py`)

| Metric | Definition | Library | Cite |
|---|---|---|---|
| WER | (S + D + I) / N over normalised tokens, optimal word alignment | `meeteval.wer.siso_word_error_rate` (meeteval 0.4.3) | von Neumann et al. 2023 (MeetEval) |
| cpWER | concatenated minimum-permutation WER: per-speaker concatenations, best speaker mapping | `meeteval` `cp_word_error_rate` via `backend/app/utils/diarization_metrics.cpwer` | Watanabe et al. 2020 (CHiME-6) |
| tcpWER (secondary, PT-4) | time-constrained cpWER, collar 5 s | `meeteval.wer.tcp_word_error_rate` | von Neumann et al. 2023 (CHiME-7 DASR) |
| WSER | word speaker error rate over aligned word pairs | `diarization_metrics.wser` | related to WDER, Shafey et al. 2019 |
| Word timing | on aligned word pairs: median and p90 of \|Δstart\| and \|Δend\|, share of words starting within 100 ms and 200 ms (`pct_start_within_100ms`, `_200ms`), timed coverage | `scripts/parity/align.py` + stdlib statistics | Bain et al. 2023 (WhisperX) for the motivation |

Normalisation: the repo's `score_earnings21_cpwer.normalize_token` (lowercase, strip diacritics and
punctuation, keep apostrophes) is the primary, because every existing gate uses it. PT-4 adds
`--normalizer whisper` to `score_asr_parity.py`, using the `EnglishTextNormalizer` shipped with
`transformers` (`transformers.models.whisper.english_normalizer`) and the English spelling map
from the pinned Whisper revision (add `normalizer.json` to the manifest set's files if the pinned
revision carries it; otherwise pin the file from `openai/whisper` at a commit). Both are reported;
literature comparisons use only the Whisper-normalised column (Radford et al. 2023 §4.1 explain
why WER without it is not comparable).

### 4.2 Diarization (`scripts/score_diar_parity.py`)

| Metric | Definition | Library | Cite |
|---|---|---|---|
| DER, collar 0 and 0.25 | (missed + false alarm + confusion) / reference speech, overlap scored; pyannote's `collar=0.25` removes 0.125 s each side of every reference boundary | `pyannote.metrics.diarization.DiarizationErrorRate(collar, skip_overlap=False)` with a `uem` | Fiscus et al. 2006 (NIST RT); Bredin 2017 (pyannote.metrics) |
| DER components | missed, false alarm, confusion, each as a fraction of reference speech | same, `detailed=True` | same |
| JER | mean over reference speakers of 1 − Jaccard of matched speaker time | `pyannote.metrics.diarization.JaccardErrorRate` | Ryant et al. 2019 (DIHARD II) |
| Speaker count error | \|hyp speakers − ref speakers\| per recording | `speaker_counts.json` as in baseline-3 | — |

Both the **app output** (speaker turns after word-level speaker assignment, what a user sees) and
the **raw diarization** (the diarizer's own turns: v0.7.0's sidecar RTTM / pyannote output, the
engine's `engine-rawdiar` turns from `engine_baseline3.py hyp`) are scored. The paper's headline
DER is the raw one (it compares diarizers), the app one is reported beside it.

### 4.3 Reference validity (must be settled before any accuracy leg, leg R-0)

The baseline-3 AMI DERs are 0.39-0.43 at collar 0 with **missed speech ~0.28** (ES2004a,
`v080-engine-app/facts.json`). The AMI/ICSI RTTMs on the NAS are built from **NXT segment**
start/end times (`/mnt/nas/datasets/speech/README.md`, `build_references.py`), so the pauses inside
a segment count as reference speech. Published AMI diarization numbers (pyannote 3.x/community-1
model cards, the BUT `AMI-diarization-setup`) use **word-derived ("only_words") references**. Our
absolute numbers are therefore not comparable with the literature, even though system-to-system
deltas stay valid.

PT-4 adds `--ref-turns words` to `score_diar_parity.py`: reference turns built from the reference
word times already in `ot-parity-ref/v1` (`benchmark/parity_refs/`), following the documented
construction of the BUT AMI-diarization-setup "only_words" RTTMs (read its README at a pinned
commit and cite it; implement the same merge rule, do not invent one). R-0 then:

1. Re-scores the existing baseline-3 hypotheses (v070-app, v080-engine-app) both ways (CPU only).
2. Runs system A's raw pyannote output on AMI test-16 (from leg A-A) with word-derived references
   and compares with the community-1 model card's AMI figure (same audio type: Mix-Headset). Within
   about ±2 pp is the external sanity anchor; a larger gap is investigated before publication
   (it would mean our reference, audio or scoring differs from the card's).
3. The paper reports **word-derived references as primary**, segment references as secondary
   (repo-gate continuity). O-10 asks the owner to confirm.

### 4.4 Speed, memory, energy, CPU

| Metric | Definition | Source |
|---|---|---|
| Wall per file | upload accepted → transcript ready (`pipeline_timing_s.upload_to_transcript_ready`) and benchmark wall (`bench_wall_s`, dispatch → completion) | `scripts/benchmark_parallel.py --upload` metrics + DB `file_pipeline_timing` |
| RTF | wall / audio duration; × real time = 1 / RTF. Pooled RTF over a set = Σ wall / Σ duration | derived |
| Aggregate throughput (concurrency) | Σ audio seconds / batch wall (first dispatch → last completion) | `benchmark_parallel.py` batch metrics |
| Stage seconds | engine `StageTimings` (`engine/crates/ot-engine-core/src/job.rs:122`; `engine_stage_s`), app `pipeline_timing_s` | engine result + DB |
| Peak VRAM | max over 100 ms NVML samples of **per-process** used memory (`nvmlDeviceGetComputeRunningProcesses`), summed over the system's processes (A: GPU worker; B: worker + sidecar; C: engine + any Python GPU process). Device `memory.used` also recorded | sampler, PT-3 |
| VRAM floor | per-process used memory after warm-up, idle, models resident | sampler |
| Energy | Δ of `nvmlDeviceGetTotalEnergyConsumption` (mJ, whole device) over the file's wall; also minus idle power × wall ("incremental"). Device-level by construction: valid only in an exclusive window with nothing else on GPU 1 | sampler |
| GPU utilisation, SM clock, memory clock, temperature, throttle reasons | NVML, 100 ms | sampler |
| CPU time | Δ of cgroup v2 `cpu.stat` `usage_usec` per container over the file (exact, not sampled `docker stats`) | sampler, PT-3 |
| Host RSS peak | cgroup `memory.peak` per container | sampler |
| Cold start | container start → `/healthz` ready; → first transcript of ES2004a | leg K |

### 4.5 Common stage taxonomy (RQ7)

The two architectures name stages differently. The paper maps both onto: **ingest/decode**
(upload, ffmpeg or `ot-engine-audio` decode, resample) → **VAD** → **ASR** (including word
alignment) → **diarization** → **speaker assignment** → **finalize** (DB writes) →
**post-process** (gender, voiceprints) → **indexing** (OpenSearch, embeddings). PT-1 writes the
mapping as data (`scripts/paper_bench/stages.py`), each row naming the v0.7.0 timer (function and
decorator at the pinned commit) and the engine `StageName`. v0.7.0 runs ASR and diarization in
parallel chains (`diarize_request_to_join`), so stage sums exceed wall: the figure shows the
**critical path** and the per-stage busy time separately.

### 4.6 Determinism (RQ5)

Canonical transcript hash: sha256 of the `ot-parity-hyp/v1` document with keys sorted, floats as
written by the exporter (`scripts/export_hypotheses.py`), timestamps of the run removed. Identity
rate = share of (recording, pass-pair) with equal hashes. For C, also
`ot-whisper-bench determinism --device cuda` (window level, G = 1 vs G = 8) and
`engine_baseline3.py table`'s `identity_failures` (solo vs concurrent). Prior evidence to cite:
`benchmark/results/v080/baseline3/ln-d-engine-630d0065f-r2/identity.json` (before WL-B, solo and
concurrent differed on all three baseline-3 files), and WL-B's measured invariance cost (1.4 % of
throughput, owner decision OD-1 of 2026-12-06).

---

## 5. Protocol

### 5.1 Host booking (shared host with OpenProcessor)

Rules from `~/host-coord/README.md` ("Fair, full use", agreed 2026-12-06), applied:

- **Timing legs (T, C, M-2, K, U)**: exclusive `flock -o ~/host-coord/heavy.lock <cmd>`, inside an
  **exclusive window booked by relay with OpenProcessor at least 30 minutes ahead, at most 60
  minutes long**. During it OpenProcessor does only niced coding and unit tests (no builds above 4
  jobs, no container starts or stops). Write `~/host-coord/heavy.lock.owner` on entry, clear it on
  exit. Never use `yield-to-opentranscribe` without the owner's word.
- **Accuracy and correctness legs (R, A, B, M-1, pilot)**: shared
  `flock -o -s ~/host-coord/heavy.lock nice -n 19 <cmd>`, one line in `~/host-coord/overlap.owner`
  (project, what, true core count, since), added and removed under
  `flock ~/host-coord/overlap.owner.lock`. Start only with 1-minute load ≤ 40, keep the host ≤ 44.
- `-o` on every `flock`: the engine's sandboxed decoder child refuses inherited fds > 2.
- GPU 1 only. **Never GPU 0.** GPU 2 only after OpenProcessor confirms by relay (§5.7). Every
  host-side CUDA process sets `CUDA_DEVICE_ORDER=PCI_BUS_ID`; the engine's declared-device guard
  (`gpu.declared = "00000000:04:00.0"`) refuses any other card.
- Orphan check (owner rule) at the start and end of every leg; the sampler and every stack started
  by a leg are stopped by that leg (`./opentr.sh stop --fresh <name>`), never by signalling processes.

### 5.2 Pre-window checklist (scripted in `paper_bench run --preflight`, PT-1)

Refuse to start a timed pass unless: 1-minute load ≤ 8 (the window's quiet target; record the
value either way); `nvidia-smi --id=1 --query-compute-apps` lists only the SUT's processes; GPU 1
temperature ≤ 50 °C after a 120 s idle settle; no throttle reason active at idle; the SUT stack is
healthy; references verify against their sha256 manifest; the freeze tag and image ids match the
pre-registration. The check result is written into the run file.

### 5.3 Run structure inside a window

- One system per window (the stacks cannot share the 12 GB card fairly).
- **Warm-up:** one full untimed pass over T (models loaded, kernels compiled, page cache warm).
  Warm numbers are the headline; cold numbers come only from leg K.
- **Timed passes:** 3 per window, each over all 8 recordings of T, **in a random order drawn per
  pass from a seed recorded in the schedule** (`paper_bench schedule --seed`), one file at a time
  (`--sequential`), 10 s cooldown between files.
- **Two windows per system**, on different days or at different times of day, in an **ABBA order
  across systems** (e.g. C, B, B, C; A, B-fp16, B-fp16, A), so slow drift of the host does not
  line up with one system. 6 timed passes per system per recording in total.
- A pass with a throttle reason (thermal or power) on any sample, or 1-minute load > 12 at any
  point, is **kept and flagged**; the analysis reports results with and without flagged passes.
  Nothing is silently discarded.

### 5.4 Statistics (`scripts/paper_bench/stats.py`, PT-1; scipy 1.18 in the backend venv)

- **Accuracy CIs:** nonparametric bootstrap over **recordings** (the independent unit), statistic =
  pooled ratio of sums (errors / reference words, error seconds / reference seconds), 10,000
  resamples, BCa intervals, fixed seed; `scipy.stats.bootstrap(..., paired=True, vectorized=False,
  method='BCa')` for system differences (each resample takes the same recordings for both
  systems). Bisani & Ney 2004 for the bootstrap in ASR evaluation; Efron & Tibshirani 1993.
  The repo already has a hand-written paired bootstrap for WSER
  (`backend/app/utils/diarization_metrics.paired_bootstrap_wser`); the paper uses the scipy one and
  PT-1 checks whether that helper's callers can move to it (no second implementation left behind).
- **Equivalence (parity claims):** two one-sided tests (Schuirmann 1987) at α = 0.05, i.e. the
  90 % paired bootstrap CI of C − B inside (−margin, +margin). "Better" requires the 95 % CI wholly
  on the good side and a Holm-adjusted p < 0.05 from a paired permutation test on per-recording
  error counts (`scipy.stats.permutation_test`, `permutation_type='samples'`).
- **Speed CIs:** hierarchical bootstrap (resample recordings, then passes within recording) of
  the pooled wall-time ratio; geometric mean of per-recording ratios reported beside it. Speedup
  claims are one-sided (H1). Run-to-run spread (coefficient of variation per recording, within and
  between windows) is reported, following Kalibera & Jones 2013 on variation at several levels.
- **Multiple comparisons:** Holm (1979) over the pre-registered family (H1-H6, H8, H10).
- **Reporting:** every number with n (recordings, passes), CI method and seed; Hoefler & Belli
  2015's rules for reporting performance results are the checklist the review pass applies.

### 5.5 Cold start (leg K)

C: stop the engine container; evict the model files from the page cache with
`os.posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED)` per file (no root needed; cite the man page);
empty `CUDA_CACHE_PATH` (cold kernel cache) or keep it (warm); start; time to `/healthz` ready and
to the first transcript of ES2004a. 5 repetitions each. A/B: restart the GPU worker (and sidecar)
with `./opentr.sh restart-backend --fresh paper070` and time to the first transcript of ES2004a,
same page-cache eviction of the model cache. Dropping the whole OS page cache needs root and is
not done; the paper says so.

### 5.6 Memory budget emulation (legs M-1, M-2)

- 12 GB: the `rtx3080ti-12g` profile as committed at the freeze tag (`vram_budget_mb = 11908`);
  `reserved_external_mb` must be 0 at the freeze (the Python GPU worker is gone in v0.8.0); record
  `config_effective.toml`.
- 8 GB emulated: `OT_ENGINE__GPU__VRAM_BUDGET_MB=7812` (8192 MiB minus the 380 MiB driver
  reserve measured on GPU 1; a real 8 GB card's reserve differs, the paper says so),
  `OT_ENGINE__GPU__RESERVED_EXTERNAL_MB=0`, headroom as the profile. Check first with
  `./opentr.sh engine --fresh paper080 config check` that the committed models fit (config check
  rejects an over-budget profile); if a pinned model cannot fit, the leg reports it as a finding.
- Workload: T through the app (which triggers ASR, diarization, gender, voiceprints and the
  post-transcript text models: embedder, toxicity, PII), solo and at concurrency 4, so the lazy text
  models must evict and reload around the pinned speech models.
- Validity checks: NVML per-process peak ≤ cap on every sample (else the emulation failed and the
  leg is red); engine metrics show load/evict counts and load seconds per model; transcript hashes
  equal to the 12 GB run.
- What it does not emulate: memory bandwidth, SM count and PCIe width of a real 8 GB card. Speed
  at 8 GB is therefore "capacity-limited speed on a 3080 Ti", never "speed on an 8 GB card".

### 5.7 Hardware matrix

| Card | Role | Condition |
|---|---|---|
| RTX 3080 Ti 12 GB (GPU 1, sm_86) | every leg | always |
| "8 GB" | M-1, M-2 | emulated on GPU 1, labelled |
| RTX A6000 48 GB (GPU 2, sm_86) | T-B, T-C, C-B, C-C replicated (4 windows) | only if OpenProcessor lends GPU 2 by relay (O-4); profile `a6000-48g` has `pending` values, which M5 fills first |
| GPU 0 | none | never |

---

## 6. Threats to validity and their controls

| Threat | Effect | Control | Residual (stated in the paper) |
|---|---|---|---|
| Shared host load (OpenProcessor, other stacks) | inflated, noisy timings | exclusive windows; preflight load and GPU-process check; load sampled every second; flagged passes reported both ways | OpenProcessor's niced coding continues during windows |
| Thermal and power state | clock drift within a window | 120 s idle settle, temperature gate, NVML clocks and throttle reasons per sample; ABBA order | clocks are not locked (`nvidia-smi -lgc` needs root) |
| Caching (page cache, CUDA kernel cache, model warm state, DB/OpenSearch state) | first-pass penalty mistaken for system speed | untimed warm-up pass; cold start measured separately (leg K) with explicit eviction; fresh stacks per system | whole-OS page-cache drop not possible without root |
| Old host CPU (2014 Haswell Xeon, dual socket, GPU on NUMA node 0) | CPU stages (decode, VAD, Python orchestration) weigh more than on a modern host; could favour the system with less CPU work | report CPU seconds per stage; state the host plainly; no CPU pinning for any system (same treatment) | generalisation to modern CPUs untested |
| Dataset overlap with training data | absolute accuracy optimistic | AMI **test** split only (pyannote segmentation lists AMI train among its training data; verify on the model cards); ICSI as a check outside that list (verify); Whisper's training set is undisclosed, so overlap cannot be ruled out. **All systems use the same weights**, so deltas are unaffected | stated as a limitation |
| Reference quality (segment-level RTTMs, NXT word times) | inflated missed speech, noisy word timing | word-derived references (§4.3); external anchor against the community-1 card; Karpathy hand labels as the timing anchor | NXT word times are themselves aligned, not hand-timed to 10 ms |
| Normalisation | WER not comparable with literature | Whisper normaliser column (§4.1) | — |
| Emulated memory cap | 8 GB claims overstated | NVML verification of the cap; "emulated" label; no speed claim for real 8 GB cards | real-card behaviour untested |
| Precision confound | speedup partly from precision | B-fp16 ablation | — |
| Baseline mis-configuration | strawman baseline | A/B run exactly as shipped (coded defaults, published image), as recorded in the existing v0.7.0 baseline-3 README; their configs are printed in an appendix | — |
| Implementation drift in C during the study | numbers from a moving target | freeze tag (§2.3); addendum rows only | — |
| Determinism of the baselines | single-run accuracy of A/B could be a lucky draw | each accuracy leg re-runs T's recordings once more; identity rate and score spread reported | — |
| Selection bias in timing set | flattering files | rule-based T fixed in this plan before measurement (§3.1) | 8 recordings |
| Researcher degrees of freedom | post-hoc metric choice | pre-registration committed before T-1 (§7) | — |

---

## 7. Pre-registration

PT-6 writes `docs/whitepaper/preregistration.md` (committed before leg T-1; its commit hash goes in
the paper's method section). It holds: RQ1-RQ10 and H1-H10 with test, α, margin and direction;
the four systems with their pins; sets and T; the statistics of §5.4; the exclusion rule
(none: flagged passes are reported both ways); what happens on a red (a failed bar is reported as
failed, the claim is dropped, not re-worded). Changes after T-1 are appended as dated amendments
with a reason, never edits.

---

## 8. Results: schema and locations

| What | Where | In git? |
|---|---|---|
| Raw hypotheses, sampler CSVs, logs, engine outputs | main checkout `benchmark/results/v080/paper/<leg>/<window-id>/` | no (git-ignored, large) |
| Per-pass run facts `ot-paper-run/v1` | `docs/benchmark-results/v080/paper/<leg>/<window-id>/run-<pass>.json` | yes |
| Score files `ot-parity-score/v1` | `docs/benchmark-results/v080/paper/<leg>/scores_<system>_<set>.json` | yes |
| Statistics `ot-paper-stats/v1` | `docs/benchmark-results/v080/paper/stats.json` | yes |
| Schedule (seeds, order, windows) | `docs/benchmark-results/v080/paper/schedule.json` | yes |
| sha256 manifest of the raw outputs | `docs/benchmark-results/v080/paper/raw.sha256` | yes |
| Paper numbers and figures | `docs/whitepaper/numbers.tex`, `docs/whitepaper/figures/*.pdf` (generated) | yes |

`ot-paper-run/v1` (one file per pass; JSON Schema in `scripts/paper_bench/schema.py`, validated on
write and on read):

```json
{
  "schema": "ot-paper-run/v1",
  "leg": "T-C", "window_id": "2026-12-08T22:00-gpu1", "pass": {"index": 2, "kind": "timed",
  "order_seed": 81723, "order": ["Bmr013", "ES2004a", "..."], "start_utc": "...", "end_utc": "..."},
  "system": {"id": "C", "code_commit": "...", "freeze_tag": "paper/v080-sut-...",
    "images": {"ot-engine": "sha256:..."}, "config_effective_sha256": "...",
    "models": [{"set": "diar", "repository": "...", "revision": "...", "files_sha256": "..."}],
    "precision": {"whisper": "f16", "segmentation": "fp32", "embedding": "tf32"}},
  "identity": {"...": "bench_identity.py block, extended per 2.5"},
  "gpu": {"index": 1, "pci_bus_id": "00000000:04:00.0", "budget_cap_mb": 11908, "emulated": false},
  "preflight": {"load1": 3.1, "gpu_temp_c": 41, "foreign_gpu_processes": 0, "ok": true},
  "files": [{"recording_id": "ES2004a", "audio_sha256": "...", "duration_s": 1049.355,
    "wall_s": 9.95, "rtf": 0.0095, "stage_s": {"asr": 3.0}, "pipeline_timing_s": {},
    "peak_vram_process_mib": 0, "peak_vram_device_mib": 0, "energy_j": 0.0,
    "energy_incremental_j": 0.0, "gpu_util_mean": 0.0, "cpu_s": {"ot-engine": 0.0},
    "rss_peak_mib": {}, "throttle_flags": [], "load1_max": 0.0, "result_sha256": "..."}],
  "raw": {"dir": "benchmark/results/v080/paper/...", "sampler_csv_sha256": "..."}
}
```

`ot-paper-stats/v1`: per (metric, system, set): point value, `n_recordings`, `n_passes`, CI
`[lo, hi]`, method, resamples, seed; per comparison: estimate, CI, p (raw and Holm), TOST result
with margin and its threshold key, verdict against the pre-registration.

---

## 9. Paper: location, build, outline

### 9.1 Location and tooling (templates read 2026-12-06, structure only, no text copied)

- `docs/whitepaper/opentranscribe_engine.tex` + built `opentranscribe_engine.pdf`, `references.bib`
  (natbib), `numbers.tex` and `figures/` generated, `preregistration.md`, `README.md` (how to build,
  what is generated, the "never hand-type a number" rule).
- Templates and what is taken from each:
  - `/mnt/nvm/repos/ortloom/docs/whitepaper/` (`ortloom_serve.tex`, `ortloom_throughput.tex`, built
    PDFs): single-author LaTeX article layout (`article`, booktabs tables, abstract with the
    measured headline, Methodology / Results / Discussion / Conclusion), the **frozen pre-review
    edition** kept in `baseline-2026-09-26/` with a README saying not to quote it, and the dated
    CHANGELOG entry (ortloom `CHANGELOG.md`, 2026-09-27) listing what the peer-review pass
    corrected. Docs-site page `docs-site/docs/white-papers.md` embedding the PDF from
    `docs-site/static/pdf/` with download and open links.
  - `/mnt/nvm/repos/triton-api/docs/paper/` (`lpr_bakeoff.tex`, `references.bib`;
    `scripts/killboy/lpr_bakeoff/paper_numbers.py`): `natbib` + `references.bib`, and the rule that
    every metric in the text comes from a generated `numbers.tex` of `\newcommand` macros. (The
    brief's `/mnt/nvm/repos/triton-api/paper/` does not exist; the paper is under `docs/paper/`.)
  - `/mnt/nvm/repos/OpenProcessor/docs/WHITEPAPER.md` and `docs-site/docs/about/whitepaper.mdx`:
    the explicit **Limitations** and **Reproducibility** sections and the docs-site summary page
    ("what it covers", which data, which release).
- Build: `latexmk -pdf opentranscribe_engine.tex` (TeX Live 2026 at
  `/usr/local/texlive/2026/bin/x86_64-linux/`). PT-7 adds `scripts/paper_bench/build.sh` that
  regenerates `numbers.tex` and figures from `docs/benchmark-results/v080/paper/`, runs `latexmk`,
  and fails if any `\todo{}` or undefined reference remains. LaTeX aux files are git-ignored; the
  PDF is committed.
- Docs-site: `docs-site/docs/developer-guide/white-paper.md` (summary, embedded PDF from
  `docs-site/static/pdf/opentranscribe_engine.pdf`, link to the source), following
  `docs-site/CLAUDE.md` and its drift checks; the `docs-build` hook gates it.
- Figures: `paper_bench figures` with matplotlib 3.11 (in the backend venv), vector PDF, one
  palette for the four systems used in every figure, light-background print style; CIs drawn as
  intervals, never bars of means alone.

### 9.2 Outline mapped to measurements

| § | Section | Content | Measurements / sources |
|---|---|---|---|
| — | Abstract | headline speedup with CI, accuracy equivalence, memory, 8 GB (emulated) result, determinism | `numbers.tex` |
| 1 | Introduction | self-hosted meeting transcription with diarization on one consumer GPU; why a Python pipeline of separate model servers leaves the card idle and duplicates weights; contributions list | `docs/market-research/LITERATURE_REVIEW.md` (landscape), `docs/research/openwhispr-comparison.md` |
| 2 | Background and related work | Whisper; faster-whisper/CTranslate2; WhisperX (word alignment); pyannote.audio, powerset segmentation, VBx, WeSpeaker; speakrs/scriptrs (Rust); NeMo Parakeet TDT; inference servers (Triton, KServe Open Inference Protocol, vLLM, SGLang); batch invariance (Thinking Machines; vLLM and SGLang deterministic modes); Rust Whisper efforts | `docs/design/v080_rust_whisper_survey.md`, `v080_research_native_stt_stack.md`, `docs/TRITON_INFERENCE_RESEARCH.md` |
| 3 | The OpenTranscribe pipeline | what the product does end to end (upload → transcript with words and speakers → voiceprints → search/chat); v0.7.0 architecture (Celery chain, GPU worker, sidecar) | `docs-site/docs/developer-guide/architecture.md`, `diarization-internals.md`, `docs/market-research/SPEAKER_CLUSTERING_RESEARCH.md` (voiceprints, cross-file identity) |
| 4 | The v0.8.0 engine | one GPU-owner process per card; model registry with lazy load and eviction under a VRAM budget; device-resident PCM and log-mel; continuous batching; native Whisper kernels and CUDA graphs; contract BI-1 and the one-algorithm-per-product-key mechanism; precision per model; the Rust/Python seam | `v080_optimization_plan.md` §3, `v080_cleanroom_engine_design.md`, `v080_whisper_loader_and_batch_invariance_plan.md`, `v080_quantization_plan.md`, `docs-site/docs/developer-guide/engine-kernels.md`; word timing design from `docs/WHISPER_TIMESTAMP_DRIFT_RESEARCH.md` |
| 5 | Methodology | systems and pins (Table 1), datasets and licences (Table 2), metrics (Table 3), host and protocol, statistics, pre-registration hash | §2-§7 of this plan |
| 6 | Results: accuracy | Table 4 WER/cpWER/WSER/DER(0, 0.25)/JER per system and set with CIs; Table 5 equivalence tests; word timing on Karpathy and AMI (Fig. 1 CDF of \|Δstart\|) | legs A-*, R-0 |
| 7 | Results: speed and latency | Fig. 2 per-recording RTF per system (points + CI); Table 6 speedups with CIs; Fig. 3 stage breakdown (critical path vs busy time); B-fp16 ablation row | legs T-*, U |
| 8 | Results: memory and one consumer GPU | Table 7 floor/peak VRAM per process; Fig. 4 VRAM timeline of one file per system; 8 GB emulated: completion, evictions, reload cost, throughput ratio | legs T-*, M-1, M-2 |
| 9 | Results: concurrency and determinism | Fig. 5 aggregate throughput vs concurrency; fairness; Table 8 identity rates (solo vs concurrent, run to run, window G1 vs G8) for each system | legs C-*, B-* |
| 10 | Cold start, energy | Table 9 cold/warm start; J per audio hour (device-level) | legs K, T-* |
| 11 | Discussion | where the speed comes from (decomposition A→B→B-fp16→C); the cost of determinism; what limits a 12 GB and an 8 GB card | — |
| 12 | Threats to validity and limitations | §6 table, shortened | — |
| 13 | Reproducibility | commits, image digests, model sha256s, scripts and their invocation, data citations, where results live | §2, §8 |
| A | Appendices | full per-recording tables; configs of A/B/C; stage taxonomy mapping | generated |

Not in this paper: live transcription and live speaker ID (Wave 4), RAG/chat
(`docs/rag-research/` and `docs-site/docs/developer-guide/rag-evaluation.md` have their own
evaluation; one sentence in §3 points to them), media redaction, AWS scale-out.

### 9.3 Prior art to cite (each verified online in the review pass, with DOI or arXiv id)

- Whisper: Radford et al., "Robust Speech Recognition via Large-Scale Weak Supervision", ICML 2023.
- WhisperX: Bain, Huh, Han, Zisserman, Interspeech 2023 (arXiv 2303.00747).
- faster-whisper (SYSTRAN, GitHub, version 1.2.1); CTranslate2 (OpenNMT; Klein et al., WNGT 2020).
- pyannote.audio: Bredin et al., ICASSP 2020; Bredin, "pyannote.audio 2.1 speaker diarization
  pipeline", Interspeech 2023; Plaquet & Bredin, "Powerset multi-class cross entropy loss for
  neural speaker diarization", Interspeech 2023; the community-1 model card.
- VBx: Landini et al., Computer Speech & Language 2022. WeSpeaker: Wang et al., ICASSP 2023.
- speakrs, scriptrs, cudakit (avencera, crates.io, versions as pinned in `engine/Cargo.lock`).
- Silero VAD (GitHub, v6).
- Parakeet TDT: Xu et al., "Efficient Sequence Transduction by Jointly Predicting Tokens and
  Durations", ICML 2023; NeMo (Kuchaiev et al. 2019); parakeet-tdt-0.6b-v3 model card.
- Thinking Machines Lab, "Defeating Nondeterminism in LLM Inference" (2025); vLLM (Kwon et al.,
  SOSP 2023) and its batch-invariance docs; SGLang (Zheng et al., NeurIPS 2024) and its
  deterministic-inference post; cuBLAS reproducibility notes.
- NVIDIA Triton Inference Server; KServe Open Inference Protocol (v2) specification.
- Metrics: Fiscus et al., NIST RT-06 (DER); Bredin, pyannote.metrics, Interspeech 2017; Ryant et
  al., DIHARD II, Interspeech 2019 (JER); Watanabe et al., CHiME-6, 2020 (cpWER); von Neumann et
  al., MeetEval, CHiME-7 workshop 2023 (cpWER/tcpWER); Shafey et al., Interspeech 2019 (WDER).
- Methodology: Hoefler & Belli, SC 2015; Georges, Buytaert & Eeckhout, OOPSLA 2007; Kalibera &
  Jones, ISMM 2013; Efron & Tibshirani 1993; Bisani & Ney, ICASSP 2004; Schuirmann 1987 (TOST);
  Holm 1979; Reddi et al., MLPerf Inference, ISCA 2020 (single-stream vs offline scenarios);
  Henderson et al., JMLR 2020 (energy reporting).
- Data: Carletta et al. 2005 (AMI); Janin et al. 2003 (ICSI); Del Rio et al., Interspeech 2021
  (Earnings-21, if used); BUT AMI-diarization-setup (GitHub, pinned commit).

---

## 10. Review and publication

1. **Draft** (opus/high): fills every section from `numbers.tex` and the figures; any statement
   not yet verified is wrapped in `\todo{verify ...}`; the build refuses to finish while one
   remains.
2. **Freeze the pre-review edition:** copy `.tex` and `.pdf` to
   `docs/whitepaper/baseline-<YYYY-MM-DD>/` with a README ("pre-review; do not quote").
3. **Peer-review pass** (a fresh opus agent, high effort, not anchored on the drafter: given the
   PDF, the raw results directory and this plan, not the drafter's notes). It checks every number
   against the raw files, every reference online (DOI/arXiv/URL resolves, claim matches the source),
   every claim against the pre-registration, and the Hoefler & Belli checklist; it writes findings
   to `docs/whitepaper/review-<date>.md`.
4. **Revise**, then record the corrections as a dated entry in `CHANGELOG.md` (Keep a Changelog)
   and in the docs-site page, as ortloom did.
5. **Publish** (owner decision O-8 on venue, licence and authorship): commit the PDF and
   `docs-site/static/pdf/` copy through the normal worktree → branch → PR flow.

---

## 11. Execution plan

### 11.0 Compressed schedule: one night (owner decision, 2026-12-06; this is what runs)

#### 11.0.1 What is dropped, what stays

Dropped for the first run (each is a named later addendum, not a silent omission): Earnings-21 (A-E),
GPU 2 (G2-*), full ICSI s8, the Parakeet arm (A-pk), concurrency legs (C-A/C-B/C-C), M-1/M-2
(8 GB emulation), cold start (K), component benchmarks (U), the determinism bench (B-1) and the
separate PILOT. Research questions that **cannot** be answered tonight: RQ4 (one-card/8 GB), RQ6
(concurrency), RQ8 (cold start), RQ9/RQ10 (optional). RQ1, RQ2, RQ3, RQ5 (identity across the
repeated passes of the timing windows, solo only), RQ7 can. The `--dry-run` of each leg plays the
pilot's role (proves the tooling without a GPU); the first accuracy leg is the live proof.

#### 11.0.2 Accuracy sets (rule-based, fixed here before any leg runs)

| Set | Manifest (`docs/benchmark-corpus/`) | Rule | Recordings | Audio |
|---|---|---|---|---|
| AMI-8 | `paper_tonight_ami8.json` | `parity_ami_test16.json` sorted by recording id, every other starting at index 0 | EN2002a, EN2002c, ES2004a, ES2004c, IS1009a, IS1009c, TS3003a, TS3003c | 15,234 s = 4.23 h |
| ICSI-4 | `paper_tonight_icsi4.json` | `parity_icsi_s8.json` sorted by recording id, every other starting at index 0 | Bdb001, Bmr003, Bmr023, Bro011 | 13,124 s = 3.65 h |
| Karpathy | `parity_karpathy.json` | acceptance row, never pooled | karpathy_full | 3,991 s = 1.11 h |

Baseline-3 (`karpathy_full`, `ES2004a`, `IS1009a`) is inside this union. Sample sizes the paper
reports: **n = 8 AMI test meetings, n = 4 ICSI meetings, n = 1 Karpathy**; 8.99 h of audio per
system, B-fp16 on AMI-8 + Karpathy only (5.34 h). With n = 12 pooled meetings the bootstrap
over recordings is wide for a 6-speaker-vs-4-speaker domain split; equivalence claims (H2) at the
plan's margins may come out "not shown", which is a reportable outcome, not a failure to re-run.

#### 11.0.3 Accuracy legs: GPU 1, shared lock, back to back (budget 4 h)

Command shape, one per leg (see §12 for the driver):
`flock -o -s ~/host-coord/heavy.lock nice -n 19 scripts/paper_benchmark.py run --leg A-C`.

| Leg | System | Sets | Audio | Plan-rate estimate incl. stack bring-up |
|---|---|---|---|---|
| A-C | C | AMI-8, ICSI-4, Karpathy | 8.99 h | 0.34 h (0.038 h per audio hour, from A-C of §11.2) |
| A-B | B | same | 8.99 h | 0.49 h (0.055) |
| A-A | A | same | 8.99 h | 0.59 h (0.066; the one rate that is a guess) |
| A-Bfp16 | B-fp16 | AMI-8, Karpathy | 5.34 h | 0.31 h (0.059) |
| **Total** | | | | **1.73 h estimated, 4 h budget** (2.3 x margin for A's unknown rate, host load and 4 stack bring-ups) |

Order: C, B, A, B-fp16 (C first so the engine, the system the paper is about, has its result if
the night is cut short). Each leg: one stack bring-up, one pass per recording
(`--sequential`, scoring is load-independent), hypotheses exported, scores written, stack stopped.
Timing numbers of these legs are not used. If the first three legs finish in under 2 h, the
coordinator may extend with the unused half of each set (`--set` takes any manifest) as a dated
addendum; it never replaces the pre-registered subset.

#### 11.0.4 Timing legs: two exclusive windows of 60 minutes

Timing set **T3** (`docs/benchmark-corpus/paper_timing_t3.json`, pre-registered here): `IS1009a`
(839 s, 4 spk), `ES2004a` (1,049 s, 4 spk), `Bro011` (2,268 s, 6 spk): 4,156 s = 1.15 h. Rule:
the session-a meeting of the two shortest AMI scenario series (both are baseline-3 files) plus
the shortest recording of the ICSI-4 set, so the diarizer sees 4 and 6 speakers. Karpathy and
`TS3003a`/`EN2002a` are not timed (the first costs a window by itself).

Each window runs systems back to back, one at a time (the stacks cannot share the card), each
**session** = stack up, 1 untimed warm-up pass, **2 timed passes** over T3 in a seeded random order,
one file at a time, 5 s cooldown between files, stack down. The window order is reversed between
windows so drift does not line up with one system:

| Window | Sessions in order | Estimated use (stack up ~7 min each incl. stop, 3 passes at solo RTF C 0.015, B/B-fp16 0.025, A 0.04 plus 15 s per file) |
|---|---|---|
| W1 | C, B, A | 7+7+7 + (321+450+633) s = ~44 min |
| W2 | B-fp16, B, C | 7+7+7 + (450+450+321) s = ~41 min |

Result: C and B get 2 sessions x 2 timed passes = 4 timed passes per recording; A and B-fp16 get
1 session x 2 = 2. The driver refuses to start a session whose estimate does not fit in the time left
of the window (`--window-minutes 60`, `--window-start`), so a slow A cannot overrun the booking.
Each window is booked by relay at least 30 minutes ahead; the commands are
`flock -o ~/host-coord/heavy.lock scripts/paper_benchmark.py window --window W1` and `... --window W2`
(the whole window as ONE command: it runs its sessions in order and writes the lock owner file).
Concurrency, cold start and the 8 GB cap are not measured in these windows.

#### 11.0.5 What the paper says about the compressed design

n = 8 + 4 + 1 recordings for accuracy; 3 recordings for timing; 4 timed passes per recording for C
and B, 2 for A and B-fp16; one night, two windows, drift controlled only by the reversed order.
Equivalence claims are made with these sample sizes or not at all. Everything else in §6 holds.

### 11.1 Sequencing (full programme; the first run follows §11.0)

```text
now ─ owner decisions O-1..O-10 ─┐
     PT-1..PT-7 tooling lanes (no GPU, worktrees) ─┐
     R-0 reference validation (CPU) ───────────────┤
W9 wave green → freeze tag paper/v080-sut-<date> ──┤
                                                   ├→ PILOT (shared) → A-* accuracy (shared)
pre-registration committed (PT-6) ─────────────────┘                 → B-*, M-1 (shared)
                                         book windows → T-*, C-*, M-2, K, U (exclusive)
                                         [GPU 2 legs if lent]  [A-E if Earnings-21 approved]
stats + figures + numbers.tex → draft → freeze pre-review → review → revise → publish
```

Accuracy legs and window booking overlap: shared legs run while windows are being booked. Coding
of other v0.8.0 work continues throughout; only the exclusive windows pause heavy OpenTranscribe
work (builds, waves).

### 11.2 Legs (full programme; the first run follows §11.0)

Every leg is driven by `scripts/paper_benchmark.py run --leg <id>` (PT-1; the entry is not named `paper_bench.py` because the package `scripts/paper_bench/` would shadow it, as `benchmark_parallel.py` avoids with `bench_parallel/`), which composes the existing
tools: `./opentr.sh` (stacks), `scripts/benchmark_parallel.py --upload --sequential` (or
`--batches N`) with `--keep-uploads`, `scripts/export_hypotheses.py`, `scripts/score_asr_parity.py`,
`scripts/score_diar_parity.py`, `scripts/bench_identity.py`, the extended sampler (PT-3), and for
C `scripts/wn_oracle/engine_baseline3.py` (identity) and `./opentr.sh engine` (config, metrics).

| Leg | Kind | System(s) | What | Host time (est.) |
|---|---|---|---|---|
| R-0 | CPU, light | — | scorer options (PT-4) applied to existing baseline-3 hyps; reference sanity (§4.3 steps 1, 3) | 0.5 h, no GPU |
| PILOT | shared | A, B, C | baseline-3 once each through the full driver: proves tooling, measures A's RTF (unknown today) to confirm window sizes; results not used in the paper | ~1 h |
| A-A | shared | A | AMI test-16 + ICSI s8 + Karpathy (18.2 h audio), raw + app hyps; T re-run for identity | ~1.2 h [E: RTF ~0.03 × 1.5 shared factor + stack] |
| A-B | shared | B | same | ~1.0 h (baseline-3 RTF 0.022) |
| A-Bfp16 | shared | B-fp16 | AMI test-16 + Karpathy | ~0.6 h |
| A-C | shared | C | same as A-A | ~0.7 h (baseline-3 RTF 0.014) |
| A-E (opt.) | shared | A, B, C | Earnings-21 (~39 h audio) | ~4 h; only on O-5 |
| A-pk (opt.) | shared | C-pk | AMI test-16 + ICSI s8 + Karpathy with Parakeet v3 | ~0.4 h; only on O-9 |
| B-1 | shared | C | `ot-whisper-bench determinism --device cuda` (G1 vs G8, run to run) at the freeze; `engine_baseline3.py` solo vs concurrent on baseline-3 | ~0.5 h |
| M-1 | shared | C | 8 GB emulated: `config check`, T solo + conc 4 through the app; correctness and hashes only | ~0.6 h |
| T-A ×2 | exclusive | A | 1 warm-up + 3 timed passes over T per window | 2 windows (~45 min each) |
| T-B ×2 | exclusive | B | same | 2 windows (~35 min) |
| T-Bfp16 ×1 | exclusive | B-fp16 | 1 warm-up + 3 timed (ablation, one window) | 1 window |
| T-C ×2 | exclusive | C | same as T-A | 2 windows (~25 min) |
| C-A, C-B, C-C | exclusive | A, B, C | T at concurrency 4 and 8 (`--batches 4,8`, `--profile` from the T manifest), 1 warm-up + 3 timed each; c = 1 taken from T-* | 3 windows |
| M-2 | exclusive | C | 12 GB vs 8 GB emulated: T solo + conc 4, 3 timed each | 1 window |
| K | exclusive | A/B, C | cold start: 5 × cold, 5 × warm kernel cache for C; 5 × for B's worker restart | 1 window |
| U | exclusive | B, C components | component benchmarks without the app: `scripts/wn_oracle/run-pipeline-leg.sh --with-sweep --sets ami-test16` (ot-whisper vs faster-whisper on identical windows) and `spike-speakrs-diarize` (`tools/engine-spikes`) vs the diar-native sidecar on baseline-3 | 1 window |
| G2-* (opt.) | exclusive | B, C | T-B, T-C, C-B, C-C on GPU 2 (A6000) | 4 windows; only on O-4 |
| S | CPU | — | `paper_bench collect`, `stats`, `figures`, `numbers` | ~1 h CPU, no lock |

### 11.3 Total host time (full programme)

- **Shared GPU 1:** pilot 1 h + accuracy 3.5 h + B-1 0.5 h + M-1 0.6 h ≈ **5.6 h** (round to 6 h
  with stack bring-up), runnable beside normal work under `flock -s`.
- **Exclusive windows on GPU 1:** T 7 + C 3 + M-2 1 + K 1 + U 1 = **13 one-hour windows**
  (about 9 h of actual use; window length capped at 60 min by the host rules). At 3-4 windows a
  day (night windows preferred), **4-5 calendar days**.
- **Optional:** GPU 2 +4 windows; Earnings-21 +~4 h shared; Parakeet +0.4 h shared + 1 window.
- Estimates marked [E] in the table come from the baseline-3 runs (B RTF 0.022, C RTF 0.014 on
  GPU 1 under shared load) and a guessed A RTF; PILOT replaces the guess before windows are booked.

### 11.4 Agent effort

| Work | Model / effort | Size |
|---|---|---|
| PT-1..PT-7 tooling lanes (each in its own worktree, light checks only) | sonnet / medium (PT-1 stats: sonnet / high) | ~1-1.5 agent-days total |
| R-0, PILOT, A-*, B-*, M-1 legs | coordinator (sonnet / medium driver agent per leg) | per §11.3 |
| Exclusive windows | coordinator, booked by relay | 13 windows |
| Stats, figures, numbers | sonnet / medium | 0.5 day |
| Draft | opus / high | 1-2 days |
| Peer review | opus / high, fresh context | 0.5 day |

---

## 12. Tooling lanes (reuse first; name every file)

Find the documented pattern before writing code; each lane cites the docs pages it read in its
commit bodies (scipy.stats `bootstrap` and `permutation_test` reference pages, NVML API reference
for `nvmlDeviceGetTotalEnergyConsumption` and `nvmlDeviceGetComputeRunningProcesses`, the cgroup
v2 admin guide for `cpu.stat`/`memory.peak`, meeteval's README for tcpWER, pyannote.metrics docs,
the transformers Whisper normaliser source at the pinned version, the BUT AMI-diarization-setup
README). Lanes run unit tests and hooks on touched files only; no stacks, no GPU.

| Lane | Scope | Files | Tests (red first) |
|---|---|---|---|
| **PT-1** | `paper_bench` package: `schedule` (seeded orders, ABBA plan), `run` (one leg: preflight, stack check, drive `benchmark_parallel.py`, export, score, write `ot-paper-run/v1`), `collect`, `stats` (§5.4), `manifest` (model table from `manifest.toml`), `stages` (taxonomy §4.5), schema validation | `scripts/paper_benchmark.py` (entry, like `scripts/benchmark_parallel.py`), `scripts/paper_bench/{cli,schedule,run,collect,stats,schema,stages,manifest}.py` | `backend/tests/unit/test_paper_bench_*.py`: stats against hand-computed small cases and a known-CI fixture; schedule determinism from a seed; schema rejects a run without identity or with `emulated` missing |
| **PT-2** | extend `scripts/bench_identity.py` with the §2.5 fields | `scripts/bench_identity.py` | its existing tests + new fields |
| **PT-3** | extend the sampler in `scripts/bench_parallel/monitors.py`: NVML per-process memory, energy counter, power, clocks, temperature, throttle reasons at 100 ms; cgroup v2 `cpu.stat`/`memory.peak` deltas per container; keep the `nvidia-smi` path as fallback. Uses `nvidia-ml-py` (NVIDIA's NVML binding) if O-7 approves adding it to `backend/requirements-dev.txt`; otherwise `nvidia-smi --query-gpu=power.draw.instant,...` plus `--query-compute-apps` with trapezoid energy, labelled as sampled | `scripts/bench_parallel/monitors.py`, `requirements-dev.txt` (O-7) | unit tests on parsed fixtures; a test that the sampler names the PCI bus id it sampled |
| **PT-4** | scorer options: `score_asr_parity.py --normalizer {repo,whisper}`, tcpWER metric; `score_diar_parity.py --ref-turns {rttm,words}` | `scripts/parity/{normalize,asr_metrics,diar_metrics}.py`, the two CLIs | red-first fixtures: a reference with an intra-segment pause scores differently under `words`; Whisper normaliser maps "Mr." / numerals as the reference implementation does |
| **PT-5** | manifests: `docs/benchmark-corpus/paper_timing_t8.json`; `parity_earnings21.json` (only on O-5); a speaker-bank set for AMI test-16 (RQ10, only if kept) | `docs/benchmark-corpus/`, `scripts/parity/make_corpora.py` if it builds them | `test_parity_corpora` picks the new files up |
| **PT-6** | pre-registration document | `docs/whitepaper/preregistration.md` | review by the coordinator; committed before T-1 |
| **PT-7** | paper skeleton and build: `.tex` with every section, `references.bib`, `numbers.tex` and figure generators (`paper_bench numbers`, `paper_bench figures`), `scripts/paper_bench/build.sh`, docs-site page stub, `.gitignore` for LaTeX aux files | `docs/whitepaper/*`, `scripts/paper_bench/{numbers,figures}.py`, `docs-site/docs/developer-guide/white-paper.md` | build passes on fixture stats; build fails on an unresolved `\todo` |

Standards that apply (global CLAUDE.md, checked by the hooks and in review): Python format, lint,
mypy, docstrings, file-size guard (split `paper_bench` by concern, as listed); shell rules for
`build.sh`; no hand-rolled statistics or NVML bindings where scipy and nvidia-ml-py exist; no
second implementation of a scorer (options on the existing ones); docs-site build and drift checks
for the page; conventional commits with one scope (`feat(scripts)`, `docs(whitepaper)`).

---

## 13. Done

- Every pre-registered hypothesis has a verdict in `stats.json`, including the failed ones.
- `docs/whitepaper/opentranscribe_engine.pdf` builds from committed inputs with one command, with
  no `\todo` left, and every number in it traces to a committed results file.
- The pre-review edition is frozen, the review file exists, the corrections are in `CHANGELOG.md`.
- The docs-site page builds and links the PDF.
- Cleanup pass: the `paper-v070`/`paper-v080` worktrees removed, fresh stacks `paper070` and
  `paper080` stopped (destroyed only with the owner's OK), sampler processes gone, no lines left in
  `overlap.owner` or `heavy.lock.owner`, raw results kept only under `benchmark/results/v080/paper/`.

---

## 14. Owner decisions needed

| # | Question | Recommendation |
|---|---|---|
| O-1 | Which v0.7.0 commit is "v0.7.0 as shipped"? `a213e319d` is a v0.8.0-line commit, not on `release/v0.7.0`; its finalize stage timer differs (§2.2) | Published image `fba117751168` (revision `14b9d1aec`), stack from `b4df535d1`; cite both |
| O-2 | Evaluation scale beyond baseline-3 (the standing "testing scale = baseline-3" rule covers dev loops, not a paper) | Approve AMI test-16 + ICSI s8 for accuracy (shared, ~3.5 h) and the 8-recording T for timing |
| O-3 | Thirteen exclusive one-hour windows over 4-5 days, booked by relay with OpenProcessor | Approve; night windows first |
| O-4 | Ask OpenProcessor to lend GPU 2 (A6000) for 4 windows? | Ask once the 3080 Ti legs are done; the paper stands without it |
| O-5 | Fetch Earnings-21 audio (~39 h) after checking its terms? | Optional; adds a second domain (financial calls), ~4 h shared |
| O-6 | Engine freeze point for system C, and how later speedups (decoder, INT8 Whisper) are reported | Freeze at the W9-green merge; later speedups as dated addendum rows (T-C, C-C only) |
| O-7 | Add `nvidia-ml-py` to `backend/requirements-dev.txt` for exact energy and per-process VRAM | Yes (official NVIDIA binding; the alternative is sampled power from `nvidia-smi`) |
| O-8 | Venue, licence and authorship of the paper (docs-site only, arXiv, a workshop) | Docs-site + arXiv preprint, CC BY 4.0 text; owner as author |
| O-9 | Include Parakeet (C-pk) as a fourth, optional arm? | Yes for accuracy (cheap), one timing window |
| O-10 | Primary DER reference: word-derived (comparable with literature) vs segment-level (repo gates) | Word-derived primary, segment-level secondary; gates unchanged |
