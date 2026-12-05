# v0.8.0 optimization, Waves 5 and 6: local load, soak and the GA gate (G5); AWS scale-out (G6)

- **Date:** 2026-12-05.
- **Parent plan:** `docs/design/v080_optimization_plan.md` (cited as **[MP §n]**). It defines the lane IDs,
  the gates (G4, G5, GN, G6), the decisions D1–D21 and the engine design. Wave 0's tooling and
  baseline are in `docs/design/v080_opt_wave0_baseline_and_gates_plan.md` (**[W0 §n]**).
- **Status:** executable briefs. Each lane section can be handed to a fresh agent, which needs
  only this file plus the files it names. The runbooks (M5-T, M5-G, M6) are for the coordinator.
- **Sibling plans written the same day, reused here:** `v080_opt_wave4_plan.md` (lane L4-J builds
  the live simulator `ot-live-sim`, `scripts/score_live_latency.py` and the `live.*` gate keys, and
  its M4 session defines the live measurement shapes A and B) and `v080_opt_wn_native_whisper_plan.md`
  (LN-K, the sm_75 tier for native Whisper; LN-E now waits for it).
- **Rulings this plan relies on:** D8 as ruled on 2026-12-05 (Celery stays the job layer; no pull
  mode or Rust-native queue in v0.8.0), D11 (Wave 6 ships as v0.8.x; G5 is the GA gate), D12 (4 GB tier
  = cap simulation on GPU 1 plus a T4 run in Wave 6), D16 (device zero-copy in v0.8.0), D20 (GN does
  not gate G5), D21 as ruled in the bullet list (torch leaves every image). Questions this plan
  raises are D25–D31 in §26 (D22–D24 are taken by the Wave 3 plan).
- **What the two waves do:**
  - **Wave 5** builds almost nothing new. It extends the tools that already exist (`./opentr.sh
    bench`, `scripts/run_benchmark.py`, `scripts/benchmark_parallel.py`, the parity scorers and
    `parity_gate.py`, the `scripts/perf/load/` harness, `ot-engine-bench`, `scripts/test-matrix.sh`,
    `scripts/release.sh`). It tunes the 3080 Ti profile, runs one gate session on the
    release-candidate commit and cuts v0.8.0.
  - **Wave 6** makes the engine run as a fleet: image legs per kernel family, a multi-node
    registry and dispatcher, drain, and a model and kernel-cache mirror. All of this stays
    vendor-neutral in this repo. The AWS infrastructure lives in a **separate deployment repo**
    (§18). It measures g6, g5 and g4dn and ships as v0.8.x.

---

## Contents

Part A, Wave 5: §0 rules · §1 what is reused · §2 pipeline review · §3 lane order · §4–§10 lane
briefs · §11 M5-T runbook · §12 M5-G runbook · §13 recording format · §14 G5 exit criteria ·
§15 the comparison table · §16 the v0.8.0 release · §17 the Wave 5 sweep.

Part B, Wave 6: §18 scope and constraints · §19 AWS architecture · §20 cost model · §21 lane
briefs · §22 M6 runbook · §23 G6 exit criteria · §24 the v0.8.x release.

Shared: §25 standards · §26 deviations and open decisions · §27 cleanup.

---

# Part A: Wave 5 (local load, soak, exit criteria; Gate G5 = the v0.8.0 release gate)

## 0. Rules for every Wave 5 and Wave 6 lane

The rules of [W0 §0] apply unchanged: one worktree per lane, light checks only, docs before code,
one commit per concern, the GPU rules, the dataset licences and where outputs go. In short:

1. **Worktree, branch, target dir.**
   - Wave 5: `git worktree add .claude/worktrees/<lane> -b v080/<lane>-<slug> release/v0.8.0`.
   - Wave 6: branch off the Wave 6 integration branch (§24).
   - Rust lanes use `CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/<lane>`.
   - Remove the worktree and the target dir when the lane merges.
2. **Light checks only.**
   - Unit and contract tests, each new test **watched failing first**.
   - Hooks on touched files: `scripts/safe-precommit.sh run --files <paths>`.
   - No stack, GPU, compose, integration, e2e, load or AWS run in a lane. Anything that needs one
     is listed as "pending M5" or "pending M6".
3. **Docs before code.** Each brief names the pages to read; cite them in a `Docs:` commit trailer.
   Justify any custom code against the library it does not use.
4. **Commits.** Conventional, ONE scope, one concern each; never `--no-verify`.
5. **GPU rules.**
   - GPU 0 is never named, reserved or sampled on this host.
   - Nothing kills a process. Tools that hold a GPU (the ballast) exit by themselves.
   - GPU 2 is used only when `nvidia-smi` shows it idle, and only in M5, never in a lane.
6. **Datasets.**
   - AMI and ICSI are CC BY 4.0. Every results page quotes the citation in
     `/mnt/nas/datasets/speech/README.md`.
   - The Karpathy set is an acceptance fixture only, read-only from the main checkout. It never
     leaves this host (§22).
   - The duration ladder lives in the main checkout's git-ignored `benchmark/test_audio/`. Its
     provenance is not recorded, so it never leaves this host either.
7. **Vendor-clean core** (`backend/CLAUDE.md`; `full-test-matrix.md`, "CI/CD readiness").
   - No AWS logic, credentials, account IDs, bucket names, registry names or pipeline definitions
     are committed to this repo.
   - Wave 6 code here speaks only vendor-neutral protocols: Redis, Prometheus, S3-compatible
     object storage (MinIO works), SIGTERM drain. Everything AWS-specific goes in the deployment
     repo (§18).
8. **AWS writes** (creating resources, pushing to ECR, quota requests) happen only in the M6
   session, with the owner's explicit go per action. Lanes may read AWS documentation only.

---

## 1. What Wave 5 reuses (no new tools; every extension is named with its lane)

| Need | Existing tool | Used for | Extension (lane) |
|---|---|---|---|
| Throughput vs concurrency, duration curve, stage split, VRAM, RSS, fairness | `./opentr.sh bench phase <name>` → `scripts/run_benchmark.py` → `scripts/benchmark_parallel.py` (otbench project, clean DB per level) | G-5: the comparison rows against Wave 0's B1/B2 | Reuse the images already built (`BENCH_IMAGE_TAG`, `--skip-build` asserts the image commit); `ti_solo` sweep widened to 1,2,3,4,8,16,32; `gpu_split` phase deleted (retired by L3-C); `dual_gpu_scale` = one engine per card; provenance assertion `ot-engine/*`; engine `/metrics` snapshot per level (L5-E1) |
| Accuracy | `benchmark_parallel.py --upload` + `scripts/export_hypotheses.py` + `score_asr_parity.py` / `score_diar_parity.py` + `parity_gate.py` (L0-B, L0-C) | G-4: Tier S on the tuned profile, per family | `--asr-family auto\|parakeet\|whisper` on upload (the per-file override from L2-H) (L5-E1) |
| Gate values and the comparison table | `docs/benchmark-corpus/parity_thresholds.json` (the single home of gate values) + `parity_gate.py --report` | §14, §15 | Report-only metrics (`"gate": false`); families `g5` and `eff`; one multi-family report (L5-E1) |
| Mixed batch + live load, efficiency, soak | `scripts/perf/load/run.sh` (Locust `pipeline` profile: real uploads through the GPU path; `sampler.py` for GPU, containers, queues, PSI; `summarize.py` with `thresholds.toml`) | G-6 (P0–P4) and G-7 (soak) | `PipelineUploader` options `--pipeline-corpus`, `--pipeline-asr`, `--pipeline-keep`, `--pipeline-jobs`, pacing by Locust `constant_pacing`; a `pipeline-soak` profile with drain checkpoints; a `live` profile (live side only); `run.sh --live <engine>:<n>`; `sampler.py --engine-metrics`; `tools/pipeline_audit.py` (L5-E1) |
| Live stream load and live scoring | L4-J (Wave 4): `ot-live-sim run` (paced, seeded AMI sessions; `--mint api` = the real product path), `scripts/score_live_latency.py` (`ot-live-latency/v1`), `parity_gate.py --live-report` over the `live.*` keys | P1–P4 and the soak's live side | `--churn-s` / `--duration-s` for the soak (L5-A) |
| Profile tuning | §3.11.4's `ot-engine tune` | M5-T | `ot-engine-bench tune` (L5-D, §5) |
| VRAM cap, load/evict cycles | S7's residency spike [W0 §6.2] | G-8, G-9 | `ot-engine-bench ballast` and `cycles` (L5-A) |
| Running the in-process GPU tools (tune, cycles, ballast) with the engine image's exact runtime libraries (the host has only the driver; the `-ct2` flavour carries cuDNN) | `./opentr.sh bench …` arms | M5-T, G-8, G-9 | `./opentr.sh bench tool <subcommand>` (L5-E2), plus the overlay knobs `ENGINE_CONFIG_FILE`, `ENGINE_CUDA_CACHE_DIR`, `ENGINE_PROFILE` (L5-E2). `ot-live-sim` needs no GPU and runs as a host binary, built once in release mode, as in M4 |
| Cold start | [W0 §8.2] B6 (stack `up` timestamps + bounded `curl` polls) | G-2 | none (engine `State.StartedAt` → first `/readyz` 200) |
| Engine ports on 127.0.0.1 for host tools | L4-J's `--with-live-bench` overlay (fresh only; also starts `fake_control`) | Shape B product-path runs need the ports **without** `fake_control` | Split the port publishing into its own fresh-only flag `--with-engine-ports`, used by `--with-live-bench` (L5-E2) |
| Throughput tables | `./opentr.sh bench collate` (`scripts/collate_benchmark.py`) | §15 | none |
| Release-candidate matrix | `scripts/test-matrix.sh pre-release` (2a-overlays, 2a-auth, 2b, 2c, 2d, 3-pki) | §16 | Leg 2c retargeted from `diar-native-smoke.sh` to the engine (L5-H) |
| Release | `scripts/release.sh` (12 stages) | §16 | `85-smoke.sh` capability probe, feature checks and Scenario D groups for engine-era images (L5-H) |
| Isolated stack | `./opentr.sh start dev --fresh v080 --gpu-device 1 --no-bindmount` (the G0–G4 stack shape) | all M5-G legs except G-5 and G-9 | none |

