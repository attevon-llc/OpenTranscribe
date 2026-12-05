# v0.8.0 optimization, Wave 0: baseline, regression gates and measurement spikes

- **Date:** 2026-12-04 (revision 2, same day: reconciliation edits E37/§5 of
  `v080_engine_plan_reconciliation.md`, the owner rulings of its §6, the native-Whisper spike from
  `v080_rust_whisper_survey.md` §8, and the efficiency spikes S12–S14 of the master plan §3.11).
- **Parent plan:** `docs/design/v080_optimization_plan.md`. The lane IDs, gates (G0, GN) and
  decisions (D1–D21) are defined there. Ruled: D1–D4, D6a, D14, D15, D17. Open: D5, D7–D13,
  D16, D18–D21.
- **Status:** executable briefs. Each lane section is meant to be handed to a fresh agent, which
  needs only this file plus the files it names.
- **Wave 0 builds no engine code.** It:
  - fixes the measurement tooling;
  - builds the regression gates every later wave is judged by;
  - writes the spike harnesses;
  - leaves the coordinator one serial measurement session (M0) on GPU 1, plus one later leg
    (M0-N) for the native-Whisper spike S11;
  - turns M0's numbers into the go/no-go table and the final thresholds (L0-G).

## 0. Rules for every Wave 0 lane

1. **Worktree, branch, target dir.** `git worktree add .claude/worktrees/<lane> -b v080/<lane>-<slug>
   release/v0.8.0`. Rust lanes use `CARGO_TARGET_DIR=<repo>/.claude/tmp/cargo-target/<lane>`.
   Remove the worktree and the target dir when the lane merges (`git worktree remove`,
   `git worktree prune`).
2. **Light checks only.** Run unit tests for the touched code, with the new test **watched
   failing first**. Run hooks on touched files with
   `scripts/safe-precommit.sh run --files <paths>`. **No stack, no GPU, no compose, no
   integration or e2e runs in a lane.** Anything that needs them is listed as "pending M0" and is
   run by the coordinator.
3. **Docs before code.** Each brief lists the pages to read. Cite them in the commit body
   (`Docs:` trailer).
4. **Commits.** One commit per concern. Conventional, ONE scope (`fix(bench): …`,
   `feat(parity): …`, `chore(ci): …`). Never `--no-verify`.
5. **GPU rules (root `CLAUDE.md`).**
   - GPU 0 is never named, reserved or monitored as a target.
   - Nothing kills a process.
   - GPU 2 is used only when `nvidia-smi` shows it idle, and only in M0, never in a lane.
6. **Datasets.**
   - AMI and ICSI at `/mnt/nas/datasets/speech/{ami,icsi}` are **CC BY 4.0**. Publishing numbers
     requires the citation in `/mnt/nas/datasets/speech/README.md`; every results page quotes it.
   - The manifest is `/mnt/nas/datasets/speech/MANIFEST.tsv`, with columns `dataset meeting_id
     audio_path sha256 bytes duration_s n_speakers n_speakers_meta split reference_txt
     reference_rttm n_words ref_last_s`.
   - AMI word times come from the NXT `words/*.words.xml` under
     `/mnt/nas/opentranscribe-benchmarks/ami/ami_public_manual_1.6.2/`. The ICSI NXT equivalent
     is under `/mnt/nas/opentranscribe-benchmarks/icsi/ICSI_plus_NXT/ICSIplus/Words/`.
   - The duration ladder is in the **main checkout only**: `/mnt/nvm/repos/transcribe-app/benchmark/test_audio`
     (`0.5h_1899s.wav`, `1.0h_3758s.wav`, `2.2h_7998s.wav`, `3.2h_11495s.wav`,
     `4.7h_17044s.wav`).
7. **Where outputs go.**
   - **Committed:** summaries under `docs/benchmark-results/v080/`, with a budget of < 20 MB in
     total.
   - **Not committed:** large raw outputs (hypothesis JSON, per-file CSVs) go to the main
     checkout's git-ignored `benchmark/results/v080/`, with a committed `sha256` manifest.
   - **Scratch:** only in `<worktree>/.claude/tmp/`, deleted at lane end.

## 1. Lane overview and order

