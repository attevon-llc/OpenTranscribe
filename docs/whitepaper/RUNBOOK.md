# Paper benchmark runbook

How to run the Rust engine paper's benchmark the moment a quiet window opens. The design and
rationale are the research benchmark design notes (the plan); the hypotheses, margins and
the rule on a failed bar are `docs/whitepaper/preregistration.md`. This file is only the procedure.

Written 2026-12-07 against `integration/v080-w9` at `8314ed28f`, updated the same day on branch
`v080/paper`. Every command below was proved with `--dry-run`, `--help` and unit tests
(`backend/tests/unit/test_paper_bench_*.py`); **no leg has been run**: the first real run is the first
test of the tools against a live stack. A unit test replays every leg and checks each flag the driver
passes against the tool it goes to, so a removed flag fails in CI, not in a window.
`paper_benchmark.py list` prints every leg id and the 13 windows with their sessions.

**Not runnable yet.** Section 1 lists the blockers. Run nothing below until each one that names your
window is closed.

## 0. Ground rules

- GPU 1 (RTX 3080 Ti, PCI `00000000:04:00.0`) only. Never GPU 0. GPU 2 only when it is free of
  other work (plan O-4).
- Every host-side CUDA process sets `CUDA_DEVICE_ORDER=PCI_BUS_ID` (the driver does it for its own
  steps; `engine/README.md` "Which GPU the engine opens").
- Never the live stack, never a bare `docker compose up`: every stack is a `./opentr.sh start dev
  --fresh <name>` started by the driver from the system's own worktree.
- No audio, transcript or reference text enters git. Raw outputs stay in the main checkout's
  git-ignored `benchmark/results/v080/paper/`; only scores, run facts and statistics are committed.
- Never `pkill`/`kill -9`. A stuck session is stopped with `./opentr.sh stop --fresh <name>` from its
  worktree. Orphan check (`nvidia-smi --id=1 --query-compute-apps=pid,process_name,used_memory
  --format=csv`) at the start and end of every leg; the driver prints the card's compute processes
  after every teardown (`leftover-check` step).
- Python: the main checkout's venv, `<main checkout>/backend/venv/bin/python`
  (scipy 1.18.1, matplotlib 3.11.2, meeteval, pyannote.metrics present). Below, `PY` is that path.

## 1. Blockers (close every one that names your window before its first leg)

| # | Blocker | Where | Effect on the paper | Owner / fix |
|---|---|---|---|---|
| B-1 | closed: system C no longer passes the removed `--pipeline-backend` flag | `scripts/bench/paper_bench/systems.py`; `test_paper_bench_flag_contract.py` | none | done (this branch) |
| B-2 | closed: A, B and B-fp16 each run from their own worktree (`paper-v070-a`, `paper-v070`, `paper-v070-fp16`) with their own `.env`; the driver creates the worktree and the file and `verify-env` checks the container | `scripts/bench/paper_bench/worktrees.py`, `systems.py` | none | done (this branch). The `.env` is a copy of the main checkout's file (or `--env-source`), mode 0600, git-ignored; the driver sets only the lines that separate the systems |
| B-3 | No engine freeze: the 2026-12-07 integration run is red, and the freeze is "the first green integration run" (O-6) | maintainer | no tag `paper/v080-sut-<date>` to pin C | maintainer, after a green integration run. The freeze must contain `deploy/compose/docker-compose.engine-gpu.yml` with the `OT_ENGINE__GPU__VRAM_BUDGET_MB` passthrough (commit `2512c56de` of this branch) or W12 and M-1 cannot cap the card |
| B-4 | Engine image ships `libcublasLt.so.13` but not `libcublas.so.13`: every device Text role (embeddings, rerank, toxicity, PII) fails to load | `engine/Dockerfile.prod` `cublas` stage (integration run step 3) | uploads complete without search indexing; RQ7 "fully indexed" cannot be measured; the stack gate's role probe aborts, so any window that starts the C stack may not start | engine image fix |
| B-5 | Parakeet stages its model under the read-only `pipeline_scratch` mount | `ot-engine-server/src/asr/load_parakeet.rs:71`, `docker-compose.yml` | default English jobs (auto family) never finish: the C-pk arm (A-pk, T-C-pk) and the batch background of W4 (the g5 mix asks for `auto`) hang; C itself pins Whisper | engine default-family fix |
| B-6 | speakrs community-1 takes 4.47 GB against a 2.72 GB lease in `rtx3080ti-12g` | `engine/config/profiles/rtx3080ti-12g.toml` | the governor under-counts; the 8 GB legs (W12, M-1) are invalid until fixed. H3 is unaffected (NVML per-process memory) | VRAM-governor fix |
| B-7 | `preregistration.md` is still a draft and has open items | `docs/whitepaper/preregistration.md` "Open items before T-1" | its commit hash is what the paper quotes; it must be final before W1 | maintainer |
| B-8 | The driver's defaults still name the excluded Karpathy recording: `ACCURACY_SETS` and the `A-Bfp16` default in `systems.py`, and `karpathy_full` in `paper_timing_t8.json` | `scripts/bench/paper_bench/systems.py`, `docs/results/benchmark-corpus/paper_timing_t8.json` | a leg run without `--set` reads unlicensed audio; every T8 window (W7 to W12) and M-1 does today | code change before T-1: drop it from the defaults; replace it in T8 with the licensed two-speaker file of `datasets.md` (or drop T8 to 7 files) by a pre-T-1 amendment |

