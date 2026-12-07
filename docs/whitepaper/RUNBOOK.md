# Paper benchmark runbook

How to run the Rust engine paper's benchmark the moment a quiet window opens. The design and
rationale are `docs/design/v080_research_benchmark_plan.md` (the plan); the hypotheses, margins and
the rule on a failed bar are `docs/whitepaper/preregistration.md`. This file is only the procedure.

Written 2026-12-07 against `integration/v080-w9` at `8314ed28f`. Every command below was checked to
exist in that tree (flags read from `--help` or the source); `paper_benchmark.py ... --dry-run` was
run for every leg it names. What does not exist yet is listed under **Gaps**, never invented.

**Not runnable yet.** Section 1 lists the blockers. Run nothing below until each is closed.

## 0. Ground rules

- GPU 1 (RTX 3080 Ti, PCI `00000000:04:00.0`) only. Never GPU 0. GPU 2 only after OpenProcessor
  lends it by relay (plan O-4).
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
- Python: the main checkout's venv, `/mnt/nvm/repos/transcribe-app/backend/venv/bin/python`
  (scipy 1.18.1, matplotlib 3.11.2, meeteval, pyannote.metrics present). Below, `PY` is that path.

## 1. Blockers (close every one before the first leg)

| # | Blocker | Where | Effect on the paper | Owner / fix |
|---|---|---|---|---|
| B-1 | **System C passes `--pipeline-backend engine` to `benchmark_parallel.py`, which no longer has that flag** (removed by `5b23fb827` "benchmarks run the engine only") | `scripts/paper_bench/systems.py:101-108`; `backend/tests/unit/test_paper_bench_plan.py:99-102` asserts it | every C leg (A-C, T-C in W1/W2) dies at its first `benchmark` step with argparse exit 2; the dry-run does not show it | paper-bench lane: drop the two list items and the test lines |
| B-2 | **A and B-fp16 cannot be selected by the driver.** `start_env` (`ENGINE_DIARIZER_BACKEND=pyannote`, `WHISPER_COMPUTE_TYPE=float16`) only reaches `opentr.sh`; v0.7.0's containers read both from the worktree's `.env` through `env_file` (no `environment:` passthrough in any `docker-compose*.yml` or the generated `.fresh/<name>.yml` at `b4df535d1`) | `scripts/paper_bench/systems.py` `SYSTEMS['A']`, `['B-fp16']`; `git show b4df535d1:docker-compose.yml` | `verify-env` refuses A and B-fp16 (correctly), so window W1 stops at its third session and W2 at its first | paper-bench lane: one detached worktree per v0.7.0 system (`paper-v070-a`, `paper-v070`, `paper-v070-fp16`), each with its own `.env` line set by the owner, and `SystemSpec.worktree` per system |
| B-3 | No engine freeze: Wave 9 is red, and the freeze is "the first green wave" (O-6) | coordinator | no tag `paper/v080-sut-<date>` to pin C | coordinator, after a green wave |
| B-4 | Engine image ships `libcublasLt.so.13` but not `libcublas.so.13`: every device Text role (embeddings, rerank, toxicity, PII) fails to load | `engine/docker/Dockerfile` `cublas` stage (Wave 9 step 3) | uploads complete without search indexing; RQ7 "fully indexed" cannot be measured; the stack gate's role probe aborts | engine image lane |
| B-5 | Parakeet stages its model under the read-only `pipeline_scratch` mount | `ot-engine-server/src/asr/load_parakeet.rs:71`, `docker-compose.yml` (`pipeline_scratch:/scratch/opentranscribe:ro` on `ot-engine`) | default English jobs (auto family) never finish; C pins Whisper so A-C is not blocked, but the C-pk arm is | ENG-default lane |
| B-6 | speakrs community-1 takes 4.47 GB against a 2.72 GB lease in `rtx3080ti-12g` | `engine/config/profiles/rtx3080ti-12g.toml` | the governor under-counts; any 8 GB-emulated leg (M-1, M-2) is invalid until fixed. H3 is unaffected (NVML per-process memory) | VRAM-governor lane |
| B-7 | `preregistration.md` is still a draft and has open items | `docs/whitepaper/preregistration.md` "Open items before T-1" | its commit hash is what the paper quotes; it must be final before W1 | coordinator / owner |