**Why two load paths, not one** (the owner's "what does it prove that no other step proves"):

- **`ot-live-sim` and `ot-engine-bench` (live, tune, cycles, ballast) drive the engine itself.**
  - Live audio goes browser → engine directly (D10), so the engine WebSocket *is* the product
    path for live. The only API call is the session mint, and the tool makes it through the real
    API.
  - The tuner needs hundreds of short cells against one card, in process. Uploads through Celery
    would add minutes per cell and measure the Python tier instead of the GPU scheduler.
- **The upload path (`benchmark_parallel.py`, the perf `pipeline` persona) drives the product.**
  - Upload, MinIO, the Celery thin client, DB writes and OpenSearch indexing are only exercised
    here. "Zero lost jobs" and "zero duplicate results" are claims about the product, so they are
    measured here.
  - It is also the method of the v0.7.0 baseline, so the comparison rows stay like-for-like.

---

## 2. Pipeline review (owner rule: one build, one run per check, signals not waits)

| Step | What it proves that no other step proves | Reuses |
|---|---|---|
| Lane checks (hooks on touched files, unit red/green) | each lane's code is correct at unit level | nothing heavy |
| **Wave 5 light sweep** (§17; once, after the tooling lanes merge, before M5-T) | the merged tooling, the metric additions and the release-pipeline changes are lint-, type- and unit-clean before GPU hours are spent | no stack, no image |
| **M5-T** tuning (§11) | the only source of the shipped `rtx3080ti-12g` and `generic-4g` values (and `a6000-48g` if GPU 2 is idle); a 10-minute P2 smoke finds reds before the long session | one image build at commit `C_T`; the tuner runs in process, no stack |
| **M5-G G-1** build (§12) | the artifacts under test at the candidate commit `C` | **the only build at `C`**: the fresh stack builds once; otbench reuses it (`BENCH_IMAGE_TAG`, `--skip-build`); the bench image is a Dockerfile target layered on the engine stage, not a second engine compile |
| G-2 cold start | cold-start numbers (cold and warm kernel cache) | these stack starts double as the bring-up for G-3, G-4 and G-6; no extra stack-up |
| G-4 accuracy, Tier S | tuning (batch sizes change FP16 batch composition) did not move accuracy; G3's accuracy pass predates the tuned profile and the Wave 4 scheduler | same stack, same images |
| G-5 otbench curves | like-for-like comparison with B1/B2 (same tool, corpus and per-level clean DB); throughput curve; G2 fairness re-held at conc 8 | same images. The per-level `up`/`down` (9 levels) is inherent to the baseline method and kept for comparability. Each level's `/readyz` time also serves as a free cross-check of G-2 |
| G-6 P0–P4 mixed load | live and batch together, efficiency under saturation, overlap and fairness. No other step runs live and batch at once (G4 ran them before tuning) | one stack bring-up for all phases |
| G-7 soak | stability over time; lost and duplicate jobs | continues on the G-6 stack, no restart |
| G-8 4 GB tier | the memory-cap configuration works end to end | same images; one stack restart with `ENGINE_PROFILE=generic-4g` |
| G-9 cycles | evict returns VRAM to the floor in the shipped registry code | bench image, stack stopped |
| G-10 image sizes | size against the baseline | inspection only |
| G-11 #713 rows | second card and two cards | same images via `bench --skip-build` |
| `release.sh test` | full backend gate + smoke e2e **at the tagged commit** | its own `rel-0.8.0` fresh stack (by design) |
| `release.sh build/scan/rehearse` | the published bytes, vulnerabilities, install, upgrade, lite, cold model download | the only build of published legs |
| `test-matrix.sh pre-release` | overlay-gated tests, auth e2e, multi-GPU topology (2b), engine smoke (2c), lite topology (2d), PKI | dev stack cycles; by design, none of these legs repeats a `release.sh` stage |
| `release.sh smoke` | the published images install and verify (signatures, capability) | Docker Hub |

**Deliberately not run** (each would duplicate a step above):

- `test-matrix.sh all`: stages 1, 3 and 4 are `release.sh preflight/verify`, `rehearse` and
  `scan`.
- Tier F accuracy: G3 ran it. Tier S on the tuned profile is the delta check.
- G4's load-insensitive rows: profile-sync latency, erasure ≤ 1 s, licence acceptance and the
  browser check. They depend on code, not on load, and the code did not change after G4 except
  through Wave 5 lanes, which do not touch them.
- A separate full backend suite in the Wave 5 sweep: `release.sh test` runs it once, at the commit
  that is tagged.
- L4-J's engine-level `--batch-load` for the batch side of G5: the product path proves the
  batch share (deviation 4).
- A rebuild between M5-G and `release.sh build`: they are different artifacts (dev tag vs version
  build args), each built once.

**Three builds, three commits, nothing rebuilt:**

- `C_T` (M5-T);
- `C` (M5-G; includes the committed profile and the L5-B fixes);
- the release build at the bump commit.

Between `C` and `tag`, only evidence-neutral commits are allowed: version files, CHANGELOG,
`docs/**`, `docs-site/**`. Any other commit invalidates the G5 rows it can affect, and the
coordinator re-runs **only those rows**.

**Signals, not waits.**

- Readiness is `/readyz` polled under `timeout`.
- The drain checkpoints read engine in-flight from `/metrics`.
- The ballast exits on an `--until-file` signal or its own `--hold-s`.
- Long commands run with `run_in_background`, and every poll has a bound.

---

## 3. Wave 5 lane overview and order

| Lane | Scope | Can start | Blocks | Model / effort |
|---|---|---|---|---|
| **L5-A** | Additions to L4-J's `ot-engine-bench` crate: `ot-live-sim --churn-s`, `ballast`, `cycles`, the `ot-load-mix/v1` file | G4 sweep green (L4-J merged) | L5-D, M5 | sonnet / medium |
| **L5-D** | `ot-engine-bench tune` | L5-A merged; L1-K, L2-C, L4-D merged | M5-T | sonnet / high |
| **L5-E1** | Python tooling: `run_benchmark.py`, `benchmark_parallel.py`, `scripts/perf/load/`, `pipeline_audit.py`, `scripts/parity/load_scores.py`, `parity_gate.py` report-only, corpora | G4 sweep green (schemas stable) | M5-T smoke, M5-G | sonnet / medium |
| **L5-E2** | Shell, compose, Dockerfile: `./opentr.sh bench tool`, overlay knobs, `--with-engine-ports`, the engine `bench` build target | same | M5-T, M5-G | sonnet / medium |
| **L5-F** | Engine metric gaps for G5 (conditional: only what the P-check in §7 lists as missing) | now | M5-T | sonnet / medium |
| **L5-H** | Release and test pipeline for engine-era images: `85-smoke.sh` probe, `test-matrix.sh` leg 2c, feature checks, Scenario D groups, criteria wiring | G3 (engine is the default) | `release.sh run` | sonnet / high |
| **L5-C** | Docs: engine operations, profiles (12 GB and 4 GB), metrics and Grafana panels, the Prometheus scrape job, sizing procedure, architecture diagram | G4 | release | sonnet / medium |
| **M5-T** | Coordinator tuning session (§11) | Wave 5 light sweep green | L5-B, M5-G | coordinator |
| **L5-B** | Fix lanes for M5 reds, one per red cluster (§10) | M5-T or M5-G red | M5-G (re-run of failing rows only) | sonnet / high |
| **M5-G** | Coordinator gate session (§12) | `C` frozen | L5-G | coordinator |
| **L5-G** | Write-up: G5 checklist, comparison table, sizing numbers, issue comments, CHANGELOG performance section | M5-G | `release.sh bump` | opus / high |

- L5-A, L5-E1, L5-E2, L5-F, L5-H and L5-C run in parallel, each in its own worktree. Their files
  are disjoint, except that L5-E1 and L5-E2 both add unit tests under `backend/tests/unit/` with
  different filenames.
- Merge order: L5-F, then L5-A, then L5-E2 (the `bench tool` arm calls L5-A's binary), then
  L5-E1, then L5-D, then L5-H, then L5-C.

---

## 4. L5-A: `ot-engine-bench` additions (soak churn, ballast, load/evict cycles, load mix)

### 4.1 Why, and what already exists

- **The live load generator already exists by Wave 5.** The Wave 4 plan
  (`docs/design/v080_opt_wave4_plan.md` §6, lane **L4-J**, its DV-2) builds
  `engine/crates/ot-engine-bench/` with:
  - the `ot-live-sim` bin: a drift-corrected 40 ms pacer, a seeded 32-session plan over AMI
    test-16, `--mint api|local`, `--batch-load`, and the `ot-live-run/v1` log with `/metrics`
    scraped at start and end;
  - `scripts/score_live_latency.py` (`ot-live-latency/v1`, every §6.1 row, plus final-text
    hypotheses in `ot-parity-hyp/v1`);
  - `parity_gate.py --live-report` over the `live.*` keys;
  - the `--with-live-bench` overlay.
- G5 reuses all of it unchanged. This lane adds only what Wave 5 needs and L4-J does not have:
  - session churn for the soak;
  - a self-terminating VRAM ballast for the 4 GB row;
  - load/evict cycles through the shipped registry;
  - the shared load-mix file that the tuner reads.

### 4.2 Read first (cite in commits)

- Wave 4 plan §6 (L4-J: `schedule.rs`, `pacer.rs`, `client.rs`, `mint.rs`, `report.rs`) and the
  merged crate. **Extend it; never write a second pacer, plan or report.**
- `nvml-wrapper` docs.rs (VRAM sampling) and the cudakit guide (`docs/guide.md`, device
  allocation) for the ballast.
- L2-C's registry and evict API (`engine/crates/ot-engine-gpu/`) for `cycles`; S7's
  residency spike [W0 §6.2] for the procedure it replaces.
- `rand` / `rand_distr` docs.rs (seeded `Exp` arrivals), only if L4-J's `schedule.rs` lacks an
  arrival process to reuse.
- [MP §3.3] (residency and eviction order), [MP §6.1], `rules/rust.md`.

### 4.3 Changes (same crate; every bin has `--help`, writes one JSON to `--out`, and refuses a device in `OT_FORBIDDEN_GPUS`, default `0`, with exit 2)

1. **`ot-live-sim run --churn-s C --duration-s D`.**
   - Each session stops after C seconds and a new one opens on the next plan entry, until D.
   - Every closed session triggers the product's final batch pass, so the soak exercises session
     end hundreds of times.
   - The `ot-live-run/v1` log gains the session uuids, so `pipeline_audit.py` (L5-E1) can check
     that each one ended as a completed file.
2. **New bin `ot-engine-bench`, subcommand `ballast`:**
   - flags `--device N --mb M --hold-s S --until-file PATH`;
   - allocates M MB through cudakit and touches every page; prints NVML used/free before and
     after;
   - exits by itself when `PATH` exists or `S` seconds pass. It never needs a signal, and the
     runbooks never kill it (root `CLAUDE.md`).
3. **`ot-engine-bench cycles`:**
   - flags `--device N --profile NAME --config-file F --models a,b,c --n 50 --out DIR`;
   - in process, it builds the shipped registry from the effective config, loads the pinned set
     and records the NVML floor;
   - then, per evictable model: N × (load, one fixed inference from a committed fixture, evict),
     recording NVML used and `ot_engine_vram_bytes{kind}` after each step;
   - writes `ot-cycles/v1`. It runs only while no engine holds the device.
4. **The load-mix file `ot-load-mix/v1`** (read by L5-D's tuner):
   - the batch arrival process (Poisson rate or closed-loop clients) and its corpus manifests;
   - the live spec per engine (sessions, churn, lookahead), seed and duration.
   - Commit `docs/benchmark-corpus/load_mix_g5.json`: 32 `nvidia_streaming` sessions plus batch
     drawn from `load_batch_g5.json` (L5-E1), and the re-decode cases (8 `parakeet`, 4 `whisper`).

### 4.4 Tests (CPU, no GPU; red first)

- `churn_replaces_sessions_on_schedule`: with a virtual clock, sessions stop at C and are
  replaced at once; the plan stays deterministic for a seed. **Watch it fail** against the
  unmodified runner, which never stops a session early.
- `ballast_exits_on_until_file`: a fake allocator; the loop exits within one poll of the file
  appearing, and on `--hold-s`.
- `forbidden_gpu_refused`: `--device 0` exits 2 under the default policy (red against a stub that
  accepts it).
- `cycles_report_schema`: a fake registry gives the expected `final_minus_floor_bytes`.
- JSON round trip for `ot-cycles/v1` and `ot-load-mix/v1`.
- Gates: `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings`, `cargo test --locked`,
  `cargo deny check` (the `engine/**` hooks).

### 4.5 Commits

1. `feat(bench): churn live sessions for soak runs`
2. `feat(bench): add the VRAM ballast and load/evict cycle commands`
3. `feat(bench): add the G5 load mix`

---

## 5. L5-D: profile tuner (`ot-engine-bench tune`)

### 5.1 Read first

- [MP §3.11.3] (batcher semantics, the Triton `batcher.md` vocabulary) and [MP §3.11.4] (profile
  shape, the objective and constraints).
- L1-K's loader (`engine/crates/ot-engine-config/`, `config check`, `config print --effective`)
  and L2-C's batchers and graph registry.
- S14's knee definition [W0 §5.3] and the M0 results in
  `docs/benchmark-results/v080/spikes/S14.*`.
- Triton Model Analyzer's documented search modes (brute and quick search,
  `triton-inference-server/model_analyzer` `docs/config_search.md`). Use them as the reference for
  the search design and say which one you follow. Do not invent an optimiser: the grid is small.

### 5.2 Design

- **Not in the production binary.** It is a subcommand of `ot-engine-bench`, in the bench image
  only, so the load generator and corpus logic stay out of `ot-engine` (deviation 5, §26).
- **In process.** For each candidate config the tuner builds the engine core with the shipped
  crates:
  - config layering: defaults < profile < candidate overrides;
  - L2-E's job service with real GPU backends, and the live crate's session API (no WebSocket);
  - load from the `ot-load-mix/v1` file (L5-A), with L4-J's plan and pacer driving the live
    sessions in process, and batch arrivals at the same time.
- **Search space per model** [MP §3.11.4]: `preferred_batch_sizes`, `max_batch`,
  `max_queue_delay_us`, `graphs`, and the live-open caps (`live_open_max_batch`,
  `open_cap_launch_ms`); `live.max_streams` and `max_redecode_sessions` are verified.
- **Objective:** maximum aggregate batch throughput (audio-seconds per second).
- **Constraints:**
  - every live p95 of [MP §6.1] measured server-side in process (chunk → partial, final, label);
  - VRAM headroom ≥ 8% at NVML peak;
  - zero OOM and zero `RESOURCE_EXHAUSTED` at the advertised capacity.
- **Search:** quick-search style coordinate descent per model, starting from L0-G's provisional
  profile. Each cell runs twice; a change counts only if the throughput gain exceeds twice the
  measured run-to-run spread. The best three are confirmed at double length.
- **Budget and resume:** `--budget-min` caps the run. Cell results are cached in `--out` by the
  config sha256, so a re-run resumes.
- **Output:**
  - `--out/<profile>.toml`, the full proposed profile, validated by the same code as
    `ot-engine config check`;
  - `--out/tuning.json` (every cell);
  - `--out/tuning.md` (the curves as tables, the chosen values and why).
  - The tuner never edits committed files; the coordinator copies the outputs in M5-T.
- **4 GB mode:** `--vram-budget-mb 4096` combined with an L5-A ballast produces the
  `generic-4g` profile (§11 step 4).

### 5.3 Tests (red first)

- `tuner_respects_live_constraint` on a synthetic cost model (a fake backend trait with a known
  optimum, where the throughput-optimal cell violates a live p95). The tuner must pick the
  feasible optimum. **Watch it fail** against a tuner that maximises throughput alone.
- `tuner_respects_headroom`: a cell above 92% of the budget is rejected.
- `proposed_profile_validates`: the output passes `config check`; an unknown key is impossible by
  construction (serialised from the typed structs).
- `resume_skips_finished_cells`.
- Rust gates as §4.5.

### 5.4 Commits

1. `feat(engine): add the profile tuner`
2. `test(engine): pin the tuner's constraint handling`

---

## 6. L5-E1 and L5-E2: bench and load tooling extensions

### 6.1 L5-E1 (Python), read first

- `scripts/run_benchmark.py` (whole file), `scripts/bench_parallel/{cli,backend_api,runner}.py`,
  `scripts/collate_benchmark.py`.
- `scripts/perf/load/README.md` (rules, profiles, run directory, thresholds) and its code:
  `profiles.py`, `personas_write.py` (`PipelineUploader`, `_Uploads`), `scenario.py`
  (`unique_wav`: read **why** uploads are made unique and apply the same rule to corpus files),
  `sampler.py`, `summarize.py`, `run.sh`.
- `scripts/lib/stack_target.py` (its `psql` helper; use it, do not add a DB client).
- Locust docs: "Custom load shapes" and `wait_time` (`constant_pacing`), for open-loop pacing of
  the soak. Cite the page.
- `prometheus_client` 0.26.0 docs (`prometheus_client.parser.text_string_to_metric_families`)
  for parsing `/metrics` snapshots. It is already pinned in `backend/requirements.txt`. No
  hand-written parser.
- L0-B / L0-C schemas [W0 §3.0, §4.2] and `scripts/parity/` modules.

### 6.2 L5-E1 changes

1. **`scripts/run_benchmark.py`:**
   - **Image reuse.** Honour `BENCH_IMAGE_TAG` (default `bench`) for every bench image.
     `--skip-build` now **asserts** that each image exists and that its `org.opencontainers.image.revision`
     label (or the label L1-A set) equals `git rev-parse HEAD`, and exits 3 otherwise.
   - **Engine stack.**
     - The file sets use the engine overlay that L3-C made the default, and no diar-native file
       (L3-E retired it); if L3-C already changed this, keep it and add the test only.
     - Delete the `gpu_split` phase (gpu-split retired, L3-C).
     - `dual_gpu_scale` runs one engine per card.
   - **Sweep.** `ti_solo` sweeps `[1, 2, 3, 4, 8, 16, 32]`. The first four stay for comparison
     with B1.
   - **Provenance.** Every row asserts provenance `ot-engine/<family>`; a file served by anything
     else invalidates the row (the L0-A pattern).
   - **Metrics.** At each level's start and end, save the engine's `/metrics` text (through the
     engine ports of `--with-engine-ports`, L5-E2) into the level directory.
2. **`scripts/benchmark_parallel.py`:** `--asr-family auto|parakeet|whisper` sets the per-file
   ASR override on upload (the L2-H field), so Tier S runs each family through the product path.
3. **`scripts/perf/load/`:**
   - **`PipelineUploader` options** (all optional; defaults keep today's behaviour):
     - `--pipeline-corpus FILE` (a `parity_*.json`-format manifest) and
       `--pipeline-audio-root DIR`: upload real corpus files, each made unique by the same rule
       as `unique_wav`. If a format cannot be made unique without re-encoding (MP4/MOV), each
       video fixture is uploaded once per run, and the summary says so.
     - `--pipeline-asr auto|parakeet|whisper|mixed`, where `mixed` = 70% auto, 20% whisper and
       10% `task=translate` (forces Whisper large-v3 load and evict under churn).
     - `--pipeline-keep`: no purge after completion, so the audit can read the results.
     - `--pipeline-jobs N`: stop submitting after N uploads in total (single Locust process; the
       profile refuses `--processes > 1`).
     - `--pipeline-pace-per-min R`: Locust `constant_pacing` per user, so the whole run submits R
       jobs a minute (open loop).
     - A ledger `pipeline_ledger.csv` (file uuid, submitted at, asr, corpus item).
   - **Profile `pipeline-soak`:** `--hold` total. Every `--drain-every` (default 3600 s), new
     submissions stop for up to `--drain-max` (default 900 s), until the sampler sees engine
     in-flight = 0 and the Celery queues empty. That window is recorded as a checkpoint in
     `checkpoints.csv`; a window that never drains is recorded as `not-drained` and fails the soak
     row.
   - **Profile `live`:** no Locust users, only the live side and the sampler, for `--hold`.
   - **`run.sh --live <engine>:<n>[:churn_s]`:** starts L4-J's host binary beside Locust with the
     same duration: `ot-live-sim run --mint api --engine <engine> --sessions <n> [--churn-s
     <churn_s>] --duration-s <hold>`, against the fresh stack's API and its `--with-engine-ports`
     ports (`OT_LIVE_SIM` names the binary built once in release mode). It writes the
     `ot-live-run/v1` log to `$RUN/live/` and stops on its own `--duration-s`, never killed.
     Engine names are L4-J's: `nvidia_streaming`, `parakeet`, `whisper`.
   - **`sampler.py --engine-metrics URL [--engine-metrics-every 30]`:** saves raw `/metrics` text
     to `$RUN/engine_metrics/<epoch>.prom.gz`. It stays standard-library only (it is run by the
     system `python3`); parsing happens in `load_scores.py`.
   - **`tools/pipeline_audit.py RUN`** (after a `--pipeline-keep` run):
     - **Lost:** every ledger uuid and every live session uuid of the run must reach `completed`.
     - **Duplicates:** any file with more than one completed transcription result, or repeated
       identical segments `(file, start, end, text)`.
     - **Failed:** the failed count.
     - **Cross-checks:** the engine counters `ot_engine_jobs_total{outcome}` (Δ over the run) and
       `ot_engine_cuda_errors_total`, and the engine container's restart count
       (`docker inspect`, read-only).
     - Writes `pipeline_audit.json` (`ot-pipeline-audit/v1`) and exits 1 on any lost, duplicate,
       CUDA error or restart. SQL goes through `stack_target.py`'s helper, one query per check,
       never one per file.
4. **`scripts/parity/load_scores.py`** (backend venv):
   - reads one or more run directories (`samples.csv`, `engine_metrics/`, `live/*.json`,
     `pipeline_audit.json`, `checkpoints.csv`, `locust_stats.csv`) and a `--warmup-s`;
   - `--reference RUN` names the run P2 is compared with (P0);
   - emits `ot-parity-score/v1` with the `g5.*` and `eff.*` keys of §14.
   - Derived values are computed from counter deltas over the window:
     - mean batch size = Δinference_count ÷ Δexec_count;
     - bytes per audio hour = Δbytes ÷ Δ`ot_engine_audio_seconds_total` × 3600;
     - edge-full share = Δ`ot_engine_stage_edge_full_seconds_total` ÷ window;
     - mean GPU utilisation from `samples.csv`.
5. **`scripts/parity_gate.py`:**
   - a metric may carry `"gate": false` (reported with baseline, value and delta, never failing);
   - `--family` accepts a comma list;
   - `--report` writes one Markdown table with columns metric, baseline (source), value, delta,
     limit and verdict, which is the generator of the §15 comparison table.
   - Exit codes are unchanged (0/1/2).
6. **Corpora** (`scripts/parity/make_corpora.py` extended, outputs committed with sha256):
   - `load_batch_g5.json`: AMI test-16 + ICSI s8 + ladder 0.5 h and 1.0 h + video fixtures v1 and
     v2 (all English).
   - `load_soak_g5.json`: `parity_full.json` cycled, plus the video fixtures at ~2% and the clips.
   - `parity_clips30.json`: 20 deterministic 30 s clips cut from AMI test-16 turns ≥ 30 s. The
     WAVs go to the main checkout's git-ignored `benchmark/clips/`; the sha256 manifest is
     committed.
   - `load_overlap_g5.json`: the 4.7 h ladder file plus the 20 clips.

### 6.3 L5-E1 tests (red first)

- `test_run_benchmark_image_reuse.py`: `--skip-build` with an image whose revision label differs
  from HEAD exits 3 (fake docker runner). **Watch it fail** against today's `--skip-build`, which
  checks nothing.
- `test_run_benchmark_phases.py`: no phase named `gpu_split`; the `ti_solo` sweep is the new list;
  no file set includes a diar-native overlay; the GPU-0 guard still holds (extends
  `test_run_benchmark_gpu_targets.py`).
- `test_load_pipeline_options.py`: corpus selection is deterministic from the seed; `--pipeline-jobs`
  stops at N; `mixed` reaches the 70/20/10 split over 1,000 draws (±3%); the pacing equals
  `constant_pacing`.
- `test_load_profiles.py` (extend): `pipeline-soak` schedules drain windows; `live` has zero users.
- `test_pipeline_audit.py`: a fake psql runner with one planted duplicate and one lost upload →
  both reported, exit 1. **Red** against an audit that only counts rows. One query per check
  (call count asserted).
- `test_load_scores.py`: two fixture `/metrics` snapshots give the expected mean batch size,
  bytes per audio hour and edge-full share; the warm-up is excluded.
- `test_parity_gate.py` (extend): a `"gate": false` metric outside its limit does not fail;
  multi-family report.
- The existing `backend/tests/unit/test_load_*.py` stay green (route coverage against
  `openapi.json` and so on).

### 6.4 L5-E2 (shell, compose, Dockerfile)

Read first: `opentr.sh` `bench)` arm and the `--fresh` handling; `scripts/notes/fresh-deployments.md`;
L1-F's engine overlay (`docker-compose.engine.yml`, `-gpu`); `engine/docker/Dockerfile`;
`rules/docker.md`; `rules/shell.md`; the Docker docs on multi-stage `--target`; Compose `run`
(`--rm`, `--no-deps`) and profiles.

1. **`./opentr.sh bench tool <subcommand> [--fresh NAME] [--gpu N] [--dry-run] -- <args>`.**
   - Runs `ot-engine-bench <subcommand>` in the `engine-bench` service of a new
     `docker-compose.engine-bench.yml` (compose profile `engine-bench`), through `compose run
     --rm --no-deps`, with the overlay chain the script derives.
   - With `--fresh NAME` it runs on that project's network. Without it, it runs stand-alone (tune,
     cycles, ballast).
   - Read-only mounts: `/mnt/nas/datasets/speech`, `docs/benchmark-corpus`, the main checkout's
     `benchmark/`. Read-write: the out dir under the main checkout's `benchmark/results/v080/`.
   - `--gpu` goes through the same GPU-0 guard as `--gpu-device` (`OT_FORBIDDEN_GPUS`).
   - `bench tool build` builds the engine image and its `bench` target with `BENCH_IMAGE_TAG`.
2. **Engine Dockerfile `bench` target.** It adds the `ot-engine-bench` binary on top of the
   runtime stage. The production target is unchanged, so the published engine image never carries
   the bench binary.
3. **Overlay knobs** (default unset = today's behaviour; documented in `.env.example` under
   advanced):
   - `ENGINE_CONFIG_FILE`: a host path, mounted read-only at the operator-override location of
     [MP §3.11.4]. This lets a fresh stack try a profile without writing to the shared model
     volume, which the owner's live stack also uses.
   - `ENGINE_PROFILE`: maps to `OT_ENGINE__GPU__PROFILE`.
   - `ENGINE_CUDA_CACHE_DIR`: a host path for `CUDA_CACHE_PATH` (default: the model-volume
     location of [MP §3.9]).
4. **`--with-engine-ports` (fresh only).** L4-J's `--with-live-bench` already publishes the
   engine's HTTP and gRPC ports on `127.0.0.1` with the fresh offset, but it also starts
   `fake_control` and repoints `live.control_url`. G5's product-path runs (Wave 4's shape B) need
   the ports **without** that. Split the port publishing into its own overlay and flag, refused
   without `--fresh` like L4-J's, and make `--with-live-bench` include it, so there is one
   definition of the ports. Prod publishes nothing ([MP §4.1]). Every runbook below reads the
   ports as `ENGINE_HTTP_PORT` (the fresh offset applied).
5. **Tests:**
   - `test_opentr_bench_tool.py` (static, the `test_opentr_bench_gates.py` style): `--gpu 0` exits
     2 (red first); `--fresh NAME` uses project `otfresh-NAME`; `--dry-run` prints the compose
     command with the overlay chain; the production target has no bench binary (Dockerfile parse).
   - Extend `test_opentr_fresh_aux_isolation.py` for the new overlay.
   - `scripts/validate-deployments.sh --json` stays clean (the new flag has a matrix entry).
   - shellcheck via the hook.

### 6.5 Commits

L5-E1:

1. `feat(bench): reuse built images and sweep the engine to concurrency 32`
2. `feat(bench): choose the ASR family per upload`
3. `feat(bench): drive real corpora and soak checkpoints through the pipeline persona`
4. `feat(bench): audit soak runs for lost and duplicate jobs`
5. `feat(parity): score load runs and report non-gating metrics`

L5-E2:

1. `feat(bench): run ot-engine-bench through opentr.sh with the stack's overlays`
2. `build(engine): add the bench image target`
3. `feat(engine): add profile, config-file and kernel-cache overlay knobs`

---

## 7. L5-F: engine metric gaps for G5 (conditional)

**P-check** (coordinator, before dispatching; read-only):

- `rg -n '<name>' engine/crates` for every metric in §13.4.
- The lane does **only** the names that are missing or have the wrong label set.
- Already known from the master plan:
  - [MP §3.9] declares `ot_engine_pcie_copies_total{direction,stage}`, while [MP §3.11.1] reads
    `{pinned="false"}`, so the `pinned` label is likely missing.
  - No metric measures "a CPU stage edge at capacity", which G5 gates on.

- **Read first:** L1-C's metrics registry (fixed label sets, the `core/stage_timing.py`
  discipline), the `prometheus-client` or `metrics` crate docs (whichever L1-C chose), and the
  tokio `mpsc` docs (`capacity()`, `max_capacity()`).