Fixed: `--mint api --cookie-file` used to send only a `Cookie` header, which the CSRF
middleware (`backend/app/middleware/csrf.py`) refuses. `mint_api` now echoes the cookie's `csrf_token`
entry as `X-CSRF-Token`, so the cookie file must hold the full `Cookie` header value including
`csrf_token=`. Verified against a mock of the middleware, not a running stack; the driver still uses
`--mint local`.

## 2. Systems under test

| ID | What | Worktree (under `<main checkout>/.claude/worktrees/`, created by the driver) | Fresh stack, port offset | What makes it that system |
|---|---|---|---|---|
| A | v0.7.0, faster-whisper `int8_float16` + in-process PyTorch pyannote | `paper-v070-a` (detached `b4df535d1`) | `ppa`, 710, `--no-diar-native` | its `.env`: `ENGINE_DIARIZER_BACKEND=pyannote`, no `WHISPER_COMPUTE_TYPE` |
| B | v0.7.0 as shipped: faster-whisper + `diar-native` 0.3.3 sidecar | `paper-v070` | `ppb`, 711 | its `.env`: `ENGINE_DIARIZER_BACKEND=native`, `ENGINE_DIARIZER_REQUIRE_SIDECAR=true`, no `WHISPER_COMPUTE_TYPE` |
| B-fp16 | B with Whisper FP16 | `paper-v070-fp16` | `ppf`, 712 | its `.env`: as B plus `WHISPER_COMPUTE_TYPE=float16` |
| C | v0.8.0 engine, native Whisper FP16 | `paper-v080` (detached at the freeze tag) | `ppc`, 720 | `benchmark_parallel.py --asr-family whisper --asr-runtime native` |
| C-pk | optional: v0.8.0 Parakeet TDT 0.6B v3 | `paper-v080` | `ppk`, 721 | `--asr-family parakeet --asr-runtime scriptrs` (B-5 first) |

`verify-env` reads the variables from the running GPU worker (A, B, B-fp16) before any upload and
refuses the system when one differs; an unset `WHISPER_COMPUTE_TYPE` must read empty, so a stray line
copied from the owner's `.env` cannot turn B into B-fp16. For a capped C session (W12, M-1) it reads
`OT_ENGINE__GPU__VRAM_BUDGET_MB` from the engine container and runs `./opentr.sh engine --fresh ppc
config check`.

Pins (owner decision O-1): A/B run the stack from `b4df535d1`, whose ML path equals revision
`14b9d1aec` of the published `davidamacey/opentranscribe-backend:v0.7.0` (`fba117751168`,
present locally). The driver's `./opentr.sh start dev --fresh` **builds a dev image** from the
worktree rather than running `fba117751168` (the existing baseline-3 v0.7.0 run did the same: image
`opentranscribe-backend:otfresh-v070base`). The run file records the built image id; the
pre-registration states which one is the pin (open item 2).

The sidecar is `davidamacey/diar-native:0.3.3` (`0e347f75164d`, present locally). With
`ENGINE_DIARIZER_REQUIRE_SIDECAR=true` a missing sidecar fails the task instead of falling back to
in-process pyannote; the driver's `provenance-*` step still voids a B run whose transcripts say
`diarization_provider != native`.