## 2. Systems under test

| ID | What | Worktree (under `/mnt/nvm/repos/transcribe-app/.claude/worktrees/`) | Fresh stack, port offset | Selected by |
|---|---|---|---|---|
| A | v0.7.0, faster-whisper `int8_float16` + in-process PyTorch pyannote | `paper-v070` (detached `b4df535d1`) | `ppa`, 710, `--no-diar-native` | `.env` `ENGINE_DIARIZER_BACKEND=pyannote` (B-2) |
| B | v0.7.0 as shipped: faster-whisper + `diar-native` 0.3.3 sidecar | `paper-v070` | `ppb`, 711 | `.env` `ENGINE_DIARIZER_BACKEND=native` (the default) |
| B-fp16 | B with Whisper FP16 | `paper-v070` | `ppf`, 712 | `.env` `WHISPER_COMPUTE_TYPE=float16` (B-2) |
| C | v0.8.0 engine, native Whisper FP16 | `paper-v080` (detached at the freeze tag) | `ppc`, 720 | `benchmark_parallel.py --asr-family whisper --asr-runtime native` |
| C-pk | optional, exploratory: v0.8.0 Parakeet TDT 0.6B v3 | `paper-v080` | not defined (gap G-1) | would be `--asr-family parakeet --asr-runtime scriptrs` |

Pins (owner decision O-1): A/B run the stack from `b4df535d1`, whose ML path equals revision
`14b9d1aec` of the published `davidamacey/opentranscribe-backend:v0.7.0` (`fba117751168`,
present locally). The driver's `./opentr.sh start dev --fresh` **builds a dev image** from the
worktree rather than running `fba117751168` (the existing baseline-3 v0.7.0 run did the same: image
`opentranscribe-backend:otfresh-v070base`). The run file records the built image id; the
pre-registration states which one is the pin (open item 2).

The sidecar is `davidamacey/diar-native:0.3.3` (`0e347f75164d`, present locally). The v0.7.0 worker
silently falls back to in-process pyannote when the sidecar is unreachable
(`docker-compose.diar-native.yml` header at `b4df535d1`); the driver's `provenance-*` step voids a B
run whose transcripts say `diarization_provider != native`. Setting
`ENGINE_DIARIZER_REQUIRE_SIDECAR=true` in B's `.env` turns that fallback into a failed task instead.

## 3. Datasets (never copied; read in place)

| Set | Manifest (`docs/benchmark-corpus/`) | Audio | References |
|---|---|---|---|
| AMI test, 16 meetings, 9.06 h | `parity_ami_test16.json` | `/mnt/nas/datasets/speech/ami/audio/<id>.Mix-Headset.wav` | rebuilt by `scripts/parity/build_word_refs.py --corpus ami` from `/mnt/nas/datasets/speech/MANIFEST.tsv`, verified against `parity_refs.sha256` |
| AMI-8 (pre-registered subset), 4.23 h | `paper_tonight_ami8.json` | same | same |
| ICSI s8, 8 meetings, 8.03 h | `parity_icsi_s8.json` | `/mnt/nas/datasets/speech/icsi/audio/<id>.interaction.wav` | `build_word_refs.py --corpus icsi`, same manifest |
| ICSI-4 (pre-registered subset), 3.65 h | `paper_tonight_icsi4.json` | same | same |
| Karpathy (acceptance row, never pooled), 1.11 h | `parity_karpathy.json` | main checkout `benchmark/diarization-boundary/karpathy/karpathy_kwSVtQ7dziU/audio.wav` (git-ignored; `download.sh` beside it) | hand-labelled `reference.words.json` / `reference.rttm` there, verified against `parity_refs_karpathy.sha256` |
| T3 timing set, 1.15 h | `paper_timing_t3.json` | IS1009a, ES2004a (AMI), Bro011 (ICSI) | not scored in timing legs |