- **Likely changes:**
  - `ot_engine_stage_edge_full_seconds_total{edge}` and `ot_engine_stage_edge_capacity{edge}`:
    time each bounded DAG edge spent at capacity;
  - the `pinned` label on the copy counter;
  - `ot_engine_audio_seconds_total{family}` (the per-audio-hour denominator);
  - `ot_engine_cuda_errors_total{sticky}`.
- **Tests:**
  - a snapshot test of every registered name and label set (red when a name is missing);
  - a tokio test that holds an edge full for 100 ms (virtual time) and reads ≈ 0.1 s.
- **Commit:** `feat(engine): export the metrics the G5 gate reads`.
- **Model:** sonnet / medium.

---

## 8. L5-H: release and test pipeline for engine-era images

**Why.** These scripts still assume the v0.7.0 shape and would block `release.sh run 0.8.0`.
Verified on this branch:

- `scripts/release/85-smoke.sh` decides capability with `python3 -c 'import torch; …torch.version.cuda'`.
  D21 removes torch from the images.
- `scripts/test-matrix.sh` leg `2c` wraps `scripts/diar-native-smoke.sh`, which L3-E retires.
- `scripts/release-tests/lib/feature-checks.sh` has a GPU pipeline check written for torch-era
  workers.
- `scripts/download-models.py` defines the pyannote and diar-native groups that Scenario D
  downloads.

Wave 3 lanes may have fixed some of this already, so **verify first and do only what remains.**

- **Read first:** `scripts/release/CLAUDE.md`, `releasing.md`, `full-test-matrix.md`,
  `release-criteria.yaml`, `criteria-lib.sh`, the `85-smoke.sh` header (#680: capture the
  `docker run` status, because "printed nothing" is not "CPU-only"), `test_release_criteria_wiring.py`
  and `test_test_matrix_execution.py`.
- **Changes:**
  1. **`85-smoke.sh` capability probe** per component. The engine image is probed with
     `ot-engine --version --json` (`cuda`, kernel tiers). The CPU engine/lite is probed the same
     way and must report no CUDA. A probe that prints nothing is `not-measured`, never a pass.
  2. **Leg 2c** wraps the engine smoke script that L1-F/L3-C created. If none exists, add
     `scripts/engine-smoke.sh` with the `smoke` exit-code contract (0/1/4), and update
     `full-test-matrix.md` in the same commit (the anti-staleness check is bidirectional).
  3. **Feature checks:** the GPU pipeline check asserts engine provenance (`ot-engine/*` on the
     completed file) and `/healthz` (profile, config sha256, kernel tier), instead of a torch
     import or a CUDA allocation in a Celery worker.
  4. **Scenario D** runs the engine model groups of L1-F's provisioning (pinned revisions and
     sha256, D2).
  5. **Criteria ids** are added or renamed in `release-criteria.yaml` and in the stage scripts
     together. `criteria_assert_all_checked` must stay green.
- **Tests:**
  - the fake-docker tests of `85-smoke.sh` gain an engine image (red first: today's probe
    `FAIL`s a torch-free CUDA image);
  - `test_test_matrix_execution.py` (leg ↔ script contract);
  - `test_release_criteria_wiring.py`.
- **Commits:**
  1. `fix(release): probe engine capability without torch`
  2. `test(release): retarget the diarization smoke leg to the engine`
  3. `fix(release): check engine provenance in the rehearsal feature checks`
- **Model:** sonnet / high.

---

## 9. L5-C (docs) and L5-G (results write-up)

**L5-C (sonnet / medium), as [MP §9]:**

- **Pages:** `docs-site/docs/operations/engine.md` and its children:
  - configuration and profiles (12 GB `rtx3080ti-12g` and 4 GB `generic-4g`, with the
    precedence rules);
  - how to tune your own card (`./opentr.sh bench tool tune`);
  - the metrics reference with the §3.11.3 set;
  - the licence-acceptance flow;
  - the sizing *procedure* (the measured numbers are filled in by L5-G, not invented here).
- **Monitoring:** the Prometheus scrape job for the engine in `monitoring/prometheus/prometheus.yml`,
  and Grafana panels for the §3.11.3 set.
- **Other docs:** the architecture diagram; `engine/README.md`.
- **Checks:** `cd docs-site && npm run build` and the docs-site drift checks (`docs-site/CLAUDE.md`).
- **Commits:** `docs(engine): …` and `feat(monitoring): scrape the engine and add its panels`.

**L5-G (opus / high; docs only; after M5-G):**

1. `docs/benchmark-results/v080/g5/README.md`: protocol, commit `C`, host state, image IDs, the
   dataset citation, and every number with its command and run directory.
2. `docs/benchmark-results/v080/g5/comparison.md` (§15), generated by `parity_gate.py --report`
   plus `bench collate` tables. Hand-written prose only around the tables.
3. **G5 checklist:** every row of §14 ticked with a link, or "red → L5-B lane X → re-run link".
   The master plan's §8.2 G5 row is updated in the same commit, so it stays the single narrative.
4. **Ratchet:** the measured G5 values are recorded in `parity_thresholds.json` as the baselines
   that later releases compare against (direction preserved; never loosened).
5. **Sizing numbers** in L5-C's sizing page.
6. **CHANGELOG** `[Unreleased]` performance section.
7. **Issue comments, ready to post** (the coordinator posts them): #511, #713, #369, #1073, #69,
   #860, #1171, #880.