## 3. Datasets (never copied; read in place)

| Set | Manifest (`docs/results/benchmark-corpus/`) | Audio | References |
|---|---|---|---|
| AMI test, 16 meetings, 9.06 h | `parity_ami_test16.json` | `<local media>` | rebuilt by `scripts/bench/parity/build_word_refs.py --corpus ami` from `<local media>`, verified against `parity_refs.sha256` |
| AMI-8 (pre-registered subset), 4.23 h | `paper_tonight_ami8.json` | same | same |
| ICSI s8, 8 meetings, 8.03 h | `parity_icsi_s8.json` | `<local media>` | `build_word_refs.py --corpus icsi`, same manifest |
| ICSI-4 (pre-registered subset), 3.65 h | `paper_tonight_icsi4.json` | same | same |
| T3 timing set, 1.15 h | `paper_timing_t3.json` | IS1009a, ES2004a (AMI), Bro011 (ICSI) | not scored in timing legs |
| ~~Karpathy~~ (**excluded**, `datasets.md`) | `parity_karpathy.json` | not to be read by any paper leg | no licence: YouTube Terms; see `datasets.md` |

Licences: the audit is `docs/whitepaper/datasets.md` (official sources, access dates, verdicts).
AMI and ICSI (Edinburgh releases) are CC BY 4.0 (`<local media>`); every
table built on them carries the attribution line of `datasets.md`. The Karpathy recording is
**excluded** (no licence; the YouTube Terms forbid the download and non-personal use): no leg reads it,
and the driver's defaults that still name it (`ACCURACY_SETS`, `A-Bfp16`, `paper_timing_t8.json`) are
pre-T-1 open items, so every command below passes `--set` explicitly. Earnings-21/22 audio has no stated
licence and is excluded (O-5 not approved on these terms). Owner decision O-2: H2 is tested on the
full AMI test split and ICSI s8 (pre-registration amendment A-1).

## 4. Metrics (what the scorers compute)

The driver runs three scorers per set and dataset (`scripts/bench/paper_bench/plan.py` `score_steps`):

| File (in `docs/results/benchmarks/v080/paper/<leg>/`) | Scorer | Metrics |
|---|---|---|
| `scores_<sys>_<set>_<ds>_asr.json` | `scripts/bench/score_asr_parity.py --hyp --ref --normalizer whisper --tcpwer-collar 5` | WER (repo normaliser), `wer_whisper` (Whisper normaliser, pinned spelling map), cpWER, tcpWER (collar 5 s), WSER, word timing |
| `scores_<sys>_<set>_<ds>_diar_words.json` | `scripts/bench/score_diar_parity.py --hyp --ref --rttm-root --ref-turns words` | **primary** DER (collar 0 and 0.25), components, JER, against reference turns built from reference word times (BUT AMI-diarization-setup `only_words` construction, `scripts/bench/parity/diar_metrics.py`; owner decision O-10) |
| `scores_<sys>_<set>_<ds>_diar_rttm.json` | same without `--ref-turns` | secondary DER/JER against the segment-level NXT RTTMs (repo-gate continuity) |

All scores are pooled ratios of sums over recordings, both sides cropped to the reference's scored
region (`scripts/bench/parity/region.py`). Statistics (`paper_benchmark.py stats`): bootstrap over
recordings, BCa, 10,000 resamples, seed 20261206; TOST for H2; Holm.

### Reading a benchmark run

`scripts/bench/run_report.py` turns one or more run directories (what `scripts/bench/stack-app-runs.py upload`
writes) into `report.md`, `report.html` and `report.json`: accuracy beside speed, per recording and
pooled, with the change between runs, the method notes and a line for everything not measured
(`n/m`). It is a view: it computes no metric. The accuracy numbers are the `scores_*.json` files of
the table above, read back (`paper_bench.collect.dataset_of` names them, `paper_bench.stats.pooled_ratio`
pools them), so the report and `numbers.tex` show the same figure for the same file.

```bash
$PY scripts/bench/run_report.py --run v0.6.1=<run dir> --run v0.7.0=<run dir> \
    --ref <ot-parity-ref/v1 dir> [--rttm-root <root>] --out <report dir>   # scores the runs, then reports
$PY scripts/bench/run_report.py --run C=<run dir> --scores <dir of scores_C_*.json> --out <report dir>
```