Licences: AMI and ICSI CC BY 4.0 (`/mnt/nas/datasets/speech/LICENSE-CCBY4.0.txt`; every table built on
them carries the attribution line of `/mnt/nas/datasets/speech/README.md`). Karpathy is a third-party
recording: publish metrics only. Owner decision O-2 approved the full AMI test and ICSI s8 sets;
which family carries H2 is pre-registration open item 1.

## 4. Metrics (what the scorers compute)

The driver runs three scorers per set and dataset (`scripts/paper_bench/plan.py` `score_steps`):

| File (in `docs/benchmark-results/v080/paper/<leg>/`) | Scorer | Metrics |
|---|---|---|
| `scores_<sys>_<set>_<ds>_asr.json` | `scripts/score_asr_parity.py --hyp --ref [--normalizer whisper --whisper-spelling <english.json>]` | WER (repo normaliser), cpWER, WSER, word timing; `wer_whisper` only with a spelling map (gap G-6) |
| `scores_<sys>_<set>_<ds>_diar_words.json` | `scripts/score_diar_parity.py --hyp --ref --rttm-root --ref-turns words` | **primary** DER (collar 0 and 0.25), components, JER, against reference turns built from reference word times (BUT AMI-diarization-setup `only_words` construction, `scripts/parity/diar_metrics.py`; owner decision O-10) |
| `scores_<sys>_<set>_<ds>_diar_rttm.json` | same without `--ref-turns` | secondary DER/JER against the segment-level NXT RTTMs (repo-gate continuity) |

All scores are pooled ratios of sums over recordings, both sides cropped to the reference's scored
region (`scripts/parity/region.py`). Statistics (`paper_benchmark.py stats`): bootstrap over
recordings, BCa, 10,000 resamples, seed 20261206; TOST for H2; Holm.

## 5. One-time setup (no GPU, no lock)

```bash
REPO=/mnt/nvm/repos/transcribe-app
PY=$REPO/backend/venv/bin/python
cd $REPO

# v0.7.0 systems: detached worktree at the pinned commit (one per system once B-2 is fixed).
git worktree add --detach .claude/worktrees/paper-v070 b4df535d1

# v0.8.0: the freeze tag (coordinator, after a green wave; local only, never pushed without the owner).
git tag -a paper/v080-sut-YYYYMMDD -m "paper system C freeze" <green merge commit>
git worktree add --detach .claude/worktrees/paper-v080 paper/v080-sut-YYYYMMDD
```

- Each worktree needs a `.env`; the owner provides it (secrets are never read or written by an agent).
- Engine models for the `ppc` stack: `./scripts/download-models.sh` from `paper-v080` (pull, convert,
  export-whisper, verify), then `./opentr.sh engine --fresh ppc models verify` once the stack exists.
- The driver runs from **the checkout whose `docs/benchmark-results/v080/paper/` should receive the
  committed results** (for example a `paper-results` worktree of this branch); `REPO` in
  `scripts/paper_bench/systems.py` is the tree the script lives in.
- Build every stack once **outside** the windows, so a window never pays an image build (the Wave 9
  cold engine build took 2960 s, more than the driver's 1800 s boot timeout and far more than the
  7 min session budget). The accuracy legs (section 7) do exactly that; run them first.

Check every leg on paper first (prints the steps, runs none, touches no stack or lock file):

```bash
$PY scripts/paper_benchmark.py run --leg A-C --dry-run --freeze-tag paper/v080-sut-YYYYMMDD
$PY scripts/paper_benchmark.py run --leg A-B --dry-run
$PY scripts/paper_benchmark.py run --leg A-A --dry-run
$PY scripts/paper_benchmark.py run --leg A-Bfp16 --dry-run
$PY scripts/paper_benchmark.py window --window W1 --dry-run
$PY scripts/paper_benchmark.py window --window W2 --dry-run
$PY scripts/paper_benchmark.py schedule --window W1      # seeded pass orders, written into the schedule
$PY scripts/paper_benchmark.py manifest --latex          # model table for the paper (engine/models/manifest.toml)
```