- **Commits:** `docs(bench): record the G5 gate session`, `docs(bench): publish the v0.8.0 vs
  v0.7.0 comparison`.

---

## 10. L5-B: fix lanes for M5 reds

- **One lane per red cluster**, by root cause, not by symptom. Several G5 rows red for one cause
  (for example the AIMD loop) are one lane.
- **The coordinator writes each brief from this template:**
  - the failing rows with their run directories;
  - the suspected subsystem;
  - the files;
  - the red test to write first: a unit or simulation test reproducing the mechanism, such as the
    AIMD simulation of L4-D or a governor test of L2-C;
  - "pending M5: re-run rows X".
- **Reds are investigated, never silenced.**
  - No threshold in `parity_thresholds.json` is changed to pass.
  - A threshold that is genuinely wrong (for example an S14 knee measured on the wrong batch
    shape) goes to the owner with the evidence, as a recorded decision.
- **After the fix merges, re-run only the failing rows.**
  - Exception: a fix that changes the scheduler or batching re-runs G-6 P0–P2 together, because
    they share the throughput reference.
  - A fix that changes code after `C` moves `C`: record `C'` and re-run the rows the diff can
    affect, decided by the coordinator and written into the G5 README.

---

## 11. M5-T: the tuning session (coordinator; GPU 1, GPU 2 only if idle)

**Preconditions** [W0 §8.1]:

- GPU 1 has no compute process. If the live dev stack holds it, ask the owner to approve
  `./opentr.sh stop`.
- Host quiet (`uptime`); no TS- timing run or search measurement window overlaps.
- `export OT_FORBIDDEN_GPUS=0`.
- Symlink the ladder as in M0:
  `ln -s /mnt/nvm/repos/transcribe-app/benchmark /mnt/nvm/repos/transcribe-app/.claude/worktrees/release-v0.8.0/benchmark`.
- Record `git rev-parse HEAD` = `C_T`.

```bash
cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/release-v0.8.0
export BENCH_IMAGE_TAG=v080m5t OUT=/mnt/nvm/repos/transcribe-app/benchmark/results/v080/m5t
./opentr.sh bench tool build                                   # engine image + bench target, once (run_in_background)

# 1. 3080 Ti tuning (~4-5 h, background; resumable)
./opentr.sh bench tool tune --gpu 1 -- --profile rtx3080ti-12g \
  --mix docs/benchmark-corpus/load_mix_g5.json --budget-min 300 --seed 1 --out "$OUT/rtx3080ti-12g"

# 2. Re-decode constraint pass on the proposed profile (8 Parakeet, 4 Whisper sessions + batch)
./opentr.sh bench tool tune --gpu 1 -- --verify-only --config-file "$OUT/rtx3080ti-12g/rtx3080ti-12g.toml" \
  --mix docs/benchmark-corpus/load_mix_g5.json --case redecode --out "$OUT/rtx3080ti-12g-redecode"

# 3. A6000 (only if nvidia-smi shows GPU 2 idle at this moment; else record "deferred: GPU 2 busy")
./opentr.sh bench tool tune --gpu 2 -- --profile a6000-48g --mix docs/benchmark-corpus/load_mix_g5.json \
  --budget-min 240 --seed 1 --out "$OUT/a6000-48g"

# 4. 4 GB profile under a physical cap: ballast first, then tune with the budget cap
touch_file="$OUT/ballast.done"
./opentr.sh bench tool ballast --gpu 1 -- --device 1 --mb <12288 - 4096 - context_mb from step 1 report> \
  --hold-s 18000 --until-file "$touch_file"                    # background; exits by itself
./opentr.sh bench tool tune --gpu 1 -- --profile generic-4g --vram-budget-mb 4096 \
  --mix docs/benchmark-corpus/load_mix_g5.json --case batch-only --budget-min 180 --out "$OUT/generic-4g"
touch "$touch_file"                                            # the ballast exits on its next check
```

**5. Discovery smoke (10 min, catches reds before the long session).**

- Start the fresh stack from the `C_T` images with the proposed profile through
  `ENGINE_CONFIG_FILE="$OUT/rtx3080ti-12g/rtx3080ti-12g.toml"`.
- Run P2 of §12 with `--hold 600`.
- Then `./opentr.sh stop --fresh v080`.

This is the only repetition of a G5 leg, and it is a 10-minute wiring and red-finding run, not
evidence.

**6. Review and commit.**

- Diff the proposed files against the committed profiles.
- `ot-engine config check` each one (inside the bench image).
- Copy them to `engine/config/profiles/` and the reports to
  `docs/benchmark-results/v080/tuning/<profile>.{md,json}`.
- Commit `perf(engine): tune the rtx3080ti-12g and generic-4g profiles from M5-T` (and `a6000-48g`
  if it ran), with a `Docs:` trailer naming the tuning reports.
- **The `generic-4g` profile is new** (deviation 10): its auto-selection matches NVML total memory
  ≤ 6 GB. L1-K's auto-selection table gains the row; L5-B or the coordinator adds it with its unit
  test.

**7. Reds** from steps 1–5 → L5-B briefs (§10).

---

## 12. M5-G: the gate session at the candidate commit `C` (coordinator)

**Entry:**

- every Wave 5 lane and every L5-B lane merged;
- the tuned profiles committed;
- `git status --porcelain` empty;
- `C = git rev-parse HEAD`;
- the §11 preconditions.

One timed leg at a time. Raw output goes to the main checkout's git-ignored
`benchmark/results/v080/g5/<leg>/`; summaries go to `docs/benchmark-results/v080/g5/` (§13).
Estimated wall time: about 14 h, with the soak overnight.

```bash
cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/release-v0.8.0
export C=$(git rev-parse HEAD) OT_FORBIDDEN_GPUS=0 OT_DEV_IMAGE_TAG=v080rc BENCH_IMAGE_TAG=v080rc
export R=/mnt/nvm/repos/transcribe-app/benchmark/results/v080/g5
export D=docs/benchmark-results/v080/g5
```

### G-0 Record the host state

`nvidia-smi --query-gpu=index,name,memory.used,utilization.gpu --format=csv`,
`nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv`, `uptime`,
`docker stats --no-stream`, and `C`. Save them to `$R/host.txt`. GPU 1 must be free; record GPU 2's
state.

### G-1 + G-2 Build once, then cold start

```bash
mkdir -p /mnt/nvm/repos/transcribe-app/.claude/tmp/m5/cuda-cache-{c1,c2,c3}
./opentr.sh start dev --fresh v080 --gpu-device 1 --no-bindmount --with-engine-ports --dry-run       # verify: engine overlay, every device id = 1, no diar-native, ENGINE_* knobs empty
ENGINE_CUDA_CACHE_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/m5/cuda-cache-c1 \
  ./opentr.sh start dev --fresh v080 --gpu-device 1 --no-bindmount --with-engine-ports --build        # THE build at C (run_in_background)
./opentr.sh bench tool build                                                     # bench target, cached engine layers
docker image ls --format '{{.Repository}}:{{.Tag}}\t{{.ID}}\t{{.Size}}' | rg 'v080rc' > "$R/images.tsv"
```

- **Cold kernel cache, run 1.** Poll `/readyz` on `127.0.0.1:$ENGINE_HTTP_PORT` (offset
  applied), in the background with `timeout 900`. Record:
  - the engine container's `State.StartedAt` (`docker inspect`, read-only);
  - the first `/readyz` 200;
  - `/healthz` (profile, config sha256, kernel tier);
  - the cache directory size afterwards.
- **Cold runs 2 and 3:** `./opentr.sh stop --fresh v080`, then start again (no `--build`) with
  `cuda-cache-c2`, and then with `cuda-cache-c3`.
- **Warm runs (3×):** stop and start with `cuda-cache-c3`, which is now warm. Then one first-job
  latency on the ladder 0.5 h file through `benchmark_parallel.py`.
- **Output:** `$R/coldstart/` and `$D/coldstart.json` (`ot-coldstart/v1`).
- The stack stays up, with the `cuda-cache-c3` warm cache, for G-3 to G-7.
- **Cross-check:** `/healthz` config sha256 must equal the sha256 of `ot-engine config print
  --effective` for `rtx3080ti-12g` at `C`. That proves the committed profile is the one under test.

### G-3 Metrics P-check

`curl -fsS 127.0.0.1:$ENGINE_HTTP_PORT/metrics` lists every name in §13.4. If one is missing,
the leg is BLOCKED: stop and go back to L5-F. Do not measure around it.

### G-4 Accuracy, Tier S, on the tuned profile

[W0 §8.3] verbatim, with:

- `--run-label v080rc_<set>_<family>`;
- `--asr-family parakeet` and then `--asr-family whisper`;
- `--system v080-rc-<family>`, for `parity_ami_test16.json` and `parity_icsi_s8.json`;
- the Karpathy row read-only from the main checkout.

Score with `score_asr_parity.py` and `score_diar_parity.py`, then:

```bash
backend/venv/bin/python scripts/parity_gate.py --scores "$D/scores_tierS_v080rc.json" \
  --thresholds docs/benchmark-corpus/parity_thresholds.json --family whisper,parakeet,diar \
  --report "$D/gate_accuracy.md"
```

Provenance check: every file is `ot-engine/parakeet-*` or `ot-engine/whisper-*` with
`ot-engine/speakrs`. A fallback file invalidates the row.

### G-5 otbench curves (stop the fresh stack first; same images)

```bash
./opentr.sh stop --fresh v080
BENCHMARK_OUTROOT=$R/otbench ./opentr.sh bench phase ti_solo --quick --skip-build          # conc 1,2,3,4,8,16,32
BENCHMARK_OUTROOT=$R/otbench ./opentr.sh bench phase duration_curve --full --skip-build    # 40 files, ~58 h of audio
./opentr.sh bench collate --root "$R/otbench" --out "$D/throughput.json"                    # flags as collate_benchmark.py --help states
```

- **Outputs:**
  - the aggregate throughput curve;
  - per-file p50/p95 at each concurrency;
  - per-file solo RTF on the ladder;
  - the stage split;
  - VRAM floor and peak, host RSS;
  - the G2 fairness row: shortest ladder file at conc 8 ÷ solo, from the conc 8 level.
- **Best stable concurrency** = the highest level with no OOM and per-file p95 ≤ 2× the conc 1
  latency. P0's user count is 2× that value.

### G-6 Mixed load, phases P0–P4 (fresh stack, no rebuild)

**Prepare:**

- `./opentr.sh start dev --fresh v080 --gpu-device 1 --no-bindmount --with-engine-ports`, with `ENGINE_CUDA_CACHE_DIR`
  set to `cuda-cache-c3` again.
- Export the `DEV_RATE_LIMIT_*` values of `scripts/perf/load/README.md` before the start.
- Seed the perf identities: `./scripts/seed-query-review.sh --fresh v080 --waveform-pm 1000 --files
  2000 --users 100 --segments-per-file 20`.
- Set the `reindex_lock:loadtest-suppress` key on the **fresh** stack's Redis as that README shows.
- Wait for the thumbnail backfill to settle.
- Start the stack with `--with-engine-ports` (shape B: the real API, servicer and `speakers_v5`).
- Seed voiceprints once, with the same mechanisms M4 used: the synthetic 100k `speakers_v5` set of
  M4 row T1b, and the AMI cross-meeting enrolment set of row T11 (S10 protocol), enrolled through
  the API. Raise `live.max_sessions_per_user` for the test user through the admin setting and
  restore it at G-12, as M4 does.
- `export OT_LIVE_SIM=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/m5/release/ot-live-sim`
  (built once: `cd engine && CARGO_TARGET_DIR=…/m5 cargo build --release -p ot-engine-bench`).

**Each phase is one `run.sh` call** (one run directory, warm-up 300 s excluded by
`load_scores.py`). `$BSC` = best stable concurrency from G-5.

```bash
L=scripts/perf/load/run.sh
COMMON="--fresh v080 --gpus 1 --engine-metrics"
CORP="--pipeline-corpus docs/benchmark-corpus/load_batch_g5.json --pipeline-audio-root /mnt/nas/datasets/speech"
# P0  batch saturation, Parakeet (Auto): solo throughput reference + efficiency rows
$L $COMMON --profile pipeline --out $R/P0  -- --target-users $((2*BSC)) --hold 2100 $CORP --pipeline-asr auto
# P0w batch saturation, Whisper forced: Whisper H2D/D2H, utilisation, batch sizes
$L $COMMON --profile pipeline --out $R/P0w -- --target-users $((2*BSC)) --hold 1500 $CORP --pipeline-asr whisper
# P1  live only: 32 NVIDIA streams, voiceprints on (latency floor without contention)
$L $COMMON --profile live --live nvidia_streaming:32 --out $R/P1 -- --hold 900
# P2  THE G5 row: 32 NVIDIA streams + saturating batch
$L $COMMON --profile pipeline --live nvidia_streaming:32 --out $R/P2 -- --target-users $((2*BSC)) --hold 3000 $CORP --pipeline-asr auto
# P3  re-decode engines under saturating batch
$L $COMMON --profile pipeline --live parakeet:8 --out $R/P3p -- --target-users $((2*BSC)) --hold 1500 $CORP
$L $COMMON --profile pipeline --live whisper:4  --out $R/P3w -- --target-users $((2*BSC)) --hold 1500 $CORP
```

**P4 overlap and fairness:**

- **Reference:** the 20 clips alone through `benchmark_parallel.py --corpus-file
  docs/benchmark-corpus/parity_clips30.json --upload --batches 20`.
- **Test:** `load_overlap_g5.json` (the 4.7 h file submitted first, then the 20 clips), with
  `$OT_LIVE_SIM run --mint api --engine nvidia_streaming --sessions 8 --duration-s 900 --out $R/P4/live`
  in the background (it ends on its own).
- Compare clip p95 latency.
- Read `ot_engine_model_queue_seconds{class}` (interactive vs bulk) from the P2 snapshots; it is
  report-only.

**Score:**

```bash
backend/venv/bin/python scripts/parity/load_scores.py --runs $R/P0 $R/P0w $R/P1 $R/P2 $R/P3p $R/P3w $R/P4 \
  --reference $R/P0 --warmup-s 300 --out $D/scores_load.json
for ph in P1 P2 P3p P3w; do   # L4-J's scorer, unchanged
  backend/venv/bin/python scripts/score_live_latency.py --run $R/$ph/live --out $R/$ph/live/latency.json
done
backend/venv/bin/python scripts/parity_gate.py --scores $D/scores_load.json \
  --thresholds docs/benchmark-corpus/parity_thresholds.json --family g5,eff \
  --live-report $R/P2/live/latency.json --report $D/gate_g5.md
backend/venv/bin/python scripts/parity_gate.py --thresholds docs/benchmark-corpus/parity_thresholds.json \
  --live-report $R/P3p/live/latency.json --report $D/gate_redecode_parakeet.md   # and P3w
```

Use the scorer's flags exactly as `score_live_latency.py --help` states; the lines above show the
inputs and outputs, not a new interface.

