---
title: "Diarization boundary correction: metrics and benchmark"
description: The boundary-correction metrics module, the benchmark harness and corpus layout, cloud-provider testing and the GPU-free regression test.
---

Part of [Diarization Boundary Correction (Internals)](./diarization-boundary-correction.md).

## Metrics module

**Module:** `backend/tests/fixtures/diarization_scoring.py`.

The headline metric is **WSER (Word Speaker Error Rate)**. Because Whisper words and timings
are held fixed across reference and hypothesis, every word has an identity, so WSER is exact,
**alignment-free, and collar-free** — a 1–3 word bleed counts as exactly 1–3 word errors.
Heavy/optional deps (`pyannote.metrics`, `meeteval`) are imported lazily so the module loads
in fast unit tests.

Key functions:

- `wser(ref_words, hyp_words)` — count- and duration-weighted WSER over a parallel word
  inventory, with the optimal hyp→ref label permutation (`linear_sum_assignment`).
- `count_bleed_islands(ref_seq, hyp_seq, max_island=3)` — the direct bug signature: spurious
  wrong-speaker islands flanked by the same correct speaker. Plus `island_histogram()`.
- `der(...)` — Diarization Error Rate via `pyannote.metrics` (cross-check).
- `cpwer(...)` — concatenated min-permutation WER via `meeteval` (cross-check).
- `boundary_prf(...)`, `speaker_count_match(...)`, and `paired_bootstrap_wser(...)` for a
  paired bootstrap CI on the pooled (OFF − ON) improvement (significant only if `ci_low > 0`).

## Benchmark harness

**Script:** `backend/scripts/benchmark_boundary.py`.

Runs inside the backend container. The expensive GPU stage runs **once per (file, model)**;
its raw inference result is cached to `*.rawinfer.json`, so re-runs are CPU-only. For each
(file, model) it produces speaker-assigned segments with `backend/scripts/boundary_replay.py`
(the Python oracle of the engine's `ASSIGNED` assembly: sentence splitting, dedup, speaker
assignment), then evaluates `finalize_segments` with smoothing **OFF vs ON**, reporting WSER (headline), cpWER
and DER (cross-checks), and a paired bootstrap over the pooled improvement.

```bash
./opentr.sh shell backend      # then, inside the container:
python /app/scripts/benchmark_boundary.py \
    --corpus <corpus.json visible in the container> \
    --models large-v3 --sample 5 --smoothing on --out <output dir>
```

The script path is `/app/scripts/benchmark_boundary.py`; the corpus file must be visible inside the
container. `--out` is required; `--cache-dir` defaults to `<out>/cache`.

Reference resolution (`--reference auto`): a positional `*.words.json` is used exactly
(no mapping); otherwise a `*.ref.rttm` is midpoint-mapped via `assign_words_from_turns`.

### Corpus layout

```text
diarization_boundary_corpus/      # under backend/tests/eval/
  corpus.json                     # manifest (one entry per file)
  <dataset>/<file_id>/
    download.sh                   # source URL + sha256 of the decoded 16 kHz mono WAV
    audio.wav                     # 16 kHz mono (gitignored)
    reference.words.json          # [{start,end,word,speaker}] — WSER reference
    reference.rttm                # same-speaker words collapsed — DER cross-check
    reference.turns.rttm          # model-independent turns (midpoint lookup for the model sweep)
    deepgram.rttm / aws.rttm / pyannote_ai.rttm   # cloud oracle outputs (after keys)
    provenance.md                 # model, commit SHA, date, labeler
  cache/<file_id>__<model>.rawinfer.json          # GPU-once fixtures (gitignored)
```

### Cloud-provider testing (reusable Karpathy clips)

The Karpathy acceptance clip is local development test material only, never a published result. It is kept here so it can be re-used without re-downloading. These are
**gitignored** (`*.wav`) — persistent on the host, never committed:

```text
karpathy/karpathy_kwSVtQ7dziU/
  audio.wav          # full ~66 min, 16 kHz mono (122 MB)  — the labeling source
  karpathy_10m.wav   # first 10 min  (19 MB)  — the cloud-vs-local comparison clip
  clip30.wav         # 30 s slice    (~940 KB) — quick single-provider smoke test
  reference.rttm     # COMMITTED — the maintainer's hand labels (ground truth for WSER)
```