Only AMI and ICSI numbers are paper-eligible; a run that scored any other recording is labelled
"local only — not paper-eligible". Speed in a run directory is a local wall time, not the timed legs'
`ot-paper-run/v1` numbers.

## 5. One-time setup (no GPU, no lock)

```bash
REPO=<main checkout>
PY=$REPO/backend/venv/bin/python
FT=paper/v080-sut-YYYYMMDD
cd $REPO

# v0.8.0: the freeze tag (maintainer, after a green integration run; local only, never pushed without a maintainer's sign-off).
git tag -a $FT -m "paper system C freeze" <green merge commit>
```

- The three v0.7.0 worktrees and system C's `paper-v080` are created by the driver on first use
  (`git worktree add --detach .claude/worktrees/<name> b4df535d1` or `$FT`); a worktree that exists at
  another commit is refused. A v0.7.0 worktree gets its own `.env`: a copy of the main checkout's
  `.env` (never printed, mode 0600, refused unless git ignores it) with only the variables of section 2
  set. `--env-source FILE` names another file to copy. Nothing from it is staged.
- Engine models for the `ppc` stack: `./scripts/ops/download-models.sh` from `paper-v080` (pull, convert,
  export-whisper, verify), then `./opentr.sh engine --fresh ppc models verify` once the stack exists.
- Rust tools for W3, W4, W13 (CPU only, outside any window; a per-build `CARGO_TARGET_DIR`): from
  `paper-v080/engine`, `cargo build --release -p ot-engine-bench -p ot-whisper-bench`; from
  `paper-v080/tools/engine-spikes`, `cargo build --release -p spike-diar`. Pass `--engine-bin-dir DIR` and
  `--spike-bin-dir DIR` when the binaries are not under `<worktree>/engine/target/release` and
  `<worktree>/tools/engine-spikes/target/release`.