| Lane | Can start | Blocks | Model / effort |
|---|---|---|---|
| L0-A bench tooling | now | M0 (otbench rows) | sonnet / medium |
| L0-B parity scorers (#880) | now | L0-C (CLI), M0 scoring | sonnet / high |
| L0-C gate runner + corpora | now (schemas fixed in §3.0) | M0 accuracy rows | sonnet / medium |
| L0-D spike harness: diarization side | now | M0 S1, S4/S4b, S5, S10, S14 (diar) | sonnet / high |
| L0-E spike harness: ASR side | now | M0 S2, S3, S6, S6b, S7, S8, S9, S12, S13, S14 (ASR) | sonnet / high |
| L0-F #274 dependabot fix | now | nothing | haiku / low |
| L0-H native Whisper spike S11 (3 weeks) | now | M0-N; track WN | opus / high |
| **M0** coordinator measurement session | L0-A..E merged into `release/v0.8.0` | L0-G | coordinator |
| **M0-N** coordinator leg for S11 | L0-H merged | GN planning, LN-B | coordinator |
| L0-G write-up, go/no-go, thresholds | M0 done | Wave 1 start (G0) | opus / high |

L0-A to L0-F and L0-H run in parallel, each in its own worktree. They touch disjoint files,
except that L0-A and L0-C both add tests under `backend/tests/unit/` with different filenames, and
L0-D, L0-E and L0-H share the `tools/engine-spikes/` workspace: L0-D lands the workspace scaffold
(its commit 1) first; L0-E and L0-H rebase on it and add only their own members, and the
coordinator merges them in the order D, E, H. **S11 does not block G0 or Wave 1**: M0-N runs when
L0-H reports done, and its go/no-go feeds track WN only.

---

## 2. L0-A: bench tooling (GPU targeting, faithful baseline stack, finalize timer)

### 2.1 Why

- `scripts/run_benchmark.py` phases `a6000_solo`, `dual_gpu_scale`, `gpu_split`,
  `duration_curve` and `dual_a6000` target GPU 0 (`:92-112`, `phase_env` `:507-534`).
- The bench redaction worker inherits `REDACTION_GPU_DEVICE_ID` (default `0`,
  `docker-compose.gpu.yml:65`), so even `ti_solo` **reserves GPU 0**.
- Neither `run_benchmark.py`'s `BASE_FILES` (`:43`) nor `opentr.sh bench engine`'s `BENCH_COMPOSE`
  (`opentr.sh:4179`) includes `docker-compose.diar-native.yml` / `docker-compose.diar-native-gpu.yml`.
  Every past bench row therefore measured **the PyAnnote fallback**, not v0.7.0's default native
  sidecar.
- `@stage_timing.stage("finalize")` decorates `_centroids_for_chain`
  (`backend/app/tasks/transcription/finalize.py:140`), not the save `_process_and_save_critical`
  (`:163`).

### 2.2 Read first

- `scripts/run_benchmark.py` (whole file, 798 lines).
- `opentr.sh` `bench)` arm (`:4171-4520`), `resolve_diar_native_models_dir` (`:382`), the
  diar-native auto-load block (`:745-830`), and `--gpu-device` handling (search
  `GPU_DEVICE_FLAG`).
- `docker-compose.diar-native.yml` and `docker-compose.diar-native-gpu.yml` headers, especially
  the `DIAR_NATIVE_IMAGE` and `DIAR_NATIVE_GPU` interpolation notes.
- `backend/app/core/stage_timing.py`, `backend/tests/unit/test_stage_timing.py`,
  `backend/tests/unit/test_opentr_bench_gates.py`, `test_opentr_bench_container_names.py`.

### 2.3 Changes

1. **Phase table** (`run_benchmark.py`):
   - Add `FORBIDDEN_GPUS = frozenset(int(x) for x in os.environ.get('OT_FORBIDDEN_GPUS', '0').split(',') if x)`.
   - Add `def phase_devices(phase) -> set[int]`, which returns **every** device id the phase's
     env would reserve (solo: `GPU_DEVICE_ID`, `REDACTION_GPU_DEVICE_ID`, `DIAR_NATIVE_GPU`;
     gpu-scale: scale + default + redaction + sidecar; gpu-split: transcribe + diarize +
     redaction + sidecar). Derive it **from `phase_env()`'s output**, not from a second table.
   - In `main()`, before any compose call, refuse every selected phase whose devices intersect
     `FORBIDDEN_GPUS`: `sys.exit(2)` with a message naming the phase and device.
   - Retarget:

     | Phase | New devices | Default run |
     |---|---|---|
     | `ti_solo` | 1 | yes |
     | `duration_curve` | 1 | yes |
     | `a6000_solo` | 2 | **no** (opt-in: GPU 2 only when idle) |
     | `dual_gpu_scale` | scaled 2 + default 1 | **no** |
     | `gpu_split` | transcribe 2 + diarize 1 | **no** |
     | `dual_a6000` | — | **deleted**: it needs GPU 0 + GPU 2 and cannot run on this host. Remove its branches in `phase_env`/`main` too |

   - `phase_env()` sets `REDACTION_GPU_DEVICE_ID` and `DIAR_NATIVE_GPU` explicitly to the phase's
     primary card (the diarize card for gpu-split).
   - `preflight()` warns about busy GPUs for the **selected phases' devices**, not for the
     hard-coded `('0','1')`.
2. **Faithful v0.7.0 stack:**
   - Add `docker-compose.diar-native.yml` and `docker-compose.diar-native-gpu.yml` to
     `BASE_FILES`, `GPU_SCALE_FILES` and `GPU_SPLIT_FILES`, **after** the bench overlays. This is
     the order `opentr.sh` uses (comment at `opentr.sh:610`).
   - In `phase_env()` set `DIAR_NATIVE_IMAGE=opentranscribe-backend:bench` (the image the bench
     builds) and `DIAR_NATIVE_MODELS_DIR`. Resolve the latter with the same rule as
     `resolve_diar_native_models_dir`: honour an exported value, else
     `${MODEL_CACHE_DIR:-./models}/diar-native`, with a Python port of the shell logic, cited in a
     comment.
   - Make the same change in `opentr.sh`'s `BENCH_COMPOSE` for `bench engine`, and export the
     same two variables there.
3. **Provenance assertion.** After each level, `run_level()` queries `media_file` for the run's
   files. It uses the existing psql helper in `scripts/bench_parallel/backend_api.py`. The
   provenance column is set by `storage.update_media_file_transcription_status`; find its exact
   name in `backend/app/models/media.py`.
   - It asserts that every file's diarization provider is the native sidecar.
   - If any file was served by PyAnnote, the level is recorded with `stable='fallback'` and the
     run exits non-zero at the end. A fallback row is never silently mixed into the baseline.
4. **Finalize timer.**
   - Move `@stage_timing.stage("finalize")` from `_centroids_for_chain` to
     `_process_and_save_critical`. Check that `_process_and_save_critical` does not already sit
     inside another `finalize` stage, so the stage is observed once.
   - Update the `stage_timing.py` docstring row for `finalize` if its wording names the wrong
     function.
5. **`--gpu N` override** for `bench phase <solo-phase>`, threaded through `opentr.sh`'s arg
   pass-through. It is validated against `FORBIDDEN_GPUS` like everything else.

### 2.4 Tests (red first)

New `backend/tests/unit/test_run_benchmark_gpu_targets.py`. Import `run_benchmark` the way
`test_benchmark_table.py` imports scripts (a `sys.path` insert of `scripts/`).

- `test_no_default_phase_touches_forbidden_gpu`: for each phase with `default_run=True` and each
  sweep conc, `phase_devices(phase) ∩ {0} == ∅`. **Watch it fail on the current tree**, where
  `a6000_solo` returns 0.
- `test_redaction_and_sidecar_follow_phase`: `phase_env(ti_solo)` has
  `REDACTION_GPU_DEVICE_ID == DIAR_NATIVE_GPU == '1'`.
- `test_main_refuses_forbidden_phase`: monkeypatch `OT_FORBIDDEN_GPUS=1`; selecting `ti_solo`
  exits 2 before any `compose()` call (monkeypatch `compose` to raise if called).
- `test_bench_stacks_include_diar_native`: every `*_FILES` list contains both diar-native
  overlays, after `docker-compose.bench.yml`.

Extend `backend/tests/unit/test_opentr_bench_gates.py` (a static text scan, its existing style)
so `BENCH_COMPOSE` must include both diar-native overlays.

Extend `backend/tests/unit/test_stage_timing.py`, or add `test_finalize_stage_timer.py`:

- calling `_process_and_save_critical` with its collaborators stubbed records exactly one
  `finalize` observation;
- calling `_centroids_for_chain` records none.

Watch both fail before the decorator moves.

### 2.5 Commands (lane)

```bash
cd .claude/worktrees/L0-A
backend/venv/bin/pytest -v backend/tests/unit/test_run_benchmark_gpu_targets.py \
  backend/tests/unit/test_opentr_bench_gates.py backend/tests/unit/test_stage_timing.py
scripts/safe-precommit.sh run --files scripts/run_benchmark.py opentr.sh \
  backend/app/tasks/transcription/finalize.py backend/app/core/stage_timing.py \
  backend/tests/unit/test_run_benchmark_gpu_targets.py backend/tests/unit/test_opentr_bench_gates.py \
  backend/tests/unit/test_stage_timing.py
```

The backend venv is `backend/venv/` in the main checkout. From a worktree, call it by absolute
path: `/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest`.

### 2.6 Commits

1. `fix(bench): keep every benchmark phase off GPU 0`
2. `fix(bench): run the native diarization sidecar in bench stacks`
3. `fix(bench): fail a level that fell back to PyAnnote`
4. `fix(timing): time the transcript save as the finalize stage`

**Pending M0:** a smoke level `./opentr.sh bench phase ti_solo --smoke` proves the stack starts
with the sidecar on GPU 1.

---

## 3. L0-B: parity scorers (#880)

### 3.0 Shared schemas (fixed here so L0-B and L0-C run in parallel)

**Hypothesis `ot-parity-hyp/v1`** (one JSON per recording):

```json
{"schema": "ot-parity-hyp/v1", "recording_id": "ES2004a", "system": "v070-baseline",
 "system_meta": {"commit": "…", "asr_provider": "…", "asr_model": "…", "diarization_provider": "…"},
 "audio_sha256": "…", "duration_s": 1049.2,
 "words": [{"w": "okay", "start": 1.23, "end": 1.51, "speaker": "SPEAKER_00", "p": 0.93}],
 "turns": [{"start": 0.8, "end": 4.1, "speaker": "SPEAKER_00"}]}
```

**Reference `ot-parity-ref/v1`:**

```json
{"schema": "ot-parity-ref/v1", "recording_id": "ES2004a", "corpus": "ami",
 "words": [{"w": "okay", "start": 1.20, "end": 1.49, "speaker": "FEE005"}],
 "turns_rttm": "ami/references/ES2004a.rttm", "scored_region": [0.0, 1049.2]}
```

`start`/`end` may be `null` for words without times. Timing metrics skip those words and report
`timed_coverage`.

**Score `ot-parity-score/v1`:** one object per recording plus a corpus aggregate. Every metric has
`value`, `n` and, for timing, `timed_coverage`. Keys are sorted, floats rounded to 6 dp, and the
same inputs always give byte-identical output.

### 3.1 Read first

- `scripts/diar-native-der-parity.py`: copy its shape and its **crop-the-reference** trap note.
- `backend/scripts/score_earnings21_cpwer.py` and `backend/app/utils/diarization_metrics.py`:
  reuse `cpwer` and the normaliser. Do not write a second one.
- meeteval 0.4.3 docs (cpWER, ORC-WER):
  https://github.com/fgnt/meeteval (README "cpWER"). The pinned version is
  `backend/requirements.txt:332`.
- pyannote.metrics 4.2.0 docs (DiarizationErrorRate `collar`, `skip_overlap`; JaccardErrorRate):
  https://pyannote.github.io/pyannote-metrics/. Pinned at `requirements.txt:497`.
  - #572 later removes `pyannote.audio`. **pyannote.metrics is a separate, torch-free package.**
    Note in the scorer header that it must move to `requirements-dev.txt` when #572 lands, and
    add that line to #572's exit checklist in the PR description.
- diar-native `validation/asr_timestamp_spike.py`: the SequenceMatcher word alignment and the
  timing statistics, to port.
- `/mnt/nas/datasets/speech/tools/build_references.py`: the AMI/ICSI NXT parsing to port for word
  times. It is not in a git repo, so copy the logic with an attribution comment.

### 3.2 Files

- `scripts/parity/__init__.py`
- `scripts/parity/schema.py`: dataclasses and loaders for the three schemas, with validation.
- `scripts/parity/normalize.py`: a thin wrapper over the existing normaliser. No new rules.
- `scripts/parity/align.py`: word alignment (normalised SequenceMatcher) and per-word Δstart/Δend.
- `scripts/parity/asr_metrics.py`:
  - WER (jiwer-free: Levenshtein over normalised tokens, or meeteval's `wer`; pick one after
    reading the docs, and write the choice down);
  - cpWER (meeteval);
  - **WSER** = the fraction of aligned words whose hypothesis speaker, mapped by the optimal
    permutation, differs from the reference speaker;
  - timing: median and p90 of |Δstart|, % of matched words with |Δstart| ≤ 100 ms and ≤ 200 ms,
    median and p90 of |Δend|;
  - **bias estimate** = the median signed Δstart, with timing after bias correction reported too.
- `scripts/parity/diar_metrics.py`: DER at collar 0.25 and collar 0 (overlap included), and JER,
  through pyannote.metrics, **cropped to `scored_region`**.
- `scripts/parity/ami_nxt.py`, `scripts/parity/icsi_nxt.py`: NXT words → `ot-parity-ref/v1`, using
  global participant ids through `meetings.xml`.
- `scripts/score_asr_parity.py`, `scripts/score_diar_parity.py`: CLIs. Each takes
  `--hyp DIR|FILE --ref DIR|FILE --out FILE [--recordings LIST]` and exits 0 on success
  (scoring only; gating is L0-C).
- `scripts/parity/build_word_refs.py`: writes `ot-parity-ref/v1` for a corpus into
  `/mnt/nvm/repos/transcribe-app/benchmark/parity_refs/<corpus>/` (main checkout, git-ignored),
  plus a committed manifest `docs/benchmark-corpus/parity_refs.sha256`.

Each file stays under ~300 lines (repo rule) with Google-style docstrings.

### 3.3 Tests (red first)

New `backend/tests/unit/test_parity_scorers.py`, with tiny synthetic fixtures committed under
`backend/tests/fixtures/parity/`:

- `test_identical_hyp_scores_perfect`: WER 0, WSER 0, Δ 0, DER 0.
- `test_shifted_word_list_is_detected` (the #880 acceptance test). Shift every hypothesis word by
  +150 ms: median |Δstart| is 0.150; the share within 100 ms is 0%; the bias estimate is +0.150;
  after bias correction the median is 0. **Watch it fail** against a stub that returns zeros.
- `test_speaker_swap_raises_wser_not_wer`: swap the labels of half the words. WER is unchanged
  and WSER > 0. cpWER is checked against meeteval directly on the same input.
- `test_crop_trap`: a reference twice as long as the hypothesis audio gives DER ≈ 0.5 uncropped
  and 0 cropped. This pins `scored_region`.
- `test_determinism`: two runs produce byte-identical output files.
- `test_untimed_words_reduce_coverage_not_error`: half the reference words have `start: null`;
  `timed_coverage == 0.5` and timing stays computed on the timed half.
- `test_ami_nxt_parser_fixture`: a 2-speaker, 10-word NXT XML fixture → the expected ref JSON.

### 3.4 Commands

```bash
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_parity_scorers.py
/mnt/nvm/repos/transcribe-app/backend/venv/bin/python scripts/score_asr_parity.py --help
scripts/safe-precommit.sh run --files scripts/parity/*.py scripts/score_*_parity.py \
  backend/tests/unit/test_parity_scorers.py backend/tests/fixtures/parity/*
```

### 3.5 Commits

1. `feat(parity): add parity schemas and NXT reference builders`
2. `feat(parity): score WER, cpWER, WSER and word timing (#880)`
3. `feat(parity): score DER and JER on the scored region`

The #880 acceptance items map to `test_shifted_word_list_is_detected`, `test_determinism`, CPU
only, and thresholds expressible in L0-C's file.

---

## 4. L0-C: gate runner, hypothesis exporter, corpora, CI form of DER parity

### 4.1 Read first

- `scripts/bench_parallel/{cli,backend_api,runner}.py`: how uploads, file UUIDs and DB queries
  work. Reuse `backend_api`'s psql helper; do not add a second DB client.
- `docs/benchmark-corpus/corpus.json`: the format (`files[{uuid, filename, duration_s, size_mb,
  tier}]`, `profiles`). The parity corpora use the same format, so `benchmark_parallel.py
  --corpus-file … --audio-dir /mnt/nas/datasets/speech` uploads them unchanged. Check that
  `filename` may hold a sub-path (`ami/audio/ES2004a.Mix-Headset.wav`); if not, add the minimal
  join fix in `bench_parallel`.
- `backend/app/models/media.py` (`TranscriptSegment`: `start_time`, `end_time`, `text`, `words`
  JSONB, `speaker_id`) and the `speaker` table's label column.
- `backend/tests/CLAUDE.md` for the `gpu` and `integration` markers and the default `addopts`.

### 4.2 Files

- `scripts/export_hypotheses.py`:
  - inputs: `--db-container NAME --run-metrics PATH/metrics.json --map docs/benchmark-corpus/parity_<set>.json --system LABEL --out DIR`;
  - for each uploaded file in the run's `metrics.json`, it maps the uploaded filename back to the
    `recording_id`, reads segments, words and speaker labels in **one query per file** (not per
    segment), and writes `ot-parity-hyp/v1`;
  - `system_meta` comes from `media_file` provenance.
- Corpus manifests (committed, generated by `scripts/parity/make_corpora.py` from `MANIFEST.tsv`
  with sha256 copied in):
  - `docs/benchmark-corpus/parity_ami_test16.json`: the 16 AMI `test` meetings. **Tier S** gate
    set (~9 h).
  - `docs/benchmark-corpus/parity_icsi_s8.json`: 8 ICSI meetings chosen **deterministically**
    (sorted by `meeting_id`, every 9th starting at index 0), recorded in the file with the rule.
  - `docs/benchmark-corpus/parity_full.json`: all 171 AMI + 75 ICSI. **Tier F**, run at G0 and
    G3 only (~172 h).
  - `docs/benchmark-corpus/parity_ladder.json`: the five ladder files.
- `docs/benchmark-corpus/parity_thresholds.json`: the **single home** of gate tolerances.
  - Shape: `{"metric": {"family": "whisper|parakeet|diar|light", "direction": "lower_is_better",
    "max_delta_abs": 0.003, "baseline": "docs/benchmark-results/v080/baseline/scores_tierS.json#<key>"}}`.
  - L0-C seeds it with the master plan §8.2 provisional values; L0-G finalises them after M0.
- `scripts/parity_gate.py`:
  - `--scores PATH --thresholds PATH --family F [--report OUT.md]`;
  - exits **0** pass, **1** regression (lists each failing metric with baseline, value, delta and
    allowed delta), **2** input or schema error;
  - prints a Markdown table.
- `backend/tests/unit/test_parity_gate.py`: CI form with fixture score files.
- `backend/tests/integration/test_diarization_parity_gate.py` (markers `integration`, `gpu`;
  **pending M0/wave**). It runs the current diarization engine (the sidecar today, the engine
  later; both through `ModelManager.get_diarizer()` / the provider seam, not a hard-coded URL) on
  the Karpathy 10-min clip and 2 AMI test meetings, scores with L0-B, and runs `parity_gate.py
  --family diar`. This replaces `scripts/diar-native-der-parity.py`'s manual role, so delete that
  script in the same lane and point its doc references at the test (no two paths doing one job).

### 4.3 Tests (red first)

- `test_gate_passes_on_baseline_fixture` (exit 0).
- `test_gate_fails_on_planted_regression`: WER +1 pp against a 0.3 pp allowance gives exit 1 and
  names the metric. **Watch it fail** against a stub gate that always passes.
- `test_gate_rejects_unknown_schema`: exit 2.
- `test_direction_higher_is_better`: "% within 200 ms" falling below baseline fails.
- `test_export_maps_filenames_to_recordings`: `export_hypotheses` with a fake psql runner (the
  same seam `backend_api` uses) produces valid `ot-parity-hyp/v1` and runs one query per file
  (assert the call count).
- `test_corpora_manifests_match_manifest_tsv`: sha256 and duration in each `parity_*.json` equal
  the NAS `MANIFEST.tsv` rows. **Skips with a reason** when `/mnt/nas` is not mounted (CI); runs
  locally.

### 4.4 Commits

1. `feat(parity): add parity corpora manifests and thresholds`
2. `feat(parity): export transcripts as parity hypotheses`
3. `feat(parity): add the parity gate runner`
4. `test(diarization): turn DER parity into a gpu-marked gate test` (deletes
   `scripts/diar-native-der-parity.py`)

---

## 5. L0-D: spike harness, diarization side (S1, S4/S4b, S5, S10, S14 diarization half)

### 5.1 Read first (cite in commits)

- speakrs README, `docs/cuda.md`, and the v0.6.0–v0.8.1 release notes
  (https://github.com/avencera/speakrs); the docs.rs pages for `speakrs =0.8.1`
  (`OwnedDiarizationPipeline`, `EmbeddingModel::embed_batch`, `MaskedEmbeddingInput`,
  `DiarizationResult::speaker_centroids`, `QueueConfig`, `CudaMath`).
- The cudakit README and `docs/guide.md` (contexts, streams, `Runtime`): https://github.com/avencera/cudakit.
- diar-native `docs/API.md`, `docs/BENCHMARK_PROTOCOL.md` and `validation/score_der.py`, for the
  output shapes to match.
- ct2rs docs.rs 0.11.x (`Whisper::new`, device and compute-type options) for the S5 CT2 leg.
- Triton user guide `batcher.md` ("Dynamic Batcher": `preferred_batch_size`,
  `max_queue_delay_microseconds`) for the S14 sweep's vocabulary and report shape.
- `rules/rust.md` (gates, no `unwrap`, `#[expect]`).

### 5.2 Location and shape

- Location: `tools/engine-spikes/`, a standalone cargo workspace (`publish = false`, its own
  `Cargo.lock`, exact pins), **not** part of any product build. If D1 = in-repo, Wave 1 moves the
  reusable parts to `engine/crates/ot-engine-bench/` and deletes the rest. The workspace exists
  for measurement and must not grow into the engine.
- Every bin has `--help`, writes **one JSON result per run** (schema in its module docs), samples
  VRAM with NVML (`nvml-wrapper`; read its docs.rs) every 100 ms **during** the run, and records
  peak and floor.

### 5.3 Bins

- `spike-speakrs-diarize` (features `cuda-rtx30` and, in a second build, `cuda`):
  - input: a list of audio files (`parity_*.json`) and an out dir;
  - output: an RTTM per file + centroids JSON + timings (decode, segmentation, embedding,
    clustering, total) + VRAM.
  - Flags: `--mode cuda|cuda-fast`, `--math fp32|tf32`, `--batch-files N` (exercises
    `run_batch_stream`).
- `spike-speakrs-tune`: wraps `speakrs cuda tune` and saves the tune file to
  `docs/benchmark-results/v080/spikes/S1-tune-3080ti.json`.
- `spike-embed-drift`:
  - input: a JSON list of `(wav_path, start_s, end_s)` windows — the 134 AMI windows of #571.
    Find the original list through `backend/tests/integration/test_native_embedding_equivalence.py`.
    If it is not recoverable, generate 134 deterministic windows from AMI test-16 RTTM turns ≥ 3 s
    and commit the list.
  - output: the speakrs embedding for each window in `fp32` and `tf32`.
  - A companion Python script `tools/engine-spikes/py/embed_reference.py` fetches the **v4
    reference** vectors for the same windows from the current sidecar's `/embed_window`. It
    reuses `native_embedding_client`; no new client.
  - Report cosine p0, p1, p50 and min per math mode.
  - **S4b** (same bin, `--mode s4b`): (a) each window embedded twice, tiled to 10 s (today's
    #571 rule) and at native length; report the cosine between the two. (b) For every AMI test-16
    speaker and file: the vector built from stored-segment windows by the migration rule (merged
    same-speaker segments, ≥ `SPEAKER_SHORT_SEGMENT_MIN_DURATION`, ≤ 5 segments, 10 s windows)
    versus the inline `speaker_centroids()` of a speakrs diarization of the same file; report the
    cosine distribution and the mean pairwise cosine of the windows used (`intra_cosine`). This
    fixes the GE gate value and L1-E's window rule.
- `spike-coresidency`:
  - one process loads `speakrs` (cuda) and `scriptrs` (cuda; Parakeet v2) and runs both on
    different threads over the same audio;
  - it records per-engine wall time alone and together, and whether both report the same CUDA
    context;
  - it prints the `nsys profile` command line to capture a timeline (the coordinator runs nsys in
    M0).
  - Read cudakit's source and report whether it exposes stream priorities (a yes/no plus a
    citation).
  - **CTranslate2 leg** (`--with-ct2`, feature `ct2`): load Whisper turbo through ct2rs in the same
    process, in both orders (CT2 first, cudakit crates first). Report whether one context is used,
    which `libcublas*`/`libcublasLt*` files are mapped (`/proc/self/maps` snapshot), whether CT2's
    allocator can be bounded (its documented caching-allocator settings), and run a 20-minute mixed
    load of all three.
- `spike-voiceprint-calib` (S10):
  - from the AMI full manifest, it builds per-participant windows of 1.5 s, 3 s and 5 s (AMI ids
    are global across meetings);
  - it embeds them with speakrs and computes same-speaker cross-meeting versus different-speaker
    cosine distributions, EER, and the τ at FAR = 1%, 0.1% and 0.01%;
  - it **micro-benchmarks** a GEMM top-2 over 1k, 10k and 100k synthetic L2-normalised 256-d
    fp16 profiles for k = 1, 8, 32 queries, through cudakit `MatmulPlan` (read cudakit guide §5),
    and reports p50/p95 latency.
  - It stores the index in FP16 and FP32 and reports the maximum cosine difference and whether any
    HIGH/MEDIUM/LOW band decision changes (L4-G storage format).
- `spike-batching-diar` (S14, diarization half): drives speakrs `SegmentationModel` and
  `EmbeddingModel::embed_batch` from a Poisson arrival generator (seeded) at 25/50/90% of the
  measured solo capacity, with batch sizes 1, 2, 4, 8, 16, 32 and a `max_queue_delay` of 0, 2, 5
  and 10 ms (our batcher in front of the models, the Triton dynamic-batcher semantics). Output per
  cell: throughput, p50/p95 queue and compute time, mean batch size, VRAM peak. The knee (smallest
  batch within 5% of peak throughput whose p95 meets the live budget) is reported per model.

### 5.4 Tests (no GPU in the lane)

- A `cargo test` on the CPU feature for pure helpers: RTTM writer, window list loader, JSON
  schema round trip, EER computation against a hand-checked fixture. **Watch the EER test fail**
  against a stub.
- `cargo build --release --features cuda-rtx30` must **compile** in the lane. The driver-only
  build needs no toolkit (speakrs README).
- Gates: `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings`, `cargo test --locked`,
  and `cargo deny check` (copy diar-native's `deny.toml` as the starting point and cite it).
  Wire them as pre-commit hooks scoped to `tools/engine-spikes/**`.

### 5.5 Commits

1. `chore(spikes): scaffold the engine spike workspace with gates`
2. `feat(spikes): add speakrs diarize and tune spikes`
3. `feat(spikes): add the embedding drift spike`
4. `feat(spikes): add the co-residency spike`
5. `feat(spikes): add voiceprint calibration and GEMM lookup spike`
6. `feat(spikes): add the diarization dynamic-batching sweep`

---

## 6. L0-E: spike harness, ASR side (S2, S3, S6, S6b, S7, S8, S9, S12, S13, S14 ASR half)

### 6.1 Read first

- The scriptrs README and CHANGELOG (https://github.com/avencera/scriptrs): the long-form API,
  `TranscriptionScheduler` (`batch_size`, `decoder_rows`, `max_requests`, `try_submit`),
  `StreamingModel`, `TimedToken`, precision modes, model files from `avencera/scriptrs-models`.
- The dialogrs source for token→word assembly (https://github.com/avencera/dialogrs).
- ct2rs docs.rs 0.11.4 (`ct2rs::Whisper`, `WhisperOptions`, `Segment`, `Word`) and the
  CTranslate2 Whisper docs (https://opennmt.net/CTranslate2/guides/transformers.html#whisper,
  https://opennmt.net/CTranslate2/python/ctranslate2.models.Whisper.html, including `align` and
  `detect_language`).
- faster-whisper 1.2.1 `transcribe.py` (`add_word_timestamps`, `find_alignment`,
  `merge_punctuations`): the reference behaviour S3 compares against.
- The NVIDIA model cards for Parakeet TDT 0.6B v2/v3, Parakeet TDT-CTC 110M and Nemotron Speech
  Streaming EN 0.6B. Record each card's licence line in the spike output. D3 is ruled (opt-in
  live, operator-downloaded); the coordinator downloads Nemotron for M0 only, and nothing is
  committed.
- `ct2rs` 0.11.x `Whisper::align` (public; `ct2rs-sys/src/sys/whisper.rs`) and
  `generate_segments`, per `v080_rust_whisper_survey.md` §3.3.
- Macháček et al. 2023, "Turning Whisper into Real-Time Transcription System" (LocalAgreement-n)
  for S6b.
- FFmpeg: `ffmpeg` stream selection (`-map`, `-vn`), libavformat custom I/O (`avio_alloc_context`)
  and the `ffmpeg-next` 9.x docs.rs; `object_store` (`get_range`/`get_opts`) docs.rs for S13.
- cudakit guide (pinned host memory / staging, `DeviceTensor` copies) for S12; NVIDIA CUDA
  C Programming Guide "Page-Locked Host Memory" (write-combining) for the pinned-vs-pageable
  comparison.

### 6.2 Bins and scripts (same `tools/engine-spikes/` workspace)

- `spike-parakeet` (S2):
  - long-form on a file list, and a scheduler mode with `--clients N` concurrent submitters (1,
    4, 16, 64);
  - flags: `--model v2|v3`, `--batch-size`, `--decoder-rows`, `--precision fp16|int8|fp8`;
  - **cache growth:** record free VRAM before load and VRAM after a sweep over ≥ 6 window shapes
    (confirms the half-of-free cache and its growth, D6a);
  - **fairness run:** submit the 4.7 h ladder file, then 20 clips of 30 s; report clip latency
    p50/p95 against the clips alone (L2-A slices);
  - **timing-snap variant:** snap word boundaries to S1's segmentation speech edges within ± 80 ms;
    report whether the median Δstart improves;
  - output: `ot-parity-hyp/v1` per file (words built with the dialogrs rule; speaker unset) +
    timings + VRAM.
- `spike-whisper-ct2` (S3):
  - Whisper turbo through ct2rs on a file list: word timing, batch 8 and 16, int8_float16 and
    float16;
  - it reports whether ct2rs's word timing path equals faster-whisper's. The companion
    `py/fw_reference.py` runs faster-whisper 1.2.1 on the same files **inside the existing GPU
    worker image** (the coordinator runs it in M0) and writes `ot-parity-hyp/v1`.
  - It lists the shared libraries the binary loads at run time (`ldd` + `/proc/<pid>/maps`
    snapshot) for the image plan.
  - It uses `ct2rs::Whisper::align` directly and states whether `generate_segments` or our
    port of faster-whisper's `add_word_timestamps` matches faster-whisper's word lists.
  - It loads a **CrisperWhisper** CT2 conversion (operator-downloaded by the coordinator for M0;
    non-commercial weights, never committed) and reports word output.
- `spike-stream` (S6): wraps scriptrs' `stream_bench` example or reimplements its loop at 8, 16,
  32 and 64 streams × chunk 160 and 560 ms. Output: p50/p95/p99 per chunk, aggregate RT, VRAM.
  **Contention mode** (`--contend`): 32 streams while (i) the scriptrs batch scheduler is
  saturated at its default and at capped batch classes, and (ii) a CTranslate2 `generate` runs at
  batch 4, 8 and 16. Report live chunk p50/p95/p99 and the largest batch class that keeps p95
  ≤ 150 ms. This decides the live-open cap and whether upstream hooks are needed at all.
- `spike-redecode` (S6b): re-decode prototype on unmodified scriptrs: 1, 4 and 8 sessions replayed
  in real time, 320 ms hop, LocalAgreement-2 commit, 600 ms VAD endpointing; the same for Whisper
  turbo through ct2rs at a 1 s hop, 1 and 4 sessions. Report partial and final latency
  p50/p95, GPU duty per session, and WER against the offline result.
- `spike-residency` (S7):
  - loads speakrs + Parakeet (capped batch) + Whisper turbo (int8_float16, bs 8) + optionally
    Nemotron with 32 streams, in that order;
  - records VRAM after each load and the peak during a 30-minute mixed run;
  - repeats with three load orders (Parakeet first, Parakeet last, and with the cache-budget patch
    once L1-I item 1 has a branch) and with large-v3 instead of turbo;
  - runs 50 load/evict cycles of the evictable family and reports VRAM after them;
  - prints the answer to "both ASR families + speakrs resident on 12 GB, with and without live".
- `py/light_candidates.py` (S9; Python, run by the coordinator in throwaway containers under
  `<repo>/.claude/tmp/` per the where-files-live rule; never installed on the host):
  - Whisper small/base/distil-large-v3 through faster-whisper/CT2 (GPU and CPU int8), as the
    reference for what ct2rs will reproduce;
  - Parakeet TDT-CTC 110M through NeMo in a throwaway container (word timestamps verified, or
    reported absent);
  - optional sherpa-onnx Parakeet int8 on CPU;
  - LID candidates: Whisper base `detect_language` vs SpeechBrain VoxLingua107 ECAPA (licence
    line recorded), on a committed **Mozilla Common Voice (CC0)** multi-language fixture set of
    ≥ 5 clips each in en, de, fr, es, ja, zh, ar, hi;
  - **Moonshine:** a documentation/code read only. Record whether any word-timestamp API exists,
    with a link.
  - LID routing thresholds: probe count (1 vs 3 windows) and the probability threshold that gives
    zero wrong routes to Parakeet on the non-European fixtures.
- `spike-transfer` (S12):
  - H2D throughput on GPU 1 for pageable, pinned and pinned write-combined host buffers at 64 KiB,
    1 MiB and 16 MiB copies (cudakit staging; `cuMemHostAlloc` flags per the CUDA Programming
    Guide);
  - bytes per audio hour actually uploaded today by speakrs (audio windows) and by scriptrs and
    the CT2 bridge (features), from a counting shim around their upload calls or from
    `nsys --trace=cuda` memcpy totals (the coordinator runs nsys in M0);
  - CPU seconds per audio hour of the scriptrs front end (`frontend.rs`) and of CT2 feature
    extraction on the ladder 0.5 h file;
  - D2H per audio hour of tokens, alignment matrices, segmentation posteriors and embeddings.
- `spike-demux` (S13 and S8):
  - **S8:** `ffmpeg` decode throughput per ladder file, then 8 in parallel; the same through the
    isolated child (no network via a separate network namespace, a seccomp allow-list, `RLIMIT_CPU`
    and `RLIMIT_AS`); piped stdin versus spooled file; an MP4 with its index at the end.
  - **S13:** on the video fixtures of M0 §8.4, read from MinIO by presigned URL: design (a), a
    prototype `ot-demux` child (`ffmpeg-next` + custom `AVIOContext` whose read/seek go over a
    socketpair to a parent doing ranged GETs with an 8 MiB read-ahead), versus design (b), the
    ffmpeg CLI on a size-capped spool, versus plain front-to-back streaming where the container
    allows it. Every variant selects only the audio stream. Report time to first PCM block,
    decode throughput (audio s per wall s), bytes fetched ÷ object size, and peak RSS of child plus
    parent.
- `spike-batching-asr` (S14, ASR half): the same sweep as `spike-batching-diar` for the scriptrs
  scheduler (driven through `batch_size`/`decoder_rows`) and CT2 `generate` (batch 1–32, 30 s
  windows), reporting the knee per model.

### 6.3 Tests and gates

Same as L0-D §5.4. A pure token→word assembly unit test with a fixture copied from dialogrs'
behaviour (punctuation, seam tokens) is watched failing first. A Python test for
`light_candidates.py`'s output writer runs in the backend venv.

### 6.4 Commits

1. `feat(spikes): add Parakeet long-form and scheduler spikes`
2. `feat(spikes): add the ct2rs Whisper word-timing spike`
3. `feat(spikes): add streaming, contention and residency spikes`
4. `feat(spikes): add the live re-decode prototype`
5. `feat(spikes): add lightweight-model and LID candidate measurements`
6. `feat(spikes): add transfer and front-end cost spike`
7. `feat(spikes): add the audio-only demux spike`
8. `feat(spikes): add the ASR dynamic-batching sweep`

---

## 6A. L0-H: native Whisper spike S11 (owner ruling D14; first milestone of track WN)

- **Why.** D14 makes native Rust Whisper the target, with the CTranslate2 bridge as a stepping
  stone. S11 answers, within a bounded effort, whether a cudakit-native Whisper reaches
  faster-whisper's accuracy and word timing at equal or better throughput. The full definition is
  `docs/design/v080_rust_whisper_survey.md` §8; this section is the executable brief.
- **Scope (3 weeks, one agent, opus / high).** In `tools/engine-spikes/whisper-native/` (a member
  of the spike workspace, with its own `kernels/` directory):
  - Week 1: `xtask export-whisper` for turbo and large-v3 (HF safetensors → our layout + manifest
    with dims, mel bins, alignment heads from `generation_config.json`, tokenizer, sha256);
    mimizuku's kernels ported (log-mel as a GEMM against a DFT basis, conv stem as im2col,
    layer norms, exact-erf GELU, flash-style encoder attention at hdim 64) and loaded through a
    cudakit `Runtime`; encoder end to end; LID; per-stage parity harness against `transformers`
    FP32/FP16 (mimizuku's `scripts/hf_reference.py` pattern).
  - Week 2: batched greedy decode with one graph per B ∈ {1, 4, 8, 16} and a device position
    counter; suppression rules and no-speech probability; the VAD-window pipeline over whole files
    using the **same** windows faster-whisper's batched pipeline produces (dump them from
    faster-whisper so both engines decode identical windows).
  - Week 3: alignment-head capture and the shared faster-whisper word-assembly port (written so
    L2-B can lift it unchanged into `ot-engine-asr/src/whisper/words.rs`); scoring; the report.
  - **Kernel toolchain:** cuda-oxide through `cudakit-build` is the target; to save days the spike
    may compile mimizuku's `.cu` to PTX offline with nvcc ([WS §6] item 3). The PTX build runs in
    the coordinator's pinned builder container in M0-N (lanes run no containers); the lane commits
    sources, the build script and the expected entry-point list. Record which toolchain was used
    and why in the report. Keep mimizuku's NOTICE (Apache-2.0 OR MIT).
  - **Not in the spike:** beam search, temperature fallback, prompts/hotwords, timestamp-token
    mode, the continuous-refill decode lane, INT8, the sm_75 tier, live, distil and
    CrisperWhisper scoring (their manifests must load).
- **Read first (cite in commits):** `v080_rust_whisper_survey.md` §3.1, §3.6, §5, §8;
  mimizuku `kernels/whisper.cu`, `src/model.rs`, `src/align.rs` at `0a0aced`; scriptrs
  `crates/scriptrs-cuda-kernels/src/attention.rs` and `src/cuda/batcher.rs` at `859cea0`; cudakit
  `docs/guide.md` (`Runtime`, `MatmulPlan`, `Gpu::capture`); `openai/whisper` `audio.py` and
  `timing.py`; faster-whisper 1.2.1 `transcribe.py` (`add_word_timestamps`, `find_alignment`,
  `merge_punctuations`).
- **Lane checks (no GPU):** host crates build and pass `cargo test --locked` on CPU fixtures (DTW,
  word assembly against faster-whisper fixtures, manifest loader, tokenizer prompts); the Rust
  gates of §5.4.
- **M0-N (coordinator, GPU 1, one window).** Fixtures and baselines exactly as [WS §8]: the
  Karpathy hand labels (full file and the 10-minute clip, read-only from the main checkout's
  `benchmark/diarization-boundary/karpathy/karpathy_kwSVtQ7dziU/`), AMI test-16 (Mix-Headset),
  faster-whisper batched (`batch_size=8`, FP16, `beam_size=1`, `without_timestamps=True`,
  `word_timestamps=True`) on the same windows, turbo and large-v3.
- **Go criteria (all must hold):** identical token sequences vs `transformers` FP16 greedy on
  ≥ 95% of the 20 oracle windows, every difference explained by FP16 ties; WER on AMI test-16 and
  Karpathy ≤ faster-whisper + 0.3 pp; median |Δstart| on the Karpathy 10-minute clip ≤
  faster-whisper's median + 10 ms and p90 ≤ + 20 ms; median |Δend| ≤ + 10 ms; throughput at B = 8
  ≥ 1.0× faster-whisper batched on turbo (stretch 1.5×), large-v3 ≥ 0.9×; peak VRAM for turbo at
  B = 8 ≤ 1.62 GB weights + 1.0 GB workspace; the same tokens at B = 1 and B = 8 on ≥ 99% of
  windows; done within 15 working days with a revised estimate for the decode lane, beam search
  and fallback of ≤ 25 days.
- **No-go** (any): unexplained token-parity failure after week 2; throughput < 0.8× after
  week 3; median Δstart more than 20 ms worse. **D14 keeps native Whisper as the target**, so a
  no-go does not close the track: the coordinator commissions an opus planning pass that writes
  `docs/design/v080_opt_wn_native_whisper_plan.md` from the report, and the bridge stays the GPU
  Whisper until GN.
- **Commits:** `chore(spikes): add the native Whisper spike crate`, `feat(spikes): port the
  Whisper encoder kernels`, `feat(spikes): add batched greedy Whisper decode`, `feat(spikes): add
  Whisper alignment-head word timing`; the report `docs(bench): record the S11 native Whisper
  spike` lands after M0-N.

---

## 7. L0-F: #274 stale dependabot ignore

- `.github/dependabot.yml:219-233`. The ignore for `nvidia/pytorch` cites #274 with a reason the
  triage found stale ([T] #274). Rewrite the comment to the current reason, or remove the ignore
  if no reason survives. Read the dependabot `ignore` docs first:
  https://docs.github.com/en/code-security/dependabot/working-with-dependabot/dependabot-options-reference#ignore--.
- Check: `scripts/safe-precommit.sh run --files .github/dependabot.yml` (yaml hooks).
- Commit: `chore(ci): restate the nvidia/pytorch dependabot ignore`.

---

## 8. M0: the coordinator measurement session (GPU 1; GPU 2 only if idle)

M0 runs **after** L0-A..E are merged into `release/v0.8.0`. It is the only place in Wave 0 where
stacks and GPUs are used. **One timed leg at a time** (diar-native `docs/BENCHMARK_PROTOCOL.md`),
on a quiet machine.

### 8.1 Preconditions (record each in `docs/benchmark-results/v080/baseline/README.md`)

```bash
git -C /mnt/nvm/repos/transcribe-app/.claude/worktrees/release-v0.8.0 rev-parse HEAD
nvidia-smi --query-gpu=index,name,memory.used,utilization.gpu --format=csv
nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv
uptime; docker stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}'
```

- **GPU 1 must have no compute process.** If the live dev stack holds GPU 1, **ask the owner**
  to approve `./opentr.sh stop` for the measurement window. It is non-destructive. Never kill
  anything.
- GPU 2 rows run only if it shows no compute process at that moment. Otherwise mark them
  "deferred: GPU 2 busy".
- **Measurement windows across plans.** M0, M0-N and M5 need a quiet host. The search plan's TEI
  GPU probe (its W0) runs on GPU 2 only after M0's spike rows finish, and the test-suite-health
  timing runs (TS-B, M1–M4) never overlap M0, M0-N or M5. The coordinator schedules them.
- Run from the release worktree. The git-ignored `benchmark/` tree exists only in the main checkout,
  and a worktree that already tracks `benchmark/diarization-boundary/` cannot take a `benchmark`
  symlink. Do not link it. Point at the main checkout instead: pass absolute
  `/mnt/nvm/repos/transcribe-app/benchmark/...` paths for `--output`, `--refs` and `--hyp`, and rely
  on the scripts' own resolution (`git rev-parse --git-common-dir`): `scripts/run_benchmark.py`
  (`AUDIO_DIR`, the duration ladder) and `scripts/wn_oracle/run-pipeline-leg.sh` (`--refs`,
  `--work-dir`) both find the main checkout's `benchmark/` from any worktree.

### 8.2 Baseline rows (v0.7.0 = `release/v0.8.0` HEAD with only L0-A..F merged)

| Row | What | Command | Output |
|---|---|---|---|
| B0 | Smoke: the bench stack has the sidecar on GPU 1 and no GPU 0 reservation | `./opentr.sh bench phase ti_solo --smoke`, then `docker inspect` of the `otbench-*` GPU containers' `DeviceRequests` | `raw/otbench/ti_solo_conc{1,2}`; a device list in the README |
| B1 | Concurrency sweep conc 1/2/3/4, corpus quick (~10–15 h): aggregate throughput (audio-h per wall-h), per-file p50/p95 latency, VRAM peak, host RSS, CPU% | `BENCHMARK_OUTROOT=docs/benchmark-results/v080/raw/otbench ./opentr.sh bench phase ti_solo --quick` | `raw/otbench/ti_solo_conc*/metrics.json`, `results.tsv` |
| B2 | Duration curve on GPU 1, full corpus (40 files, ~58 h), sequential: RTF per file, stage split (`vad`, `asr`, `diarization`, `speaker_assignment`, `finalize`, `postprocess`, from the `benchmark:{task_id}` hashes and `TIMING:` lines), VRAM floor and peak per file, host RSS peak | `BENCHMARK_OUTROOT=… ./opentr.sh bench phase duration_curve --full` | `raw/otbench/duration_curve/` |
| B3 | Accuracy, Tier S: AMI test-16 + ICSI s8 on the **owner's isolated stack**, default settings (Whisper large-v3-turbo, native diarization) | see §8.3 | `benchmark/results/v080/hyp/v070/…`, `baseline/scores_tierS.json` |
| B4 | Accuracy, Tier F: all AMI + ICSI (~172 h at ~63× ≈ 2.7 h of GPU) | same as B3 with `parity_full.json` (overnight) | `baseline/scores_tierF.json` |
| B5 | #1180: diarization under concurrency on GPU 1, conc 1/2/4. Scrape `diarization_runs_total{backend,reason}` from the worker metrics port before and after; sidecar sub-stage timings with `RUST_LOG=speakrs=trace` (stderr, safe per diar-native `CLAUDE.md`); `diarization` wait versus `asr` from B1's timing hashes | rerun `ti_solo --quick --conc N` with `RUST_LOG` exported for the bench stack (L0-A passes it through), plus a metrics scrape | `raw/1180/`; write-up in L0-G |
| B6 | Cold start and image size: stack `up` → `/readyz` of backend, worker and sidecar; first-job latency on the 0.5 h file; `docker image ls` sizes of `opentranscribe-backend:bench` and the published images | timestamps from `./opentr.sh start dev --fresh v080 …` output + `curl` polls (bounded with `timeout 600`) | `baseline/coldstart.json` |
| B7 | #713 runnable rows (only if GPU 2 idle): `a6000_solo --smoke`, `dual_gpu_scale --smoke` (scaled 2 + default 1), the sidecar cross-card arrangement (`--gpu-device 2 --diar-native-gpu 1`) | `./opentr.sh bench phase <name> --smoke` | `raw/713/` |

### 8.3 Accuracy run procedure (B3/B4)

```bash
cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/release-v0.8.0
./opentr.sh start dev --fresh v080 --gpu-device 1 --no-bindmount --dry-run   # verify: diar-native + -gpu overlays, all device ids = 1
./opentr.sh start dev --fresh v080 --gpu-device 1 --no-bindmount             # add --port-offset N if prompted
./opentr.sh status --fresh v080
# Upload and process like a user. BENCHMARK_* point at the fresh stack: container prefix
# otfresh-v080, backend URL with the offset port.
BENCHMARK_DB_CONTAINER=otfresh-v080-postgres \
BENCHMARK_BACKEND_URL=http://localhost:<backend-port> \
BENCHMARK_STATS_CONTAINERS=otfresh-v080-celery-worker,otfresh-v080-celery-cpu-worker \
  backend/venv/bin/python scripts/benchmark_parallel.py \
    --corpus-file docs/benchmark-corpus/parity_ami_test16.json --upload \
    --audio-dir /mnt/nas/datasets/speech --sequential --batches 1 \
    --output /mnt/nvm/repos/transcribe-app/benchmark/results/v080/runs/v070_ami_test16 \
    --run-label v070_ami_test16 --gpu-id 1
backend/venv/bin/python scripts/export_hypotheses.py --db-container otfresh-v080-postgres \
  --run-metrics /mnt/nvm/repos/transcribe-app/benchmark/results/v080/runs/v070_ami_test16/metrics.json \
  --map docs/benchmark-corpus/parity_ami_test16.json --system v070-baseline \
  --out /mnt/nvm/repos/transcribe-app/benchmark/results/v080/hyp/v070/ami_test16
backend/venv/bin/python scripts/parity/build_word_refs.py --corpus ami   # once; verifies against the committed sha256 manifest (--write-manifest only to regenerate)
backend/venv/bin/python scripts/score_asr_parity.py  --hyp …/hyp/v070/ami_test16 --ref …/parity_refs/ami \
  --out docs/benchmark-results/v080/baseline/asr_ami_test16.json
backend/venv/bin/python scripts/score_diar_parity.py --hyp …/hyp/v070/ami_test16 --ref …/parity_refs/ami \
  --out docs/benchmark-results/v080/baseline/diar_ami_test16.json
```

Repeat for `parity_icsi_s8.json`. Merge the results into `scores_tierS.json` (L0-C's
`parity_gate.py --merge`, if L0-C adds it; otherwise L0-G merges them).

- **Verify provenance** for every file: the native diarization provider and Whisper turbo. A
  fallback file invalidates the row.
- **Word-timing reference:**
  - AMI NXT word times are the primary reference.
  - **Karpathy hand-labelled reference: FOUND** (coordinator, 2026-12-04). It lives in the MAIN
    checkout's git-ignored `benchmark/` tree, not in worktrees:
    `/mnt/nvm/repos/transcribe-app/benchmark/diarization-boundary/karpathy/karpathy_kwSVtQ7dziU/`.
    - `reference.words.json`: per-word `start`/`end`/`word`/`speaker`, hand-labelled by the maintainer.
    - `reference.rttm`.
    - `audio.wav`: the full ~66 min No Priors podcast, 2 speakers, 16 kHz mono, sha256 in `provenance.md`.
    - `karpathy_10m.wav` and `clip30.wav`: shorter cuts.
    - `backend/tests/fixtures/boundary/karpathy_10m.rawinfer.json`: the faster-whisper large-v3 raw output.

    The corpus index is `benchmark/diarization-boundary/corpus.json`. Per `provenance.md`, this set is an
    **acceptance fixture only, never a tuning input**. Add a Karpathy row for word timing, WER and DER.
    Lanes read it from the absolute path above, read-only, and never copy it into a worktree or commit it.
  - Other labelled sets to include in the row matrix:
    - **AMI**: 171 meetings with NXT word times and RTTM, `/mnt/nas/datasets/speech/ami`. Use its Full-corpus-ASR **test** split (16) for scoring. Train and dev are only for any threshold tuning.
    - **ICSI**: 75 meetings, `/mnt/nas/datasets/speech/icsi`.
    - **Earnings**: 44 RTTMs under `/mnt/nas/opentranscribe-benchmarks/earnings`. Check its licence tier in that tree's `MANIFEST.tsv` before publishing any number.

    `MANIFEST.tsv` files carry sha256s and durations; verify them before a run.

### 8.4 Spike rows (after the baseline; stop the bench and fresh stacks first, so GPU 1 is exclusive)

Build the spikes once with `CARGO_TARGET_DIR=<repo>/.claude/tmp/cargo-target/m0` in release mode.
Run each spike with `CUDA_VISIBLE_DEVICES=1`.

| Spike | Command (abridged) | Records | Answers |
|---|---|---|---|
| S1 | `spike-speakrs-tune`; `spike-speakrs-diarize --mode cuda --math fp32` and `--math tf32` on `parity_ami_test16.json`, `parity_icsi_s8.json`, `parity_ladder.json`; then `--batch-files 4` | DER/JER through `score_diar_parity.py`, RT factor, VRAM floor and peak, tune file | Native diarization speed and DER against B3; G1 inputs; these 3080 Ti numbers **replace** every figure scaled from the 4090/5090/A10 in the master plan §3.3, the research note §8 and [CR §9.3] |
| S2 | `spike-parakeet --model v2` (English sets) and `--model v3` (all), long-form, then the scheduler at `--clients 1,4,16,64`, sweeping `--batch-size`/`--decoder-rows` to fit ≤ 4 GB | WER, word timing (raw and bias-corrected, and with the ± 80 ms snap), bias constants, VRAM against batch, throughput, free VRAM before/after the shape sweep, fairness clip latency vs clips alone; 3080 Ti long-form and scheduler RT replacing the scaled 5090 numbers | Parakeet G2 feasibility; calibration constants; D6a; L2-A slices |
| S3 | `spike-whisper-ct2` and `py/fw_reference.py` on AMI test-16 + ladder 0.5 h | Median word-start gap between ct2rs (`align` + our word port, and `generate_segments`) and faster-whisper; RT at bs 8/16; runtime libs; CrisperWhisper word output | The shared word-assembly port's scope (L2-B); image libs; D4 follow-through |
| S4 / S4b | `spike-embed-drift` + `py/embed_reference.py` (v4 sidecar vectors); then `--mode s4b` | Cosine distribution per math mode; embedding dimension; checkpoint identity (with an HF token from the environment, **never** read from `.env` by an agent); tile-vs-native cosine; migrated-vs-inline cosine and `intra_cosine` | Math mode; whether v4 vectors are the same space (Wave E optimisation flag); L1-E window rule; GE gate value |
| S5 | `spike-coresidency`, then `--with-ct2`, plus `nsys profile -o …/S5 --trace=cuda` around it | Shared context yes/no (with and without CT2, both load orders); mapped cuBLAS/cuBLASLt files; CT2 allocator bound; concurrent kernel overlap; slowdown together against alone; stream priority exposure | One process per card, or two; image libs; R19 |
| S6 | `spike-stream` (Nemotron EN) at 8/16/32/64 streams × 160/560 ms; then `--contend` | p50/p95/p99 per chunk; VRAM; under contention, the largest batch class per engine that keeps live p95 ≤ 150 ms | Live capacity (G4); the live-open cap; whether upstream hooks are needed (D6a scope, L1-I items 3–4) |
| S6b | `spike-redecode` (Parakeet 320 ms hop at 1/4/8 sessions; Whisper turbo 1 s hop at 1/4) | Partial/final p50/p95, GPU duty per session, WER vs offline | `live.max_redecode_sessions`; G4 re-decode rows; L4-B2 |
| S7 | `spike-residency` (three load orders, large-v3, 50 load/evict cycles) | VRAM after each load, mixed peak, after cycles | §3.3 residency policy; D6a; G5 cycle gate |
| S8 | `spike-demux --s8`: `ffmpeg` decode throughput per ladder file, then 8 in parallel; plain vs isolated child; piped vs spooled; `moov`-at-end MP4; speakrs clustering CPU seconds from S1 timings | CPU decode × RT per core; isolation overhead | The CPU ceiling of the e2e target; L1-D design |
| S9 | `py/light_candidates.py` (throwaway containers) + `spike-whisper-ct2 --model small|base|distil-large-v3 --device cpu|cuda` | WER, timing, RT, VRAM/RAM per candidate; LID accuracy per language; probe count and the threshold with zero wrong routes to Parakeet; Moonshine word-timestamp finding | Light tier adoption (§3.7 criteria); L2-J go/no-go; LID model choice; `lid.min_confidence` |
| S10 | `spike-voiceprint-calib` | EER, τ per FAR, GEMM lookup p50/p95 at 1k/10k/100k; FP16 vs FP32 index difference | Live bands (L4-G); the ≤ 1 ms target; index storage format |
| S12 | `spike-transfer`, with `nsys --trace=cuda` for memcpy totals | H2D GB/s pageable vs pinned vs pinned-WC; H2D and D2H bytes per audio hour by kind; CPU front-end seconds per audio hour | §3.11.1 budgets (`eff.h2d_*`, `eff.d2h_*`); D16; L1-G2 and L2-M go-ahead |
| S13 | `spike-demux --s13` on the video fixtures below, from MinIO of the fresh stack by presigned URL. **Exception to the stop-stacks rule:** S13 is CPU-only, so it runs right after B3/B4 while the idle `--fresh v080` stack is still up (no jobs queued), before the stacks are stopped for the GPU spikes | time to first audio, decode throughput, bytes fetched ÷ object size, peak RSS, per design and container | §3.11.2 targets; DR-4 (design (a) or (b)); L1-D |
| S14 | `spike-batching-diar`, `spike-batching-asr` | throughput and p50/p95 per (batch, max_queue_delay, load) cell; knee per model | `preferred_batch_sizes` and delays in `rtx3080ti-12g.toml`; G5 knee values |

**Video fixtures for S13** (built once in M0, kept in the main checkout's git-ignored
`benchmark/video/`, never committed; a sha256 manifest is committed as
`docs/benchmark-corpus/video_fixtures.sha256`). From the ladder audio, mux an AAC 48 kHz stereo
track with a synthetic H.264 video (`ffmpeg -f lavfi -i testsrc2=size=1920x1080:rate=30`,
`-preset ultrafast`, a bitrate chosen to reach the target size), audio stream index 0, and an
extra second audio track on one fixture:

| Fixture | Source audio | Video | Container | Approx. size |
|---|---|---|---|---|
| `v1_4.7h_1080p_faststart.mp4` | `4.7h_17044s.wav` | 1080p, ~2.5 Mb/s | MP4, `-movflags +faststart` | ~5 GB |
| `v2_4.7h_1080p_moovend.mp4` | same | same | MP4, `moov` at the end | ~5 GB |
| `v3_2.2h_1080p.mkv` | `2.2h_7998s.wav` | 1080p | Matroska, two audio tracks | ~2.5 GB |
| `v4_1.0h_2160p_moovend.mov` | `1.0h_3758s.wav` | 4K, ~15 Mb/s | MOV, `moov` at the end | ~7 GB |

Upload them into the fresh stack's MinIO through the normal upload path, so the objects and keys
are the ones the engine will read. Building them is CPU-heavy: run it before the GPU legs, one
ffmpeg at a time.

**M0-N (native Whisper spike, after L0-H reports done).** One GPU-1 window with the same
preconditions as §8.1: build the spike kernels in the pinned builder container, then run the
[WS §8] measurements listed in §6A on turbo and large-v3. Results go to
`docs/benchmark-results/v080/spikes/S11.md`.

Stop every stack started in M0 (`./opentr.sh stop --fresh v080`; the bench stack tears itself
down). Restart the owner's dev stack only if it was running before, with their approval. Remove
the `benchmark` symlink. Delete `<repo>/.claude/tmp/cargo-target/m0` once L0-G has what it
needs.

### 8.5 Results layout (committed)

```
docs/benchmark-results/v080/
  README.md                    protocol, commit, host state, dataset citation (CC BY 4.0)
  baseline/
    README.md                  B0-B7 narrative + provenance check
    scores_tierS.json          L0-B output (AMI test-16 + ICSI s8)
    scores_tierF.json
    throughput.json            B1/B2 aggregates (from results.tsv / metrics.json)
    coldstart.json
  raw/otbench/...              small CSV/JSON only (<20 MB total; larger -> benchmark/results/v080)
  spikes/S1..S14.{json,md}     (S4b, S6b included; S11 from M0-N)
  1180.md                      #1180 write-up (L0-G)
  go-no-go.md                  L0-G
benchmark/results/v080/        (main checkout, git-ignored) hypotheses, per-file raw
docs/benchmark-results/v080/hyp.sha256   manifest of the ignored hypothesis files
```

---

## 9. L0-G: write-up, go/no-go, final thresholds (after M0)

- **Inputs:** everything in §8.5. **Docs only, no code.**
- **Outputs:**
  1. `docs/benchmark-results/v080/baseline/README.md`: every baseline number with its command,
     commit and provenance.
  2. `docs/benchmark-results/v080/go-no-go.md`: one row per question below (spikes S1–S14,
     S4b, S6b), with its decision. Use this shape:

     | Question | Evidence | Decision | Affects |
     |---|---|---|---|
     | Do scriptrs and speakrs share one context concurrently? | S5 | yes → one process per card / no → two | L2-C, R2 |
     | Embedding math mode | S4 | fp32 or tf32 | L1-E, LE-A `_meta` |
     | Are v4 vectors the same space (cosine ≥ 0.999)? | S4 | yes/no | Wave E matching-during-migration flag |
     | Does ct2rs word timing equal faster-whisper's? | S3 | yes / port DTW | L2-B scope |
     | Do both ASR families + speakrs fit 12 GB with live off? With live on? | S7 | yes/no | residency policy |
     | Parakeet bias constants (v2, v3) | S2 | values | L2-A |
     | Light tier adoptions (Whisper small/base, distil, Parakeet 110M, LID model) | S9 | per candidate | L2-I, L2-J, L2-K |
     | Live bands τ_HIGH/MEDIUM/LOW for 1.5/3/5 s windows; GEMM latency | S10 | values | L4-G |
     | Streaming capacity (streams at p95 ≤ 150 ms per chunk) | S6 | value | G4 |
     | CPU decode ceiling; isolated-child overhead | S8 | × RT | e2e target; L1-D |
     | Is the scriptrs cache bounded without a patch (load order)? | S2, S7 | yes / needs D6a fork | L1-J, L2-A, §3.3 |
     | Does a long file block short ones in the unmodified scheduler? | S2 | latency ratio | L2-A slices, L1-I item 3 |
     | Do CTranslate2 and cudakit coexist in one process? | S5 | yes / two processes | L2-C, R19 |
     | Largest batch class that holds the live budget, per engine | S6 | values | live-open cap, L4-D |
     | Are upstream scheduler hooks needed for v0.8.0? | S6 | yes / no | L1-I items 3–4 |
     | Re-decode capacity and latency | S6b | values | L4-B2, G4 rows, profile |
     | Migrated vs inline vector comparability; tile vs native | S4b | cosine distributions | GE, L1-E |
     | Index storage FP16 or FP32 | S10 | max cosine diff, band changes | L4-G |
     | H2D/D2H bytes per audio hour; pinned vs pageable; CPU front-end cost | S12 | values | `eff.*` budgets, D16, L1-G2, L2-M |
     | Video: design (a) `ot-demux` or (b) spool; time to first audio | S13 | choice + values | DR-4, L1-D, `eff.decode_*` |
     | Dynamic-batching knee per model | S14 | batch size, max_queue_delay | `rtx3080ti-12g.toml`, G5 |
     | Native Whisper go/no-go (reported after M0-N, does not block G0) | S11 | go / no-go + re-plan | track WN, GN |

  3. `docs/benchmark-corpus/parity_thresholds.json` final values. Each comes from the plan's §8.2
     rule applied to the measured baseline, with a `"why"` string per metric, including the
     `eff.*` efficiency budgets of the master plan §3.11 and the S4b GE value.
  3a. Provisional values for `engine/config/profiles/rtx3080ti-12g.toml` (batch knees from S14,
     live-open cap from S6, re-decode session caps from S6b, residency from S7), written as a table
     in `go-no-go.md` for L1-K to encode.
  4. **Re-set the provisional e2e targets** in the master plan §1/§8.2: target = min(plan value,
     0.6 × the slowest measured component ceiling from S1/S2/S8). Edit the master plan in the
     same commit so it stays the single narrative.
  5. `docs/benchmark-results/v080/1180.md`: what served diarization under concurrency, queueing in
     the sidecar, and where the fix lives (engine admission). Draft the closing comment for #1180.
  6. #713 row updates for the rows that ran.
- **Acceptance (G0):** every G0 item in the master plan §8.2 is ticked with a link, or explicitly
  marked deferred with a reason. D1–D4, D6a, D14, D15 and D17 are ruled; for D16 and D18–D21 the
  owner has answered, or the coordinator records the default assumption the Wave 1 briefs will
  use (the master plan's recommendation).
- **Commits:** `docs(bench): record the v0.7.0 baseline`, `docs(bench): record Wave 0 spike
  results and decisions`, `chore(parity): finalise gate thresholds from the baseline`.

---

## 10. Standards applied in Wave 0 and how each is checked

| Standard | Lanes | Check |
|---|---|---|
| Python rules (ruff, mypy, bandit; split by concern; files ≤ ~300 lines) | L0-A, L0-B, L0-C | `scripts/safe-precommit.sh run --files …`; the wave runs both tiers `--all-files` |
| Rust rules (fmt, clippy `-D warnings`, doc, test `--locked`, deny; no `unwrap` outside tests; `#[expect]` with reason; `// SAFETY:` on every unsafe block in kernel/FFI code) | L0-D, L0-E, L0-H | pre-commit hooks scoped to `tools/engine-spikes/**`; planted clippy warning watched failing |
| Kernels (L0-H): sources and the offline build script committed, PTX built in the pinned builder container by the coordinator, entry-point list checked; ported code keeps its NOTICE | L0-H, M0-N | review question; the entry-point check in M0-N |
| Docs before hand-rolling (each brief's "Read first" list, cited in a `Docs:` trailer); custom code justified against the library it does not use (e.g. the `ot-demux` read/seek relay) | all | review question at merge |
| Tests that can fail; red first | all code lanes | named red tests in each brief; `python3 scripts/audit-tests.py backend/tests` in the wave |
| No hand-rolled duplicates (one normaliser, one cpWER, one psql helper, one stage-timing module) | L0-B, L0-C | review question; `rg` for second implementations |
| Database (one query per file in the exporter; no OFFSET) | L0-C | call-count test |
| Shell (`opentr.sh` edits) | L0-A | shellcheck hook; `test_opentr_bench_gates.py` |
| GPU safety (never GPU 0, never kill) | L0-A, M0 | `test_run_benchmark_gpu_targets.py`; M0 preconditions |
| Where files live (worktrees, cargo targets, scratch in `.claude/tmp`, raw results and video fixtures in the git-ignored main-checkout `benchmark/`) | all | lane cleanup pass; `git worktree list` at the end |
| Model licences (Nemotron, CrisperWhisper: operator-downloaded for M0 only, never committed; licence line recorded in the spike output) | L0-E, M0 | review question; `git ls-files` shows no weights |
| Dataset licence (CC BY 4.0 citation) | M0, L0-G | the citation appears in every results README |

## 11. Wave 0 test sweep (coordinator, once, on the merged tree)

After L0-A..F merge, before M0 (L0-H merges later; its crate is covered by the same workspace
commands in whichever wave sweep is current when it lands):

```bash
cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/release-v0.8.0
scripts/safe-precommit.sh run --all-files
scripts/safe-precommit.sh run --all-files --hook-stage pre-push
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_run_benchmark_gpu_targets.py \
  backend/tests/unit/test_parity_scorers.py backend/tests/unit/test_parity_gate.py \
  backend/tests/unit/test_opentr_bench_gates.py backend/tests/unit/test_stage_timing.py
python3 scripts/audit-tests.py backend/tests
(cd tools/engine-spikes && CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/w0 \
  cargo fmt --all -- --check && cargo clippy --workspace --all-targets -- -D warnings && cargo test --workspace --locked && cargo deny check)
```

The full backend suite runs in M0's window through `./scripts/run-integration-tests.sh`, only if
the coordinator is also merging other v0.8.0 plans' lanes in this wave. Otherwise the targeted set
above plus the gpu-marked `test_diarization_parity_gate.py` (run in M0 against the fresh stack) is
the sweep. Green → tag the wave `v0.8.0-w0` (annotated).