The backend and worker containers mounts only `backend/` → `/app`, so this folder is **not** visible
inside the container. Stage the clips into the worker's `/tmp` before running a test:

```bash
K=backend/tests/eval/diarization_boundary_corpus/karpathy/karpathy_kwSVtQ7dziU
docker compose cp $K/karpathy_10m.wav celery-worker:/tmp/karpathy_10m.wav
docker compose cp $K/clip30.wav       celery-worker:/tmp/clip30.wav
docker compose cp $K/reference.rttm   celery-worker:/tmp/karpathy_ref.rttm
```

Then run the harness (config ids are rows in `user_asr_settings`; keys decrypt from the DB):

```bash
# single provider, quick smoke test (validate + transcribe the 30 s clip)
docker compose exec -T celery-worker python -m scripts.test_cloud_asr \
    --config-id <id> --audio /tmp/clip30.wav --max-speakers 2
```

**If the clips are missing** (e.g. fresh checkout, or the host copy was cleared), re-download the
source with the folder's `download.sh`, or rebuild from a copy of the labeled file already stored
in the object store (substitute that file's object key):

```bash
docker compose exec -T celery-worker python -c \
  "from app.services.storage.minio_service import download_file_to_path; \
   download_file_to_path('<object-key>.mp4','/tmp/karp_src.mp4')"
docker compose exec -T celery-worker bash -lc \
  'ffmpeg -y -i /tmp/karp_src.mp4 -ar 16000 -ac 1 -t 600 /tmp/karpathy_10m.wav && \
   ffmpeg -y -ss 90 -t 30 -i /tmp/karpathy_10m.wav -ar 16000 -ac 1 /tmp/clip30.wav'
# then docker compose cp them back into this folder to re-persist.
```

Results table + per-provider notes: `docs/results/diarization-boundary/cloud-comparison.md`.
If you ingest the Karpathy clip into a deployment to hand-label it, **do not reprocess that file
afterwards**: the DB row holds the hand labels. (The maintainers' labeled copy is `media_file` uuid
`b1c6e10a…`; it exists only on their deployment.)

## GPU-free regression test

**Test:** `backend/tests/integration/test_boundary_regression.py`.
**Fixtures:** `backend/tests/fixtures/boundary/` (committed `*.rawinfer.json` + sibling
`*.ref.words.json` / `*.baseline.json`).

This module **never calls the GPU** — the expensive transcription/diarization output is
frozen in committed fixtures, so the test replays only the CPU path:

```text
json.loads(fixture)
  → replay_assigned                  (CPU only — GPU output frozen)
  → finalize_segments OFF / ON       (boundary smoothing under test)
  → WSER / island / DER assertions   (vs a frozen baseline)
```

Two layers:

1. `test_fixture_regression` — parametrized over `fixtures/boundary/*.rawinfer.json`. A real
   fixture **is committed**: `karpathy_10m` (the reporter's clip, 10-min slice) ships as a
   trio — `karpathy_10m.rawinfer.json` (frozen GPU output, ~200 KB), `karpathy_10m.ref.words.json`
   (per-word ground truth, derived from the committed `reference.rttm` turns), and
   `karpathy_10m.baseline.json` (frozen OFF/ON WSER + island + DER numbers). For each fixture
   the test asserts ON WSER does not worsen vs the frozen OFF baseline (5% slack), ON introduces
   **zero** new bleed islands, word-derived collar-0 DER does not worsen, and — against the
   committed baseline — ON WSER and island count have not drifted. This is the gate that stops a
   future change to `assign_speakers`, the margin logic, or `smooth_word_speakers` from silently
   regressing the fix; it runs **GPU-free in CI** (the GPU output is frozen in the fixture).
   Regenerate the trio after an intentional change with
   the engine's regression-fixture builder (the Python `build_regression_fixture` script was removed in v0.7.0), run on a GPU host.
2. `test_synthetic_bleed_fixed` — fully self-contained (no GPU, no fixture, no engine).
   Builds a crafted 2-word bleed island in Python, runs `finalize_segments` OFF/ON, and
   asserts ON clears the island and improves WSER while OFF preserves it. Always runs in CI.

Run it:

```bash
cd backend && PYTHONPATH=. python -m pytest \
    tests/integration/test_boundary_regression.py -v
```

Unit tests for the resolver itself live in
`backend/tests/unit/diarization/test_boundary_resolver.py`.
