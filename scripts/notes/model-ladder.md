# Model ladder: every speech model, with diarization, on AMI and ICSI

What it answers: how accurate the engine can be on a small card while staying fast. For every ASR
model of `engine/models/manifest.toml` it measures word error rate, speaker error (DER, JER), speed
(RTFx) and the peak GPU memory of the engine process, then ranks the models, draws speed against
WER and against DER with the Pareto front marked, and says which model is best for a 4, 6, 8, 12
or 24+ GB card.

**Data: the AMI and ICSI meeting corpora only** (the paper's `paper_tonight_ami8` and
`paper_tonight_icsi4` sets, 12 recordings, 7.88 h). They are licensed data that may be published.
Never put local podcast or dev-clip names in anything committed here.

It is the paper pipeline with generated systems, not a second pipeline: `scripts/bench/paper_bench/`
(`ladder_models.py` reads the manifest and `engine/config/models.gen.json`, `ladder_systems.py` makes one
system per model, precision and diarization mode, `ladder_run.py` runs each as an accuracy leg,
`ladder_report.py` writes the report through `parity/run_render.py`). Results are the same
`ot-paper-run/v1` run files and `ot-parity-score/v1` score files, under
`docs/results/benchmarks/v080/ladder/<leg id>/`.

## What a leg is

| Dimension | Values | Source |
|---|---|---|
| Model | every `whisper-*-native` set, the three `parakeet-*` sets | manifest, joined to `models.gen.json` |
| Precision | Whisper: `fp16` (default) and `int8`; Parakeet: `fp16` only | `engine.proto` `ModelSetStatus.precisions`; FP32 is the CPU lane only, so it is not a CUDA leg |
| Diarization | `cuda` (default) and `cuda-fast` | `[models.speakrs-community1] mode` in the engine config |