- The playback leg builds its video with the pinned ffmpeg (`backend/tests/fixtures/playback_matrix.py`
  resolves it; `PLAYBACK_FFMPEG_DIR` or the host's `/opt/ffmpeg-9.1`).
- The driver runs from **the checkout whose `docs/results/benchmarks/v080/paper/` should receive the
  committed results** (for example a `paper-results` worktree of this branch); `REPO` in
  `scripts/bench/paper_bench/systems.py` is the tree the script lives in.
- Build every stack once **outside** the windows, so a window never pays an image build (the 2026-12-07
  cold engine build took 2960 s, more than the driver's 1800 s boot timeout and far more than the
  7 min session budget). The accuracy legs (section 7) do exactly that; run them first.

Check every leg on paper first (prints the steps, runs none, touches no stack or lock file):

```bash
$PY scripts/bench/paper_benchmark.py list                       # every leg id, the 13 windows and their sessions
for leg in A-C A-B A-A A-Bfp16 A-pk M-1; do $PY scripts/bench/paper_benchmark.py run --leg $leg --dry-run; done
for w in $(seq 1 13); do $PY scripts/bench/paper_benchmark.py window --window W$w --dry-run; done
$PY scripts/bench/paper_benchmark.py schedule --window W1       # seeded pass orders and estimates of a window
$PY scripts/bench/paper_benchmark.py manifest --latex           # model table for the paper (engine/models/manifest.toml)
```

## 6. Host protocol (optional shared host lock, plan section 5.1)

`HOST_COORD_DIR` names a directory that every heavy job on a shared host agrees on (`heavy.lock`,
`heavy.lock.owner`, `overlap.owner`). Unset, the driver takes no lock and writes no owner files;
the `flock` wrappers below are then optional.

| Kind | Wrapper | Before start | During |
|---|---|---|---|
| Accuracy (shared) | `flock -o -s $HOST_COORD_DIR/heavy.lock nice -n 19 <cmd>` | 1-minute load <= 40; no `NO-OVERLAP` or `HOLD opentranscribe` line in `$HOST_COORD_DIR/overlap.owner` | the driver adds and removes its own `overlap.owner` line (8 cores) |
| Timing (exclusive) | `flock -o $HOST_COORD_DIR/heavy.lock <cmd>` inside a window **booked with the host's other users at least 30 min ahead, at most 60 min long** | preflight (driver, `hostcheck.TIMING`): load <= 8, GPU 1 <= 50 C, no other compute process on GPU 1, no throttle reason at idle | other users of the host run only niced coding and unit tests (no builds over 4 jobs, no container starts or stops). The `window` command writes `$HOST_COORD_DIR/heavy.lock.owner` and clears it on exit |

`-o` on every `flock` matters: the engine's sandboxed decoder child refuses inherited descriptors
above 2. O-3 approved 13 one-hour windows over 4-5 days, night windows first.

## 7. Phase A: accuracy legs (shared lock, GPU 1)

Order C, B, A, B-fp16 (C first so the paper's subject has a result if the night is cut short).

```bash
cd $REPO   # the results checkout, see section 5
SETS=parity_ami_test16,parity_icsi_s8      # H2 family (O-2, pre-registration amendment A-1)
# never parity_karpathy: excluded by the licence audit (datasets.md, amendment A-1)
# a leg with CTC forced alignment on (results go to <leg>-align, never into the statistics):
#   ... run --leg A-C --forced-alignment en --set $SETS --freeze-tag $FT
flock -o -s $HOST_COORD_DIR/heavy.lock nice -n 19 $PY scripts/bench/paper_benchmark.py run --leg A-C --set $SETS \
    --freeze-tag paper/v080-sut-YYYYMMDD
flock -o -s $HOST_COORD_DIR/heavy.lock nice -n 19 $PY scripts/bench/paper_benchmark.py run --leg A-B --set $SETS
flock -o -s $HOST_COORD_DIR/heavy.lock nice -n 19 $PY scripts/bench/paper_benchmark.py run --leg A-A --set $SETS
flock -o -s $HOST_COORD_DIR/heavy.lock nice -n 19 $PY scripts/bench/paper_benchmark.py run --leg A-Bfp16 \
    --set parity_ami_test16
```

Optional Parakeet arm (after B-5): `... run --leg A-pk --set $SETS --freeze-tag $FT`.

Without `--set` a leg runs the default in `ACCURACY_LEGS` (`systems.py`), which is still the superseded
AMI-8/ICSI-4/Karpathy design: **always pass `--set`** until a code change updates it. The ASR scorer
always writes the repo-normalised WER, the Whisper-normalised `wer_whisper` (the pinned spelling map,
`scripts/bench/parity/data/whisper_normalizer/`, openai/whisper at `ea1c266`, MIT) and `tcpwer` (collar 5 s,
meeteval).

Each leg: worktree check, preflight, stack up from the system's worktree, health check, (A/B/B-fp16)
container environment check, then per set and dataset: write `corpus.json`, rebuild and verify
references, one sequential upload pass (`benchmark_parallel.py --upload --keep-uploads --sequential
--batches 1 --cooldown 5 --gpu-id 1`), export `ot-parity-hyp/v1` hypotheses, provenance check,
pipeline timing from the DB, delete the uploads, score; then the run file, stack down, leftover check.

Estimated time (plan 11.0.3, shared rates): C 0.34 h, B 0.49 h, A 0.59 h, B-fp16 0.31 h on the
AMI-8/ICSI-4 design; about twice that on the full sets of amendment A-1. Timing numbers of these legs are never used.

Outputs:

| What | Where | Committed |
|---|---|---|
| hypotheses, bench metrics, sampler CSVs, refs | `$REPO_MAIN/benchmark/results/v080/paper/<leg>/<window-id>/` | no |
| score files | `docs/results/benchmarks/v080/paper/<leg>/scores_*.json` | yes |
| run facts `ot-paper-run/v1` | `docs/results/benchmarks/v080/paper/<leg>/<window-id>/run-0.json` | yes |

## 8. Phase B: exclusive windows (GPU 1)

The 13 windows approved by O-3, each ONE command (`W` below is the window number):

```bash
flock -o $HOST_COORD_DIR/heavy.lock $PY scripts/bench/paper_benchmark.py window --window W<n> --freeze-tag $FT
```

A window runs its sessions in order, each only if its estimate still fits in the 60 minutes
(`--window-minutes`); it writes `$HOST_COORD_DIR/heavy.lock.owner` and clears it on exit. `--timed-passes N`
changes the timed passes per level; `--systems A,B` runs those systems in the window's slots instead.
Estimates are the plan's budget rates (`schedule.py`), replaced by the first measured run. "Dry-run"
below means the whole window was listed with exit 0; **nothing was run for real**.

| Window | Sessions (estimate) | Feeds | Needs, besides the blockers | Status |
|---|---|---|---|---|
| W1 | T3: C, B, A: stack up, 1 warm-up, 2 timed passes in seeded order, 5 s cooldown, stack down (~46 min) | H1, H3, H5, H7, F3-1..F3-3 | `$FT`, owner `.env` to copy | dry-run ok; ready after B-3, B-4, B-7 |
| W2 | T3: B-fp16, B, C, reversed (~43 min) | same, precision ablation | same | dry-run ok; ready after B-3, B-4, B-7 |
| W3 | live first-word latency on C (F3-5): `ot-live-sim run` over 12 AMI sessions (nvidia_streaming, parakeet, whisper), 300 s each, then `score_live_latency.py` (~32 min) | F3-5 (descriptive) | `ot-live-sim` built | dry-run ok; blocked by B-3, B-4, B-5 (parakeet sessions) |
| W4 | stepped live load on C (F3-6): `ot-engine-bench load run` over the g5 mix at 1/4, 1/2 and all of its live sessions with a closed-loop batch background, 300 s + 120 s grace per step (~42 min) | F3-6 (descriptive) | `ot-engine-bench` built | dry-run ok; blocked by B-3, B-4, B-5 (the mix's batch family is `auto`) |
| W5 | playback beside a transcription on C (F3-7): `playback_matrix.py` builds `load_long.avi`, `playback-load-test.py --sessions 2 --max-sessions 2` against the stack (~32 min) | F3-7 (descriptive) | pinned ffmpeg for the video | dry-run ok; blocked by B-3, B-4. Exit 1 of the tool (a gate failed) is recorded as a result |
| W6 | C on T3 with CTC forced alignment on (`T-C-align`: `--forced-alignment en`, 1 warm-up + 1 timed), then cold start of C (`K-C`: 5 warm and 5 emptied-kernel-cache rounds, each followed by an ES2004a upload; ~43 min) | F3-4 (descriptive), RQ8 | none | dry-run ok; ready after B-3, B-4 |
| W7 | T8 ABBA first half: C, B (1 warm-up + 1 timed pass each; ~48 min) | full-programme H1 | none | dry-run ok; ready after B-3, B-4, B-7, B-8 |
| W8 | T8 ABBA second half: B, C (~48 min) | same | none | dry-run ok; ready after B-3, B-4, B-7, B-8 |
| W9 | T8 at concurrency 4 and 8 on A (leg `C-A`; 1 warm-up at 4, 1 timed pass per level; ~50 min) | RQ6 / H6 | none | dry-run ok; ready after B-3, B-7, B-8 |
| W10 | same on B (`C-B`; ~37 min) | RQ6 / H6 | none | dry-run ok; ready after B-3, B-7, B-8 |
| W11 | same on C (`C-C`; ~28 min) | RQ6 / H6 | none | dry-run ok; ready after B-3, B-4, B-7, B-8 |
| W12 | M-2: C on T8 solo and at 4, first with the profile budget (`M-2-12g`), then 7812 MiB emulated (`M-2-8g`: starts the engine with `OT_ENGINE__GPU__VRAM_BUDGET_MB`, `config check`, fails the leg if any file's VRAM exceeds the cap; ~56 min) | RQ4 | the compose passthrough in the freeze | dry-run ok; blocked by B-3, B-4, B-6, B-8 |
| W13 | cold start of B (`K-B`: 5 GPU-worker restarts, each followed by an ES2004a upload; ~22 min), then components (`U`: `run-pipeline-leg.sh --with-sweep --sets ami-test16` and `spike-speakrs-diarize` on T3, no stack; ~32 min) | RQ8, U rows | `WN_MODELS_DIR`, `WN_FW_MODELS_DIR`, `WN_ORACLE_DIR` exported; `spike-speakrs-diarize` built (the sweep's own binaries: see the header of `run-pipeline-leg.sh`) | dry-run ok; ready after B-3 (U's sweep needs exported models and the oracle) |

Shared-lock legs outside the 13 windows (`flock -o -s $HOST_COORD_DIR/heavy.lock nice -n 19 ...`):

| Leg | Command | Notes |
|---|---|---|
| M-1 | `$PY scripts/bench/paper_benchmark.py run --leg M-1 --freeze-tag $FT` | 8 GB emulated, T8 solo and at 4, correctness and hashes only (compare `result_sha256` with the W7 and W11 runs); blocked by B-6, B-8 |
| B-1 | `$PY scripts/bench/paper_benchmark.py run --leg B-1 --det-model DIR --det-windows DIR --det-recording ID --engine-bin-dir DIR` | `ot-whisper-bench determinism --device cuda`, groups 1 and 8, beams 1 and 5; needs the exported model and the oracle's `windows/` directory |

Not driven: the full programme asks for 7 timing windows of T8 (T-A, T-A, T-B, T-B, T-B-fp16, T-C,
T-C: plan 11.3), W7 and W8 give C and B two half-sized halves each. More T8 sessions are one command
each, `window --window W7 --systems A` (and `B-fp16`), but they need more windows than O-3 approved.

A window command refuses to start a session whose estimate does not fit in the time left
(`--window-minutes 60`). A pass with a throttle reason or a 1-minute load above 12 is kept and
flagged, never dropped (pre-registration "Protocol").

Timed outputs: `docs/results/benchmarks/v080/paper/<leg>/<window-id>/run-<pass>.json` where `<leg>` is
`T-<sys>`, `T-C-align`, `C-A`, `C-B`, `C-C`, `M-2-12g`, `M-2-8g` or `M-1` (per file:
`wall_s`, `rtf`, `stage_s`, `pipeline_timing_s`, `peak_vram_process_mib`, energy from sampled power,
throttle flags, `load1_max`, `result_sha256`; per pass: `concurrency` and `batch_wall_s`; per capped
pass: `gpu.budget_cap_mb` and `emulated`; energy is the NVML counter difference, `energy_method` says
which), raw sampler CSVs under the main checkout's `benchmark/results/v080/paper/<leg>/<window-id>/`.
The statistics (`stats`) read only the legs of the pre-registration (`T-A`, `T-B`, `T-B-fp16`, `T-C`,
`T-C-pk` and the `A-*` legs); every other leg is descriptive and is read from its files directly.

Tool and programme legs (`L-live`, `L-load`, `L-playback`, `K-C`, `K-B`, `U`, `B-1`) write
`docs/results/benchmarks/v080/paper/<leg>/<window-id>/aux-0.json` (`ot-paper-aux/v1`: identity, preflight,
the commands with exit codes, digests of every output, telemetry) beside the aggregate report of the tool
(`live-latency.json`, `load-x*.json`, `playback.json`, `cold-start.json`, `determinism.json`). Raw logs
(the live run log carries words) stay under the main checkout's `benchmark/results/`.

## 9. Analysis and build (CPU, no lock)

```bash
$PY scripts/bench/paper_benchmark.py stats       # -> docs/results/benchmarks/v080/paper/stats.json (ot-paper-stats/v1)
$PY scripts/bench/paper_benchmark.py numbers --stats docs/results/benchmarks/v080/paper/stats.json
$PY scripts/bench/paper_benchmark.py tables --stats docs/results/benchmarks/v080/paper/stats.json   # -> docs/whitepaper/tables/*.tex
$PY scripts/bench/paper_benchmark.py figures --stats docs/results/benchmarks/v080/paper/stats.json
PAPER_PYTHON=$PY scripts/bench/paper_bench/build.sh   # all four, then latexmk; refuses while a \todo is left
```

### Generated tables: slot to file (for task #110)

`tables` writes one booktabs `tabular` per table into `docs/whitepaper/tables/` (`tables.py`; values
and rounding are the `numbers.tex` helpers, so a cell equals its macro). A leg or window that has not run
becomes `\todo{not run: ...}` inside the table, so `build.sh` keeps refusing until every one ran.
Only AMI/ICSI inputs pass: a score file of another dataset makes `tables` exit 1. To wire a slot, replace
its `\todo{...}` in `opentranscribe_engine.tex` by `\input{tables/<file>}` (wrap in `center` where the
slot sat in one).

| Slot in the .tex | Generated file | Source in `stats.json` (leg or window) |
|---|---|---|
| Section "Results: accuracy", table WER, cpWER, WSER, word start per system and set | `table_accuracy_asr.tex` | `accuracy.asr`; legs A-B, A-C, A-A, A-Bfp16 |
| same section, DER (collar 0.25 and 0) and JER, word-turn and segment references | `table_accuracy_diar.tex` | `accuracy.diar_words`, `accuracy.diar_rttm`; same legs |
| Table of H2 equivalence tests, C minus B | `table_h2.tex` | `comparisons` pair `C-B`; legs A-B, A-C |
| F3 slot table (`tabular` of F3-1 to F3-7) | `table_f3.tex` | F3-1: `speed.per_system` (W1, W2). F3-2 to F3-7 stay `\todo` (see below) |
| H1 speedup ratios with one-sided bounds | `table_h1.tex` | `speed.pairs` (W1, W2); figure `figures/speed.pdf` is separate |
| H3 peak VRAM and H5 identity rates | `table_h3_h5.tex` | `memory`, `identity` (W1, W2) |

Not generated yet (no aggregator reads them; `table_f3.tex` leaves their cells as open `\todo`): F3-2
files per hour and F3-3 and F3-4 stage seconds per audio hour (the per-file `stage_s` and `wall_s` are in
the run files but not in `stats.json`; W1, W6), F3-5 (W3), F3-6 (W4) and F3-7 (W5) from the aux
reports, and the H7 stage times. `figures/accuracy.pdf` is already produced by `figures`.

`build.sh` uses TeX Live 2026 (`/usr/local/texlive/2026/bin/x86_64-linux/latexmk`, present). While
the draft still has `\todo` slots it refuses by design; a layout check of the draft is
`latexmk -pdf -interaction=nonstopmode opentranscribe_engine.tex` in a scratch copy.

## 10. Gaps (what the driver still cannot do; none invented above)

Closed on this branch: G-1 (system C-pk, legs A-pk and T-C-pk), G-2 (live, load and playback are window
sessions with an `ot-paper-aux/v1` record, identity, preflight and sampler), G-3 (`--forced-alignment`,
through the admin API), G-4 for what the tools allow (below), G-5 (`nvidia-ml-py==13.615.71` pinned in
`backend/requirements-dev.txt`, installed once into the shared venv; the sampler reads the device energy
counter through it), G-6 (the Whisper spelling map vendored at a pinned commit), G-7 (`cpu_services` is read:
the sampler records cgroup CPU seconds and peak memory of the system's services, `ot-engine` named
correctly), G-8 (tcpWER through meeteval).

| # | Gap | Needed for |
|---|---|---|
| G-4a | Per-process VRAM is still read from `nvidia-smi --query-compute-apps` (about 0.3 s period); only the energy counter uses NVML | exact peak VRAM at 100 ms |
| G-4b | No tool times the diar-native sidecar alone; U compares speakrs with the diarization time inside the T-B runs | the diarizer row of U |
| G-4c | `engine_baseline3.py` solo versus concurrent identity (needs the engine pid and gRPC address) is not driven; B-1 drives only `ot-whisper-bench determinism` | RQ5 across concurrency (the C-C run files carry `result_sha256` per file and can be compared with the W7 passes) |
| G-4d | K-C empties the CUDA kernel cache and the page cache of the models directory only (`posix_fadvise`, no root); the OS page cache is not dropped. K-B restarts the GPU worker and leaves the sidecar warm | RQ8 (the paper says so) |
| G-4e | The full programme's seven T8 timing windows (plan 11.3) are not all in the 13: W7/W8 run C and B with one timed pass each; A and B-fp16 on T8 need `window --window W7 --systems A` and a window of their own | full-programme H1 |
| G-4f | Concurrency passes are budgeted at the solo rate and use one timed pass per level (the plan's 3 timed passes do not fit 60 minutes with the plan's per-file overhead) | RQ6 power |
| G-10 | Nothing has been run against a live stack: the live token flow, `docker inspect` addresses, `cold-start`, `engine config check` and the aux records are proved only by unit tests and dry-runs | the first real window is the pilot of these tools |
| G-9 | `docs/whitepaper/references.bib` exists (2026-12-08); the docs-site page `docs-site/docs/developer-guide/white-paper.md`, the frozen pre-review edition and the review file do not exist yet (plan 9, 10): they follow the results | publication |