## 6. Host protocol (`~/host-coord/README.md`, plan section 5.1)

| Kind | Wrapper | Before start | During |
|---|---|---|---|
| Accuracy (shared) | `flock -o -s ~/host-coord/heavy.lock nice -n 19 <cmd>` | 1-minute load <= 40; no `NO-OVERLAP` or `HOLD opentranscribe` line in `~/host-coord/overlap.owner` | the driver adds and removes its own `overlap.owner` line (8 cores) |
| Timing (exclusive) | `flock -o ~/host-coord/heavy.lock <cmd>` inside a window **booked by relay with OpenProcessor at least 30 min ahead, at most 60 min long** | preflight (driver, `hostcheck.TIMING`): load <= 8, GPU 1 <= 50 C, no other compute process on GPU 1, no throttle reason at idle | OpenProcessor does only niced coding and unit tests (no builds over 4 jobs, no container starts or stops). The `window` command writes `~/host-coord/heavy.lock.owner` and clears it on exit |

`-o` on every `flock` matters: the engine's sandboxed decoder child refuses inherited descriptors
above 2. A relay to OpenProcessor goes through its own session (memory note "Reaching the
OpenProcessor session": notes in its repo's `.claude/work`); never `yield-to-opentranscribe` without
the owner's word. O-3 approved 13 one-hour windows over 4-5 days, night windows first.

## 7. Phase A: accuracy legs (shared lock, GPU 1)

Order C, B, A, B-fp16 (C first so the paper's subject has a result if the night is cut short).

```bash
cd $REPO   # the results checkout, see section 5
SETS=paper_tonight_ami8,paper_tonight_icsi4,parity_karpathy          # pre-registered H2 family
# SETS=parity_ami_test16,parity_icsi_s8,parity_karpathy             # O-2 full sets (open item 1)
flock -o -s ~/host-coord/heavy.lock nice -n 19 $PY scripts/paper_benchmark.py run --leg A-C --set $SETS \
    --freeze-tag paper/v080-sut-YYYYMMDD
flock -o -s ~/host-coord/heavy.lock nice -n 19 $PY scripts/paper_benchmark.py run --leg A-B --set $SETS
flock -o -s ~/host-coord/heavy.lock nice -n 19 $PY scripts/paper_benchmark.py run --leg A-A --set $SETS
flock -o -s ~/host-coord/heavy.lock nice -n 19 $PY scripts/paper_benchmark.py run --leg A-Bfp16 \
    --set paper_tonight_ami8,parity_karpathy
```

Without `--set` a leg runs its pre-registered default (`ACCURACY_LEGS` in `systems.py`). Add
`--whisper-spelling <english.json>` to every leg once gap G-6 is closed.

Each leg: worktree check, preflight, stack up from the system's worktree, health check, (A/B/B-fp16)
container environment check, then per set and dataset: write `corpus.json`, rebuild and verify
references, one sequential upload pass (`benchmark_parallel.py --upload --keep-uploads --sequential
--batches 1 --cooldown 5 --gpu-id 1`), export `ot-parity-hyp/v1` hypotheses, provenance check,
pipeline timing from the DB, delete the uploads, score; then the run file, stack down, leftover check.

Estimated time (plan 11.0.3, shared rates): C 0.34 h, B 0.49 h, A 0.59 h, B-fp16 0.31 h on the
pre-registered sets; about twice that on the full sets. Timing numbers of these legs are never used.

Outputs:

| What | Where | Committed |
|---|---|---|
| hypotheses, bench metrics, sampler CSVs, refs | `$REPO_MAIN/benchmark/results/v080/paper/<leg>/<window-id>/` | no |
| score files | `docs/benchmark-results/v080/paper/<leg>/scores_*.json` | yes |
| run facts `ot-paper-run/v1` | `docs/benchmark-results/v080/paper/<leg>/<window-id>/run-0.json` | yes |

## 8. Phase B: exclusive windows (GPU 1)

The 13 windows approved by O-3. W1 and W2 are the pre-registered timing design (H1, H3, H5, H7) and
run with the driver today (after B-1 and B-2). W3-W13 produce the F3 slots and the full-programme
legs; each row says whether its command exists.

| Window | Runs | Command | Feeds | Status |
|---|---|---|---|---|
| W1 | sessions C, B, A on T3: stack up, 1 warm-up, 2 timed passes in seeded order, 5 s cooldown, stack down (~46 min planned) | `flock -o ~/host-coord/heavy.lock $PY scripts/paper_benchmark.py window --window W1 --freeze-tag paper/v080-sut-YYYYMMDD` | H1, H3, H5, H7, F3-1, F3-2, F3-3 | ready after B-1..B-3, B-7 |
| W2 | sessions B-fp16, B, C (reversed order, ~43 min) | `... window --window W2 --freeze-tag ...` | same, plus the precision ablation | ready after B-1..B-3, B-7 |
| W3 | live first-word latency on C (F3-5): `ot-live-sim run` over AMI test meetings with API-minted tokens, scored by `scripts/score_live_latency.py` | `ot-live-sim run --corpus docs/benchmark-corpus/parity_ami_test16.json --audio-root /mnt/nas/datasets/speech --sessions N --mint api --api-url <ppc API> --cookie-file <file> --out live-run.jsonl`, then `$PY scripts/score_live_latency.py --run live-run.jsonl --out live-latency.json` | F3-5 (descriptive) | tools exist; binaries built from `paper-v080` with `cargo build --release -p ot-engine-bench` (CPU only, outside the window); not wired to the driver (G-2) |
| W4 | concurrent live sessions on C (F3-6): stepped live load with a batch background | `ot-engine-bench load run --mix docs/benchmark-corpus/load_mix_g5.json --seconds 600 --grpc <engine host:port> --secret-file <file> --mint api ... --out load-report.json` | F3-6 (descriptive) | tool exists; the mix file names its own session counts; a step series needs one mix per step (G-2) |
| W5 | playback transcode beside a transcription on C (F3-7) | `$PY scripts/playback-load-test.py --video <long file> --transcribe-file <file> --sessions N --max-sessions <engine playback.max_sessions> --json playback.json` (video from `$PY backend/tests/fixtures/playback_matrix.py --out DIR --rows load_long.avi`) | F3-7 (descriptive) | tool exists, runs against a running stack; not wired to the driver (G-2) |
| W6 | alignment cost on C (F3-4): T3 with CTC re-timing on | set `engine.forced_alignment_languages = en` in the `ppc` stack's admin settings, then `flock -o ~/host-coord/heavy.lock $PY scripts/paper_benchmark.py run --leg T-C --window W1 --window-id W6-align --seed <new seed> --freeze-tag ...` | F3-4 (descriptive) | runnable, but the setting is a manual step (G-3) |
| W7, W8 | timing set T8 (plan 3.1), ABBA | none | full-programme H1 | **gap G-4**: no `paper_timing_t8.json`; `TIMING_SET` is fixed to T3 |
| W9-W11 | concurrency c = 4, 8 for A, B, C (legs C-A, C-B, C-C) | none in the driver (`benchmark_parallel.py --batches 4,8` exists) | RQ6 / H6 | **gap G-4** |
| W12 | 12 GB vs 8 GB emulated on C (M-2), plus K cold start | none (`OT_ENGINE__GPU__VRAM_BUDGET_MB=7812`, `./opentr.sh engine --fresh ppc config check` exist) | RQ4, RQ8 | **gap G-4**, and B-6 first |
| W13 | component benchmarks (U): `scripts/wn_oracle/run-pipeline-leg.sh --with-sweep --sets ami-test16`; `spike-speakrs-diarize` (`tools/engine-spikes/crates/spike-diar`) vs the sidecar | those two | U rows | tools exist; not wired to the driver |
| opt. | C-pk on T3 | none | exploratory | **gap G-1**, and B-5 first |

A window command refuses to start a session whose estimate does not fit in the time left
(`--window-minutes 60`). A pass with a throttle reason or a 1-minute load above 12 is kept and
flagged, never dropped (pre-registration "Protocol").

Timed outputs: `docs/benchmark-results/v080/paper/T-<sys>/<window-id>/run-<pass>.json` (per file:
`wall_s`, `rtf`, `stage_s`, `pipeline_timing_s`, `peak_vram_process_mib`, energy from sampled power,
throttle flags, `load1_max`, `result_sha256`), raw sampler CSVs under the main checkout's
`benchmark/results/v080/paper/T-<sys>/<window-id>/`.

## 9. Analysis and build (CPU, no lock)

```bash
$PY scripts/paper_benchmark.py stats       # -> docs/benchmark-results/v080/paper/stats.json (ot-paper-stats/v1)
$PY scripts/paper_benchmark.py numbers --stats docs/benchmark-results/v080/paper/stats.json
$PY scripts/paper_benchmark.py figures --stats docs/benchmark-results/v080/paper/stats.json
PAPER_PYTHON=$PY scripts/paper_bench/build.sh   # all three, then latexmk; refuses while a \todo is left
```

`build.sh` uses TeX Live 2026 (`/usr/local/texlive/2026/bin/x86_64-linux/latexmk`, present). While
the draft still has `\todo` slots it refuses by design; a layout check of the draft is
`latexmk -pdf -interaction=nonstopmode opentranscribe_engine.tex` in a scratch copy.

## 10. Gaps (missing scripts, data or wiring; none invented above)

| # | Gap | Needed for |
|---|---|---|
| G-1 | No `C-pk` system or legs in `scripts/paper_bench/systems.py` (would be C with `--asr-family parakeet --asr-runtime scriptrs`) | optional Parakeet arm (O-9) |
| G-2 | Live (`ot-live-sim`, `ot-engine-bench load`) and playback (`playback-load-test.py`) are not driven by `paper_benchmark.py`: no run file, identity, preflight or sampler for W3-W5 | F3-5, F3-6, F3-7 with the same provenance as F3-1 |
| G-3 | No driver flag turns forced alignment on for a session (`engine.forced_alignment_languages` is a DB setting) | F3-4 |
| G-4 | Full-programme legs: `docs/benchmark-corpus/paper_timing_t8.json` does not exist; the driver has only windows W1/W2 on T3 and no concurrency (C-*), memory-cap (M-1, M-2), cold-start (K), determinism (B-1) or component (U) legs | W7-W13, RQ4, RQ6, RQ8 |
| G-5 | `nvidia-ml-py` (O-7, approved) is not in `backend/requirements-dev.txt` and not importable; VRAM, power and energy are sampled through `nvidia-smi` (`scripts/bench_parallel/gpu_telemetry.py`) at about 0.3 s, labelled as sampled | exact per-process VRAM and the energy counter |
| G-6 | No pinned Whisper English spelling map in the tree (`--whisper-spelling` needs `english.json`); the pinned Whisper set's files (`engine/models/manifest.toml`) do not include `normalizer.json` | the Whisper-normalised WER column, needed for any comparison with published WER |
| G-7 | `SystemSpec.cpu_services` is declared but never read, and C's value names `engine` while the compose service is `ot-engine` | per-container cgroup CPU seconds (plan 4.4) |
| G-8 | tcpWER (plan 4.1, secondary) is not implemented in `scripts/parity/` | secondary ASR metric |
| G-9 | `docs/whitepaper/references.bib`, the docs-site page `docs-site/docs/developer-guide/white-paper.md`, the frozen pre-review edition and the review file do not exist yet (plan 9, 10) | publication |