A leg id is `L-<engine id>-<precision>-<mode>`. The model is chosen per job like systems `C` and
`C-pk` choose theirs: `--asr-family F --asr-runtime R --asr-model <catalog id>` (the catalog id is
sent as the upload's `whisper_model`). A Whisper leg first sets its precision through the model
library (`POST /api/admin/local-models/precision`), restarts the engine with
`./opentr.sh restart-backend --fresh ladder --only ot-engine` (compose `restart -t` with the CUDA stop
grace, issue #782; the same path the crash tests use) so the slot model picks it up, and checks it
(`paper_benchmark.py set-precision` and `check-precision`). Every leg gets its own
fresh stack (`otfresh-ladder`, port offset 730, `paper-v080` worktree), so its peak VRAM is that
model's alone.

Not run, and listed in `ladder plan` with the reason:

- **Nemotron streaming 0.6B (both sets)**: the engine serves them to live sessions only. They have
  no descriptor and no per-job selection, so a batch benchmark cannot ask for them.

**`cuda-fast` legs** (diarization mode `cuda-fast`, speakrs' 2 s segmentation step) start their stack
with `./opentr.sh start dev --fresh ladder ... --with-fast-diarization`. The engine reads the mode from an
operator file only (a model table cannot come from the environment), so that flag loads
`deploy/compose/dev/docker-compose.engine-fast-diarization.yml`, which mounts `engine/config/operator.fast-diarization.toml`
(one key, `[models.speakrs-community1] mode = "cuda-fast"`) and points `serve` at it, as
`--with-engine-sweep` does for its own file. It is opt-in, the default mode stays `cuda`, the flag is
isolated by `--fresh` like the other `--with-*` overlays, and it cannot be combined with
`--with-engine-sweep` (`serve` takes one operator file). **The stack scripts run from the `paper-v080`
worktree, so the freeze tag must contain this overlay and flag**: cut it after this change merges.

## INT8 exports and the shared model cache (read from the code)

- `download-models.sh --int8` runs one-shot engine containers that mount the MAIN models root
  (`$MODEL_CACHE_DIR/engine`, default `models/engine`) read-write and write the INT8 copy as a new
  directory `whisper-native/<engine id>/<revision>-i8` (`models export-whisper`, `export.rs`:
  `<fp16 dir>-i8`, built in a `.partial` directory and renamed into place). It never opens a weight
  file of the FP16 export for writing, so the hardlinks the rehearsals make
  (`scripts/release-tests/lib/model-cache.sh`, which links every file of 1 MiB or more and copies the
  `MC_ENGINE_WRITABLE` ones) cannot change under it; `model-precision.json` is in that list, so a
  rehearsal copy of the cache holds its own record. New `-i8` directories simply appear in `models/`.
- A fresh ladder stack writes nowhere in that tree. Its engine models root is
  `.fresh/<name>/engine/models`; `engine_link_shared_models` makes each set directory a symlink to
  `/models/engine-shared/<dir>`, the read-only mount of the main cache (compose `:ro`, and
  `fresh-deployments.md`: "nothing writes back"). The engine's own writes (`model-precision.json`, the
  `models verify` marker, tune and CUDA caches, licences) land in the stack's own directory. An INT8
  export asked for from inside a stack would go to `whisper-native/<id>/<rev>-i8` through that
  read-only symlink and fail as `MODEL_STORE_NOT_WRITABLE` (`install.rs`, `NotWritable`); it cannot
  reach the shared tree. One quirk: `engine_link_shared_models` also symlinks a `model-precision.json`
  the main cache holds into the stack; the engine replaces that link by rename (temporary file in the
  stack's own directory), so the shared file is never written, and every leg sets its precision
  explicitly anyway.
- So the INT8 copies are made once, up front, in the main models root, and every leg reads them
  read-only. `ladder run` enforces it: before any stack starts it checks that each INT8 leg's model has
  a non-empty `*-i8` export under the main models root (`--models-dir` overrides; the default is
  `ENGINE_SHARED_MODELS_DIR`, else `$MODEL_CACHE_DIR/engine`, else `<main checkout>/models/engine`), and
  stops with exit 2 and the command to run when one is missing. A dry run reports it and carries on.

## One-time preparation (owner-approved window; nothing here starts a stack)

1. The `paper-v080` worktree at the freeze tag is created by the first run (`--freeze-tag <tag>`).
2. Provision every model, FP16 and INT8, once, from the main checkout (this is the only writer of the
   shared cache): `OT_ENGINE_OPTIONAL_SETS=all ./scripts/ops/download-models.sh --int8 all`. The models under their own
   licence (CrisperWhisper, Parakeet TDT-CTC 110M) ask for acceptance; accept them in the model
   settings first, or those legs fail at the engine.
3. AMI and ICSI audio and references on the NAS (`/mnt/nas/datasets/speech`); the run verifies the
   references against their pinned hashes before scoring.

## Run order

All from the main checkout, GPU 1 only (`CUDA_DEVICE_ORDER=PCI_BUS_ID` is set for every stack
command by the driver; export it in your shell too), **one stack at a time** (stop the owner's dev
stack first; the preflight refuses a busy host), under the shared host lock:

```bash
export CUDA_DEVICE_ORDER=PCI_BUS_ID
PY=backend/venv/bin/python
# 1. what would run, how long (no stack, no GPU)
$PY scripts/bench/paper_benchmark.py ladder plan
# 2. exactly which commands the first leg runs (nothing executes)
$PY scripts/bench/paper_benchmark.py ladder run --dry-run --limit 1 --freeze-tag <tag>
# 3. a pilot: the default model at both precisions, then read its speed out of the plan
flock -o "$HOST_COORD_DIR/heavy.lock" nice -n 19 \
  $PY scripts/bench/paper_benchmark.py ladder run --freeze-tag <tag> --models large-v3-turbo
# 4. everything else; resumable: a leg with its three score files and a run file is skipped,
#    so after a stop run the same command again
flock -o "$HOST_COORD_DIR/heavy.lock" nice -n 19 \
  $PY scripts/bench/paper_benchmark.py ladder run --freeze-tag <tag>
# 5. rankings, card-size view and charts (CPU only)
$PY scripts/bench/paper_benchmark.py ladder report      # docs/results/benchmarks/v080/ladder/report/
```

`ladder plan --models tiny --precisions int8` (and the same flags on `run`) narrow the legs;
`--rtfx-table speeds.json` feeds known speeds (`{"<leg id>": 300, "<catalog id>:int8": 250}`) into the
estimate; `run --force` redoes a finished leg.

## Expected duration

78 legs (21 models; Whisper at two precisions; each at both diarization modes). `ladder plan` prints the estimate: about
**26.8 GPU hours** before anything is measured (about 13.4 h for the 39 `cuda` legs alone, selected with
`--diar-modes cuda`), with raw per-leg figures of 18 to 21 minutes. The `cuda-fast` legs are estimated at the `cuda` diarization speed, so they are a little long. That
rests on an assumed 100x ASR speed for every model except Large V3 Turbo (224x FP16 and 252x INT8,
measured 2026-12-08 with diarization off) and 15 minutes of stack start, engine restart, export and
scoring per leg; diarization is added at the measured 475x. Small models will beat it and the large
ones may not. As legs finish, `plan` replaces the assumption with each leg's own speed.

## Reading the result

`ladder.md` and `ladder.html` (self-contained, light and dark) hold the two rankings, the table
"what fits on a card" and the two charts; `ladder.json` (`ot-ladder-report/v1`) holds every row.
A card of N GB is taken to hold any model whose measured peak is at most N GiB, so the best model for
8 GB may belong to the 4 GB class. "Fastest within one WER point" is the highest RTFx among models
at most one percentage point of WER above the most accurate one that fits.

Tests: `backend/tests/unit/test_paper_bench_ladder_{systems,report,cli}.py`.