**Live WER under load:** `score_live_latency.py` writes the P2 final-text hypotheses in
`ot-parity-hyp/v1`; the `live.final.wer_delta_pp` key (≤ 2.0 vs batch Parakeet) is checked by the
same `--live-report` call.

### G-7 Soak: ≥ 6 h, ≥ 1,000 jobs (continues on the same stack)

```bash
$L $COMMON --profile pipeline-soak --live nvidia_streaming:8:300 --out $R/soak -- \
  --target-users 6 --hold 21600 --drain-every 3600 --drain-max 900 \
  --pipeline-jobs 1000 --pipeline-pace-per-min 2.8 --pipeline-keep \
  --pipeline-corpus docs/benchmark-corpus/load_soak_g5.json --pipeline-audio-root /mnt/nas/datasets/speech \
  --pipeline-asr mixed
python3 scripts/perf/load/tools/pipeline_audit.py $R/soak --final-drain-max 3600   # exit 1 on any lost/duplicate
backend/venv/bin/python scripts/parity/load_scores.py --runs $R/soak --soak --out $D/scores_soak.json
```

- **Pacing:** 2.8 jobs a minute over 6 h is about 1,000 uploads, at about 40–50% of the measured
  capacity. This is a stability run, not a throughput run.
- **Live churn:** 8 NVIDIA sessions, each lasting 5 min, about 576 sessions in total, each ending
  in a final batch pass.
- **VRAM and RSS growth** are computed at the drain checkpoints only. Each checkpoint value is the
  median of the idle part of its window. A checkpoint counts only when the engine's
  `ot_engine_model_loaded` set equals the profile's pinned set, which is why `--drain-max` must
  exceed the profile's idle-evict timeout. Growth = (last checkpoint − first post-warm-up
  checkpoint) ÷ first.
- **Then:** `./opentr.sh stop --fresh v080`.

### G-8 The 4 GB tier (#511)

```bash
./opentr.sh bench tool ballast --gpu 1 -- --device 1 --mb <12288 - 4096 - context_mb> --hold-s 7200 \
  --until-file $R/tier4g/ballast.done                                              # background; self-terminating
ENGINE_PROFILE=generic-4g ENGINE_CUDA_CACHE_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/m5/cuda-cache-c3 \
  ./opentr.sh start dev --fresh v080 --gpu-device 1 --no-bindmount --with-engine-ports
backend/venv/bin/python scripts/benchmark_parallel.py --corpus-file docs/benchmark-corpus/parity_ladder.json \
  --upload --audio-dir /mnt/nvm/repos/transcribe-app/benchmark/test_audio --sequential --batches 1 \
  --output $R/tier4g/ladder --run-label tier4g_ladder --gpu-id 1 --asr-family parakeet
# + the first 4 meetings of parity_ami_test16.json (accuracy), and video fixtures v1 and v2; then:
touch $R/tier4g/ballast.done && ./opentr.sh stop --fresh v080
```

Restrict the ladder to 1.0 h and 4.7 h with `--min-duration`/`--max-duration`. The ladder audio
lives only in the main checkout, hence `--audio-dir`. The sampler, or `nvidia-smi
--query-compute-apps` every 5 s in a bounded loop, gives the engine process's peak VRAM.

### G-9 Load/evict cycles (stack stopped)

```bash
./opentr.sh bench tool cycles --gpu 1 -- --device 1 --profile rtx3080ti-12g \
  --models <non-default ASR family>,whisper-large-v3,<nvidia streaming if installed> --n 50 --out $R/cycles
```

### G-10 Image sizes

`docker image ls` (from `$R/images.tsv`) against Wave 0's `baseline/coldstart.json`, per image.
The D21 "no torch in any image" test result is quoted from the Wave 3 gate, not re-run here.

### G-11 #713 rows (only if GPU 2 is idle at that moment)

```bash
BENCHMARK_OUTROOT=$R/713 ./opentr.sh bench phase a6000_solo --smoke --skip-build
BENCHMARK_OUTROOT=$R/713 ./opentr.sh bench phase dual_gpu_scale --quick --skip-build   # one engine per card: GPU 1 + GPU 2
```

- Otherwise record "deferred: GPU 2 busy".
- The functional multi-GPU topology check is `test-matrix.sh` leg 2b in §16, not this. This row is
  throughput.
- arm64 and Blackwell are **restated** in the #713 comment: arm64 = the engine CPU build; Blackwell
  = `cuda-rtx50` on AWS g7e in Wave 6.

### G-12 Teardown

- `./opentr.sh stop --fresh v080`.
- After L5-G has copied every number: `./opentr.sh fresh-destroy v080` (our own throwaway stack;
  `release.sh test` refuses to start while another `otfresh-*` stack runs).
- Remove the `benchmark` symlink and `.claude/tmp/m5/`.
- Restart the owner's dev stack only if it ran before, and with their approval.

---

## 13. Recording format

### 13.1 Layout

```
benchmark/results/v080/g5/          (main checkout, git-ignored; raw)
  host.txt images.tsv coldstart/ accuracy/ otbench/ P0 P0w P1 P2 P3p P3w P4/ soak/ tier4g/ cycles/ 713/ enrol/
  <run.sh run dir>: env.txt locust_*.csv samples.csv engine_metrics/*.prom.gz live/{ot-live-run log, latency.json, hyp/} pipeline_ledger.csv
                    checkpoints.csv pipeline_audit.json summary.md
benchmark/results/v080/m5t/         (tuning raw)
docs/benchmark-results/v080/g5/     (committed, < 20 MB in total)
  README.md            protocol, C, host state, image IDs, CC BY 4.0 citation, every number -> command -> run dir
  coldstart.json       ot-coldstart/v1
  scores_tierS_v080rc.json gate_accuracy.md
  throughput.json      bench collate output
  scores_load.json scores_soak.json gate_g5.md   (g5.* and eff.* families)
  soak_audit.json      copy of pipeline_audit.json (ot-pipeline-audit/v1)
  cycles.json          ot-cycles/v1
  tier4g.json images.tsv
  comparison.md        §15
  raw.sha256           manifest of the raw files the summaries were computed from
docs/benchmark-results/v080/tuning/<profile>.{md,json}   (M5-T)
```

### 13.2 Schemas (each JSON carries `schema`, `commit`, `host`, `started_at`, `ended_at`)

- **`ot-live-run/v1`** and **`ot-live-latency/v1`:** defined by L4-J (Wave 4 plan §6.3); used
  unchanged. L5-A adds the churned session uuids to the run log.
- **`ot-coldstart/v1`:** `runs[{kernel_cache: "cold"|"warm", engine_started_at, readyz_at, seconds,
  healthz{profile, config_sha256, kernel_tier}, cache_dir_bytes}]`, `median_cold_s`,
  `median_warm_s`, `first_job_s`.
- **`ot-cycles/v1`:** `floor_bytes`, `models[{model, n, after_each_bytes[], final_minus_floor_bytes}]`.
- **`ot-pipeline-audit/v1`:** `submitted`, `live_sessions`, `completed`, `lost[uuid]`,
  `duplicates[{uuid, kind}]`, `failed`, `engine_jobs_delta{outcome}`, `cuda_errors_delta`,
  `engine_restarts`, `checkpoints[{at, drained, gpu_used_bytes, rss_bytes{container}}]`.
- **Scores:** `ot-parity-score/v1` [W0 §3.0], one object per metric key of §14 with `value`, `n`
  and the run directory it came from.

### 13.3 Recording rules

- Every number in a README names its command and run directory.
- A row that did not run is written `deferred: <reason>`, never omitted.
- A gate row with no measurement is `not-measured`, which fails the gate, as `release.sh` does
  with blocking criteria.

### 13.4 Engine metrics the G5 gate reads

`ot_engine_gpu_utilization` · `ot_engine_model_batch_size{model,op}` ·
`ot_engine_model_inference_count_total` · `ot_engine_model_exec_count_total` ·
`ot_engine_model_queue_seconds{model,class}` · `ot_engine_h2d_bytes_total{kind}` ·
`ot_engine_d2h_bytes_total{kind}` · `ot_engine_pcie_copies_total{direction,stage,pinned}` ·
`ot_engine_frontend_cpu_seconds_total` · `ot_engine_audio_seconds_total{family}` ·
`ot_engine_stage_edge_full_seconds_total{edge}` · `ot_engine_decode_first_audio_seconds` ·
`ot_engine_live_chunk_latency_seconds{engine}` · `ot_engine_live_ingress_seconds` ·
`ot_engine_live_sessions{engine}` · `ot_engine_admission_rejections_total{reason}` ·
`ot_engine_jobs_total{outcome}` · `ot_engine_model_loaded{model}` · `ot_engine_vram_bytes{kind}` ·
`ot_engine_cuda_errors_total{sticky}` · the voiceprint match histogram L4-G exports.

---

## 14. G5 exit criteria (numbers)

The values live in `docs/benchmark-corpus/parity_thresholds.json` (the single home). This table is
the intent:

- Keys marked † were re-set at G0 by L0-G (`min(plan value, 0.6 × slowest measured component
  ceiling)`); the plan value is shown.
- "Proposed" rows are added by this plan (deviation 8).
- Everything else comes from [MP §8.2 G5], [MP §6.1] and [MP §3.11].

**Live under mixed load (P2: 32 `nvidia_streaming` sessions + saturating batch; p50 / p95).** These are
L4-J's `live.*` keys with G4's values, checked again on the tuned profile through
`parity_gate.py --live-report`; G5 adds no second set of live keys:

| Key | Criterion |
|---|---|
| `live.transport.ingress_ms` | ≤ 20 / ≤ 50 |
| `live.streaming.chunk_ms` | ≤ 60 / ≤ 150 (server) |
| `live.streaming.first_word_ms` | ≤ 400 / ≤ 700 (end to end on loopback; the LAN case) |
| `live.streaming.eou_final_ms` | ≤ 600 / ≤ 1,200 |
| `live.diar.label_ms` | ≤ 1,000 / ≤ 2,000 |
| `live.diar.relabels_per_speaker_10min` | ≤ 1 |
| `live.vp.lookup_ms@100k` | ≤ 0.2 / ≤ 1.0 |
| `live.vp.identity_ms` | ≤ 1,500 / ≤ 3,000 |
| `live.session.start_warm_ms` | ≤ 50 / ≤ 200 |
| `live.final.wer_delta_pp` | ≤ 2.0 vs batch Parakeet on the same meetings |
| `live.committed_word_changes` / `live.batch.slice_over_cap` | 0 / 0 |
| `live.redecode.<engine>.s<n>.*` | the S6b values, at 8 (`parakeet`) and 4 (`whisper`) sessions under saturating batch (P3) |
| `g5.live.busy_at_capacity` (proposed) | 0 `busy` and 0 disconnects at 32 streams (read from the P2 run log) |

**Batch and fairness:**

| Key | Criterion |
|---|---|
| `g5.mixed.batch_share_of_solo` | ≥ 0.50 (P2 ÷ P0 audio-h per wall-h; same tool, corpus and stack) |
| `g5.batch.solo_rtf_parakeet_en` † | ≥ 250× for every ladder file (B2 definition, `duration_curve`) |
| `g5.batch.aggregate_rt_parakeet` † | ≥ 300× at best stable concurrency (`ti_solo` sweep) |
| `g5.batch.aggregate_whisper_ratio` | ≥ 2.0 × baseline (the G2 row re-held on the tuned profile) |
| `g5.fairness.shortest_conc8_share` | ≥ 0.40 |
| `g5.overlap.clip_p95_ratio` (proposed) | clip p95 with the 4.7 h file + 8 live streams ≤ 2.0 × clips alone |

**Soak (G-7):**

| Key | Criterion |
|---|---|
| `g5.soak.completed_jobs` / `g5.soak.duration_h` | ≥ 1,000 / ≥ 6 h (the duration is proposed) |
| `g5.soak.vram_growth` | ≤ 0.02 (checkpoint method, §12 G-7) |
| `g5.soak.rss_growth` | ≤ 0.05 for each of engine, backend and every celery container |
| `g5.soak.lost` / `duplicates` / `failed` | 0 / 0 / 0 |
| `g5.soak.cuda_errors` / `engine_restarts` (proposed) | 0 / 0 |
| `g5.soak.drained_checkpoints` | every checkpoint drained |

**4 GB tier, cold start, residency, image:**

| Key | Criterion |
|---|---|
| `g5.tier4g.completed` | 100% of the G-8 files |
| `g5.tier4g.engine_peak_mb` | ≤ 4,096 |
| `g5.tier4g.oom` | 0 |
| `g5.tier4g.wer_delta_pp` | ≤ +0.3 vs uncapped Parakeet on the same 4 meetings |
| `g5.coldstart.warm_kernel_s` | ≤ 30 (median of 3; warm model cache) |
| `g5.coldstart.cold_kernel_s` | **report-only** (deviation 7; owner D29) |
| `g5.coldstart.first_job_s` | report-only |
| `g5.cycles.final_minus_floor` | ≤ max(2% of floor, 64 MB) per evictable model after 50 cycles |
| `g5.image.<name>_bytes` | report-only against baseline; R10 warns at > 2× |

**Efficiency (P0 for Parakeet with diarization; P0w for Whisper):**

| Key | Criterion |
|---|---|
| `eff.gpu_util_mean` | ≥ 0.85 (P0) |
| `eff.batch_size_mean.<model>` | ≥ the S14 knee of that model |
| `eff.edge_full_share.<edge>` | ≤ 0.05 for every CPU stage edge (the GPU batchers are the only intended queues) |
| `eff.pageable_copies` | 0 |
| `eff.h2d_mb_per_audio_h.<family>` | ≤ 121 on every path whose device input has landed (D16); the interim value is report-only on the others |
| `eff.d2h_mb_per_audio_h` | ≤ 80 Whisper; ≤ 10 Parakeet + diarization |
| `eff.frontend_cpu_s_per_audio_h` | 0 on device paths |
| `eff.decode_first_audio_s` | ≤ 2.0 for v2 (5 GB, `moov` at the end); ≤ 0.5 for v1 and audio files |

**Accuracy (G-4, tuned profile; the G2 rows):**

| Family | Criterion |
|---|---|
| Whisper | WER ≤ baseline + 0.3 pp; median Δstart ≤ baseline + 10 ms; % within 200 ms ≥ baseline − 1 pp |
| Parakeet | WER ≤ baseline (English); median Δstart ≤ 80 ms; % within 200 ms ≥ 90%; WSER ≤ baseline + 1.0 pp |
| Diarization | DER ≤ baseline + 0.5 pp (collar 0.25) |

**Configuration and hardware:**

- `rtx3080ti-12g` is the profile L5-D tuned and the coordinator committed. `/healthz`'s config
  sha256 during M5-G equals the committed file's effective sha256.
- #713: rows run, or "deferred: GPU 2 busy"; arm64 and Blackwell restated.

**G5 passes when** every gating key passes (`parity_gate.py` exit 0 for `whisper`, `parakeet`,
`diar`, `g5` and `eff`), the soak audit exits 0, and every report-only row is recorded. Only then
does §16 start.

---

## 15. The final comparison table (v0.8.0 vs the v0.7.0 baseline)

- **Generated, not typed.** It is the `parity_gate.py --report` output over all families, with
  every metric pointing at its Wave 0 baseline key, plus `bench collate`'s curve table. A row whose
  baseline has no v0.7.0 equivalent shows `n/a (no v0.7.0 feature)`. L5-G adds prose around it,
  never numbers.
- **Columns:** metric · v0.7.0 (source file#key) · v0.8.0 (source) · ratio or Δ · limit · verdict.
- **Row groups:**
  1. **Batch speed:** solo RTF per ladder file; aggregate audio-h per wall-h at conc 1, 2, 3, 4
     and best (and 8, 16, 32 for v0.8.0); per-file p50/p95 at conc 4; the fairness share; the
     stage split (decode, VAD, ASR, diarization, assemble, finalize).
  2. **Resources:** VRAM floor and peak; host RSS peak and per job; CPU% during P0; image sizes
     per repository.
  3. **Start:** cold start (warm and cold kernel cache, v0.8.0 only) against B6's stack-to-ready;
     first-job latency.
  4. **Accuracy (Tier S):** WER, cpWER, WSER, median and p90 |Δstart|, % within 100/200 ms,
     DER/JER (collar 0 and 0.25), per family, plus Karpathy.
  5. **Efficiency** (v0.8.0 only, with v0.7.0's interim H2D from S12 where measured): H2D/D2H per
     audio hour, pageable copies, GPU utilisation, mean batch sizes.
  6. **Live and soak** (v0.8.0 only).
- The release notes quote this table's group 1 and group 4 headline rows, with a link to the file.

---

## 16. The v0.8.0 release (through `./scripts/release.sh` only)

### 16.1 Entry conditions

1. G0–G4, GE and G5 are green. GN is green, or the D20 fallback is recorded (the bridge ships on
   GPU and GN moves to v0.8.x).
2. Every v0.8.0 plan's lanes are merged (security, search, BYO, test-suite health). The tracker
   shows no running lane.
3. L5-C, L5-G and L5-H are merged. CHANGELOG `[Unreleased]` is complete.
4. **D3's written licence review of the NVIDIA streaming model is done before GA.** If it is
   negative, R9 applies: the model is not offered.
5. The owner's signing key exists (releasing.md, "Release signing key"); cosign is pinned; trivy,
   grype and syft are on `PATH`.
6. A quiet host slot of about one working day.

### 16.2 Where to run

Follow `docs/design/v070_release_runbook.md`:

- **Relocate to the main checkout** on `release/v0.8.0`. The git-ignored files `preflight` needs
  live there; there is no release worktree. Remove this worktree first (`git worktree remove`)
  once everything is committed.
- Push `release/v0.8.0`, because `rehearse` installs from origin.

### 16.3 Sequence

```bash
cd /mnt/nvm/repos/transcribe-app && git switch release/v0.8.0 && git pull --ff-only
scripts/safe-precommit.sh run --all-files && scripts/safe-precommit.sh run --all-files --hook-stage pre-push

# Matrix legs release.sh does not repeat (GPU 2 must be idle for leg 2b's two-card topology; else record it)
scripts/test-matrix.sh pre-release                     # 2a-overlays, 2a-auth, 2b, 2c (engine), 2d, 3-pki

./scripts/release.sh reset 0.8.0
./scripts/release.sh preflight 0.8.0
./scripts/release.sh bump 0.8.0                        # version-bump commit; refreshes the roadmap snapshot
./scripts/release.sh verify 0.8.0
./scripts/release.sh test 0.8.0                        # its own rel-0.8.0 fresh stack; no otfresh-* stack may run
./scripts/release.sh build 0.8.0                       # every declared leg incl. the engine repositories (USE_REMOTE_BUILDER=true for arm64)
./scripts/release.sh scan 0.8.0
./scripts/release.sh rehearse 0.8.0 --yes              # D, fresh install, upgrade (v0.7.0 -> 0.8.0 incl. the voiceprint upgrade), lite
# Each of the following is a separate go from the owner; never chained with run --yes:
./scripts/release.sh tag 0.8.0 --yes                   # cuts release/0.8 from the tag
export COSIGN_KEY=<path>; read -rs COSIGN_PASSWORD && export COSIGN_PASSWORD
./scripts/release.sh publish 0.8.0 --yes
./scripts/release.sh smoke 0.8.0 --yes                 # live stack stopped
./scripts/release.sh promote 0.8.0 --yes
./scripts/release.sh finish 0.8.0 --yes; unset COSIGN_PASSWORD
gh release view v0.8.0 --json assets --jq '.assets[].name'   # release-artifacts.sums + signature present
```

### 16.4 Rules

- **G5 and the tag.**
  - The G5 evidence names commit `C`. Between `C` and `tag`, only the bump commit and
    evidence-neutral paths (CHANGELOG, `docs/**`, `docs-site/**`) may land.
  - `git diff --stat $C..HEAD -- ':!docs' ':!docs-site' ':!CHANGELOG.md'` must list only the
    version files `bump` writes. Otherwise re-run the affected G5 rows (§10) before `tag`.
- **Upgrade rehearsal:** Scenario B upgrades a v0.7.0 install, so it exercises the Wave E
  voiceprint upgrade path on the rehearsal data. Its v0.6.0 feature checks are adapted by L5-H.
- **A red gate** is investigated and goes to one L5-B lane, never just re-run. `--force-<stage>`
  needs the owner and a reason, and is ledgered.
- **Merge to master:**
  - Open the PR `release/v0.8.0` → `master` after `tag`, as a **merge commit**, never squash.
  - **Merge only after `finish`** has passed `signed-install-verified`.
  - Then `git merge-base --is-ancestor v0.8.0 origin/master`.
  - The PR body has one `Closes #N` per line. Verify issue state and milestone after the merge.
- **Close-out:**
  - post L5-G's issue comments;
  - update `docs/design/v080_tracker.md`;
  - tag the wave annotated `v0.8.0-w5` on the merged commit (`git tag -a`; the release tag is
    made by `release.sh`);
  - run the cleanup pass (§27).

---

## 17. Wave 5 light sweep (coordinator, once, after the tooling lanes merge, before M5-T)

```bash
cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/release-v0.8.0
scripts/safe-precommit.sh run --all-files
scripts/safe-precommit.sh run --all-files --hook-stage pre-push
(cd engine && CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/w5 \
  cargo fmt --all -- --check && cargo clippy --workspace --all-targets -- -D warnings \
  && cargo test --workspace --locked && cargo deny check)
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v \
  backend/tests/unit/test_run_benchmark_*.py backend/tests/unit/test_load_*.py \
  backend/tests/unit/test_pipeline_audit.py backend/tests/unit/test_load_scores.py \
  backend/tests/unit/test_parity_gate.py backend/tests/unit/test_opentr_bench_*.py \
  backend/tests/unit/test_opentr_fresh_aux_isolation.py backend/tests/unit/test_release_criteria_wiring.py \
  backend/tests/unit/test_test_matrix_execution.py
python3 scripts/audit-tests.py backend/tests
scripts/test-matrix.sh --list                          # leg table parses; 2c names the engine smoke
```

- Green → M5-T. The full suites run once, in `release.sh test` (§2).
- The tracker records the sweep. The annotated tag `v0.8.0-w5` comes at the end of §16.

---

# Part B: Wave 6 (AWS scale-out, v0.8.x per D11)

## 18. Scope and constraints

- **Goal ([MP §3.10], G6):**
  - the engine runs as a fleet of one-GPU nodes;
  - autoscaling on backlog per instance (the AWS-documented pattern);
  - live sessions behind an ALB;
  - per-GPU profiles for L4, A10G and T4, tuned by the same tuner;
  - cost per audio hour recorded;
  - the T4 run that completes D12's 4 GB-tier proof.
- **Where things live:**
  - **This repo (vendor-neutral):**
    - image legs per kernel family;
    - the multi-node registry and dispatcher, drain, and the model and kernel-cache mirror over
      S3-compatible storage;
    - fleet metrics on Prometheus;
    - tooling host policy;
    - docs.
  - **A separate deployment repo** (new, owner decision D25):
    - IaC, CloudWatch agent configuration, the scaling policies, lifecycle and drain agents;
    - AWS runbooks and AWS-specific scripts (ECR push, corpus upload).
    - Path: `/mnt/nvm/repos/<name>`, created with `git init` per the where-files-live rule.
  - The repo's "CI/CD readiness" contract allows exactly this: a future consumer "shells out to
    `scripts/test-matrix.sh <stage> --json --yes` and reads the exit code".
- **Patch eligibility (releasing.md, "Cutting a patch release").** A v0.8.x patch must be
  revertible by pulling the previous image. So:
  - Wave 6 adds **no Alembic migration and no data fix**;
  - every new setting defaults to today's single-node behaviour.
  - If a lane finds it needs a migration, stop and ask the owner: D31, v0.9.0 or an exception.
- **Measurement data on AWS:**
  - AMI/ICSI (CC BY 4.0, citation in the bucket README) and the synthetic video fixtures rebuilt
    from AMI audio.
  - **Ladder-equivalent files concatenated from AMI meetings** (0.5, 1.0, 2.2, 3.2 and 4.7 h),
    built by L6-C. The local ladder and the Karpathy set never leave this host.

## 19. AWS architecture

```mermaid
flowchart LR
  U[Browser / API clients] -->|HTTPS| ALB[ALB: HTTPS + WebSocket listeners]
  ALB -->|/api, SPA| CT[Control tier: API, frontend, Celery CPU + thin-client workers]
  ALB -->|/v1/live WS, duration stickiness| GN
  CT -->|gRPC + internal secret, private subnets| GN
  subgraph ASG[GPU Auto Scaling group: mixed instances, warm pool]
    GN[ot-engine node 1 GPU, profile auto: l4-24g / a10g-24g / t4-16g]
  end
  CT --- R[(Redis: Celery + engine registry)]
  CT --- PG[(Postgres)]
  CT --- OS[(OpenSearch)]
  GN --- R
  GN -->|range reads, derivative writes| S3[(S3: media)]
  GN -->|boot: weights + kernel cache, sha256-verified| MIR[(S3: model mirror)]
  CW[CloudWatch: agent nvidia_gpu + backlog metric] -->|target tracking + step scaling| ASG
  CT -->|/metrics: backlog audio-s, free live slots| CW
```

### 19.1 Two shapes

- **Measurement shape (M6):** the control tier is the app's own prod compose stack on one CPU EC2
  instance, so every existing tool runs unchanged there (the `psql` helpers address containers).
- **Reference shape (documented in the deployment repo):** RDS, ElastiCache, Amazon OpenSearch
  Service and S3.
- G6 is about the GPU tier, which is identical in both.

### 19.2 GPU node

- Each node runs one `ot-engine` container per GPU (single-GPU instance sizes), launched from a
  GPU-ready AMI that the deployment repo picks after reading the AWS DLAMI/ECS-GPU AMI docs.
- The profile is `gpu.profile = "auto"`, so NVML picks `l4-24g`, `a10g-24g` or `t4-16g`.
- At boot the engine syncs weights and the kernel cache from the mirror and verifies them against
  the D2 manifest. It registers in Redis (`engine:{id}`, TTL heartbeat) with its private address,
  kernel family, profile and config sha256, free audio-seconds, free live slots per engine,
  loaded models and a `draining` flag.

### 19.3 Dispatch

- D8 stays ruled: Celery, plus a dispatcher that picks the engine with capacity and the model
  already loaded, routing by capability (Whisper never goes to a node whose profile lacks it; see D27).
- On `RESOURCE_EXHAUSTED` or `UNAVAILABLE` it retries the next engine with jitter.
- Pull mode is built only if M6 shows the dispatcher limits scale (G6 row).

### 19.4 Live routing (D28)

[MP §3.10] says "the live token names the engine with a free slot", which works on one host. Behind
an ALB the target is chosen by the ALB, so:

- **Option A (recommended):**
  - the API checks fleet capacity in the registry and mints a token that does **not** name a node;
  - the WebSocket lands on any healthy engine through the ALB, which reserves the slot at connect
    and answers `busy` when full, so the client retries;
  - **duration-based stickiness** (`AWSALB` cookie, enabled per target group; requires cross-zone
    load balancing) brings a reconnect back to the same node, where the session state is.
  - An established WebSocket stays on its target for its whole life anyway.
- **Option B:** keep naming the engine. The ALB routes on a query-string or header condition to a
  per-node target group, managed by a controller in the deployment repo. It is heavier, and it
  makes listener rules churn with every scale event.
- L6-B verifies option A against the ALB docs (sticky sessions; WebSocket upgrade; idle timeout
  above the frame cadence; deregistration delay) before building.

### 19.5 Scaling signals

| Signal | Source | Used for |
|---|---|---|
| **Batch backlog per instance** = (queued + in-flight audio-seconds) ÷ InService GPU instances | dispatcher `/metrics` (`ot_dispatch_backlog_audio_seconds`), metric math over the ASG's InService count | **Target tracking.** Target = acceptable latency × per-instance throughput (audio-s per s), the AWS "acceptable backlog per instance" formula with audio-seconds as the message unit. Example: 600 s for bulk × 150 audio-s/s (an L4 at 150×) = 90,000 audio-s per instance. The per-family throughput is M6's measured value |
| **Free live slots** across the fleet | `ot_fleet_free_live_slots{engine}` | **Step scaling:** +1 node when free slots < max(8, 20% of fleet capacity). Live is latency-critical, batch can wait |
| In-flight work on a node | engine `/metrics` (`ot_engine_live_sessions`, in-flight jobs) | **Instance scale-in protection** set or cleared by a node agent. A node with live sessions is never chosen for scale-in |
| Termination | ASG lifecycle hook `autoscaling:EC2_INSTANCE_TERMINATING` | **Drain:** the agent sends SIGTERM through `docker stop` with a long grace period. The engine sets `draining`, `/readyz` → 503, finishes in-flight work within `drain_s`, and the agent sends heartbeats until done, then completes the lifecycle action |
| Oldest job age | dispatcher | an SLO alarm, not a scaling signal |
| GPU utilisation, memory | CloudWatch agent `nvidia_gpu` (`utilization_gpu`, `memory_used`) | dashboards and sanity only. Batching hides headroom, so utilisation is a poor scaling signal |

### 19.6 Capacity and cost levers

- **Warm pool** of stopped, pre-initialised instances (image pulled, weights and kernel cache on
  EBS) to cut scale-out time.
- **Mixed instances policy:**
  - an on-demand base sized for live capacity;
  - Spot above it for batch, with `capacity-optimized` allocation and **Capacity Rebalancing**;
  - Spot interruption → the drain path. Jobs re-dispatch through idempotent submit and Celery
    retry.
- Minimum fleet 1 (live availability). Batch-only deployments may scale to 0 with a warm pool
  (owner choice).

### 19.7 Pages read (cite in L6-B)

- EC2 Auto Scaling "Scaling policy based on Amazon SQS" (backlog per instance; acceptable backlog
  per instance);
- the ECS "Scale … based on an Amazon SQS queue" page (metric math for backlog per task);
- "How lifecycle hooks work in Auto Scaling groups";
- warm pools ("Decrease latency for applications with long boot times");
- ALB "Edit target group attributes" (sticky sessions: duration- and application-based cookies;
  cross-zone requirement);
- CloudWatch agent "Collect NVIDIA GPU metrics" and "Scrape Prometheus metrics on Amazon EC2
  instances";
- the Capacity Rebalancing blog and the Spot interruption notice docs;
- "Amazon EC2 instance type quotas": "Running On-Demand G and VT instances" **defaults to 0 vCPUs**,
  so request it before M6;
- the G6 instance page (g6.xlarge 4 vCPU/16 GiB; g6.2xlarge 8 vCPU/32 GiB; L4 24 GB);
- the accelerated-computing page (**g6f** fractional L4: g6f.large/.xlarge 1/8 GPU with 3 GB,
  g6f.2xlarge 1/4 GPU with 6 GB, hardware-partitioned).

## 20. Cost model

### 20.1 Formula

Cost per audio hour (batch):

```
c_batch = (P_gpu / (T × u)) + (C_ctrl / A)
```

- `P_gpu` = instance $/h (on-demand or Spot);
- `T` = sustained aggregate audio-h per wall-h of one node at best stable concurrency (M6);
- `u` = fleet utilisation the scaling policy achieves (the measured busy share in the scale test);
- `C_ctrl` = control-tier $/h; `A` = audio hours processed per hour at the expected load.

Live:

```
c_live_stream_h = P_gpu / S_live + batch_displacement
```

- `S_live` = streams per node at the §6.1 p95 budgets (M6);
- `batch_displacement` = the batch throughput the live streams take (from the P2-style ratio).

Storage and transfer are listed separately: S3 GB-month of originals and derivatives, PUT/GET
requests, and cross-AZ traffic.

### 20.2 Planning inputs (approximate, us-east-1 Linux on-demand)

**Re-read at M6 time** from the AWS Price List API (`pricing:GetProducts`, read-only) or the EC2
pricing page, and never written into code.

| Instance | $/h (approx.) | GPU | Planning throughput vs 3080 Ti (replaced by M6) | GPU $ per audio h at `u` = 1, if the 3080 Ti sustains 300× |
|---|---|---|---|---|
| g6.xlarge / g6.2xlarge | ~0.80 / ~0.98 | L4 24 GB, 300 GB/s | 0.4–0.6× (memory-bandwidth-bound decode) | ~0.004–0.007 |
| g5.xlarge / g5.2xlarge | ~1.01 / ~1.21 | A10G 24 GB, 600 GB/s | 0.7–0.8× | ~0.004–0.006 |
| g4dn.xlarge / g4dn.2xlarge | ~0.53 / ~0.75 | T4 16 GB, 320 GB/s | 0.3–0.4× (Whisper only with LN-K, D27) | ~0.004–0.008 |

- Spot is typically 50–70% lower: on interruption-tolerant batch it divides the GPU term
  accordingly.
- **xlarge vs 2xlarge:** decode and clustering are CPU work (S8 gives decode × RT per core), so the
  4-vCPU sizes may be CPU-bound below the GPU's capacity. M6 measures both, and the cheaper
  $/audio-h wins.
- **Control tier:**
  - reference shape (RDS small, ElastiCache small, OpenSearch Service 2 small nodes, ALB, NAT, S3):
    roughly $250–450 a month before traffic;
  - measurement shape: one m7i-class instance.
  - Quoted as ranges; the deployment repo computes them from the Price List API.

### 20.3 M6 spend estimate (owner approves before M6, D26)

- About 10 GPU-hours per family (2xlarge: tune about 4 h, curves, accuracy, live, 4 GB):
  ≈ $10 + $12 + $8.
- Scale test with 4 × g6.xlarge for about 3 h ≈ $10.
- Control tier for about 3 days ≈ $20–40; S3 corpus of about 250 GB for 1 month ≈ $6.
- Optional g7e/g6f rows extra.
- **Total ≈ $100–150.**
- An AWS Budgets alarm at the approved amount is part of L6-B.

## 21. Wave 6 lane briefs

| Lane | Repo | Scope | Depends on | Model / effort |
|---|---|---|---|---|
| **L6-A1** | this | image legs per kernel family | G5 | sonnet / medium |
| **L6-A2** | this | multi-node registry, dispatcher, drain, mirror, fleet metrics | G5 | sonnet / high |
| **L6-C** | this | tooling host policy (GPU-0 rule env-driven everywhere) + AMI ladder-equivalents | G5 | sonnet / low |
| **L6-B** | deployment | IaC, agents, scaling policies, runbook | L6-A2 contract (metric names, drain), D25, D26, D28 | opus / high |
| **L6-D** | this + deployment | docs: vendor-neutral scale-out guide and sizing (here); AWS runbook (there) | M6 | sonnet / medium |
| **M6** | — | coordinator AWS measurement session (§22) | L6-A1, A2, B, C merged; release build of 0.8.x | coordinator |
| **L6-E** | this | write-up, G6 checklist, cost table | M6 | opus / high |
| **L6-F** | as found | fix lanes for M6 reds | M6 | sonnet / high |

### L6-A1: image legs per kernel family

- **Read first:**
  - `scripts/notes/docker-build-push.md`, `.claude/skills/docker-build-push/SKILL.md` and
    `./scripts/docker-build-push.sh list-platforms` (the single home of the platform set; #680
    capability tags);
  - the speakrs and scriptrs README feature tables (`cuda-rtx30`, `cuda-rtx40`, …, the portable
    `cuda` PTX feature) and the cudakit tier docs;
  - the L1-G artifact crates (`ot-ptx-sm{75,80,120}` and sm_86 cubins);
  - the NVIDIA CUDA compatibility docs (PTX JIT on newer architectures).
- **Do:**
  - add legs `cuda-rtx40` (sm_89, L4), `cuda-rtx50` (Blackwell, g7e, #274) and `cuda-sm90` (if
    the crates support it);
  - **resolve the sm_75 gap.** [MP §3.10] lists no image family for T4, while `t4-16g` exists.
    Add a `cuda-sm75` leg, or use the portable PTX image if the crates' portable feature runs
    sm_75. It carries native Whisper through LN-K when LN-K has merged, otherwise Parakeet +
    speakrs only (D27);
  - every leg gets the same Dockerfile and a build arg per tier, and is listed in
    `list-platforms`; Trivy and hygiene run in `release.sh scan`.
- **Tests:**
  - `list-platforms` output snapshot (red first);
  - the Dockerfile build-arg table parses;
  - `85-smoke.sh`'s capability probe (L5-H) accepts each leg's `ot-engine --version --json`.
- **Commits:** `build(engine): add per-family CUDA image legs`, `build(engine): add the sm_75 leg
  for T4 nodes`.

### L6-A2: multi-node engine (vendor-neutral)

- **Read first:**
  - [MP §3.10] and [MP §4.1] (internal secret; nothing published);
  - the Wave 4 registry code (L4-A's pick) and L2-F's thin client;
  - the Redis docs on key expiry, plus the `redis-py` client already pinned;
  - the `object_store` docs.rs (S3 `get_opts`, conditional GET);
  - the NVIDIA CUDA environment-variable docs (`CUDA_CACHE_PATH`, `CUDA_CACHE_MAXSIZE`; the JIT
    cache is invalidated by a driver change, so key the mirror by driver version and kernel
    family);
  - L1-C's SIGTERM drain.
- **Do:**
  1. **Registry record v2:** advertise address, family, profile, config sha256, capacity, live
     slots per engine, loaded models, `draining`. The heartbeat TTL comes from config.
  2. **Dispatcher:** capability and capacity routing; retry the next engine; never route to
     `draining`.
  3. **Fleet metrics** on the API's `/metrics`: `ot_dispatch_backlog_audio_seconds{class}`,
     `ot_dispatch_engines{state}`, `ot_fleet_free_live_slots{engine}`, `ot_dispatch_latency_seconds`.
  4. **Drain:** SIGTERM sets `draining` in the registry first, then L1-C's drain. Live sessions
     finish, up to `live.drain_max_s`.
  5. **Mirror:**
     - `models.mirror_url` (S3-compatible) syncs weights at boot, verified against the D2 sha256
       manifest, then runs offline;
     - `kernel_cache.mirror_url` syncs a tarball keyed by `<driver version>/<kernel family>`, and
       uploads a new one after a cold JIT when `kernel_cache.publish = true` (off by default);
     - both are unset by default (single-node behaviour unchanged).
  6. **Live option A** if D28 picks it: the token no longer has to name a node, and the engine
     reserves at connect. Single-host behaviour stays identical.
- **Tests (red first):**
  - the dispatcher skips `draining` and capability-mismatched engines (fake registry);
  - the retry order;
  - the backlog metric arithmetic;
  - a mirror sha256 mismatch refuses to start (fake object store);
  - a kernel-cache key includes the driver version;
  - draining flips the registry before admission stops.
  - Pending M6: a MinIO-backed mirror run.
- **No Alembic migration.**
- **Commits:** one per item, scopes `engine`, `dispatch`, `metrics`.

### L6-C: tooling host policy + AMI ladder

- The GPU-0 refusal is a **policy of this host**, so make it env-driven everywhere with the same
  variable: `OT_FORBIDDEN_GPUS`, default `0`. It is already env-driven in `run_benchmark.py`; make
  `scripts/perf/load/sampler.py` (today `FORBIDDEN_GPUS = frozenset({0})`), the `bench tool` guard
  and `ot-engine-bench` match.
- Tests assert the **default** still refuses GPU 0 (red first for the sampler). On AWS, M6 sets
  `OT_FORBIDDEN_GPUS=` explicitly, because GPU 0 is the only GPU.
- `make_corpora.py --ami-ladder` writes AMI-concatenated ladder equivalents (deterministic list,
  sha256 manifest) and an AMI-audio video fixture set.
- **Commit:** `fix(bench): make the forbidden-GPU policy host configuration`.

### L6-B: deployment repo (separate; opus / high)

- **Location and tool:**
  - `/mnt/nvm/repos/<name>` (D25); `git init` after writing a `.gitignore` that excludes state,
    secrets and `cdk.out`.
  - The IaC tool is owner choice. Recommendation: **AWS CDK in Python**. The team is
    Python-first, the L2 constructs cover ASG, target tracking with metric math, lifecycle hooks,
    warm pools and the ALB, and it synthesises CloudFormation with no state backend. Alternative:
    OpenTofu.
- **Contents:**
  - VPC with private subnets for engines; security groups (gRPC only from the control tier;
    observability only from the CloudWatch agent);
  - the ALB (HTTPS, WebSocket, stickiness per D28, idle timeout, deregistration delay);
  - the GPU ASG: launch template, mixed instances, warm pool, Capacity Rebalancing, the
    target-tracking policy on backlog per instance with metric math over InService, the live-slot
    step policy, the termination lifecycle hook;
  - **the node agent** (drain through `docker stop`, lifecycle heartbeats and completion, scale-in
    protection toggled from engine `/metrics`);
  - the CloudWatch agent config (`nvidia_gpu`, plus a Prometheus scrape of the API's fleet
    metrics);
  - **the backlog metric path:** the agent's Prometheus pipeline if its metrics can back a
    target-tracking policy (verify in the docs), otherwise a small `PutMetricData` publisher, the
    procedure in the SQS scaling doc. Justify the choice;
  - private ECR repositories; S3 buckets (media; mirror) with least-privilege engine role (read
    originals, write derivatives and live prefixes, read the mirror);
  - the reference-shape managed services;
  - the AWS Budgets alarm;
  - the service-quota request text (G and VT vCPUs);
  - scripts: `push-candidate-images.sh` (push the release-built legs by local image ID; record
    digests; compare the config digest with `.release/<v>/legs.tsv`), `pull-candidate-images.sh`
    (for all-in-one nodes) and `upload-corpus.sh`;
  - `RUNBOOK.md` (M6 steps).
- **Checks (no deploy in the lane):** `cdk synth` (or `tofu validate`), `cdk-nag` (or checkov),
  `cfn-lint`, `shellcheck`, unit tests of the agent's drain state machine (fake IMDS, fake
  lifecycle API).

### L6-D: docs

- **This repo:** `docs-site/docs/operations/scale-out.md` (registry, dispatcher, drain, mirror,
  scaling signals in vendor-neutral terms, per-GPU profiles, the sizing table from M6), the
  profile table, and the #713 and #274 restatements.
- **The deployment repo:** the AWS guide and the cost calculator inputs.

## 22. M6: the AWS measurement session (coordinator; every AWS write needs the owner's go)

### Preconditions

- D25–D28 ruled; budget approved (D26); G and VT quota granted.
- L6-B synthesised and reviewed.
- `release.sh build 0.8.x` and `scan` done locally (a candidate commit `C6`, ledger legs recorded).
- The corpus uploaded (`upload-corpus.sh`: AMI/ICSI, the AMI ladder equivalents, the AMI-audio
  video fixtures, the manifests).
- `push-candidate-images.sh` pushed the exact built legs to private ECR, and their config digests
  equal `legs.tsv`.

### Per family (g6.2xlarge, g5.2xlarge, g4dn.2xlarge; then the xlarge size of the winner)

All-in-one node, so the existing tools run unchanged:

1. **Bring-up.** `pull-candidate-images.sh`, then `OT_FORBIDDEN_GPUS= ./opentr.sh start dev
   --fresh m6 --gpu-device 0 --no-bindmount --with-engine-ports` from a checkout at `C6`, with `ENGINE_CUDA_CACHE_DIR`
   empty.
2. **Cold start** (§12 G-2 procedure) cold and warm; plus the boot from the mirror with a
   pre-published kernel cache.
3. **Tune.**
   - `./opentr.sh bench tool tune --gpu 0 -- --profile l4-24g|a10g-24g|t4-16g …` (the T4 runs
     Whisper only if LN-K has merged, D27).
   - Apply the proposed profile through `ENGINE_CONFIG_FILE` for every later step on that family.
4. **Accuracy Tier S** (§12 G-4) through the product path, per family the node runs.
5. **Curves.** `bench phase ti_solo --quick --skip-build` with `OT_FORBIDDEN_GPUS=` and the
   phase's device = 0.
6. **Live capacity.** P1/P2-style runs at 8, 16, 32 and 48 streams; the capacity is the largest
   count that meets §6.1.
7. **T4 only, the D12 4 GB proof:** §12 G-8 with the ballast and `generic-4g`.
8. **Optional rows** (owner choice D30):
   - g6f.2xlarge (a hardware-partitioned 6 GB slice, engine budget 4 GB);
   - g7e for #274 Blackwell, if the region offers it and the quota allows.

### Fleet (reference GPU tier: control node + ASG)

9. **Scale test.**
   - Desired 1, warm pool 2.
   - Inject 100 audio-hours (AMI + ICSI) through `benchmark_parallel.py` on the control node,
     plus 16 live sessions (`ot-live-sim run --mint api --engine nvidia_streaming --sessions 16`
     against the ALB).
   - Record the ASG activity history, alarm times and the backlog curve.
   - Let it drain, and wait for scale-in back to 1.
   - Then `pipeline_audit.py` on the control node.
10. **Live sticky.**
    - Pin 16 sessions on node A (connect while A has the slots).
    - Force a scale-in of node B: set desired −1 with A protected.
    - Expected: 0 disconnects on A, a maximum gap between partials ≤ 1 s, and no protected node
      terminated.
11. **Optional:** Spot interruption through AWS FIS
    (`aws:ec2:send-spot-instance-interruptions`). Expected: no lost jobs.
12. **Cost.**
    - Per-family $/audio-h from steps 5–6 and the Price List.
    - The fleet's measured $/audio-h = Σ(instance-hours from the ASG activity history × price) ÷
      audio hours processed.

### Profiles

The proposed `l4-24g`, `a10g-24g` and `t4-16g` are committed in this repo by the coordinator
(`perf(engine): tune the AWS GPU profiles from M6`). The release is rebuilt at the profile commit
`C6'`. Then:

- **M6-S** (short smoke per family on the rebuilt, ECR-pushed legs): `/healthz` config sha256 under
  `auto` equals the M6-measured effective sha256, and throughput is within ±5% of the M6 value. No
  full re-measurement.
- The release-built bytes are what was smoke-tested.

### Teardown

Destroy every M6 resource through the IaC (`cdk destroy`). Confirm in the billing console that
nothing is left running. Delete the corpus bucket after L6-E, or keep it with the owner's approval.

### Recording

`docs/benchmark-results/v080x/g6/`, with the same layout and schemas as §13, plus
`cost.json` (`ot-cost/v1`: prices with their read date and source, instance-hours, audio hours,
`T`, `u`, $/audio-h on-demand and Spot) and `scale_test.json` (alarm, launch, InService, readyz and
terminate timestamps; backlog series; audit).

## 23. G6 exit criteria (numbers; proposed where [MP §8.2 G6] gives none)

1. **Profiles.** g5 (A10G) and g6 (L4) measured, each on its tuned profile (`a10g-24g`, `l4-24g`)
   with `config check` green. M6-S confirms the shipped `auto` selection reproduces the measured
   effective config.
2. **Accuracy per family on each instance:** the G2 per-family bounds against the v0.7.0 baseline
   (same models and rules as §14 accuracy).
3. **Recorded per family and size:**
   - the throughput curve, best stable concurrency and live capacity;
   - **cost per audio hour** (on-demand and Spot, GPU-only and all-in);
   - cold start (container → `/readyz` with the mirrored kernel cache: proposed **≤ 30 s**;
     warm-pool instance → InService + `/readyz`: proposed **≤ 120 s**; from scratch: recorded).
4. **Backlog autoscaling 1 → N → 1** (the scale test):
   - ≥ 3 InService within 10 min of the backlog alarm with a warm pool (proposed; 15 min without);
   - back to 1 within 30 min of an empty backlog (proposed);
   - **0 lost, 0 duplicates, 0 failed**;
   - every job interrupted by a scale-in completes on another node (reattach or retry evidence in
     the logs).
5. **Live sticky:** 0 disconnects and a maximum partial gap ≤ 1 s on the surviving node during
   another node's scale-in; no node with open sessions is terminated.
6. **D12, the T4 4 GB proof:** G-8 criteria on g4dn (completes, peak ≤ 4,096 MB, 0 OOM, ΔWER
   ≤ +0.3 pp).
7. **Dispatcher:** dispatch latency p95 ≤ 1 s at the scale test's peak. If it is the bottleneck,
   D8's pull mode is opened as an issue, not built in v0.8.x.
8. **Images:** every new leg Trivy-clean in `release.sh scan`, and smoke-tested on its instance
   family (M6-S).

## 24. The Wave 6 release (v0.8.x)

1. **Integration branch.**
   - `release/v0.8.1` cut from `release/0.8` (the branch `70-tag.sh` cut at v0.8.0).
   - Wave 6 lanes branch from it and the coordinator merges them `--no-ff`.
   - The PR `release/v0.8.1` → `release/0.8` is a merge commit.
2. **Wave 6 light sweep** as §17, plus `scripts/test-matrix.sh pre-release` on the 3080 Ti host
   (leg 2b with GPU 2 idle).
3. **Build and measure.**
   - `./scripts/release.sh run 0.8.1 --patch` up to `scan`.
   - `--patch` VERIFIES patch eligibility and refuses a non-patch delta. The compose and
     Dockerfile changes of Wave 6 mean `rehearse` runs in full, which is expected.
   - Then M6, then the profile commit and rebuild (`build`, `scan` again: the ledger records the
     new IDs), then M6-S on the rebuilt legs.
4. **Rehearse, then publish.** `rehearse --yes`, then `tag`, `publish`, `smoke`, `promote` and
   `finish`, each with its own owner go, as in §16.
5. **Back-merge.** Merge `release/0.8` back into `master` by PR (merge commit). This step has no
   gate today (releasing.md), so it is an explicit checklist item.
6. **Deployment repo.** Tag a version that pins the v0.8.1 image **digests**, never `:latest`.

---

## 25. Standards applied in Waves 5 and 6 and how each is checked

| Standard | Where | Check |
|---|---|---|
| Rust gates (fmt, clippy `-D warnings`, doc, test `--locked`, deny; no `unwrap` outside tests) | L5-A, L5-D, L5-F, L6-A1, L6-A2 | engine pre-commit hooks + CI; §17 |
| Python (ruff, mypy, bandit; split by concern; files ~300 lines; Google docstrings) | L5-E1, L5-H, L6-C | `safe-precommit.sh` both tiers |
| Shell | L5-E2, L5-H, L6-B scripts | shellcheck hook; static `test_opentr_*` tests |
| Docker (multi-stage, non-root, slim; the bench binary never in the production target) | L5-E2, L6-A1 | Dockerfile parse test; Trivy and hygiene in `release.sh scan` |
| API and database (thin handlers; bounded; one query per check, no query per row; cursor paging; no OFFSET) | L5-E1 audit tool, L6-A2 dispatcher | call-count tests; review question |
| Configuration (one source per kind: engine TOML for infrastructure knobs, DB settings for user choices; unknown keys rejected) | L5-D, L5-E2 knobs, L6-A2 mirror and registry settings | `config check`; review question "infrastructure or user-facing?" |
| Docs before hand-rolling | every lane | `Docs:` trailers. HdrHistogram, prometheus_client's parser, Locust `constant_pacing`, Triton Model Analyzer's search modes and the AWS scaling patterns instead of custom versions |
| Tests that can fail, red first | every code lane | named red tests; `audit-tests.py` in §17 |
| Gate values in one home | L5-E1, L5-G, L6-E | `parity_thresholds.json` only; `parity_gate.py` is the only gate runner |
| Multi-agent lanes and one sweep per wave | both waves | §2, §17; coordinator-only GPU, stack and AWS runs |
| GPU safety (GPU 0 never on this host; never kill; self-terminating ballast) | M5, L5-A, L6-C | guard tests; runbooks |
| Vendor-clean core | Wave 6 | review question; `rg -i 'aws\|amazon\|ecr\|cloudwatch' engine backend/app scripts` finds only docs and comments |
| Where files live | all | worktrees in `.claude/worktrees/`, cargo targets in `.claude/tmp/cargo-target/`, raw results in the main checkout's git-ignored `benchmark/`, the deployment repo under `/mnt/nvm/repos/`; cleanup pass per lane (§27) |
| Pipeline review at phase exit | end of Wave 5 and of Wave 6 | an opus reviewer checks the test and CI pipeline against §2 (duplicate runs, rebuilds, repeated stack-ups, waits instead of signals) |

---

## 26. Deviations from the master plan, and decisions for the owner

### 26.1 Deviations (each with its reason)

1. **M5 is split into M5-T (tuning) and M5-G (gate).** The tuned profile is an input to the image
   under test. Measurement sessions: 3 → 6 (M0, M0-N, Wave 4's M4, M5-T, M5-G, M6).
2. **New lanes:**
   - Wave 5 adds L5-E1, L5-E2, L5-F (conditional), L5-G and L5-H: 4 → 9 lanes.
   - Wave 6 splits L6-A into A1 and A2, adds L6-C (tooling), L6-D (docs), L6-E (write-up) and L6-F
     (fixes), and turns the master's L6-C (measurement) into the coordinator session M6.
   - Total lanes 65 → 75 (Wave 4's L4-J +1, Wave 5 +5, Wave 6 +4).
3. **L5-A's live half moved to Wave 4.** The Wave 4 plan (L4-J, its DV-2) builds `ot-live-sim`,
   `score_live_latency.py` and the `live.*` keys, because G4 needs them [MP §6.1]. G5 reuses them
   unchanged, and L5-A only adds churn, the ballast, cycles and the load mix (§4).
4. **L5-A is narrowed further.** Batch load for G5 is not in `ot-engine-bench`: it reuses
   `run_benchmark.py`, `benchmark_parallel.py` and the perf pipeline persona (§1), so the batch
   share is measured on the product path. L4-J's engine-level `--batch-load` stays the G4 tool, and
   M4's T15 number stays recorded evidence.
5. **The tuner is `ot-engine-bench tune`** in the bench image, not `ot-engine tune` in the
   production binary.
6. **GPU tools run in the bench image and the live simulator on the host.** Tune, cycles and the
   ballast need the engine image's exact CUDA libraries; `ot-live-sim` needs no GPU and runs as
   M4 runs it. The port publishing of L4-J's `--with-live-bench` is split into
   `--with-engine-ports`, so product-path runs get the ports without `fake_control`.
7. **Cold start with a cold kernel cache is report-only.** [MP §8.2] says "≤ 30 s with a warm model
   cache, measured with and without a warm kernel cache". This plan gates the warm-kernel case and
   records the cold one, which then feeds Wave 6's kernel-cache mirror (D29).
8. **Added G5 rows (proposed):**
   - soak ≥ 6 h with checkpoint-based growth;
   - zero `busy` at 32 streams;
   - zero CUDA errors and engine restarts;
   - the overlap clip ratio;
   - live final WER under load;
   - Tier S on the tuned profile.
9. **Not re-run in G5** (load-insensitive; G4 or G3 evidence stands): profile sync, erasure,
   licence acceptance, the browser check, Tier F.
10. **A shipped `generic-4g` profile** for #511. The [MP §3.11.4] profile table has none, but
    L5-C's docs need one.
11. **IaC lives in a separate deployment repo**, required by the vendor-clean rule
    (`full-test-matrix.md`, "CI/CD readiness"; `backend/CLAUDE.md`).
12. **Live routing on AWS:** option A reserves the slot at connect and uses ALB stickiness for
    reconnects, instead of "the token names the engine" (D28).
13. **sm_75 image gap.**
    - [MP §3.10] has no T4 image family, while `t4-16g` exists.
    - The WN plan resolves the Whisper side: LN-K adds the sm_75 tier (unfused attention), and
      LN-E's bridge retirement now waits for it.
    - The image leg is still missing: L6-A1 adds it.
    - D27 covers the case where LN-K has not landed by Wave 6.
14. **Release pipeline coupling** to torch and diar-native (the `85-smoke.sh` probe, matrix leg 2c,
    the feature checks, Scenario D groups) is assigned to L5-H. No master-plan lane owned it.
15. **D21 inconsistency in [MP §11]:** the ruling bullet says "torch leaves the image entirely",
    while the table row still recommends keeping `torch+cpu`. This plan follows the ruling. G5's
    image row quotes Wave 3's "no torch in any image" test.
16. **[MP §3.9] vs [MP §3.11.1] metric labels** (`pcie_copies_total` without and with `pinned`),
    and no edge-occupancy metric: L5-F.
17. **M5-G measures dev-tagged images built from `Dockerfile.prod` at `C`**, not the
    release-built legs, because the `--fresh` tooling consumes local dev tags.
    - The shipped bytes are covered by `release.sh test`, `rehearse` and `smoke`.
    - Rust builds are not bit-reproducible, so G-1 records the image IDs and `/healthz` build info.
    - Wave 6 does measure the release-built bytes (ECR push by local image ID).
18. **AWS measurement data** never includes the local ladder or the Karpathy set (unknown provenance
    and personal recordings). AMI-concatenated equivalents replace them.
19. **D12 option:** g6f (a hardware-partitioned 3 or 6 GB L4 slice) as a stronger memory-cap proof
    alongside the T4 (D30).

### 26.2 Decisions for the owner

| # | Question | Recommendation |
|---|---|---|
| D25 | Deployment repo name and location; IaC tool | `/mnt/nvm/repos/opentranscribe-deploy-aws` (private); AWS CDK in Python |
| D26 | AWS account, region and the M6 budget | us-east-1 (widest G6/G5/G4dn/g7e availability; check at M6); about $150 with a Budgets alarm; request G and VT vCPU quota (default 0) ≥ 32 |
| D27 | Whisper on T4 (sm_75) if LN-K has not landed by Wave 6 | With LN-K merged, T4 nodes run native Whisper through it. Without it, T4 nodes serve Parakeet + speakrs only, and capability routing sends Whisper to sm_80+ nodes. Keeping a `-ct2` sm_75 flavour is not recommended (LN-E deletes it) |
| D28 | Live routing behind the ALB | Option A (reserve at connect + duration stickiness), verified in L6-B |
| D29 | Is cold-kernel-cache start gated at 30 s? | Report-only in G5; gated in G6 via the mirrored cache (≤ 30 s) |
| D30 | Extra memory-cap proofs | Optional g6f.2xlarge row in M6. The Windows RTX 3050 Ti 4 GB laptop is **not** recommended: the engine's Windows/WSL GPU path is untested and the laptop serves other projects |
| D31 | A Wave 6 change that needs a migration or a data fix | Stop; either v0.9.0 or an owner-recorded exception to the patch rule |
| D11, D12 | Confirm as recommended (W6 = v0.8.x; cap + T4) | Yes; this plan assumes both |

---

## 27. Cleanup (every lane and session)

- **Lanes:** `git worktree remove .claude/worktrees/<lane>`, `git worktree prune`, delete
  `.claude/tmp/cargo-target/<lane>`, and delete the merged branch after
  `git merge-base --is-ancestor`.
- **M5-T and M5-G:**
  - `./opentr.sh stop --fresh v080`, then `fresh-destroy v080` after L5-G has its numbers;
  - remove the `benchmark` symlink in the release worktree;
  - delete `.claude/tmp/m5/` (kernel-cache dirs) and `.claude/tmp/cargo-target/{m5,w5}`;
  - the raw results stay in the main checkout's git-ignored `benchmark/results/v080/`, with a
    committed sha256 manifest.
- **M6:**
  - `cdk destroy` (or the IaC equivalent) of every resource, with a billing check;
  - delete the ECR candidate tags that were not published;
  - delete or keep the corpus bucket per the owner.
- **Close:** `git worktree list` shows only the main checkout, and `git branch` shows no merged
  lane branches. Report the pass in one line in the tracker.
