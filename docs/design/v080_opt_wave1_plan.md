# v0.8.0 optimization, Wave 1: engine foundation, diarization and Embed

- **Date:** 2026-12-05.
- **Parent plan:** `docs/design/v080_optimization_plan.md` (the master plan). Lane IDs, gates and
  decisions are defined there. Its §11 rulings are binding here: D1, D2, D3, D4, D6a, D14, D15,
  D16, D17, D18, D19/D20 and D21, and the D8 ruling of 2026-12-05 (Celery stays the job and
  queueing layer; its tasks become thin clients of the engine; no pull mode in v0.8.0). Wave 1
  is consistent with D8: the backend reaches the engine from its existing Celery tasks, and the
  engine's own queue orders work only inside the engine. Cited as **[MP §n]**. Other inputs: the
  clean-room design
  **[CR §n]**, the reconciliation **[RC §n]**, the hot-path audit **[A §n]**, and the Wave 0 plan
  **[W0 §n]** (`v080_opt_wave0_baseline_and_gates_plan.md`).
- **Status:** executable briefs. A fresh agent needs §0–§2 of this file, its own lane section, and
  the files that section names.
- **What Wave 1 builds.** The first running `ot-engine`:
  - the `engine/` Rust workspace with its gates, CI and image (L1-A);
  - contract v1 and its Python stubs (L1-B);
  - the engine core: jobs, admission, the pipelined stage DAG, metrics, health, auth (L1-C);
  - ingest and the sandboxed audio-only decoder (L1-D);
  - diarization and `Embed` on speakrs 0.8.1, behind the diar-native-compatible routes (L1-E);
  - the backend switch and the compose overlay (L1-F);
  - the kernel toolchain and the first kernel, `cosine_topk` (L1-G);
  - the GPU host layer: NVML, VRAM ledger, pinned staging, and the DevicePcm arena (L1-G2);
  - persisted stage records (L1-H);
  - the upstream PRs to avencera and the fork checker (L1-I, L1-J);
  - the engine TOML config and per-GPU profiles (L1-K).
- **What it does not build.** No ASR (Wave 2), no VRAM eviction (L2-C), no live (Wave 4). The
  v0.7.0 Python pipeline and the diar-native sidecar stay runnable for the whole wave.
- **Exit:** gate **G1** (§19), measured by the coordinator in session **M1** (§18) with the Wave 0
  tooling.
- **Sources read for this plan** (2026-12-05), beyond the design documents: the published crate
  sources of `speakrs 0.8.1`, `scriptrs 0.5.1`, `cudakit 0.3.0`, `cudarc 0.19.10`,
  `tonic-prost-build 0.14.9`, `object_store 0.14.2` and `nvml-wrapper 0.13.0`; diar-native's
  gate files and `docs/API.md`; and the backend files each brief cites. What they changed in the
  design is in §2.6, and every place this plan departs from the master plan is in §21.

## 0. Rules for every Wave 1 lane

1. **Worktree, branch, target dir.**
   `git worktree add .claude/worktrees/<lane> -b v080/<lane>-<slug> release/v0.8.0`.
   Rust builds use `CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/<lane>`
   (git-ignored, inside the repo folder [MP §9]). Remove the worktree and the target dir when the
   lane merges.
   - **Bounded targets (owner rule, 2026-12-05; the disk reached 93%).** Build with
     `CARGO_INCREMENTAL=0`. `engine/Cargo.toml` keeps `[profile.dev]` small for every lane and
     CI: `debug = "line-tables-only"` (file and line backtraces only), `incremental = false`,
     and `[profile.dev.package."*"] debug = false` for dependencies; `test` inherits `dev`
     (Cargo profiles reference, https://doc.rust-lang.org/cargo/reference/profiles.html). Do
     not widen them in a lane; a debugging session sets `CARGO_PROFILE_DEV_DEBUG=full` in its
     own shell instead.
   - **Cleaning.** At lane end, record the peak with
     `du -sh .claude/tmp/cargo-target/<lane>`, run
     `cargo clean --target-dir /mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/<lane>`
     from `engine/`, and put the size in the report. The coordinator runs the same `cargo clean`
     for every merged or abandoned lane's dir when it merges, and checks
     `du -sh .claude/tmp/cargo-target/*` before each sweep. `cargo-sweep` is not used: its
     README marks it unmaintained.
   - **Upstream crates.** An avencera crate is cloned at `/mnt/nvm/repos/<crate>` and changed
     on a local branch there. No PR and no push until our end-to-end build passes.
2. **Light checks only.** Unit, property and contract tests for the touched code, with each new
   test **watched failing first**; hooks on touched files through
   `scripts/safe-precommit.sh run --files <paths>`. **No stack, GPU, compose, container,
   integration or e2e run in a lane.** Work that needs them is listed as "pending wave" (the
   sweep, §17) or "pending M1" (the measurement session, §18).
3. **Docs before code.** Each brief lists what to read. Read the docs for the **pinned version**
   of every crate you touch and cite the pages in a `Docs:` commit trailer. Where a brief
   recommends a crate, confirm it from the docs, and justify in the commit body if you pick
   another. Never hand-roll what the crate already does.
4. **Commits.** One commit per concern, conventional, ONE scope (`engine`, `kernels`, `ci`,
   `compose`, `backend`, `timing`, `upstream`, `docs`). Never `--no-verify`.
5. **GPU rules (root `CLAUDE.md`).** GPU 0 is never named, reserved or probed. Nothing kills a
   process. GPU 2 is used only by the coordinator, and only when idle.
6. **Rust rules** (`~/.claude/rules/rust.md`, [MP §13]).
   - Gates: `cargo fmt --all -- --check`; `cargo clippy --workspace --all-targets -- -D warnings`;
     `cargo doc` with warnings denied; `cargo test --workspace --locked`; `cargo deny check`.
   - No `unwrap`/`expect` outside tests; `thiserror` enums in libraries; no `panic!` on a request
     path; a lint is silenced only with `#[expect(lint, reason = "…")]`.
   - `#![forbid(unsafe_code)]` in every crate except `ot-engine-gpu`, `ot-demux` and the
     `sandbox` module of `ot-engine-audio` (they need CUDA, libav and `prctl`/seccomp FFI). Each
     `unsafe` block there has a `// SAFETY:` comment and sits behind a safe API.
   - Every channel, queue and task is bounded. Every network call has a timeout. Blocking work
     runs on a blocking pool. tokio runs only I/O and timers [MP §3.3].
7. **Dependencies.** Exact versions (`=x.y.z`) in `engine/Cargo.toml` `[workspace.dependencies]`;
   member crates use `workspace = true`. `Cargo.lock` is committed. If your branch conflicts on
   `Cargo.lock`, take the integration branch's file and run `cargo check --workspace` once
   without `--locked`: Cargo keeps every locked version and adds only what is missing. Then run
   `cargo deny check`.
8. **Licences (D18).** `engine/kernels/`, `engine/upstream/` and the generated `ot-ptx-*` crates
   are **Apache-2.0**. Everything else under `engine/` is **AGPL-3.0-or-later**. Each
   `Cargo.toml` states its `license`. Ported code keeps its NOTICE.
9. **Models and fixtures.**
   - Tests that need model files are `#[ignore]` and read the directory from
     `OT_ENGINE_TEST_MODELS`. The sweep runs them with `--include-ignored`; a guard test fails if
     the variable is set and a required file is missing, so a skip is never silent.
   - Datasets, the ladder and the Karpathy set: as [W0 §0.6]. Read-only, never copied into a
     worktree, never committed.
   - No weights are committed. Hashes of model files are locked by the coordinator before the
     sweep (§8.4, §16).
10. **Read M0's numbers, do not guess them.** Wave 1 starts at G0. Each brief names the row of
    `docs/benchmark-results/v080/go-no-go.md` it depends on (§2.2). Use that value. If the row is
    missing, stop and report it; do not take a number from this plan in its place.
11. **Everything measurable.** Each brief ends with **the metric the lane moves and how it is
    measured**. The lane exports that metric (names fixed in §2.5), and M1 reads it. A lane whose
    metric is not exported does not merge.
12. **Where outputs go.** Scratch only in `<worktree>/.claude/tmp/`, deleted at lane end.
    Committed measurement summaries go under `docs/benchmark-results/v080/wave1/` (written by
    the coordinator in M1, not by lanes).
13. **Close with a cleanup pass** and report it in one line: worktree, target dir, scratch,
    upstream clones, background shells.

## 1. Lane overview and order

| Lane | Scope in one line | Can start | Merges after | Blocks | Model / effort |
|---|---|---|---|---|---|
| L1-A | `engine/` workspace, gates, CI, image, licences | now | — | every Rust lane | sonnet / medium |
| L1-K | engine TOML config, profiles, `config check` | now (structs fixed in §2.4) | L1-A | L1-C, L1-E, L1-F | sonnet / medium |
| L1-B | contract v1: proto, stubs, Python mapping | now | L1-A | L1-C, L1-H | opus / high |
| L1-C | engine core: jobs, admission, stage DAG, metrics, health, auth | now (interfaces fixed in §2.3) | L1-K, L1-B | L1-D, L1-E, L1-G2 | **opus / high** (§21 V18) |
| L1-D | ingest, sandboxed decoder, `PcmSpool`, waveform | parent side now; child design at G0 (S8, S13) | L1-C | L1-E | sonnet / high |
| L1-G2 | part **a**: NVML, VRAM ledger, pinned staging. Part **b**: DevicePcm arena (held) | part a now; part b at G0 (S12) | a: L1-C. b: with its first consumer | a: L1-E, L1-G | opus / high |
| L1-G | kernel toolchain, `cosine_topk` | now | L1-A, L1-G2a | L4-G (Wave 4) | opus / high |
| L1-E | speakrs diarization, `Embed`, compat routes, diarization-only jobs | fakes now; model code at G0 (S1, S4, S4b) | L1-C, L1-D, L1-G2a | L1-F, Wave E | sonnet / high |
| L1-F | compose overlay, `--with-engine`, provisioning, backend switch | at L1-E's first commit | L1-E | G1 | sonnet / medium |
| L1-H | #1171 persisted stage records, `bench parity` | now | L1-B (and the Alembic queue) | — | sonnet / medium |
| L1-I | upstream PRs and proposals | **item 1 now, before G0** (S7 needs its branch) | — (docs and patches) | L1-J, L2-A, L2-M | opus / high |
| L1-J | fork ledger and the pin checker | now | L1-A, L1-I item 1 | L2-A | sonnet / medium |
| **M1** | coordinator measurement session | all merged, sweep green | — | G1 | coordinator |

```mermaid
flowchart LR
  A["L1-A workspace + gates"] --> K["L1-K config"]
  A --> B["L1-B contract"]
  A --> J["L1-J fork checker"]
  I["L1-I upstream PRs"] --> J
  K --> C["L1-C core"]
  B --> C
  B --> H["L1-H stage records"]
  C --> D["L1-D ingest + decoder"]
  C --> G2a["L1-G2a NVML, ledger, pinned pool"]
  G2a --> G["L1-G kernels + cosine_topk"]
  A --> G
  D --> E["L1-E diarization + Embed"]
  G2a --> E
  E --> F["L1-F backend switch"]
  F --> SW["sweep (§17)"]
  G --> SW
  H --> SW
  J --> SW
  SW --> M1["M1 (§18)"] --> G1["Gate G1 (§19)"]
  G2b["L1-G2b DevicePcm (held)"] -.->|"merges with its first consumer"| W2["Wave 2 / WN"]
```

- **Coding is parallel, merging is serial.** §2 fixes the interfaces between lanes so that L1-B,
  L1-C, L1-D, L1-E, L1-G2 and L1-K can code at the same time against fakes. The coordinator
  merges in the order of §16.
- **What waits for G0.** L1-D's child (design (a) or (b) from S13, isolation cost from S8),
  L1-E's model code (S1, S4, S4b), L1-G2b (S12). Everything else starts at once.
- **Shared files inside the wave.** `engine/Cargo.toml` and `Cargo.lock` (rule 7);
  `engine/crates/ot-engine-server/src/main.rs` and `routes.rs` (L1-C creates them; L1-E and L1-K
  each add one registration line); `opentr.sh` (L1-F and L1-H: L1-F merges first);
  `.pre-commit-config.yaml` (L1-A, then L1-B's drift hook).

---

## 2. Interfaces fixed here (so lanes run in parallel)

### 2.1 Workspace and crate map

L1-A creates every crate below as a documented, empty library, so no later lane creates a crate
and two lanes never race on the member list.

```text
engine/
  Cargo.toml  Cargo.lock  rust-toolchain.toml  rustfmt.toml  clippy.toml  deny.toml  about.toml
  proto/ot_engine/v1/engine.proto          contract (L1-B)
  config/defaults.toml  config/profiles/*.toml                              (L1-K)
  models/manifest.toml                     pinned model revisions and sha256 (L1-F; hashes in M1)
  crates/
    ot-engine-proto     generated tonic/prost types; no logic                (L1-B)
    ot-engine-config    TOML schema, layered loading, validation; pure       (L1-K)
    ot-engine-core      jobs, admission, class queue, stage DAG, cancel,
                        metrics registry, transfer meter, readiness; no GPU  (L1-C)
    ot-engine-audio     sources, range cache, decoder supervision, sandbox,
                        PcmSpool, waveform peaks                             (L1-D)
    ot-demux            decoder child binary; built only where libav exists  (L1-D, design (a))
    ot-engine-gpu       NVML, VRAM ledger, pinned pool, runtime, top-k,
                        DevicePcm                                            (L1-G2, L1-G)
    ot-engine-diar      speakrs adapter: runner, Embed, result mapping       (L1-E)
    ot-engine-vad       Silero scan over PCM blocks -> speech probabilities
                        and regions (CPU)                                    (W2 L2-0)
    ot-engine-asr       ASR traits, types, options, model descriptors,
                        calibration, word validation; the backends           (W2 L2-0; L2-A, L2-B, L2-K)
    ot-engine-assemble  post-processing port                                 (W2 L2-D)
    ot-engine-align     word timing by wav2vec2 CTC forced alignment: chunks, targets,
                        the torchaudio Viterbi port, the aligner over ot-encoder
                        (docs/design/v080_alignment_flag_plan.md)            (RF-AL)
    ot-engine-live      live sessions: /v1/live protocol and schema, live token,
                        sequence slots, PCM ring, session loop, the seams the
                        live ASR, diarization, voiceprint and archive parts
                        plug into (docs/design/v080_opt_wave4_plan.md §3.7)  (W4 L4-A)
    ot-engine-server    binary `ot-engine`: tonic services, axum routes,
                        auth, health, CLI                                    (L1-C; L1-E, L1-K add)
    ot-ptx-sm75 / -sm80 / -sm120   generated kernel artifact crates          (L1-G)
    ot-whisper          native Whisper runtime; depends on no engine crate (WN-10;
                        docs/design/v080_opt_wn_native_whisper_plan.md)    (LN-A, LN-C*)
    ot-whisper-bench    its kernel, stage and pipeline leg binary            (WN LN-A, LN-C1)
    ot-whisper-ptx-sm75 / -sm80   generated Whisper kernel artifact crates   (WN LN-B1, WN-11)
    ot-nn               shared encoder kernels: nn areas + reused Whisper areas,
                        launchers, references, kernel parity, `ot-nn-bench`  (RF-K0; full-pipeline
                        plan docs/design/v080_rust_full_pipeline_plan.md section 3.3)
    ot-nn-ptx-sm75 / -sm80   generated nn kernel artifact crates             (RF-K0)
    ot-encoder          native encoder runtime (BERT family first): export, weights, FP32
                        host reference, heads, backend trait, the device pass as a
                        program, its host emulation and the CUDA backend on ot-nn's
                        kernels (graphs per batch class and length bucket, one shared
                        arena); no engine crate
                        (docs/design/v080_rust_full_pipeline_plan.md §3.3)      (RF-E1; RF-E2..E6)
    ot-encoder-bench    its export, reference, stages and run binary            (RF-E1, RF-E2)
    ot-cpu              CPU compute layer: f32 GEMM (matrixmultiply through ndarray) and the
                        thread pool sized by the [cpu] budget; knows no model; CUDA-banned
                        (full-pipeline plan RF-E6, FD-3)                          (RF-E6)
    ot-engine-bench     the load harness: paced simulated /v1/live streams, the run log,
                        scripted fake servers (live and batch); the load generator
                        (`load`: batch over gRPC plus live, seeded, latency report);
                        the profile tuner (`tune`) and its cell runner (`cell`);
                        depends only on ot-engine-config and ot-engine-proto    (L4-J, L5-A, L5-D)
    ot-spacy-nn         spaCy en_core_web_sm thinc layers, tagger, parser and NER
                        transition systems on the CPU; no internal deps, no CUDA (RF-S2)
    ot-spacy            spaCy en_core_web_sm 3.8.0 on the CPU: package reader, string ids,
                        lexeme attributes, tokenizer; no internal deps, CUDA-banned
                        (docs/design/v080_rust_full_pipeline_plan.md §3.3, §4)   (RF-S1, RF-S3)
    ot-pii              Presidio-compatible PII pattern recognizers on the CPU: validators,
                        phone matcher, email suffix check, context enhancer, dedup; depends on
                        ot-spacy only, CUDA-banned (full-pipeline plan §3.1 row 9) (RF-P1, RF-P2)
    ot-engine-text      the Text service glue: bounds, roles, class-queue admission,
                        tokenizers, backend traits; the encoders, spaCy and Presidio
                        ports behind them (docs/design/v080_rust_full_pipeline_plan.md
                        §3.3, §3.4)                                      (RF-T1, RF-T2)
    ot-engine-playback  on-demand HLS playback: sessions, fMP4 segmenter, VOD playlist,
                        bounded segment cache; jobs on ot-engine-audio's ffmpeg runner;
                        depends on ot-engine-audio (docs/design/v080_media_playback_plan.md §3) (PB-E)
  kernels/              standalone workspace, pinned nightly, Apache-2.0     (L1-G)
  xtask/                kernels build/check, proto gen, upstream check, licences
  upstream/             UPSTREAM_PRS.md, pins.toml, patches/<crate>/NNNN-*.patch (L1-I, L1-J)
  fuzz/                 cargo-fuzz targets, outside the workspace (CI and coordinator only)
  docker/Dockerfile  docker/Dockerfile.kernel-builder                        (L1-A, L1-G)
```

**Layering** (a workspace test in L1-A fails on a violation; it reads `cargo metadata`):

- `ot-engine-config` and `ot-engine-proto` depend on no internal crate.
- `ot-engine-core` depends on `ot-engine-config` only. It has no tonic, axum or CUDA types.
- `ot-engine-audio`, `ot-engine-gpu` and `ot-engine-diar` depend on `ot-engine-core`.
  `ot-engine-gpu` also depends on `ot-engine-config` (Wave 2 L2-C: the governor, registry and
  batchers read their `[registry]` and `[models.*]` tables through it; `tests/layering.rs`
  holds the edge).
  `ot-engine-diar` also depends on `ot-engine-audio` (for `PcmSpool`), `ot-engine-gpu` (for
  the ledger) and, behind its `gender` feature, `ot-encoder` (the wav2vec2 gender model).
- `ot-engine-vad` depends on `ot-engine-core` and `ot-engine-audio` (for `PcmRead`).
  `ot-engine-asr` depends on those two, on `ot-engine-vad` (its planners read `VadFrames`) and on
  `ot-engine-gpu` (leases, and the model runner and batcher the native Whisper backend runs on),
  and, behind its `native` feature, on `ot-whisper` (the engine adapter, LN-D).
  `ot-engine-assemble` depends on no internal crate (Wave 2 plan §2.2).
  `ot-engine-align` depends on `ot-encoder` only (the CTC model's host and CUDA paths; RF-AL).
- `ot-engine-live` depends on `ot-engine-core` (the live metric families), on `ot-engine-asr`
  (the `AsrBackend` trait the re-decode adapters submit live windows through; no backend
  feature), on `ot-engine-audio` (`PcmRead`), on `ot-engine-vad` (the shared endpointer), on
  `ot-diart` (online clustering, pure) and on `ot-engine-assemble` (the batch overlap rule that
  gives a live word its speaker) only: the server turns `[live]` into its settings, and the
  engine → API `LiveControl` calls are a trait there, implemented over the generated client in
  `ot-engine-server` (Wave 4 plan §4.3). `tests/layering.rs` (`LIVE_DEPS`) holds the edges.
- Only `ot-engine-server` depends on `ot-engine-proto` and wires concrete types together.
- `ot-whisper` depends on no internal crate except its own kernel artifact crates
  `ot-whisper-ptx-sm75|sm80`; the engine adapter lives in `ot-engine-asr` (WN-10, WN-11).
  `ot-whisper-bench` depends on `ot-whisper` and on `ot-engine-asr` (the shared Whisper word
  module, LN-C4); no engine crate depends on the bench.
- `ot-nn` depends on `ot-whisper` (the reused Whisper kernel areas, the parity metric and the
  reference primitives) and its own kernel artifact crates `ot-nn-ptx-sm75|sm80` only.
- `ot-encoder` depends on `ot-whisper` (its `st` mapping, `parity` metrics and
  `reference::ops`; plan RF-E1) and `ot-nn` (the kernels it runs on and their host references;
  RF-E2 for the BERT family, RF-E5 for wav2vec2) and `ot-cpu` (the CPU backend, RF-E6) only;
  `ot-encoder-bench` depends on `ot-encoder`.
- `ot-cpu` depends on no internal crate and names no CUDA crate (`CUDA_BANNED_CRATES`);
  the CPU backends run on it (RF-E6 for `ot-encoder`, and the CPU Whisper path).
- `ot-spacy-nn` depends on no internal crate and names no CUDA crate (cudarc, cudakit): the spaCy
  models run on the CPU (v0.8.0 full Rust pipeline plan, sections 3.1 and 3.3).
- `ot-spacy` depends on no internal crate (it gains `ot-spacy-nn` in RF-S3) and on no CUDA crate
  (`tests/layering.rs` `CUDA_BANNED_CRATES`).
- `ot-pii` depends on `ot-spacy` only (CPython's Unicode predicates and `str.lower`; RF-P2 adds
  its lemmas) and on no CUDA crate (`CUDA_BANNED_CRATES`).
- `ot-engine-text` depends on `ot-engine-core` and `ot-engine-config`, and (RF-T2) on
  `ot-engine-gpu`, `ot-encoder`, `ot-spacy` and `ot-pii`; it is not CUDA-banned.

**Cargo features of `ot-engine-server`** (forwarded to the member crates):

| Feature | Enables | Image |
|---|---|---|
| `cpu` | speakrs `cpu` | every image; the only backend of the lite image |
| `cuda-rtx30` | speakrs `cuda-rtx30` (driver-only, exact sm_86 cubins) | the default GPU image |
| `cuda` | speakrs `cuda` (every tier, cuDNN/cuBLAS fallback) | the portable GPU image |
| `kernels` | our `ot-ptx-*` artifact crates and `ot-engine-gpu::topk` | on once L1-G's artifacts are committed |
| `gender` | the ORT-CPU gender classifier (D9) | GPU images; off for lite |

Ports [MP §3.1]: HTTP `:8710`, gRPC `:8711`. Neither is published on the host.

### 2.2 M0 outputs that Wave 1 reads

All from `docs/benchmark-results/v080/` (L0-G). "Default if the row says 'deferred'" is the only
case where a lane may proceed without the number.

| Input | From | Read by | Used for | If deferred |
|---|---|---|---|---|
| speakrs RT factor, VRAM floor and peak, tune file `spikes/S1-tune-3080ti.json` | S1 | L1-E, L1-K, G1 | the lease sizes in the profile; the G1 VRAM bound; `SPEAKRS_CUDA_TUNE_FILE` | block L1-E's model commit |
| gain of `--batch-files 4` over single files | S1 | L1-E | `diar.max_files_per_unit` (1, or 2–4) | 1 |
| embedding math mode (fp32 or tf32) | S4 | L1-E, L1-K | `models.speakrs-community1.embedding_math` | tf32 (speakrs' default) |
| window rule (tile-to-10 s or native length), GE value | S4b | L1-E | `embed.window_rule`; the quality value | tile-to-10 s (today's #571 rule) |
| the 134-window list and the reference vectors | S4 | M1 row E3 | the G1 Embed check | block G1 |
| one context for cudakit crates; stream-priority finding | S5 | L1-G2 | one process per card; whether L1-G2b needs CUDA IPC | one process |
| decode ceiling, isolation overhead | S8 | L1-D | `decode.concurrency`; the rlimit scaling | cores / 2 |
| design (a) `ot-demux` or (b) CLI spool; first-audio values | S13, DR-4 | L1-D | the child | block L1-D's child commit |
| H2D/D2H bytes per audio hour, pinned vs pageable GB/s, CPU front-end cost | S12 | L1-G2, L1-I, L1-K | `eff.*` budgets; the evidence in the D16 PRs | — |
| knees for speakrs segmentation and embedding | S14 | L1-E, L1-K | read with §21 V5: the embedding knee is 1 on CUDA today | file units of 1 |
| scriptrs cache finding, with and without the patch | S2, S7 | L1-I item 1, L1-J | the evidence in PR U1 | — |
| provisional `rtx3080ti-12g` table | L0-G item 3a | L1-K | profile values | — |
| baseline rows B1–B6, `baseline/scores_tierS.json` | M0 | M1, G1 | every comparison | block G1 |
| `scripts/parity_gate.py`, `score_diar_parity.py`, `export_hypotheses.py`, `parity_thresholds.json` | L0-B, L0-C | L1-H, M1 | the gate | block G1 |
| GPU-0 refusal guard, bench provenance assertion | L0-A | L1-F | the engine joins both | — |

### 2.3 Core types (owned by L1-C in `ot-engine-core`; other lanes code against these)

```rust
/// Admission order, highest first [MP §3.5]. `Live` is never a job priority.
pub enum Class { Live, Interactive, Bulk, Backfill }

/// Opaque round-robin key inside a class (an HMAC of the owner; the engine never interprets it).
pub struct FairnessKey(pub [u8; 16]);

pub struct JobId(pub uuid::Uuid);                    // = the Celery task id
pub struct AudioSeconds(pub f64);

/// Everything a stage needs about its job. Cheap to clone.
pub struct JobCtx {
    pub id: JobId,
    pub file_ref: uuid::Uuid,                        // logs only
    pub class: Class,
    pub fairness: FairnessKey,
    pub cancel: tokio_util::sync::CancellationToken,
    pub deadline: std::time::Instant,
    pub progress: ProgressTx,                        // rate-limited, lossy (keeps the latest)
    pub meter: std::sync::Arc<JobMeter>,             // stage timings + transfer totals of this job
}

/// A bounded queue with the engine's ordering. One implementation, used by the job queue and by
/// every batcher (L1-E now; L2-C, L4-B later).
/// Pop order: class priority; then the backfill minimum share; then round-robin over
/// `FairnessKey`; then FIFO.
pub struct ClassQueue<T> { /* … */ }
impl<T> ClassQueue<T> {
    pub fn new(cfg: &QueueConfig) -> Self;
    pub fn try_push(&self, class: Class, key: FairnessKey, cost: AudioSeconds, item: T)
        -> Result<(), QueueFull<T>>;
    pub async fn pop(&self) -> Queued<T>;            // cancel-safe
    pub fn try_pop_where(&self, pred: impl Fn(&Queued<T>) -> bool) -> Option<Queued<T>>;
    pub fn depth(&self, class: Class) -> usize;
}

pub struct Admission { /* … */ }
impl Admission {
    pub fn try_admit(&self, spec: &JobSpec) -> Result<Permit, Rejection>;
    /// Replace the declared duration with the decoded one.
    pub fn correct(&self, permit: &Permit, actual: AudioSeconds);
    pub fn snapshot(&self) -> AdmissionSnapshot;
}
pub struct Rejection { pub reason: RejectReason, pub retry_after: std::time::Duration }
pub enum RejectReason { QueueFull, AudioBudget, DeviceBytes, NotReady, Draining }
/// Dropping a `Permit` releases the budget. `Permit::defer_release(until)` hands the release to
/// a GPU unit that cannot be interrupted (§7.5).
pub struct Permit { /* … */ }

/// One step of the pipeline. Stages are connected by bounded channels; a full channel blocks
/// the stage before it [MP §3.11.3].
pub trait Stage: Send + Sync + 'static {
    type In: Send + 'static;
    type Out: Send + 'static;
    fn name(&self) -> StageName;                     // fixed enum: queue, fetch, decode, vad, asr,
                                                     // diarization, embed, assemble, redact
    fn run(&self, ctx: &JobCtx, input: Self::In)
        -> impl std::future::Future<Output = Result<Self::Out, StageError>> + Send;
}

/// Engine-wide errors map one-to-one onto gRPC status codes [MP §4.3].
pub enum EngineError {
    ResourceExhausted { reason: RejectReason, retry_after: std::time::Duration },
    Unavailable(String),          // draining, CUDA fault: infrastructure requeue
    InvalidArgument(UserMessage), // bad request or undecodable media: file ERROR
    FailedPrecondition(String),   // contract or model revision mismatch
    DeadlineExceeded,
    Cancelled,
    Internal(String),
}
```

`ot-engine-gpu` (L1-G2a) exposes the VRAM ledger that L2-C later replaces with the evicting
governor, behind the same trait:

```rust
pub trait Governor: Send + Sync {
    fn lease_weights(&self, model: &ModelId, bytes: u64, residency: Residency) -> Result<Lease, VramError>;
    fn lease_workspace(&self, model: &ModelId, bytes: u64) -> Result<Lease, VramError>;
    fn snapshot(&self) -> VramSnapshot;   // budget, leased by kind, NVML used, held by others
}
pub struct Lease { /* released on drop */ }
```

`ot-engine-audio` (L1-D) exposes the host PCM store that L1-E reads:

```rust
pub enum PcmFormat { S16, F32 }
pub struct PcmSpool { /* one file under scratch, mode 0600, unlinked on drop */ }
impl PcmSpool {
    pub fn format(&self) -> PcmFormat;
    pub fn len_samples(&self) -> u64;
    pub fn duration(&self) -> AudioSeconds;
    pub fn read_f32(&self, range: std::ops::Range<u64>, out: &mut [f32]) -> std::io::Result<()>;
    pub fn read_s16(&self, range: std::ops::Range<u64>, out: &mut [i16]) -> std::io::Result<()>;
    /// Zero-copy view of the whole recording. `Err` unless `format() == F32`.
    pub fn map_f32(&self) -> std::io::Result<F32Map>;   // derefs to &[f32]; file-backed
}
```

### 2.4 Config skeleton (owned by L1-K in `ot-engine-config`)

A key lands together with the code that reads it (§21 V13). Wave 1 sections:

```toml
[gpu]
profile = "auto"                # auto | <profile name>
vram_budget_mb = 11200
headroom_mb = 1000
reserved_external_mb = 0        # what another process holds on this card (the Python GPU worker in Waves 1-2)
pcm_arena_mb = 0                # DevicePcm; 0 until L1-G2b merges
kernel_tier = "sm86"

[admission]
max_audio_seconds_in_flight = 72000
max_queue_size = 256
unknown_duration_s = 3600       # charged until the decoder reports the real duration
backfill_min_share = 0.05
load_wait_s = 30

[pipeline.edges]                # capacity of each DAG edge, in items
fetch_decode = 4
decode_diar = 2
diar_post = 4

[decode]
concurrency = 6
read_ahead_mib = 8
read_chunk_mib = 4
first_audio_timeout_s = 30
min_rt_factor = 20.0            # RLIMIT_CPU = max(30 s, duration / min_rt_factor)
address_space_mib = 1024
allowed_hosts = []              # presigned-URL hosts; empty = refuse URLs

[scratch]
root = "/scratch/opentranscribe"        # read-only handoff from the Python workers
spool_dir = "/var/lib/ot-engine/spool"
spool_max_bytes = 8589934592

[server]
http_bind = "0.0.0.0:8710"
grpc_bind = "0.0.0.0:8711"
max_message_bytes = 16777216
result_chunk_bytes = 4194304
result_ttl_s = 600
result_cache_max = 512

[auth]
internal_secret_file = "/run/secrets/ot_engine_internal_secret"
compat_routes_require_secret = true

[shutdown]
drain_s = 25                    # below compose stop_grace_period

[observability]
nvml_sample_ms = 1000
log_format = "json"

[models.speakrs-community1]
residency = "pinned"
dir = "/models/engine/speakrs"
mode = "cuda"                   # cuda | cuda-fast | cpu
segmentation_math = "fp32"
embedding_math = "tf32"         # S4
graphs = true
tune_file = "/models/engine/tune/speakrs.json"
vram = { weights_mb = 40, workspace_mb = 1000 }   # S1; summed by the budget check
[models.speakrs-community1.diar]
max_files_per_unit = 1          # S1
max_queue_delay_us = 2000
queue_size = 64
[models.speakrs-community1.embed]
window_rule = "tile_to_10s"     # tile_to_10s | native_length (S4b)
max_windows_per_unit = 32
max_windows_per_request = 512
max_queue_delay_us = 2000
queue_size = 256
```

`[live]`, the ASR model tables and their batching keys are added by the lanes that read them
(L2-A, L2-B, L2-C, L4-A).

### 2.5 Metric names (owned by L1-C; label sets are Rust enums, never free strings)

| Metric | Type | Labels | Written by |
|---|---|---|---|
| `ot_engine_jobs_total` | counter | `outcome` | L1-C |
| `ot_engine_stage_seconds` | histogram | `stage` | L1-C (the DAG) |
| `ot_engine_stage_inflight` | gauge | `stage` | L1-C |
| `ot_engine_edge_depth`, `ot_engine_edge_blocked_seconds_total` | gauge, counter | `edge` | L1-C |
| `ot_engine_queue_depth` | gauge | `class` | L1-C |
| `ot_engine_admission_rejections_total` | counter | `reason` | L1-C |
| `ot_engine_inflight_audio_seconds` | gauge | — | L1-C |
| `ot_engine_deferred_release_audio_seconds` | gauge | — | L1-C (§7.5) |
| `ot_engine_job_rtf` | histogram | `kind` (`diarize`, `embed`) | L1-E |
| `ot_engine_h2d_bytes_total`, `ot_engine_d2h_bytes_total` | counter | `kind` (`pcm`, `features`, `tokens`, `alignment`, `embeddings`, `posteriors`, `other`) | every transfer site, through `TransferMeter` |
| `ot_engine_pcie_copies_total` | counter | `direction`, `stage`, `memory` (`pinned`, `pageable`, `upstream`) | same (§21 V7) |
| `ot_engine_host_pcm_bytes` | gauge | `format` (`s16`, `f32`) | L1-D |
| `ot_engine_decode_first_audio_seconds` | histogram | `container` | L1-D |
| `ot_engine_decode_bytes_read_total`, `ot_engine_decode_object_bytes_total` | counter | — | L1-D |
| `ot_engine_decode_audio_seconds_total`, `ot_engine_decode_wall_seconds_total` | counter | — | L1-D |
| `ot_engine_decode_failures_total` | counter | `reason` (`exit`, `cpu_limit`, `memory_limit`, `seccomp`, `timeout`, `protocol`) | L1-D |
| `ot_engine_decode_unreaped_children` | gauge | — | L1-D (decoder children still running after their session; degraded while above 0) |
| `ot_engine_model_queue_seconds` | histogram | `model`, `class` | L1-E |
| `ot_engine_model_compute_seconds` | histogram | `model`, `op`, `phase` (`input`, `infer`, `output`) | L1-E |
| `ot_engine_model_batch_size` | histogram | `model`, `op` | L1-E |
| `ot_engine_model_inference_count_total`, `ot_engine_model_exec_count_total` | counter | `model`, `op` | L1-E |
| `ot_engine_model_pending` | gauge | `model`, `class` | L1-E |
| `ot_engine_model_request_total` | counter | `model`, `outcome` | L1-E |
| `ot_engine_model_loaded` | gauge | `model` | L1-E |
| `ot_engine_vram_bytes` | gauge | `kind` (`nvml_used`, `nvml_total`, `leased_weights`, `leased_workspace`, `external`) | L1-G2a |
| `ot_engine_vram_lease_error_bytes` | gauge | `model` | L1-E (measured minus leased) |
| `ot_engine_gpu_utilization`, `ot_engine_gpu_memory_used_bytes` | gauge | — | L1-G2a |
| `ot_engine_config_info` | gauge (=1) | `profile`, `config_sha256`, `engine_version` | L1-K |

Per job, the same numbers travel in `JobResult.stage_timings` (seconds per stage, plus
`transfer{h2d_bytes, d2h_bytes, pcie_copies}` and `decode{first_audio_s, bytes_read}`), and from
there into L1-H's stage records.

### 2.6 Facts verified in upstream source, and what each one changes

Read from the published crates on 2026-12-05. Paths are inside the crate.

| # | Fact | Where | Consequence |
|---|---|---|---|
| F1 | `cudakit::Gpu::open` retains the device's **primary context** and creates a **new non-blocking stream**; it takes no priority | `cudakit 0.3.0 src/gpu.rs:45-88`; `cudarc 0.19.10 src/driver/safe/core.rs:77` | One context per process holds for every cudakit crate. Each model already runs on its own stream. Priorities are only settable on streams **we** create |
| F2 | `cudarc` has `new_stream_with_priority`, `alloc_pinned_with_flags`, `CudaStream::wait(&CudaEvent)`, `record_event`, `mem_get_info`; no safe CUDA IPC wrapper | `core.rs:748, 1503, 821, 806, 321` | L1-G2's pinned pool and events use `cudakit::cudarc` directly. Upstream streams get a priority only through PR U2 (§15) |
| F3 | scriptrs' pinned write-combined staging pattern | `scriptrs 0.5.1 src/cuda.rs:84-150` (`HostStaging`) | The pattern L1-G2 follows, cited |
| F4 | `speakrs::inference::{SegmentationModel, EmbeddingModel, MaskedEmbeddingInput}` are public, with `with_mode_and_config`; the borrowed `DiarizationPipeline::new_with_config(&mut seg, &mut emb, models_dir, config)` runs on models the caller owns | `speakrs 0.8.1 src/inference.rs:17,29`; `inference/segmentation.rs:137`; `inference/embedding/load.rs:22`; `pipeline.rs:373-410` | **One weight copy serves diarization and `Embed`**: the diar runner owns both models and borrows them into a pipeline per unit. `OwnedDiarizationPipeline` hides its models and is not used |
| F5 | `run_inference_only` returns `InferenceArtifacts`; `speakrs::pipeline::post_inference(artifacts, config, &plda)` is public and needs no model | `pipeline.rs:62, 121`; `pipeline/post_inference.rs:15` | GPU inference on the runner thread, clustering on the CPU pool, overlapped with the next unit |
| F6 | `InferenceArtifacts::try_new` is `pub(in crate::pipeline)` | `pipeline/types/data.rs:163` | Artifacts cannot be assembled outside speakrs, so the engine **cannot form cross-request window batches for diarization** with the unmodified crate (§21 V5) |
| F7 | `EmbeddingModel::embed_batch` on CUDA is a loop over `embed_masked` | `inference/embedding.rs:319-345` | `Embed` has no device batch today; its batcher coalesces requests but each window is one launch (§21 V5; proposal U11) |
| F8 | Every entry point takes the **whole recording as host f32**: `run(&[f32])`, `BatchInput { audio: &[f32] }`, `OwnedBatchInput { audio: Vec<f32> }`, `QueuedDiarizationRequest::new(_, Vec<f32>)`; scriptrs `submit(impl Into<Arc<[f32]>>)` | `pipeline.rs:96`; `pipeline/types/data.rs:145`; `pipeline/batch.rs:11`; `pipeline/queued.rs:86`; `scriptrs src/scheduler.rs:463` | An s16-only spool cannot feed them. The spool format is chosen per job (§21 V6). The owned-`Vec` APIs (the queue, `run_batch_stream`) are not used: they would hold 230 MB per audio hour in anonymous memory per queued file |
| F9 | speakrs' own queue worker drains what is waiting, calls `run_batch_with_config`, and on an error re-runs each file alone | `pipeline/queued.rs:401-470` | The pattern L1-E's multi-file unit follows when S1 enables it |
| F10 | speakrs uploads each batch's audio **span once** and unfolds windows on the device, from the caller's slice | `inference/cuda/segmentation.rs:330-352`; `inference/embedding/cuda.rs:222-269` | Interim H2D for diarization is about two spans (segmentation and embedding) of f32 PCM, from **pageable** memory. It cannot be made pinned without PR U3 (§21 V7) |
| F11 | `speaker_centroids()` returns L2-normalised vectors **and may omit a label** | `pipeline/types/speakers.rs:8-36` | "row i = `SPEAKER_{i:02d}`" does not hold; centroids are keyed by label (§21 V1) |
| F12 | Device ordinal 0 is hard-coded | `speakrs inference/segmentation/cuda.rs:171`; `scriptrs src/cuda/model.rs:231` | One process per card; PR U2 |
| F13 | scriptrs sizes **two** caches as `free / 2` | `scriptrs src/cuda/model.rs:35, 235-237`; `src/cuda/batcher.rs:115-123` | PR U1 must cover both |
| F14 | speakrs pins its model repository and revision and lists the files a mode needs; the tune file path comes from `SPEAKRS_CUDA_TUNE_FILE` | `speakrs src/models.rs:88-91, 458`; `inference/cuda/tuning/file.rs:270` | D2 provisioning uses the crate's own revision plus our sha256 manifest |
| F15 | Default math: segmentation FP32, embedding TF32; math is fixed **at model load** | `pipeline/config.rs` (`RuntimeConfig`, its `Default`) | A per-request `math` on `Embed` is not servable with one weight copy (§21 V2) |
| F16 | tonic 0.14 generates prost code through `tonic-prost-build` (`configure()`, `compile_fds`) | `tonic-prost-build 0.14.9 src/lib.rs:83, 870` | Rust stubs are built in `build.rs` with no `protoc` binary (§21 V14) |
| F17 | speakrs and scriptrs need Rust 1.96 | their `Cargo.toml` | The toolchain pin is ≥ 1.96 |
| F18 | The Python client maps centroid row `i` to `SPEAKER_{i:02d}` and skips a row whose norm is 0 or whose label has no segment | `backend/app/transcription/diarizer_native.py:473-493` | The compat route pads a missing label with a zero row (§7.4) |
| F19 | Stored waveforms are three resolutions (`small` 500, `medium` 1000, `large` 2000 points), each `{data, samples, duration, sample_rate}` | `backend/app/tasks/transcription/waveform_generator.py:20-24, 277-286` | The result carries that shape, not one peaks array (§21 V3) |

---

## 3. L1-A: engine workspace, gates, CI and image

### 3.1 Why

Nothing under `engine/` exists (D1 puts it in this repo). Every other lane needs the workspace,
the commit gates, the CI job and the image before its first commit. A project without the gates
gets them before feature work continues (global standard).

### 3.2 Read first (cite in commits)

- `~/.claude/rules/rust.md` and `~/.claude/rules/docker.md`.
- diar-native's gate files, as starting points: `/mnt/nvm/repos/diar-native/{rust-toolchain.toml,
  clippy.toml,rustfmt.toml,deny.toml,Cargo.toml}` and its `.github/workflows/ci.yml`. Read the
  comments: they record why the toolchain is pinned and why lint levels live on the command line.
- The Cargo Book: workspaces (`[workspace.dependencies]`, `[workspace.lints]`, `resolver`),
  features, profiles: https://doc.rust-lang.org/cargo/reference/workspaces.html
- cargo-deny book (licences, bans, sources, advisories): https://embarkstudios.github.io/cargo-deny/
- cargo-about book: https://embarkstudios.github.io/cargo-about/
- Clippy lint configuration: https://doc.rust-lang.org/clippy/lint_configuration.html
- pre-commit, "Creating new hooks" (`repo: local`, `files`, `stages`, `pass_filenames`):
  https://pre-commit.com/#creating-new-hooks
- This repo: `.pre-commit-config.yaml` (the tier comments near `default_stages`),
  `scripts/safe-precommit.sh`, `scripts/lib/precommit_entry.py`,
  `backend/tests/unit/test_precommit_stage_ci_parity.py`, `test_superseded_hook_skips.py`,
  `test_precommit_hook_file_scope.py`, `test_precommit_tool_pin_parity.py`,
  `test_notice_attribution.py`, `NOTICE`.
- speakrs README, "NVIDIA GPUs" (GPU-specific builds are driver-only); cudakit README,
  "Requirements" and "cudarc" (never depend on upstream `cudarc` as well).
- Docker docs, multi-stage builds; `backend/Dockerfile.prod` (the non-root `appuser`, 1000:999)
  and `backend/docker/ffmpeg.sh` (the pinned, signature-checked FFmpeg).
- Trivy action docs, and how `.github/workflows/security-scan.yml` already calls it.

### 3.3 Files

- `engine/Cargo.toml`: workspace, `edition = "2024"`, `resolver = "3"`,
  `[workspace.package]` (`rust-version`, `license = "AGPL-3.0-or-later"`, `publish = false`),
  `[workspace.lints]`, `[workspace.dependencies]` with exact pins, and the members of §2.1.
  `exclude = ["kernels", "fuzz"]`.
- `engine/rust-toolchain.toml`: one pinned stable, ≥ 1.96 (F17), with `rustfmt` and `clippy`. Use
  the same channel as `tools/engine-spikes/rust-toolchain.toml` (L0-D).
- `engine/rustfmt.toml`, `engine/clippy.toml` (complexity limits: `too-many-lines-threshold`,
  `cognitive-complexity-threshold`, `too-many-arguments-threshold`; values in the file with a
  reason), `engine/deny.toml`, `engine/about.toml` + template.
- `engine/crates/*/{Cargo.toml,src/lib.rs}`: every crate of §2.1, each with crate docs,
  `#![forbid(unsafe_code)]` where rule 6 requires it, and `[lints] workspace = true`.
- `engine/crates/ot-engine-server/tests/layering.rs`: the layering test of §2.1.
- `engine/xtask/`: `cargo xtask licences` (runs cargo-about, writes
  `engine/THIRD_PARTY_LICENSES.md`); the other subcommands are added by their lanes.
- `scripts/engine-cargo-hook.sh <fmt|clippy|test|doc|deny>`: one entry point for hooks and CI. It
  sets `CARGO_TARGET_DIR` to `<repo>/.claude/tmp/cargo-target/hooks` when unset, runs from
  `engine/`, and has `--help`.
- `.pre-commit-config.yaml`: local hooks `engine-fmt` and `engine-clippy` (commit stage), and
  `engine-test`, `engine-doc`, `engine-deny` (pre-push stage), all with `files: ^engine/` and
  `pass_filenames: false`.
- `.github/workflows/engine.yml`: the five gates, the layering test, and (added by later lanes)
  `xtask kernels check`, `xtask upstream check --offline`, the proto drift check. Actions pinned
  by SHA, as the other workflows are.
- `engine/docker/Dockerfile`: stages `ffmpeg` (runs `backend/docker/ffmpeg.sh`), `build` (pinned
  Rust image by digest; `ARG ENGINE_FEATURES=cuda-rtx30,cpu`), and `runtime` (a `-slim` base by
  digest; user 1000:999; no shell tools beyond what the healthcheck needs;
  `HEALTHCHECK CMD ["ot-engine","healthcheck"]`). No CUDA toolkit, cuDNN or cuBLAS: the
  `cuda-rtx30` build is driver-only.
- `backend/tests/unit/test_engine_gates_wired.py` (static, no cargo): see §3.5.
- `NOTICE` and `backend/tests/unit/test_notice_attribution.py`: entries for the models the engine
  loads in Wave 1 (segmentation-3.0, MIT; WeSpeaker ResNet34 and the community-1 PLDA,
  CC-BY-4.0), with `avencera/speakrs-models` and the pinned revision of F14.
- `.gitignore`: nothing new is needed for `.claude/tmp/`; check and say so.

### 3.4 Decisions fixed here

- **Lints.** `[workspace.lints.rust]`: `unsafe_op_in_unsafe_fn = "deny"`, `missing_docs = "warn"`
  (the gate turns warnings into errors). `[workspace.lints.clippy]`: `unwrap_used`,
  `expect_used`, `panic`, `undocumented_unsafe_blocks`, `await_holding_lock` at `deny`;
  `allow_attributes` and `allow_attributes_without_reason` at `deny` (this enforces
  `#[expect(…, reason)]`). Tests are exempted through `clippy.toml`
  (`allow-unwrap-in-tests`, `allow-expect-in-tests`, `allow-panic-in-tests`).
- **Tiers.** fmt and clippy run at commit stage; test, doc and deny at pre-push. CI runs all
  five. Follow whichever mechanism `test_precommit_stage_ci_parity.py` and
  `test_superseded_hook_skips.py` already accept; do not weaken either test.
- **cargo-deny.** Licence allow-list: Apache-2.0, MIT, BSD-2-Clause, BSD-3-Clause, ISC, Zlib,
  Unicode-3.0, MPL-2.0, CC0-1.0. Workspace crates are private (`publish = false`), so their own
  AGPL licence is not checked against the list. Bans: a second `cudarc` (cudakit's README);
  wildcard versions. Sources: crates.io, plus the fork URLs L1-J adds.
- **Image flavours.** Wave 1 builds one flavour, driver-only. The `-ct2` flavour is added by
  L2-B, the first lane with CTranslate2 to put in it (§21 V15). The image is built locally as
  `opentranscribe-engine:dev`; the Docker Hub repository entry is L3-C's.
- **File-size guard.** Check whether the repo's file-size hook covers `*.rs`. If it does not,
  extend it to `engine/**/*.rs` with the repo's limit, so "files stay small and about one
  concern" is a ratchet and not a review opinion.

### 3.5 Tests (red first)

`backend/tests/unit/test_engine_gates_wired.py`, a static scan in the style of
`test_precommit_stage_ci_parity.py`:

- `test_engine_hooks_exist_and_are_scoped`: the five hook ids exist, each has `files: ^engine/`,
  and each calls `scripts/engine-cargo-hook.sh`. **Watch it fail** before the hooks exist.
- `test_clippy_denies_warnings`: the hook script's clippy arm contains `-D warnings` and
  `--all-targets`.
- `test_ci_runs_every_engine_gate`: `engine.yml` invokes all five arms of the script.
- `test_toolchain_pins_agree`: `engine/rust-toolchain.toml`, the Dockerfile's builder tag and
  (when present) `tools/engine-spikes/rust-toolchain.toml` name the same channel.
- `test_engine_image_is_non_root_and_pinned`: the Dockerfile has more than one `FROM`, every
  `FROM` is pinned by digest, and the last stage has a numeric non-root `USER`.
- `test_deny_has_no_wildcard_allow`: `deny.toml` has an explicit licence list and bans `cudarc`.

In the workspace: `tests/layering.rs` fails when `ot-engine-core` gains a dependency on tonic,
axum or an internal crate other than `ot-engine-config` (watch it fail with a planted
dependency, then remove it).

**Planted failures, watched and recorded in the commit body** (not left in the tree): an unused
variable in a crate turns `engine-clippy` red; a dependency under a licence outside the
allow-list turns `engine-deny` red.

### 3.6 Commands

```bash
cd .claude/worktrees/L1-A
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L1-A
for arm in fmt clippy test doc deny; do scripts/engine-cargo-hook.sh "$arm"; done
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v \
  backend/tests/unit/test_engine_gates_wired.py backend/tests/unit/test_notice_attribution.py \
  backend/tests/unit/test_precommit_stage_ci_parity.py backend/tests/unit/test_superseded_hook_skips.py
scripts/safe-precommit.sh run --files .pre-commit-config.yaml .github/workflows/engine.yml \
  scripts/engine-cargo-hook.sh engine/Cargo.toml engine/deny.toml NOTICE \
  backend/tests/unit/test_engine_gates_wired.py
```

Pending wave: `docker build -f engine/docker/Dockerfile` and the Trivy scan of the image.

### 3.7 Commits

1. `chore(engine): scaffold the engine workspace and its crates`
2. `chore(engine): add fmt, clippy, test, doc and deny gates as hooks`
3. `chore(ci): run the engine gates in CI`
4. `build(engine): add the multi-stage non-root engine image`
5. `chore(engine): generate third-party licences and model notices`

### 3.8 Acceptance

- All five gates pass on the scaffold and fail on the two planted defects (recorded).
- `test_precommit_stage_ci_parity.py` and `test_superseded_hook_skips.py` are green and
  unmodified in what they assert.
- The layering test and `test_engine_gates_wired.py` are green.
- `cargo build -p ot-engine-server --features cpu` builds with no CUDA toolkit on the host.

### 3.9 Metric and measurement

- **Moves:** image size and gate time. It moves no pipeline metric; it is what lets the others
  be trusted.
- **Measured:** M1 row E8 records `docker image ls` bytes of `opentranscribe-engine:dev` beside
  the baseline's B6 backend image size [W0 §8.2]. The sweep records the wall time of each gate
  arm, cold and warm, in the wave notes.

### 3.10 Agent

sonnet / medium.

---

## 4. L1-B: contract v1

### 4.1 Why

One protobuf file is the Rust ↔ Python contract [MP §4.1]. The Python side must be able to
generate, check and map it before any engine path is used, and the two known proto3 traps
(unknown fields are dropped silently; the 4 MiB default message limit) need a designed answer
[RC §2.5].

### 4.2 Read first

- [MP §4] in full (it is the specification), [A §4, §6.2] (the seam), and
  `backend/app/transcription/engine/job.py:126-170` (`RawInferenceResult`).
- protobuf language guide (proto3): field presence and `optional`, unknown fields, updating a
  message type: https://protobuf.dev/programming-guides/proto3/
- protobuf Python: generated code and the cross-version runtime guarantee:
  https://protobuf.dev/reference/python/python-generated/ and
  https://protobuf.dev/support/cross-version-runtime-guarantee/
- gRPC Python `grpcio-tools` docs; the pins in `backend/requirements.txt` (`grpcio==1.85.3`,
  `protobuf==7.36.2`): the generator must not be newer than the runtime.
- tonic 0.14 docs.rs: `tonic-prost-build` (`configure`, `compile_fds`), `tonic::Status`, max
  message size setters on the generated client and server; the `protox` docs.rs (a pure-Rust
  protobuf compiler, so no `protoc` binary).
- `backend/tests/unit/test_transcription_stage_wire.py` (the stage wire pin) and
  `backend/tests/fixtures/boundary/karpathy_10m.rawinfer.json` (a real v0.7.0 result).
- `backend/app/transcription/CLAUDE.md`: the `device`-field incident.
- The repo's vulture configuration and whitelist (how a module without a caller yet is recorded).

### 4.3 Files

- `engine/proto/ot_engine/v1/engine.proto`.
- `engine/crates/ot-engine-proto/{Cargo.toml,build.rs,src/lib.rs}`: `build.rs` compiles the proto
  with `protox` and hands the descriptor set to `tonic_prost_build::configure().compile_fds(…)`.
  `src/lib.rs` includes the generated module and exports
  `pub const CONTRACT_VERSION: (u32, u32) = (1, 0)` and `pub const FEATURES: &[&str]`.
- `scripts/gen-engine-proto.sh [--check]`: generates the Python stubs with the backend venv's
  `grpcio-tools` into `backend/app/engine_client/_gen/`. `--check` generates into a temporary
  directory and diffs. `--help`.
- `backend/app/engine_client/__init__.py`, `_gen/` (generated, committed, excluded from ruff and
  mypy by path), `mapping.py`, `contract.py`.
- `backend/requirements-dev.txt`: `grpcio-tools` at the version that matches the pinned `grpcio`.
- `.pre-commit-config.yaml`: hook `engine-proto-drift`,
  `files: ^(engine/proto/|backend/app/engine_client/_gen/)`.
- `backend/tests/unit/test_engine_contract_mapping.py`, `test_engine_contract_version.py`,
  `test_engine_proto_drift.py`; fixtures under `backend/tests/fixtures/engine_contract/`.
- `engine/crates/ot-engine-proto/tests/roundtrip.rs`.

### 4.4 The contract

Services, as [MP §4.1]. Every RPC and message of v1 is declared now. What an engine build
actually serves is its **feature list**, not the schema.

```protobuf
syntax = "proto3";
package ot_engine.v1;

service Jobs {
  rpc Submit(JobRequest) returns (stream JobEvent);   // idempotent on job_id: re-submit reattaches
  rpc Cancel(CancelRequest) returns (CancelReply);
  rpc Get(GetRequest) returns (JobEvent);
  rpc Forget(ForgetRequest) returns (ForgetReply);
}
service Embed { rpc Embed(EmbedRequest) returns (EmbedReply); }
service Media { rpc Redact(RedactRequest) returns (stream JobEvent); }
service Admin { rpc Capacity(CapacityRequest) returns (CapacityReply); }
```

Messages follow [MP §4.2–§4.5] field for field, with these points fixed:

| Message | Fields (beyond the obvious) | Note |
|---|---|---|
| `JobRequest` | `job_id`, `file_ref`, `oneof source { S3Object s3; string scratch_path; string presigned_url; }`, `audio_stream_index`, `optional double declared_duration_s`, `AsrOptions asr`, `DiarizationOptions diarization`, `ExternalTranscript external_transcript`, `AssemblyOptions assembly`, `Priority priority`, `bytes fairness_key`, `uint32 deadline_s`, `repeated string required_features` | `declared_duration_s` lets admission charge audio-seconds before decode (§21 V4) |
| `AsrOptions` | `family` (`AUTO`, `PARAKEET`, `WHISPER`, `EXTERNAL`), `model`, `on_unsupported`, `language`, `task`, `beam`, `batch_class_cap`, `Vad vad`, `hotwords[]`, `initial_prompt`, `hallucination_silence_threshold`, `repetition_penalty`, `word_timestamps` | Wave 1 serves only `EXTERNAL` with an empty transcript: a diarization-only job |
| `JobEvent` | `oneof kind { Accepted accepted; Progress progress; JobResult result; ResultChunk result_chunk; JobError error; Cancelled cancelled; }` | `ResultChunk { uint32 seq; bool last; bytes data; }` carries a serialised `JobResult` above `result_chunk_bytes` |
| `JobError` | `code`, `retryable`, `message`, `retry_after_ms` | mirrors the gRPC status for a job that fails after `Accepted` |
| `JobResult` | `language`, `segments[]`, `diarize_records[]`, `Overlap overlap`, `centroids[]`, `bool centroids_normalised`, `map<string, Gender> speaker_gender`, `Provenance provenance`, `StageTimings stage_timings`, `map<string, WaveformResolution> waveform`, `assigned_segments[]`, `double audio_duration_s` | |
| `Centroid` | `string label`, `repeated float vector` (256), `uint32 chunk_count`, `double speech_seconds` | **keyed by label** (F11, §21 V1) |
| `WaveformResolution` | `repeated uint32 data`, `uint32 samples`, `double duration`, `uint32 sample_rate` | keys `small`, `medium`, `large` (F19, §21 V3) |
| `StageTimings` | `map<string, double> seconds`, `Transfer transfer { h2d_bytes, d2h_bytes, pcie_copies, upstream_h2d_bytes }`, `Decode decode { first_audio_s, bytes_read, object_bytes }` | stage keys are the `StageName` enum of §2.3 |
| `EmbedRequest` | `oneof input { Source source; bytes samples_f32le; }`, `audio_stream_index`, `repeated EmbedItem items { string item_id; repeated Window windows { double start_s; double end_s; } }`, `Priority priority`, `bytes fairness_key`, `repeated string required_features` | no `math` field (F15, §21 V2) |
| `EmbedReply` | `repeated EmbedVector vectors { string item_id; repeated float vector; optional float quality; uint32 windows_used; SkipReason skipped; }`, `Provenance provenance` | `quality` is absent when one window was used |
| `Provenance` | `diarization_provider` (`ot-engine/speakrs`), `diarization_model` (revision), `asr_provider`, `asr_model`, `asr_routing_reason`, `engine_version`, `kernel_tier`, `segmentation_math`, `embedding_math`, `embed_window_rule` | |
| `CapacityReply` | `ContractVersion contract_version { major; minor; }`, `repeated string features`, `engine_id`, `engine_version`, `Gpu gpu { name; total_mb; profile; }`, `config_sha256`, `free_audio_seconds`, `map<string, uint32> queue_depth`, `repeated string loaded_models`, `live_slots_free` | |

**Versioning rules (the answer to the proto3 traps).**

- The client calls `Admin.Capacity` before its first dispatch and after every reconnect. It
  refuses a different `major`, and it never populates a field whose feature the engine does not
  list.
- Every request carries `required_features`: the features its populated fields need. The engine
  answers `FAILED_PRECONDITION` when it does not know one of them. This is what makes an
  **older engine reject a newer request** instead of ignoring part of it: an old build cannot
  see a new field, but it can see an unknown feature name.
- Wave 1 features: `jobs.diarize`, `jobs.forget`, `embed`, `embed.quality`, `result.chunked`,
  `result.waveform`, `admin.capacity`.
- Max message size is set explicitly on both sides from `server.max_message_bytes`. A result
  above `server.result_chunk_bytes` is sent as ordered `ResultChunk` events.
- Field numbers are never reused. Removed fields are `reserved`. The comment block at the top of
  the proto says so and names this section.

### 4.5 Python side

```python
# backend/app/engine_client/contract.py
SUPPORTED_MAJOR: Final = 1
class ContractMismatchError(RuntimeError): ...
def check_capacity(reply: pb.CapacityReply) -> frozenset[str]:
    """Return the engine's feature set; raise ContractMismatchError on another major."""
def required_features(request: pb.JobRequest | pb.EmbedRequest) -> list[str]:
    """Features the populated fields of ``request`` need (one table, tested for completeness)."""

# backend/app/engine_client/mapping.py
def job_result_to_raw_inference(result: pb.JobResult, *, task_id: str,
                                config_snapshot: dict) -> RawInferenceResult: ...
class ResultAssembler:
    """Reassemble ordered ResultChunk events; reject a gap, a repeat or an oversize total."""
```

- `native_speaker_embeddings` becomes `{centroid.label: list(centroid.vector)}`. Nothing is
  derived from the row index.
- `audio_path` is `""`: the engine owns the audio [MP §4.4].
- `mapping.py` has no production caller until L2-F. Record it in the vulture whitelist with the
  reason "caller lands in L2-F", as the repo's practice is. `contract.py` is called in Wave 1 by
  L1-F's engine diagnostics.

### 4.6 Tests (red first)

Python (`backend/tests/unit/`):

- `test_golden_result_maps_field_for_field`: build a `JobResult` from
  `karpathy_10m.rawinfer.json` with a test helper, map it back, and compare with the original
  dataclass field by field (floats exactly; they are copied, not computed). **Watch it fail**
  against a mapper that returns an empty result.
- `test_centroid_with_missing_label_maps_by_label`: centroids for `SPEAKER_00` and `SPEAKER_02`
  only. The dict has exactly those keys. This test fails for any index-based mapper.
- `test_client_refuses_major_mismatch` (red first), `test_feature_gate_blocks_unadvertised_field`,
  `test_required_features_table_is_complete` (every non-default field of every request message
  has an entry; the test walks the descriptor, so a new field without an entry fails).
- `test_result_chunks_reassemble`, and property tests with `hypothesis` if it is already a dev
  dependency (otherwise parametrised cases): any split of a serialised result reassembles to the
  same bytes; a missing, duplicated or reordered chunk raises.
- `test_engine_proto_drift`: `scripts/gen-engine-proto.sh --check` exits 0 on the tree and 1
  after the test appends a field to a temporary copy of the proto.
- `test_stage_names_match_wire_enum`: the proto's progress stages map onto
  `TranscriptionStage` exactly as [MP §4.3] says.

Rust (`ot-engine-proto/tests/roundtrip.rs`):

- encode/decode round trip of a populated `JobRequest` and `JobResult`;
- `FEATURES` has no duplicates and every name matches `^[a-z]+(\.[a-z_]+)+$`;
- a property test (`proptest`): any byte string decodes to `Ok` or `Err`, never a panic.

Fuzz target (committed, run in CI and by the coordinator): `fuzz_targets/decode_job_request.rs`.

### 4.7 Commands

```bash
cd .claude/worktrees/L1-B
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L1-B
(cd engine && cargo test -p ot-engine-proto --locked && cargo clippy -p ot-engine-proto --all-targets -- -D warnings)
scripts/gen-engine-proto.sh && scripts/gen-engine-proto.sh --check
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_engine_contract_mapping.py \
  backend/tests/unit/test_engine_contract_version.py backend/tests/unit/test_engine_proto_drift.py \
  backend/tests/unit/test_transcription_stage_wire.py
scripts/safe-precommit.sh run --files engine/proto/ot_engine/v1/engine.proto \
  backend/app/engine_client/*.py backend/tests/unit/test_engine_contract_*.py scripts/gen-engine-proto.sh
```

If `grpcio-tools` is not in the backend venv, say so in the lane report; the coordinator installs
`requirements-dev.txt` into the venv. Do not install anything on the host.

### 4.8 Commits

1. `feat(engine): add contract v1 as one protobuf file`
2. `feat(engine): generate Rust contract types at build time`
3. `feat(backend): generate and drift-check the engine client stubs`
4. `feat(backend): map engine results onto RawInferenceResult`
5. `feat(backend): check the engine contract version and features`

### 4.9 Acceptance

- The golden round trip is field-for-field equal; the drift hook fails on an unregenerated
  change; a major mismatch is refused (each watched red first).
- No `protoc` binary is needed to build `ot-engine-proto`.
- Every field of [MP §4.2–§4.5] is present, or its omission is listed in §21.

### 4.10 Metric and measurement

- **Moves:** nothing at run time. It carries the measurements: `StageTimings.transfer` and
  `.decode` are the per-job home of the §3.11 budgets [MP].
- **Measured:** M1 row E1 records the serialised `JobResult` size for the 4.7 h ladder file
  (bytes, and bytes per audio hour) and whether it was chunked; the value goes into
  `parity_thresholds.json` as `eff.result_bytes_per_audio_hour` (recorded, no bound yet).

### 4.11 Agent

opus / high.

---

## 5. L1-C: engine core

### 5.1 Why

This lane is what makes the engine a server and not a library call: bounded admission, an
ordering that puts live and interactive work first while backfill still advances, a pipeline
whose stages overlap across requests, and a job that survives a client reconnect. It also fixes
the diar-native defects of [A §5.8]: an unbounded wait, no `Retry-After`, no cancellation, no
timings.

### 5.2 Read first

- [MP §3.3, §3.5, §3.8, §3.9, §3.11.3, §4.1, §4.3]; [CR §5.12]; [A §5.8, §6.2].
- Triton user guide, read as design references, not as software we run:
  `docs/user_guide/batcher.md` (queue policy, priority levels, `max_queue_size`,
  `timeout_action`), `ensemble_models.md` ("Limit Memory Growth in Ensemble Models"),
  `rate_limiter.md`, `metrics.md`
  (https://github.com/triton-inference-server/server/tree/main/docs/user_guide).
- Tokio docs: bounded `mpsc` and backpressure, `sync::watch`/`broadcast`, `task::JoinSet`,
  `spawn_blocking`, `time::pause` for virtual-clock tests, and the "Graceful Shutdown" topic:
  https://tokio.rs/tokio/topics/shutdown
- `tokio_util::sync::CancellationToken` docs.rs.
- tonic 0.14 docs.rs: `Server::builder` (`serve_with_shutdown`, HTTP/2 keepalive), interceptors
  and tower layers, `Status` details, server-streaming responses, message size limits.
- axum 0.8 docs.rs: `serve(...).with_graceful_shutdown`, `State`, tower timeouts and body limits.
- The `prometheus-client` docs.rs (typed label sets with `EncodeLabelSet`; registries) and, for
  comparison, the `metrics` + `metrics-exporter-prometheus` docs. Recommended:
  `prometheus-client`, because its label sets are Rust types, which is the "label sets fixed in
  code" rule of [MP §3.9].
- `subtle::ConstantTimeEq` docs.rs (comparing the internal secret).
- `backend/app/core/stage_timing.py` (the fixed-label discipline being mirrored),
  `backend/app/core/task_cancellation.py`, `core/task_liveness.py` (what the thin client will
  rely on in Wave 2).

### 5.3 Files

```text
engine/crates/ot-engine-core/src/
  lib.rs
  class.rs        Class, FairnessKey, AudioSeconds
  queue.rs        ClassQueue<T>
  admission.rs    Admission, Permit, Rejection, retry hint
  job.rs          JobSpec, JobCtx, JobMeter, ProgressTx
  registry.rs     JobRegistry: submit / attach / cancel / get / forget, result cache with TTL
  stage.rs        Stage trait, StageName, Envelope
  dag.rs          Pipeline builder: stage workers over bounded edges
  metrics.rs      registry, typed label sets, every metric of §2.5
  transfer.rs     TransferMeter (pure counters; no CUDA)
  readiness.rs    Readiness state machine, FaultLatch
  error.rs        EngineError
engine/crates/ot-engine-server/src/
  main.rs         CLI: serve | healthcheck | selftest | config … (L1-K) | models … (L1-F) | client … (L1-E)
  selftest.rs     case registry for checks that need the container or a GPU; lanes add cases
  serve.rs        runtime, signal handling, drain
  grpc/{mod.rs,auth.rs,jobs.rs,admin.rs,status.rs}
  http/{mod.rs,health.rs,metrics.rs}
  routes.rs       one place where services and routes are registered
engine/crates/ot-engine-core/tests/{queue_props.rs,admission.rs,dag_backpressure.rs,registry.rs}
engine/crates/ot-engine-server/tests/{auth.rs,drain.rs,submit_reattach.rs}
```

### 5.4 Behaviour

**Admission.**

- The budget is audio-seconds in flight (`admission.max_audio_seconds_in_flight`), queued jobs
  (`max_queue_size`, per class), and device bytes (read from `Governor::snapshot()`; zero until
  a device arena exists).
- A request is charged `declared_duration_s`, or `admission.unknown_duration_s` when absent, and
  corrected by `Admission::correct` once the decoder knows.
- Over budget: `RESOURCE_EXHAUSTED` with `retry_after_ms`. The hint is
  `(audio-seconds over budget) ÷ (EWMA of audio-seconds completed per wall second)`, clamped to
  250 ms – 60 s. With no completion history it is 1 s.
- Not ready or draining: `UNAVAILABLE`.

**Ordering (`ClassQueue`).**

- Strict class priority: `Live > Interactive > Bulk > Backfill`.
- **Backfill minimum share.** The queue tracks audio-seconds served per class over a sliding
  window of the last `N` pops (N = 200). When backfill has work and its served share is below
  `admission.backfill_min_share`, the next pop is a backfill item.
- Inside a class: round-robin over `FairnessKey`, FIFO inside a key.
- `try_pop_where` lets a batcher take the next item that fits its unit without breaking the
  order for the rest.

**The stage DAG.**

- A pipeline is a chain of stage workers joined by bounded `tokio::sync::mpsc` channels with
  the capacities of `[pipeline.edges]`. Each stage has a worker count (`decode.concurrency` for
  decode; 1 for a GPU stage, whose real concurrency is its model runner).
- A worker receives an envelope, checks the job's cancellation token, runs the stage, and
  `send().await`s the output. **A full edge blocks the worker**, which stops it taking new
  input, back to admission. Nothing is buffered outside the channels.
- CPU-bound stage bodies run under `spawn_blocking` or a bounded rayon pool owned by the stage.
  GPU stages hand a unit to the model runner's `ClassQueue` and await a `oneshot`.
- Per stage: `ot_engine_stage_seconds`, `ot_engine_stage_inflight`. Per edge:
  `ot_engine_edge_depth` and `ot_engine_edge_blocked_seconds_total` (the time producers spent
  blocked; G5 later bounds it [MP §3.11.3]).
- Wave 1 pipelines, built by L1-E from these parts: `fetch → decode → diarization → result` and
  `fetch → decode → embed → reply`.

**Jobs and reattach.**

- `JobRegistry::submit(spec)` with a new id admits, queues and returns a handle. With an id that
  is queued or running it **attaches**: the caller receives `Accepted` or the latest `Progress`,
  then live events. With an id that finished within `server.result_ttl_s` it receives the stored
  terminal event. Two attached clients both receive every later event.
- Events: `Accepted{queue_position}`, `Progress{stage, fraction}` (lossy, latest wins, at most
  1 per second per job), one terminal event. A job has exactly one terminal event.
- The result cache is bounded (`server.result_cache_max`, oldest finished first) and swept by
  one timer task.
- `Cancel`: fires the token. A queued job leaves the queue at once. A job inside a GPU unit that
  cannot be interrupted ends its stream with `CANCELLED` at once, and its permit is released
  when the unit returns (`Permit::defer_release`, §7.5). `ot_engine_deferred_release_audio_seconds`
  shows what is still held.
- `Forget(file_ref)`: drops cached results and spool files of that file. Returns what it removed.
- No heartbeat event. Liveness of the stream is HTTP/2 keepalive, set on the server and (in
  L2-F) the client.

**Readiness, faults, shutdown [MP §3.8].**

- States: `Starting → Ready → Draining`, and `Faulted(reason)` from any state.
- `/healthz` is 200 in every state (the diar-native guarantee [A §5.1]); `/readyz` is 200 only
  in `Ready`.
- `FaultLatch::trip(reason)` (called by a model runner on a sticky CUDA error): readiness goes
  to `Faulted`, admission stops, in-flight jobs fail with `UNAVAILABLE`, and the process exits
  with **exit code 75** after the drain. The container's restart policy restarts it.
- SIGTERM: `Draining`; new work gets `UNAVAILABLE`; in-flight jobs run for up to
  `shutdown.drain_s`; the rest fail with `UNAVAILABLE`; servers close. **The engine never sends
  SIGKILL to anything.**

**Auth.**

- gRPC: a tower layer checks `authorization: Bearer <secret>` against the content of
  `auth.internal_secret_file` in constant time. Missing or wrong: `UNAUTHENTICATED`. The secret
  is read once at start, never logged, never taken from an environment variable.
- HTTP: `/healthz`, `/readyz` and `/metrics` are open (no content, internal network only). The
  compat routes take the same secret when `auth.compat_routes_require_secret` is true (§21 V10).
- mTLS under the PKI overlay is wired by the lane that brings the engine into that overlay
  (L3-C); the config has no TLS keys until then.

**Metrics.** Every metric of §2.5 is registered here with typed label sets. `TransferMeter` is a
pure counter API:

```rust
pub enum TransferKind { Pcm, Features, Tokens, Alignment, Embeddings, Posteriors, Other }
pub enum HostMemory { Pinned, Pageable, Upstream }   // Upstream = issued inside a third-party crate
impl TransferMeter {
    pub fn h2d(&self, job: Option<&JobMeter>, kind: TransferKind, bytes: u64, mem: HostMemory, stage: StageName);
    pub fn d2h(&self, job: Option<&JobMeter>, kind: TransferKind, bytes: u64, mem: HostMemory, stage: StageName);
}
```

### 5.5 Tests (red first)

Unit and property (`proptest`), all on a virtual clock (`tokio::time::pause`):

- `queue_rejects_at_capacity`: push `max_queue_size + 1`; the last returns `QueueFull` with the
  item. **Watch it fail** against an unbounded queue.
- `class_priority_is_strict`, `fairness_round_robins_keys` (two keys with 10 and 1 items
  alternate until the short one is empty), `fifo_inside_a_key`.
- Property `backfill_share_holds`: under any arrival sequence with saturating `Bulk` and
  `Backfill` work, backfill's share of served audio-seconds over every window of 200 pops is at
  least `min_share − 1/200`. Property `no_key_starves`: every pushed item is popped within a
  bound that depends only on the queue contents ahead of it.
- `full_edge_blocks_its_producer`: a three-stage DAG whose last stage is paused. Assert that
  the first stage has taken at most `capacities + workers` items and that memory does not grow
  as more are submitted; `edge_blocked_seconds_total` rises. **Watch it fail** with an
  unbounded channel.
- `cancel_releases_admission`; `cancel_inside_an_uninterruptible_unit_defers_the_release`.
- `reattach_returns_the_same_stream`: two submits of one id observe the same terminal event and
  exactly one job ran (a counting fake stage). `reattach_after_finish_replays_the_result`;
  `result_expires_after_ttl`.
- `retry_hint_tracks_throughput`: the hint shrinks as the EWMA rises; clamps hold.
- `duration_correction_updates_the_budget`.
- `shutdown_drains_within_drain_s`: a job shorter than `drain_s` finishes; a longer one gets
  `UNAVAILABLE`; the server future returns before `drain_s + 1 s`.
- `fault_latch_fails_inflight_and_stops_admission`.
- `call_without_the_secret_is_refused` (red first), `wrong_secret_is_refused`,
  `secret_never_appears_in_logs` (a captured `tracing` layer).
- `metrics_have_fixed_label_sets`: render `/metrics` and compare the set of names and label
  keys with a committed snapshot.

Concurrency: a `loom` model of the registry's attach-versus-finish race, behind `cfg(loom)`, run
in CI.

### 5.6 Commands

```bash
cd .claude/worktrees/L1-C
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L1-C
(cd engine && cargo test -p ot-engine-core -p ot-engine-server --locked \
  && cargo clippy -p ot-engine-core -p ot-engine-server --all-targets -- -D warnings \
  && RUSTDOCFLAGS="-D warnings" cargo doc -p ot-engine-core --no-deps)
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0...HEAD)
```

### 5.7 Commits

1. `feat(engine): add classes, the fair bounded queue and admission`
2. `feat(engine): add the pipelined stage DAG with bounded edges`
3. `feat(engine): add the job registry with reattach, cancel and forget`
4. `feat(engine): add the metrics registry and transfer meter`
5. `feat(engine): serve gRPC and HTTP with health, drain and the internal secret`

### 5.8 Acceptance

Every test of §5.5 green, with the four marked tests watched red. No unbounded channel, queue or
`spawn` in either crate (review question, plus `rg 'unbounded_channel|mpsc::channel\(\)'` finds
nothing). `ot-engine-core` has no tonic, axum or CUDA dependency (the layering test).

### 5.9 Metric and measurement

- **Moves:** throughput under concurrency and the queueing that #1180 measured: with v0.7.0,
  diarization wait grows to 4–5 times ASR under concurrency, because the sidecar queues without
  a bound and the GPU task holds its slot while it waits [A §7.6, §7.7].
- **Measured, M1 row E5:** the conc 1/2/4 sweep of `./opentr.sh bench phase ti_solo` with the
  engine serving diarization, against baseline row B5. Read `ot_engine_model_queue_seconds`,
  `ot_engine_queue_depth`, `ot_engine_admission_rejections_total`, and the **stage overlap
  ratio** = Σ `ot_engine_stage_seconds` ÷ wall time of the run (above 1 means stages of
  different jobs overlapped). The Python side's `diarization` stage seconds come from the same
  `benchmark:{task_id}` hashes as B1.
- **Also:** `ot_engine_edge_blocked_seconds_total` per edge, recorded as the first data point of
  G5's "no CPU edge at capacity for more than 5% of the run".

### 5.10 Agent

opus / high. The master plan lists sonnet / high; the tracker's policy puts the engine scheduler
on opus, and this lane's admission, reattach and drain logic is the concurrency-critical core
every later lane builds on (§21 V18).

---

## 6. L1-D: ingest, sandboxed decoder, `PcmSpool`, waveform

### 6.1 Why

v0.7.0 decodes a file three or four times across processes and writes a whole WAV first; a
video is fully read and transcoded before any work starts [A §7.3]. The engine decodes once,
audio only, streaming from object storage, in a child that cannot reach the network or the
filesystem, and holds PCM once on the host [MP §3.4, §3.11.2]. It closes #1073 step 2 and gives
#1263 (track choice) its engine home.

### 6.2 Read first

- [MP §3.4, §3.11.2], [CR §5.6, §10.5], [RC §2.10]; the S8 and S13 rows of `go-no-go.md` and
  decision record DR-4; `tools/engine-spikes/` `spike-demux` (the prototype of both designs).
- `object_store` 0.14 docs.rs: `ObjectStore::get_range`, `get_opts` with `GetRange`, the `aws`
  builder (endpoint, path-style addressing for MinIO, timeouts, retry config). Use its retries;
  do not write a retry loop.
- `reqwest` docs.rs for presigned URLs: `Range` requests, `redirect::Policy::none()`, connect and
  read timeouts, and how to pin the resolved address (the SSRF check).
- libavformat custom I/O (`avio_alloc_context`, read and seek callbacks, `AVSEEK_SIZE`) and
  `AVDISCARD_ALL`: https://ffmpeg.org/doxygen/trunk/group__lavf__io.html ; the `ffmpeg-next`
  docs.rs for the pinned version (design (a)). The `ffmpeg` manual, "Stream selection" (`-map`,
  `-vn -sn -dn`) (design (b)).
- Linux man pages: `seccomp(2)`, `prctl(2)` (`PR_SET_NO_NEW_PRIVS`, `PR_SET_PDEATHSIG`,
  `PR_SET_DUMPABLE`), `setrlimit(2)`, `landlock(7)`, `socketpair(2)`.
- The `seccompiler` docs.rs (the rust-vmm BPF filter compiler) and the `landlock` docs.rs.
  Recommended: both. Read Docker's default seccomp profile to confirm an unprivileged process
  may install a filter and a Landlock ruleset inside the container.
- `memmap2` docs.rs (`MmapOptions`, `advise`); `cap-std` docs.rs (opening beneath a directory
  handle, no symlink escape); `hound` docs.rs (WAV header parsing).
- `backend/app/tasks/transcription/waveform_generator.py` (the stored format, F19),
  `backend/tests/unit/test_waveform_generator.py`, `backend/app/services/audio_processor.py`
  and `backend/tests/unit/test_audio_processor_error_messages.py` (the user-facing texts),
  `backend/tests/integration/test_preprocess_broken_inputs.py` (the broken-input matrix),
  `backend/tests/unit/test_diarizer_native_path_containment.py`,
  `backend/app/core/scratch_paths.py`.

### 6.3 Files

```text
engine/crates/ot-engine-audio/src/
  lib.rs
  source.rs       MediaSource trait; ObjectRangeSource, PresignedUrlSource, ScratchFileSource
  range_cache.rs  bounded read-ahead cache over a MediaSource
  ssrf.rs         host allow-list, no redirects, resolved-address check
  decoder.rs      Decoder trait, DecodeRequest, DecodeSession, StreamProbe, DecodeLimits
  child.rs        child supervision: spawn, limits, reap; no SIGKILL
  protocol.rs     length-prefixed frames between parent and child; the parser is fuzzed
  sandbox.rs      no-new-privs, rlimits, Landlock, seccomp allow-list (the unsafe surface)
  spool.rs        PcmSpool, SpoolWriter, SpoolReader, F32Map
  wav.rs          adopt a canonical 16 kHz mono s16 WAV from the scratch root (the handoff path)
  waveform.rs     PeakEnvelope -> the three stored resolutions
  errors.rs       DecodeError and its mapping onto the audio_processor texts
  stage.rs        FetchStage and DecodeStage (implement ot_engine_core::Stage)
engine/crates/ot-demux/                      design (a) only
  src/main.rs     sandbox first, then libav demux + decode + resample to s16 16 kHz mono
  src/avio.rs     AVIOContext whose read/seek callbacks ask the parent
engine/crates/ot-engine-audio/tests/{spool.rs,protocol.rs,range_cache.rs,child_fake.rs,errors.rs}
engine/crates/ot-engine-audio/tests/bin/fake_child.rs    speaks the protocol; used by child tests
engine/fuzz/fuzz_targets/{child_frames.rs,wav_header.rs}
engine/tests/media/                          tiny committed fixtures (see §6.5)
```

`ot-demux` links libav, which exists only in the image's build stage and in CI. It is outside
`default-members`, so `cargo test --workspace` on a lane host does not build it.

### 6.4 Types and behaviour

```rust
#[async_trait::async_trait]            // or a boxed-future trait; pick per the docs, one style
pub trait MediaSource: Send + Sync {
    fn len(&self) -> Option<u64>;
    async fn read_at(&self, offset: u64, len: u32) -> Result<bytes::Bytes, FetchError>;
}

pub struct DecodeRequest {
    pub audio_stream_index: u32,
    pub declared_duration: Option<AudioSeconds>,
    pub limits: DecodeLimits,          // cpu seconds, address space, wall clock, max samples
    pub spool_format: PcmFormat,       // chosen by the job plan (below)
}
pub struct StreamProbe { pub container: ContainerKind, pub audio_streams: u32,
                         pub selected: u32, pub duration: Option<AudioSeconds>,
                         pub opened_decoders: Vec<CodecKind> }
pub struct DecodeSession {
    pub probe: tokio::sync::oneshot::Receiver<Result<StreamProbe, DecodeError>>,
    pub blocks: tokio::sync::mpsc::Receiver<Result<PcmBlock, DecodeError>>,   // capacity 4
}
pub struct PcmBlock { pub index: u64, pub samples: Box<[i16]> }   // at most 16 000 samples
pub trait Decoder: Send + Sync {
    fn start(&self, req: DecodeRequest, source: std::sync::Arc<dyn MediaSource>)
        -> Result<DecodeSession, DecodeError>;
}
```

**Sources.**

- `scratch_path`: opened beneath the configured `scratch.root` directory handle; a path that
  escapes it, or crosses a symlink, is `INVALID_ARGUMENT`. A canonical WAV (16 kHz, mono, s16)
  takes the **handoff fast path** (`wav.rs`): the header is parsed with `hound`, and the data is
  copied block by block into the spool with no child. Anything else goes through the decoder.
- `presigned_url`: the host must be in `decode.allowed_hosts`; redirects are not followed; the
  resolved address is checked again at connect. Ranged GETs through the read-ahead cache
  (`decode.read_ahead_mib`, reads of `decode.read_chunk_mib`).
- `s3{bucket,key,version}`: through `object_store`, with credentials read from files. Unit-tested
  against its in-memory store. No engine storage identity is provisioned in Wave 1: the Python
  side sends presigned URLs, so the engine holds no credentials at all until a lane needs
  engine-side writes (L3-A, L4-E).
- Every network call has a connect timeout, a read timeout and the crate's bounded retries.
  `decode.first_audio_timeout_s` bounds the wait for the first block.

**The child (the design S13 chose).**

- **(a) `ot-demux`** when DR-4 says so: our binary on the pinned libav. Its first actions, before
  it reads one byte of media, are the sandbox steps below. It opens the input through a custom
  `AVIOContext` whose read and seek callbacks send `Read{offset,len}` to the parent over a
  socketpair and block for `Data`. It selects audio stream `audio_stream_index`, sets
  `AVDISCARD_ALL` on every other stream, opens **one** decoder, resamples to s16 16 kHz mono,
  and writes `Pcm` frames. It reports the decoders it opened in `Probe`.
- **(b) ffmpeg CLI** when DR-4 says so: `ffmpeg -nostdin -i <spool or pipe> -map 0:a:<n> -vn -sn
  -dn -ac 1 -ar 16000 -f s16le pipe:1`, with seekable containers first spooled to a size-capped
  file under `scratch.spool_dir`. The sandbox is applied between fork and exec, with the wider
  allow-list an `execve` and the dynamic loader need.
- Either way the parent side is the same `Decoder` implementation over `protocol.rs`, and the
  lane writes only the one DR-4 chose (no two paths for one job).

**The sandbox (`sandbox.rs`).** In this order, each step fatal if it fails:

1. `PR_SET_NO_NEW_PRIVS`, `PR_SET_DUMPABLE = 0`, `PR_SET_PDEATHSIG = SIGTERM`.
2. `RLIMIT_CPU = max(30 s, declared_duration ÷ decode.min_rt_factor)`,
   `RLIMIT_AS = decode.address_space_mib`, `RLIMIT_NOFILE` small, `RLIMIT_CORE = 0`,
   `RLIMIT_FSIZE = 0` for (a).
3. Landlock: no filesystem access at all for (a); read-only access to the one spool file for (b).
4. seccomp allow-list, default action kill-process. It has **no** `socket`, `connect`, `bind`,
   `open*`, `execve` (for (a)), `kill`, `tgkill`, `ptrace`, `process_vm_*`, `prctl` re-entry or
   namespace calls. What remains is read/write/recv/send on inherited descriptors, memory
   management, futex, clock and exit calls. The list is a table in the source with one reason
   per syscall, and S8's harness is the reference for what libav needs.
5. Close every descriptor except the socketpair and the PCM pipe.

A separate UID is **not** used: the engine container runs non-root with all capabilities
dropped and `no-new-privileges`, so it cannot change UID or create a user namespace. The
allow-list above removes what a same-UID process could do to its parent (§21 V9).

**The parent treats the child as hostile** once it has parsed media: every frame is
length-checked; `Read` offsets and lengths are bounded by the object size and
`decode.read_chunk_mib`; a `Pcm` frame is at most one block; total samples are capped by
`limits.max_samples`. A violation ends the job with a decode error and never panics.

**Supervision.** The parent never sends SIGKILL. It ends a child by closing the child's only
channel (the child then sees EOF and exits), waits `decode` reap grace, and sends SIGTERM if the
child is still there. The kernel enforces the CPU limit. A crash, a limit or a filter kill fails
**only that job**, with `error_class` `audio_decode` and the metric
`ot_engine_decode_failures_total{reason}` (`exit`, `cpu_limit`, `memory_limit`, `seccomp`,
`timeout`, `protocol`).

**`PcmSpool`.**

- One file per job under `scratch.spool_dir`, mode 0600, unlinked when the last handle drops.
  The decoder always emits s16; the writer stores **s16 or f32** as `spool_format` says.
- **The format follows the consumers.** A job whose plan contains a consumer that needs the
  whole recording as host `&[f32]` (speakrs 0.8.1 and scriptrs 0.5.1 do, F8) gets an f32 spool,
  so that consumer maps it with no copy. A job whose consumers read device PCM or blocks gets
  s16. There is always exactly **one** host materialisation per job (§21 V6).
- s16 → f32 is `x / 32768.0`, the scaling v0.7.0's loaders use, so PCM is unchanged. f32 → s16
  for a later device upload is exact, because every value came from an s16.
- Readers: `read_f32` / `read_s16` for bounded ranges; `SpoolReader` follows the writer's
  watermark for streaming consumers; `map_f32` gives the whole-file view. The mapping is
  `MADV_SEQUENTIAL`, and its pages are dropped (`MADV_DONTNEED` and `posix_fadvise(DONTNEED)`)
  when the last consumer finishes.
- No code path builds a whole-recording `Vec`. `spool_max_bytes` bounds the directory; a job
  that would exceed it waits at the decode edge (backpressure), it does not fail.
- **The host memory bound is on anonymous memory.** [MP §8.2 G2] says "host RSS per job ≤
  300 MB". The spool mapping is file-backed and reclaimable, so the bound is defined as
  `RssAnon` of the engine attributable to the job plus the child's RSS (§21 V6). With the tmpfs
  scratch overlay the spool is shared memory; then `scratch.spool_max_bytes` is the bound.

**Waveform.** While blocks pass, `PeakEnvelope` keeps max |x| per 160 samples (10 ms): 0.72 MB
per audio hour, bounded. At the end it produces the three stored resolutions (500, 1000 and 2000
points) with the binning and normalisation of `waveform_generator.generate_from_16khz_wav`,
which is the oracle for the parity test.

**Errors.** `DecodeError` variants map onto the existing user-facing messages (no audio stream,
unsupported or corrupt media, zero duration, track index out of range). The texts live in one
table; a test compares it with the strings `test_audio_processor_error_messages.py` pins.

**Stages.** `FetchStage` resolves the source and its size. `DecodeStage` runs the session, feeds
the spool and the envelope, calls `Admission::correct` with the real duration, and emits
`Progress{decode, fraction}`. Metrics: `ot_engine_decode_first_audio_seconds{container}`
(job accepted → first block in the spool), `…_bytes_read_total`, `…_object_bytes_total`,
`…_audio_seconds_total`, `…_wall_seconds_total`, `ot_engine_host_pcm_bytes{format}`.

### 6.5 Tests (red first)

Fixtures: tiny files generated once by a committed script
(`engine/tests/media/make_fixtures.sh`, run by the coordinator with the pinned ffmpeg; outputs
committed, each < 200 KB, synthetic tones and silence, no third-party content): a faststart MP4
and a `moov`-at-end MP4 with video, an MKV with two audio tracks, a video-only MP4, MP3, FLAC,
Ogg/Opus, a truncated MP4, a zero-length file, a text file named `.mp3`.

Unit and property, on the lane host (no libav, no child binary needed):

- `spool_round_trips` (property): any sequence of s16 blocks written in either format reads
  back exactly through `read_s16`, and `read_f32` equals `x / 32768.0`. `map_f32` on an s16
  spool is an error.
- `no_whole_file_vec`: decode a synthetic 4 h stream from the fake child with a counting global
  allocator; the largest single allocation stays below 4 MiB and peak anonymous growth below
  the bound. **Watch it fail** with a writer that buffers.
- `spool_is_unlinked_on_drop`, `spool_budget_applies_backpressure`.
- `range_cache_is_bounded` (property): for any read pattern, the cache holds at most
  `read_ahead_mib` and every returned byte equals the source's. `gap_larger_than_window_is_skipped`.
- `ssrf_refuses_unlisted_host`, `ssrf_refuses_redirect`, `ssrf_refuses_private_resolution`.
- `path_outside_scratch_root_is_refused`, `symlink_escape_is_refused` (red first).
- `protocol_rejects_oversize_and_out_of_range_frames` (property over arbitrary byte strings:
  the parser returns `Ok` or `Err`, never panics, never allocates above the frame cap).
- `child_crash_fails_only_its_job`: two sessions on fake children; one child exits mid-stream;
  the other job completes.
- `closing_the_channel_ends_the_child` and `no_sigkill_is_ever_sent` (the supervisor's signal
  calls go through one function; the test asserts it is never called with SIGKILL).
- `error_table_matches_python_texts`.
- `waveform_matches_python` : golden output generated from the Python generator on
  `backend/tests/fixtures/media/sample_short.wav`, committed as JSON; equal within ± 1 unit per
  point.
- `first_audio_metric_is_emitted_once_per_job`.

Fuzz targets (CI and coordinator): `child_frames`, `wav_header`.

**Pending wave** (need the image, libav and the child binary):

- the fixture matrix through the real child, including "no video decoder is ever opened"
  (asserted on `StreamProbe.opened_decoders`), track selection on the two-track MKV, and the
  broken inputs of `test_preprocess_broken_inputs.py` ported one for one;
- `the_child_cannot_open_a_socket` and `the_child_cannot_open_a_file`: a test build of the child
  that attempts each after the sandbox and must die by the filter;
- `cpu_limit_fails_only_its_job`.

**Pending M1:** the S13 video fixtures (§18 row E7).

### 6.6 Commands

```bash
cd .claude/worktrees/L1-D
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L1-D
(cd engine && cargo test -p ot-engine-audio --locked \
  && cargo clippy -p ot-engine-audio --all-targets -- -D warnings)
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_waveform_generator.py
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0...HEAD)
```

### 6.7 Commits

1. `feat(engine): add media sources with bounded range reads`
2. `feat(engine): add the file-backed PCM spool`
3. `feat(engine): add the decoder protocol and child supervision`
4. `feat(engine): sandbox the decoder child`
5. `feat(engine): add the audio-only decoder child` (design (a) or (b), after G0)
6. `feat(engine): compute waveform peaks during decode`
7. `feat(engine): add fetch and decode stages with their metrics`

### 6.8 Acceptance

- Unit and property tests green, with the three marked tests watched red.
- Pending-wave tests listed above pass in the sweep.
- No network call without a timeout; no whole-file buffer; no SIGKILL (each has a test).
- The sandbox commit is reviewed by an opus agent before merge (security-sensitive code).

### 6.9 Metric and measurement

- **Moves:** time to first audio, bytes fetched per object, decode throughput, host memory per
  job, and the number of host PCM materialisations (from 3–4 decodes to 1).
- **Measured, M1 row E7,** on the four S13 video fixtures and the ladder, read from the fresh
  stack's MinIO by presigned URL through a diarization-only job:
  `ot_engine_decode_first_audio_seconds` against the targets of [MP §3.11.2] (≤ 2 s for the
  5 GB `moov`-at-end MP4, ≤ 0.5 s for faststart and audio-only files) and against S13's spike
  values; `decode_bytes_read_total ÷ decode_object_bytes_total`; audio seconds per wall second
  per decoder against S8's ceiling; peak `RssAnon` of the engine and the child for the 4.7 h
  file; `ot_engine_host_pcm_bytes`. Results go to `wave1/decode.json` and into the `eff.decode_*`
  keys.

### 6.10 Agent

sonnet / high, with an opus / medium review of commit 4.

---

## 7. L1-E: diarization and `Embed` on speakrs

### 7.1 Why

This is Wave 1's measurable win and the first model in the engine: speakrs 0.8.1's native CUDA
kernels in place of the ORT sidecar (about 89× real time on the 3080 Ti today), behind the
routes the backend already calls [MP D5]. It also provides the batched `Embed` that Wave E's
voiceprint migration depends on, on the **same weight copy**.

### 7.2 Read first

- speakrs 0.8.1: README ("Local models", "Choosing a mode", "NVIDIA GPUs", "Public API"),
  `docs/cuda.md`, the 0.6.0–0.8.1 release notes; and the source items of §2.6 F4–F15. Read
  `src/pipeline/queued.rs` whole: it is upstream's own serving loop and the pattern for §7.5.
- cudakit README and `docs/guide.md` (threads, streams, graphs).
- [MP §3.3, §3.4, §3.11.3, §4.4, §4.5]; [A §5] in full (the surface being replaced);
  diar-native `docs/API.md` and `docs/CONFIGURATION.md`.
- `backend/app/transcription/diarizer_native.py` (`_post_diarize`, `_native_embeddings`, the
  overlap regions at `:192-211`), `backend/app/services/native_embedding_client.py`
  (`fit_to_window`, `:124-160`), `backend/app/transcription/diar_sidecar_status.py` (what
  `/healthz` and `/readyz` fields it reads, how it classifies 429/503),
  `backend/tests/unit/test_diarizer_native_embed_window.py` (#571).
- diar-native `crates/diar-core/src/gender.rs` and `ort_compat.rs` (the classifier to port), and
  the `ort` docs.rs for the version you pin.
- The S1, S4, S4b and S14 rows of `go-no-go.md`.

### 7.3 Files and types

```text
engine/crates/ot-engine-diar/src/
  lib.rs
  backend.rs      DiarBackend trait; SpeakrsBackend; FakeBackend (tests)
  load.rs         model directory -> SegmentationModel + EmbeddingModel + PldaTransform, through the Governor
  runner.rs       the one OS thread that owns the models; unit former; execution
  unit.rs         DiarUnit, EmbedUnit, UnitQueue (two ClassQueues behind one pop)
  result.rs       speakrs result -> Diarization (turns, overlap, centroids, timings)
  embed.rs        window rule, pooling, quality
  h2d.rs          UpstreamTransferEstimator (bytes speakrs uploads, from its window geometry)
  gender.rs       feature `gender`: ORT-CPU classifier (D9)
  stage.rs        DiarizationStage, EmbedStage (ot_engine_core::Stage)
engine/crates/ot-engine-server/src/
  http/compat.rs  POST /diarize, POST /embed_window, and the compat fields of /healthz, /readyz
  grpc/embed.rs   Embed service
  jobs/diar_only.rs   Jobs.Submit pipeline for diarization-only requests
  client.rs       `ot-engine client diarize|embed|capacity` (measurement and smoke; runs in the container)
engine/crates/ot-engine-diar/tests/{result_map.rs,units.rs,embed_rule.rs,runner_fake.rs,models_cpu.rs}
engine/crates/ot-engine-server/tests/{compat_contract.rs,embed_grpc.rs,diar_only_job.rs}
engine/fuzz/fuzz_targets/compat_requests.rs
```

```rust
pub struct DiarInput<'a> { pub audio: &'a [f32], pub file_id: &'a str }   // a mapped f32 spool
pub struct DiarOptions { pub return_centroids: bool, pub request_gender: bool,
                         pub hints: SpeakerHints }                          // hints: logged, ignored
pub struct Turn { pub start: f64, pub end: f64, pub speaker: SpeakerLabel }
pub struct Centroid { pub label: SpeakerLabel, pub vector: [f32; 256],
                      pub chunk_count: u32, pub speech_seconds: f64 }
pub struct Diarization { pub exclusive: Vec<Turn>, pub overlapping: Vec<Turn>,
                         pub overlap: OverlapInfo, pub centroids: Vec<Centroid>,
                         pub num_speakers: u32, pub rttm: String,
                         pub gender: Option<GenderMap>, pub timings: DiarTimings }

pub enum Inference { Artifacts(Box<speakrs::pipeline::InferenceArtifacts>),   // one-file unit
                     Finished(Box<speakrs::DiarizationResult>) }              // multi-file unit
pub trait DiarBackend: Send {
    fn capabilities(&self) -> DiarCapabilities;   // window and min samples, mode, math, revision, max_files
    /// GPU work for 1..=max_files recordings. One result per input, in order.
    fn infer(&mut self, inputs: &[DiarInput<'_>]) -> Vec<Result<Inference, DiarError>>;
    /// Embeddings for prepared windows (each already fitted by the window rule). One row per window.
    fn embed(&mut self, windows: &[&[f32]]) -> Result<Vec<[f32; 256]>, DiarError>;
    /// A handle for the CPU half; holds the PLDA, no model.
    fn finisher(&self) -> std::sync::Arc<dyn Finisher>;
}
pub trait Finisher: Send + Sync {
    fn finish(&self, inference: Inference, opts: &DiarOptions) -> Result<Diarization, DiarError>;
}
```

### 7.4 Behaviour: loading, results, routes

**Loading (one weight copy).**

- `load.rs` builds what speakrs' `PipelineBuilder::build` builds, but keeps the models:
  `SegmentationModel::with_mode_and_config(bundle.segmentation_path(), step, mode, &runtime)`,
  `EmbeddingModel::with_mode_and_config(bundle.embedding_path(), mode, &runtime)`,
  `PldaTransform::from_dir(bundle.plda_dir())`, from `ModelBundle::from_dir(config.dir)`.
  **Never `from_pretrained`**: the serving path has no download code path (D2).
- `RuntimeConfig`: `cuda_segmentation_math` and `cuda_embedding_math` from the config (S4),
  `cuda_graphs` from `graphs`. `SPEAKRS_CUDA_TUNE_FILE` points at the S1 tune file when
  `tune_file` exists.
- Before loading, take `Governor::lease_weights` and `lease_workspace` with the profile's
  `vram` figures. A refused lease fails the load with a clear reason and leaves `/readyz` at
  503. After loading, measure the `mem_get_info` delta and export
  `ot_engine_vram_lease_error_bytes` (measured minus leased); warn above 10%.
- After loading, run a smoke clip and only then report `models_state = "verified"`.
- `clone_shared` is never called (it loads a second copy on CUDA).

**Result mapping (`result.rs`).**

- `exclusive_segments` → `exclusive`; `segments` → `overlapping`; overlap regions computed as
  `diarizer_native.py:192-211` computes them today (port, with its cases as fixtures).
- `speaker_centroids()` → `centroids`, **keyed by label**, already L2-normalised. A label
  without a centroid simply has none (F11). When `return_centroids` is false the list is empty
  and nothing is computed.
- Hints (`num_speakers`, min, max) are logged once at WARN and ignored, as today [A §5.6].

**Compat routes** (the bodies of diar-native `docs/API.md`, so the existing client works):

- `POST /diarize` `{wav_path | media_path | audio_path, file_id?, gender?, device?}`:
  admit (class `Interactive` unless the header `x-ot-priority` says `bulk` or `backfill`),
  adopt the WAV through L1-D's fast path (or decode anything else), run a diarization unit,
  reply `{segments, exclusive_segments, centroids, num_speakers, rttm, speaker_gender?,
  stage_timings}`.
  - `centroids` is the **dense row form** the old client expects: row `i` is the centroid of
    `SPEAKER_{i:02d}`, and a label with no centroid gets a **row of zeros**. The Python client
    skips a zero-norm row (F18), so nothing is mislabelled.
  - `stage_timings` is an added field; old clients ignore it.
  - `device`: `null` or the loaded device is accepted; anything else is a 400 that names the
    devices served.
  - Admission rejection → **429 with `Retry-After`**; not ready or draining → 503. Both are what
    `diar_sidecar_status.py` already treats as retryable backpressure, and now it really fires.
- `POST /embed_window` `{samples_b64 | wav_path + start_s + end_s, device?}` →
  `{embedding: [256]}`. One window, fitted by the configured window rule, class `Interactive`.
  `samples_b64` is capped (30 s of f32).
- `/healthz` and `/readyz` add the fields the client reads: `devices`, `supported_devices`,
  `default_device`, `models_verified`, `models_state`, `models_reason`, `models_dir`,
  `models_set`, `models_pipeline_revision`, `models_smoke_at`, `models_gender`; plus the engine's
  own: `engine = "ot-engine"`, `engine_version`, `crates{speakrs,cudakit}`, `math`,
  `kernel_tier`, `profile`, `config_sha256`, `contract_version`.
- `x-request-id` is accepted, sanitised and echoed; `x-diar-device` is set.
- Request structs use `deny_unknown_fields`: an unknown field is a 400, never a silent ignore.

**gRPC `Embed`.** For each item: fit each window by the rule, embed, pool the item's windows as
the mean of the L2-normalised vectors, L2-normalise the mean, and report `quality` = the mean
pairwise cosine of the item's window vectors (absent for one window) and `windows_used`. A
window shorter than the model's `min_num_samples` is skipped with a reason, never padded with
silence. The whole request is bounded by `embed.max_windows_per_request`.

- **Window rule** (`embed.window_rule`, from S4b): `tile_to_10s` is a port of `fit_to_window`
  and its tests (#571); `native_length` passes the span as it is. Only the rule S4b chose is
  implemented.
- `source` requests run `fetch → decode` once per request and read windows from the spool.

**Diarization-only jobs.** `Jobs.Submit` with `asr.family = EXTERNAL` and no transcript runs
`fetch → decode → diarization → result` and returns `JobResult` with `diarize_records`,
`overlap`, `centroids`, `waveform`, `stage_timings` and `provenance`. Any request that needs a
feature not in the Wave 1 list gets `FAILED_PRECONDITION` (§4.4). This is the path M1 uses to
measure L1-C and L1-D end to end (§21 V16).

**Gender (D9), last commit, feature `gender`.** The diar-native classifier (a wav2vec2 model on
ONNX Runtime, CPU) ported into `gender.rs`; enabled by file presence, exactly as today
(`models_gender` reports it). When the feature or the file is absent, a request for gender
returns 200 with no genders. If this commit endangers G1 it moves to a follow-up lane; G1 does
not require it, G3 does.

### 7.5 Behaviour: units, overlap across requests, cancellation

**One runner thread owns the models** (they are `&mut` and used by one thread at a time). It
serves three kinds of work on the one weight copy: diarization units, embed units, and, from
Wave 4, live ticks.

```text
loop:
  unit = UnitQueue.pop()                    # class priority, backfill share, fairness (ClassQueue)
  match unit:
    Diar(files)   -> inference = backend.infer(files)      # GPU; borrowed DiarizationPipeline
                     for each file: cpu_pool.spawn(finisher.finish(inference))   # clustering overlaps the next unit
    Embed(windows)-> vectors = backend.embed(windows)      # GPU
```

- **What overlaps.** Decode of job N+1 runs while job N is on the GPU (the DAG). Inside one
  file, speakrs runs segmentation and embedding concurrently on their own streams. Clustering
  of job N runs on the CPU pool while the GPU takes job N+1 (the documented
  `run_inference_only` / `post_inference` split, F5). The CPU pool is bounded
  (`min(4, cores / 4)` workers; its queue is the `diar_post` edge).
- **Diarization units are files, not windows.** With unmodified speakrs the engine cannot build
  cross-request window batches (F6). A unit is `1..=diar.max_files_per_unit` files:
  - 1 file (the default): `run_inference_only`, then `post_inference` on the pool.
  - More than 1, only if S1 measured a gain for `--batch-files`: `run_batch_with_config` over
    the borrowed slices, which lets speakrs segment the next file while it embeds the current
    one; on an error the unit is re-run file by file (upstream's own pattern, F9). The unit
    former takes further files only of the **same class** and waits at most
    `diar.max_queue_delay_us` for them.
- **Embed units coalesce requests.** The former takes up to `embed.max_windows_per_unit`
  windows from any waiting requests (highest class first, fairness inside a class) or whatever
  is there after `embed.max_queue_delay_us`. On CUDA today each window is still one launch
  (F7), so the gain is in queueing and in keeping the runner busy, not in a device batch;
  `ot_engine_model_batch_size{op="embed"}` records what was formed. A real device batch is
  upstream proposal U11.
- **Metrics per unit:** `ot_engine_model_queue_seconds{model,class}`,
  `ot_engine_model_compute_seconds{model,op,phase}` (`input` = mapping and unit forming,
  `infer` = the GPU call, `output` = clustering or pooling), `…_batch_size`, `…_exec_count`,
  `…_inference_count`, `…_pending`.
- **Transfers.** speakrs issues its own uploads, from the mapped (pageable) slice, one span per
  batch for segmentation and one for embedding (F10). The engine cannot count them directly, so
  `h2d.rs` computes them from the window geometry and reports them through `TransferMeter` with
  `memory = Upstream`. M1 checks the estimate against `nsys --trace=cuda` totals once; a
  difference above 5% is a lane red.
- **Cancellation.** speakrs has no cancel or step hook. So:
  - a job cancelled while queued leaves the queue at once;
  - a job cancelled during its unit ends its stream with `CANCELLED` at once, its result is
    dropped, and its permit is released when the unit returns
    (`Permit::defer_release`); clustering of a cancelled job is skipped;
  - a later unit can therefore wait behind one long file. M1 row E10 measures that wait; it is
    the evidence for upstream proposal U6 (a gate and cancel check between batches).
- **CUDA faults.** A speakrs `CudaError` is classified: an allocation failure fails the unit
  with a retryable error; anything that marks the context unusable trips the `FaultLatch`
  (§5.4).

### 7.6 Tests (red first)

With `FakeBackend`, always run:

- `labels_and_order`: turns keep speakrs' labels; exclusive turns never overlap; overlapping
  turns produce the same regions as the Python port's fixtures.
- `centroid_holes_are_padded_with_zero_rows` (compat) and `centroids_are_label_keyed` (gRPC).
  **Watch the first fail** against a mapper that compacts rows.
- `return_centroids_false_yields_none`.
- `embed_window_rule` : the #571 cases of `test_diarizer_native_embed_window.py`, ported.
  Property: tiling never reads outside the span and always yields the model window length.
- `embed_pooling_and_quality`: known vectors give the expected pooled vector and mean pairwise
  cosine; one window gives no quality; a short window is skipped with a reason.
- `one_weight_copy`: the fake counts loads; diarization and Embed in one process load once.
- `units_respect_class_and_fairness`: an interactive embed queued behind three bulk files runs
  after the unit in flight and before the other two files (virtual clock).
- `clustering_overlaps_the_next_unit`: with a slow fake finisher, the second file's `infer`
  starts before the first file's `finish` ends.
- `multi_file_unit_isolates_a_failure`: one failing file in a unit of three; the other two
  succeed after the per-file re-run.
- `cancel_while_queued_frees_the_slot`; `cancel_in_flight_defers_release_and_drops_the_result`.
- `embed_units_coalesce_across_requests`: three requests of 10 windows become one unit of 30
  when `max_windows_per_unit ≥ 30`, and results return to the right requests in order.
- `lease_refused_keeps_not_ready`: a `Governor` that refuses → load error, `/readyz` 503 with a
  reason.
- `serve_has_no_download_path`: the serve wiring is built with a model source that panics on
  any network use; loading from an empty directory reports `unverified` with the remediation
  command.

Contract (`compat_contract.rs`), against the examples of diar-native `docs/API.md`:

- request and response shapes of both routes, the aliases, the `device` 400, the 429 with
  `Retry-After`, `/healthz` always 200, `/readyz` 503 until verified;
- `call_without_the_secret_is_refused`, and accepted with it.

Model-backed, `#[ignore]`, CPU feature, `OT_ENGINE_TEST_MODELS` set (sweep):

- `diarize_fixture_cpu`: `backend/tests/fixtures/media/fox_speech.wav` yields at least one
  speaker, exclusive turns, a 256-d unit-norm centroid per label.
- `embed_equals_inline_centroid_direction`: an `Embed` over a speaker's turns has cosine above
  the S4b value with that speaker's inline centroid.

Fuzz target: `compat_requests` (JSON bodies and `samples_b64`).

**Pending wave (GPU):** `test_diarization_parity_gate.py` (L0-C) and the live tests listed in
§19 against the engine. **Pending M1:** rows E1–E6 and E10.

### 7.7 Commands

```bash
cd .claude/worktrees/L1-E
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L1-E
(cd engine && cargo test -p ot-engine-diar -p ot-engine-server --features cpu --locked \
  && cargo build -p ot-engine-server --release --features cuda-rtx30,cpu \
  && cargo clippy -p ot-engine-diar -p ot-engine-server --all-targets --features cpu -- -D warnings)
# only if a provisioned models directory exists on this host (read-only):
(cd engine && OT_ENGINE_TEST_MODELS=<dir> cargo test -p ot-engine-diar --features cpu --locked -- --include-ignored)
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0...HEAD)
```

The `cuda-rtx30` build must **compile** in the lane (it needs no toolkit); it is never run there.

### 7.8 Commits

1. `feat(engine): load speakrs once through the VRAM ledger`
2. `feat(engine): map speakrs results onto the diarization contract`
3. `feat(engine): run diarization and embed units on one model runner`
4. `feat(engine): add batched Embed with the window rule and quality`
5. `feat(engine): serve the diar-native-compatible routes`
6. `feat(engine): serve diarization-only jobs and the Embed RPC`
7. `feat(engine): add the measurement client subcommands`
8. `feat(engine): classify speaker gender on CPU` (may move to a follow-up lane)

### 7.9 Acceptance

- Unit and contract tests green; the marked test watched red.
- The `cuda-rtx30,cpu` release build compiles with no CUDA toolkit.
- No call to `from_pretrained`, `clone_shared`, `into_queued` or `run_batch_stream`
  (`rg` finds none; each has a reason in §2.6).
- Pending: G1's DER/JER, speed, VRAM and Embed rows (§19).

### 7.10 Metric and measurement

- **Moves:** diarization RTF (target ≥ 4× the baseline sidecar on the ladder); DER/JER (must
  stay within +0.5 pp); the engine's VRAM floor (≤ S1 + 10%, against the sidecar's 2.25 GB);
  `Embed` vectors per second (against one HTTP POST per window today [A §7.5]).
- **Measured in M1 with the Wave 0 tooling:**
  - **E1 accuracy:** AMI test-16 and ICSI s8 uploaded through the app with the engine serving
    diarization ([W0 §8.3] procedure) → `scripts/export_hypotheses.py --system v080-w1` →
    `scripts/score_diar_parity.py` → `scripts/parity_gate.py --family diar` against
    `baseline/scores_tierS.json`.
  - **E2 speed:** `./opentr.sh bench phase duration_curve` with the engine; the `diarization`
    stage seconds per ladder file against B2. Also engine-only: `ot-engine client diarize` on
    the ladder WAVs inside the container, read from `ot_engine_job_rtf{kind="diarize"}`.
  - **E3 Embed:** `ot-engine client embed --windows <the S4 list> --out vectors.json`, compared
    with `spike-embed-drift`'s vectors in the chosen math mode by its companion script: minimum
    cosine ≥ 0.999 over the 134 windows.
  - **E4 VRAM:** `ot_engine_vram_bytes{kind="nvml_used"}` idle after warm-up (the floor) and its
    peak over the ladder, against S1.
  - **E6 efficiency:** `ot_engine_h2d_bytes_total` ÷ audio hours (the interim upstream figure,
    validated by nsys), `ot_engine_gpu_utilization` mean over the ladder, the
    `ot_engine_model_batch_size` histograms, `ot_engine_model_compute_seconds` by phase.
  - **E10 head-of-line:** p50/p95 latency of a one-window `Embed` while the 4.7 h file
    diarizes.

### 7.11 Agent

sonnet / high.

---

## 8. L1-F: compose overlay, provisioning, backend switch

### 8.1 Why

The engine must start like every other part of the stack, through `./opentr.sh`, on the right
card, isolated under `--fresh`, with its models provisioned offline; and the backend must reach
it with one switch, so the sidecar and the engine can be compared and the default can flip after
G1.

### 8.2 Read first

- Root `CLAUDE.md` (the `./opentr.sh` rule, fresh deployments, GPU rules);
  `scripts/notes/fresh-deployments.md`; `scripts/CLAUDE.md`.
- `opentr.sh`: `add_diar_native_overlay` (`:748`) and its three call sites, the flag table, the
  `--fresh` aux block, the ports preflight; `scripts/lib/gpu-device.sh` (`GPU_DEVICE_VARS`),
  `scripts/lib/embeddings-overlay.sh` (**the pattern to copy** for a new overlay helper),
  `scripts/lib/diar-native-expected.sh`.
- `docker-compose.diar-native.yml` and `-gpu.yml` (headers and comments: CPU-safe base file, the
  GPU reservation in a second file, never a bare 0), `docker-compose.monitoring.yml` (how
  compose `secrets:` are used here).
- Docker Compose file reference: `secrets`, `deploy.resources.reservations.devices`,
  `healthcheck`, `stop_grace_period`, `read_only`, `cap_drop`, `security_opt`.
- `backend/tests/unit/test_opentr_fresh_aux_isolation.py` (issue #347),
  `test_opentr_diar_native_gpu_override.py`, `test_dev_test_diar_native_overlay.py`,
  `test_run_benchmark_gpu_targets.py` (L0-A).
- `backend/app/transcription/native_provision.py` and `scripts/model_download/` (today's
  provisioning; read, do not replace), `scripts/download-models.sh`.
- `backend/app/transcription/diar_sidecar_status.py`, `diarizer_native.py`,
  `services/native_embedding_client.py`, `tests/integration/test_diar_native_is_actually_used.py`.
- speakrs `src/models.rs` (F14): `MODEL_REPOSITORY`, `MODEL_REVISION`, `required_model_files`,
  `ModelManager::with_cache_dir`; the hf-fetch README (pinned revisions, offline behaviour).

### 8.3 Files

- `docker-compose.engine.yml`: service `ot-engine` (image
  `${OT_ENGINE_IMAGE:-opentranscribe-engine:dev}`), CPU-safe on its own
  (`OT_ENGINE__GPU__PROFILE=cpu` unless the GPU overlay is loaded), non-root, `read_only: true`,
  `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `stop_grace_period: 30s`,
  healthcheck `ot-engine healthcheck`, **no `ports:`**, volumes: `pipeline_scratch` read-only at
  `/scratch/opentranscribe`, `engine_spool` at `/var/lib/ot-engine/spool`,
  `${MODEL_CACHE_DIR:-./models}/engine` at `/models/engine`, the compose secret
  `ot_engine_internal_secret`. It sets `DIAR_NATIVE_URL=http://ot-engine:8710` and mounts the
  same secret on the Celery workers and the backend.
- `docker-compose.engine-gpu.yml`: the device reservation on `${ENGINE_GPU_DEVICE_ID}` and
  `OT_ENGINE__GPU__PROFILE=auto`, `CUDA_CACHE_PATH=/models/engine/cuda-cache`.
- `scripts/lib/engine-overlay.sh`: flag parsing, the overlay adder, the banner, usage text, the
  fresh service and volume lists, secret generation.
- `opentr.sh`: the flag row and the dispatch lines the isolation test scans, and the `engine`
  subcommand (below); the logic lives in the helper.
- `scripts/lib/gpu-device.sh`: `ENGINE_GPU_DEVICE_ID` joins `GPU_DEVICE_VARS`.
- `engine/models/manifest.toml`; `engine/crates/ot-engine-server/src/models.rs`
  (`ot-engine models pull|verify|lock`); `scripts/model_download/` gains the engine step.
- `backend/app/transcription/diar_sidecar_status.py`, `diarizer_native.py`,
  `backend/app/services/native_embedding_client.py`, and one new helper
  `backend/app/engine_client/http_auth.py`.
- `scripts/run_benchmark.py` and the `bench` arm of `opentr.sh`: the engine as a bench
  diarization engine.
- Tests: `backend/tests/unit/test_opentr_engine_overlay.py`,
  `test_opentr_fresh_aux_isolation.py` (extended), `test_run_benchmark_gpu_targets.py`
  (extended), `test_engine_http_auth.py`, `test_engine_provision_manifest.py`,
  `test_diar_provenance_engine.py`; `engine/crates/ot-engine-server/tests/models_cli.rs`.
- `.env.example`: the new variables, commented, in the advanced tier.
- `docs-site/docs/operations/`: one page, "Engine (preview)": the flag, the models step, the
  profile and config hash in `/healthz`.

### 8.4 Behaviour

**The flag.**

- `./opentr.sh start dev --with-engine` loads `docker-compose.engine.yml`, and
  `docker-compose.engine-gpu.yml` when the GPU overlay is loaded. `--no-engine` suppresses it.
- In Wave 1 the flag is **explicit**. After G1 passes, the coordinator's flip commit makes it
  auto-load under the same predicate the sidecar uses today (backend default native, models
  present). The sidecar stays available through `--with-diar-native` until L3-E.
- With `--with-engine`, the diar-native overlay is **not** added: both set `DIAR_NATIVE_URL`,
  and the last file would win silently. Passing both flags exits 2 with a message.
- `--gpu-device N` moves `ENGINE_GPU_DEVICE_ID` with the rest. The L0-A guard refuses a stack
  whose engine would land on a forbidden GPU.
- `--fresh <name>`: the service, the `engine_spool` volume, the secret file and the models
  directory are re-pinned into the fresh project. No port is offset because none is published.
- The overlay has a `build:` block (context: the repo root; `engine/docker/Dockerfile`), so
  `./opentr.sh build --with-engine` builds the image and `start` builds it when missing.
- **`./opentr.sh engine [--fresh <name>] <args…>`** runs `ot-engine <args…>` inside the engine
  container of the right compose project (the engine publishes no port, so `client`, `selftest`,
  `config print` and `models verify` are reached this way). It is the only supported way to run
  engine commands; nothing in this plan calls bare `docker compose`.
- **During Waves 1–2 the Python GPU worker shares the card** (it still runs Whisper). The
  overlay sets `OT_ENGINE__GPU__RESERVED_EXTERNAL_MB` from `ENGINE_RESERVED_EXTERNAL_MB`
  (default: the baseline B2 worker peak, recorded in the profile notes), so the engine's budget
  check accounts for it.

**The internal secret.** `scripts/lib/engine-overlay.sh` creates
`${OT_ENGINE_SECRET_FILE:-./secrets/ot_engine_internal_secret}` on first use (32 random bytes,
hex, mode 0600, directory git-ignored) and never prints it. `setup-opentranscribe.sh` creates it
with the other deployment secrets. A fresh stack gets its own. The file is mounted as a compose
secret; it is never an environment variable.

**Provisioning (D2).**

- `engine/models/manifest.toml` lists each model set: repository, revision, and every file with
  its sha256 and size. For speakrs the repository and revision are the crate's own constants;
  a unit test fails if the manifest and the crate disagree.
- `ot-engine models pull --set diar` downloads the set at the pinned revision into
  `/models/engine/speakrs/<revision>/` and verifies every hash. It is the **only** code that
  touches the network, and it runs only from the model-download step
  (`scripts/model_download/`, in a one-shot container), never in the serving container.
- `ot-engine models verify` re-hashes and writes the marker `engine-provision.json`. The serving
  process reads the marker and the hashes at start: `verified`, `stale` (manifest changed),
  `unverified` (no marker) or `failed`, with a reason that names the command to run.
- `ot-engine models lock --set diar` writes the hashes of a freshly pulled set into the
  manifest. **The coordinator runs it once before the sweep (§16) and commits the result**
  (`chore(engine): lock the speakrs model hashes`). Until then the manifest carries the revision
  and file names with empty hashes, and `verify` fails closed. The lane tests the logic with
  fixture files.
- `native_provision.py` is not touched. It provisions the sidecar, which stays until L3-E
  (§21 V11).

**Backend switch.**

- `http_auth.py`: `engine_auth_headers() -> dict[str, str]` reads the secret file named by
  `OT_ENGINE_INTERNAL_SECRET_FILE` once and returns the bearer header, or `{}` when the variable
  is unset. The three existing clients add it to their requests. The sidecar ignores the header.
- Provenance: when `/healthz` carries `engine = "ot-engine"`, `last_provider` is
  `ot-engine/speakrs` and `last_model` is `models_pipeline_revision`; otherwise it stays
  `native`. `test_diar_native_is_actually_used.py` accepts either named engine and still fails
  on PyAnnote.
- `stage_timings` from the `/diarize` reply are recorded through L1-H's writer (if L1-H has
  merged; otherwise the call site is added by L1-H at its merge).
- Diagnostics: the admin engine status calls `engine_client.contract.check_capacity` when the
  target is an engine, and shows profile, config hash and contract version.
- Nothing is removed from `backend/Dockerfile*` in this wave (§21 V11).

**Bench.** `BENCH_DIAR_ENGINE=engine|sidecar` (default `sidecar`) selects the overlay in
`run_benchmark.py`'s file lists and in `opentr.sh bench`. The provenance assertion of L0-A
expects the provider that matches the selection, and still fails a level served by PyAnnote.

### 8.5 Tests (red first)

- `test_engine_overlay_is_cpu_safe`: `docker-compose.engine.yml` alone has no device
  reservation and no `ports:` (static YAML read). **Watch it fail** with a planted `ports:`.
- `test_engine_gpu_overlay_never_names_gpu_zero`: the reservation is an interpolated variable
  with no `:-0` default.
- `test_with_engine_excludes_diar_native` and `test_both_flags_exit_2` (static scan plus
  `./opentr.sh start dev --with-engine --dry-run`, which starts nothing).
- `test_engine_subcommand_targets_the_fresh_project`: with `--fresh x --dry-run` the printed
  command names project `otfresh-x` and service `ot-engine`.
- `test_opentr_fresh_aux_isolation.py`: `--with-engine` joins the table the test enumerates.
- `test_run_benchmark_gpu_targets.py`: `phase_devices` includes `ENGINE_GPU_DEVICE_ID` when
  `BENCH_DIAR_ENGINE=engine`; no default phase touches a forbidden GPU (red first).
- `test_engine_http_auth`: header present when the variable is set, absent otherwise; the secret
  never appears in a log record.
- `test_diar_provenance_engine`: a `/healthz` body with `engine = "ot-engine"` yields provider
  `ot-engine/speakrs` (red first); the old body yields `native`.
- `test_engine_provision_manifest` (Python, static): every file entry has a name, a size and a
  sha256 field; no entry is duplicated; the set names match the config's model ids.
- Rust `models_cli.rs`: the manifest's speakrs repository and revision equal
  `speakrs::models::{MODEL_REPOSITORY, MODEL_REVISION}` and its file list equals
  `required_model_files(mode)` (red first, with a wrong revision); `verify` passes on a fixture
  set, fails on one flipped byte, reports `stale` when the manifest changes and `unverified`
  with no marker; `serve` with an empty directory performs no network call.
- shellcheck through the hook on every touched script.

**Pending wave:** stack up with `--with-engine` on GPU 1; `docker inspect` shows the device
request on GPU 1 and none on GPU 0; `test_diar_native_is_actually_used.py`,
`test_diar_native_smoke_live.py`, `test_diarization_cpu_only.py` (CPU profile).

### 8.6 Commands

```bash
cd .claude/worktrees/L1-F
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_opentr_engine_overlay.py \
  backend/tests/unit/test_opentr_fresh_aux_isolation.py backend/tests/unit/test_run_benchmark_gpu_targets.py \
  backend/tests/unit/test_engine_http_auth.py backend/tests/unit/test_engine_provision_manifest.py \
  backend/tests/unit/test_diar_provenance_engine.py
./opentr.sh start dev --with-engine --gpu-device 1 --dry-run     # prints the overlay chain; starts nothing
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0...HEAD)
```

### 8.7 Commits

1. `feat(compose): add the engine overlay and its GPU overlay`
2. `feat(compose): add --with-engine with fresh isolation and the GPU remap`
3. `feat(engine): provision and verify pinned models offline`
4. `feat(backend): authenticate to the engine and record its provenance`
5. `feat(bench): measure with the engine as the diarization engine`
6. `docs(operations): describe the engine preview overlay`

### 8.8 Acceptance

Unit tests green with the four marked tests watched red; the dry run shows the engine overlays
after the GPU overlay and no diar-native overlay; `.env.example` and the docs page are in sync.

### 8.9 Metric and measurement

- **Moves:** the app-level `diarization` stage seconds (what a user's job sees, including the
  HTTP hop and the handoff), and cold start to ready.
- **Measured:** M1 row E2 (the `diarization` stage against B2); row E8: `up` → `/readyz` 200 of
  the engine with a warm page cache, with a cold and a warm `CUDA_CACHE_PATH`, against B6; row
  E0: `docker inspect` device requests and the provenance of every file in the run.

### 8.10 Agent

sonnet / medium.

---

## 9. L1-G: kernel toolchain and `cosine_topk`

### 9.1 Why

The engine writes its own CUDA kernels only where nothing exists [MP §1 item 2]. The toolchain
(cuda-oxide through `cudakit-build`, artifacts committed, consumers need no toolkit) must exist
and be checked in CI before the larger kernel sets arrive (the Whisper kernels of track WN, the
device front end of L2-M). The first kernel is the voiceprint top-k selection, which L4-G calls
on every live match [RC §2.6].

### 9.2 Read first

- cudakit `docs/guide.md` (profile, `KernelArea`, embedded modules, threads, graphs, the kernel
  toolchain) and `docs/design.md`; `src/runtime.rs`, `src/artifact.rs`, `src/profile.rs`.
- `cudakit-build` on crates.io and docs.rs: building cuda-oxide kernels to PTX, pinning cubins
  with `ptxas`, generating the tier crates, checking committed artifacts.
- speakrs as the reference implementation of the scheme: its `xtask`, `crates/speakrs-ptx-sm*`,
  `src/inference/cuda/kernels.rs` and the `src/inference/cuda/ptx/*.manifest` files
  (https://github.com/avencera/speakrs). scriptrs `src/cuda/kernels.rs` (PTX only, no cubins:
  the cold-start cost [RC §3.1 W10]).
- NVlabs cuda-oxide README (status, supported Rust subset, pinned nightly):
  https://github.com/NVlabs/cuda-oxide
- The S11 report `docs/benchmark-results/v080/spikes/S11.md` when it exists, and L0-H's build
  script under `tools/engine-spikes/whisper-native/kernels/`: reuse its toolchain choice and its
  builder image; do not make a second one. [WS §6] item 3 is the nvcc fallback.
- The S10 row of `go-no-go.md` (GEMM lookup latency at 1k/10k/100k profiles; FP16 or FP32).
- [MP §6.5] (how L4-G will call the kernel: scores from one GEMM, top-2 per query for the
  margin rule).

### 9.3 Files

```text
engine/kernels/                      standalone workspace (pinned nightly), Apache-2.0
  Cargo.toml  rust-toolchain.toml  LICENSE
  ot-topk-kernels/src/lib.rs         device code: topk_chunks, topk_merge
engine/xtask/src/kernels.rs          `cargo xtask kernels build|check`, through cudakit-build
engine/kernels/manifest.toml         per area: state (source-only | built), entry points, hashes
engine/docker/Dockerfile.kernel-builder   pinned by digest: the cuda-oxide revision, its toolchain, ptxas
engine/crates/ot-ptx-sm75|sm80|sm120/     generated; sm80 also carries exact sm_86 cubins
engine/crates/ot-engine-gpu/src/
  runtime.rs      OtKernels (KernelArea), the engine's cudakit Profile, open()
  topk.rs         TopK host API (feature `kernels`) and `topk_reference`
engine/crates/ot-engine-gpu/tests/{topk_reference.rs,topk_gpu.rs}
engine/crates/ot-engine-server/src/client.rs    `ot-engine client topk-bench` (feature `kernels`)
docs-site/docs/developer-guide/engine-kernels.md   how to rebuild PTX and cubins
```

### 9.4 Types and behaviour

```rust
/// Scores are row-major [q, n] f32 on the device (the output of one GEMM, Q · Pᵀ).
/// Result per row: the k largest, ordered by score descending, ties by lower index.
/// A NaN score is never selected. Rows shorter than k are padded with (u32::MAX, -inf).
pub struct TopK { /* runtime, function handles, device scratch, pinned result block */ }
impl TopK {
    pub fn new(rt: &std::sync::Arc<OtRuntime>, max_q: usize, max_n: usize, k: usize)
        -> Result<Self, GpuError>;
    pub fn select(&mut self, scores: &cudakit::DeviceTensor<f32>, q: usize, n: usize)
        -> Result<TopKResult, GpuError>;        // one D2H of q*k*(4+4) bytes, through the pinned pool
}
pub struct TopKResult { pub ids: Vec<u32>, pub scores: Vec<f32>, pub k: usize }

/// The host reference. Same contract, plain Rust; the oracle for every parity test.
pub fn topk_reference(scores: &[f32], q: usize, n: usize, k: usize) -> TopKResult;
```

- **Kernel shape** (a suggestion; the contract above is what is binding): `topk_chunks` gives
  each block one chunk of one row and writes that chunk's local top-k; `topk_merge` reduces a
  row's chunk results to the final k. No sort of the whole row, no library call.
- **Source first, artifacts by the coordinator.** Lanes run no containers. The lane commits the
  device source, the xtask, the builder Dockerfile, the entry-point list and
  `manifest.toml` with `state = "source-only"`. The coordinator runs
  `cargo xtask kernels build` in the pinned builder before the sweep (§16) and commits the generated
  `ot-ptx-*` crates and the manifest with `state = "built"` and the hashes
  (`chore(kernels): build the top-k kernels`). This is the Wave 0 precedent [W0 §6A].
- **`kernels` feature.** `ot-engine-gpu::topk` and the artifact crates compile only with the
  `kernels` feature, which is off until the artifacts exist, so the workspace builds and tests
  on a lane host from the first commit. `topk_reference` is always compiled.
- **`xtask kernels check`** (CI, no GPU): for a `built` area, the committed PTX and cubin hashes
  match the manifest, every entry point the host code names exists in the PTX, and the PTX ISA
  is within what the oldest supported driver can JIT. For a `source-only` area, it fails if any
  crate enables `kernels` for that area.
- **Runtime.** `OtRuntime = cudakit::Runtime<OtKernels>`, opened with a driver-only profile
  (the top-k kernels call no library). It loads embedded cubins by exact identity and never
  falls back silently (cudakit's rule). It is a third stream in the one primary context (F1).
- **GPU tests never run by accident.** `topk_gpu.rs` runs only with `OT_ENGINE_REQUIRE_GPU=1`
  and then fails without a GPU, the convention cudakit documents for its own tests.

### 9.5 Tests (red first)

- `topk_reference` against a full sort (property, `proptest`): any `q ≤ 8`, `n ≤ 5000`,
  `k ≤ 16`, including repeated values, NaN, ±inf and `n < k`. **Watch it fail** against a
  reference without the tie rule.
- `xtask kernels check`: fixture manifests — a planted hash mismatch fails; a missing entry
  point fails; `source-only` with `kernels` enabled fails (each watched red).
- `manifest_lists_every_entry_point_the_host_names`.
- **Pending M1 (GPU), row E9:** `topk_gpu.rs` — GPU result equals `topk_reference` exactly (ids
  and bit-identical scores) for random scores at (q, n, k) in {1, 8, 32} × {1 000, 10 000,
  100 000} × {1, 2, 8}, and for adversarial rows (all equal, descending, NaN runs).

### 9.6 Commands

```bash
cd .claude/worktrees/L1-G
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L1-G
(cd engine && cargo test -p ot-engine-gpu --locked && cargo xtask kernels check \
  && cargo clippy -p ot-engine-gpu --all-targets -- -D warnings)
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0...HEAD)
```

The `engine/kernels/` workspace is not built in the lane (it needs the pinned nightly and
cuda-oxide). Its formatting is checked with `cargo fmt --check` under its own toolchain file in
the builder.

### 9.7 Commits

1. `chore(kernels): add the kernel workspace, builder image and xtask`
2. `feat(kernels): add the top-k device kernels`
3. `feat(engine): add the top-k host API with a host reference`
4. `chore(ci): check committed kernel artifacts`
5. `docs(engine): describe rebuilding kernel artifacts`

### 9.8 Acceptance

- Lane: property and xtask tests green; three checks watched red; the workspace builds and
  tests with the `kernels` feature off.
- After the coordinator's build (§16): the workspace builds with `kernels` on.
- M1: GPU parity exact on every case; `xtask kernels check` green in CI on the built manifest.
- The docs page lets a reader rebuild the artifacts byte for byte in the builder image.

### 9.9 Metric and measurement

- **Moves:** live voiceprint match compute time (the G4 budget: ≤ 1 ms p95 at 100k profiles).
- **Measured, M1 row E9:** `ot-engine client topk-bench` times `select` at the S10 grid (CUDA
  events around the launch group, warm-up, alternating order, medians — speakrs' tuner method),
  and reports p50/p95 beside S10's GEMM-only numbers, so GEMM + top-k can be compared with the
  1 ms budget before Wave 4 starts. Results in `wave1/topk.json`.

### 9.10 Agent

opus / high.

---

## 10. L1-G2: GPU host layer (NVML, VRAM ledger, pinned staging) and the DevicePcm arena

### 10.1 Why

Two things the owner asked for depend on this lane. **Model placement:** one accounting of what
is on the card, checked against the profile before anything loads, and exported. **Transfers:**
every copy the engine issues goes through pinned memory and is counted; and audio reaches the
device once (D16). Part **a** is needed by G1 and merges in Wave 1. Part **b**, the DevicePcm
arena, has no consumer until a device front end or a device-input API exists [RC §2.6], so it is
written and unit-tested now and merges with its first consumer (§21 V12).

### 10.2 Read first

- [MP §3.3, §3.4, §3.11.1]; [CR §5.4, §5.5]; the S5 and S12 rows of `go-no-go.md`.
- NVIDIA CUDA C++ Programming Guide, "Page-Locked Host Memory" (pinned, write-combined: fast to
  write, very slow to read back) and "Asynchronous Concurrent Execution" (streams, events).
- CUDA Driver API reference: `cuMemHostAlloc` flags, `cuMemcpyHtoDAsync`, `cuEventRecord`,
  `cuStreamWaitEvent`, `cuStreamCreateWithPriority` (priorities affect kernels, not copies).
- `cudakit::cudarc` (cudarc 0.19.10) docs.rs: `CudaContext::alloc_pinned_with_flags`,
  `PinnedHostSlice`, `CudaStream::{memcpy_htod, memcpy_dtoh, record_event, wait}`,
  `CudaContext::mem_get_info` (F2). scriptrs `src/cuda.rs:60-150` (`HostStaging`): the working
  pattern, including why it keeps its own `done` event.
- cudakit `src/graph.rs`: the event-tracking pause during capture, and the buffer lifetime
  rules a graph imposes.
- `nvml-wrapper` 0.13 docs.rs: `Nvml::init`, `device_by_index`, `Device::{name, uuid,
  memory_info, utilization_rates, running_compute_processes}`.
- Triton `rate_limiter.md` (resources and leases as the model for the ledger).

### 10.3 Files

```text
engine/crates/ot-engine-gpu/src/
  nvml.rs        GpuIdentity, NvmlSampler                                   (part a)
  governor.rs    Governor trait (§2.3), StaticLedger, Lease, VramSnapshot   (part a)
  device.rs      DeviceBackend trait; CudaDevice; FakeDevice (tests)        (part a)
  staging.rs     PinnedPool, PinnedBlock, Direction                         (part a)
  pcm.rs         PcmArena, DevicePcm, PcmView, ConsumerId                   (part b, held)
engine/crates/ot-engine-gpu/tests/{ledger.rs,staging_fake.rs,pcm_fake.rs,pcm_props.rs}
```

Branches: `v080/L1-G2a-gpu-host` (merges in Wave 1) and `v080/L1-G2b-device-pcm` (rebased on
the integration branch at each wave start; the worktree is removed, the branch is kept and
listed in the tracker as "held: merges with its first consumer").

### 10.4 Types and behaviour

**Part a.**

```rust
pub struct GpuIdentity { pub name: String, pub uuid: String, pub total_mb: u64,
                         pub compute_capability: (u32, u32), pub driver: String }
impl GpuIdentity { pub fn query() -> Result<Option<Self>, GpuError>; }   // None on a CPU host

pub struct StaticLedger { /* budget, leases by kind and model, a VramProbe */ }
impl StaticLedger {
    pub fn new(budget: VramBudget, probe: std::sync::Arc<dyn VramProbe>) -> Self;
}
impl Governor for StaticLedger { /* §2.3 */ }

pub trait DeviceBackend: Send + Sync + 'static {
    type Buffer: Send;  type Event: Send + Sync;  type Pinned: Send;
    fn alloc(&self, bytes: usize) -> Result<Self::Buffer, GpuError>;
    fn alloc_pinned(&self, bytes: usize, dir: Direction) -> Result<Self::Pinned, GpuError>;
    fn upload(&self, src: &Self::Pinned, len: usize, dst: &mut Self::Buffer, offset: usize)
        -> Result<Self::Event, GpuError>;                    // asynchronous; the event marks completion
    fn download(&self, src: &Self::Buffer, range: std::ops::Range<usize>, dst: &mut Self::Pinned)
        -> Result<Self::Event, GpuError>;
    fn mem_info(&self) -> Result<(u64, u64), GpuError>;      // free, total
}

pub struct PinnedPool<D: DeviceBackend> { /* a fixed number of blocks */ }
impl<D: DeviceBackend> PinnedPool<D> {
    pub fn new(dev: std::sync::Arc<D>, dir: Direction, block_bytes: usize, blocks: usize)
        -> Result<Self, GpuError>;
    pub async fn acquire(&self) -> PinnedBlock<'_, D>;       // waits when every block is out
}
// Upload blocks are write-combined and expose only `fill_from(&[u8])`; they cannot be read.
// Download blocks are plain pinned memory and expose `as_slice()` after their event completes.
```

- **Identity.** NVML is matched to the CUDA device by UUID. On a CPU host `query` returns `None`
  and no GPU metric is registered. If more than one NVML device is visible and none matches, the
  engine refuses to start and says so (it never guesses a card).
- **Sampler.** One task, every `observability.nvml_sample_ms`, writes
  `ot_engine_vram_bytes{kind}`, `ot_engine_gpu_utilization` and
  `ot_engine_gpu_memory_used_bytes`. `external` = NVML used minus this process's own use.
- **`StaticLedger`.** The usable budget is
  `vram_budget_mb − headroom_mb − reserved_external_mb − pcm_arena_mb`. A lease is refused when
  the sum of leases plus the request exceeds the budget, **or** when the device reports less
  free memory than the request (another process took more than the profile declared). The
  error names both numbers. Leases are released on drop. There is no eviction: that is L2-C,
  which replaces `StaticLedger` behind the `Governor` trait and keeps its tests.
- **`PinnedPool`.** Blocks are allocated once at start. `acquire` is the backpressure point:
  when all blocks are in flight, the producer waits. Every use reports to `TransferMeter` with
  `memory = Pinned`. The only upload function in the crate takes a `PinnedBlock`, so **a
  pageable engine-issued transfer cannot be written**; that is the meaning of the "zero
  pageable transfers" budget (§21 V7).
- **Stream priorities.** cudakit creates its streams without a priority (F1). The engine's own
  runtime may create its stream with one (`new_stream_with_priority`); whether that helps is
  S5's finding and Wave 4's decision, so part a only records the valid range in `/healthz`.

**Part b (held).**

```rust
pub struct PcmArena<D: DeviceBackend> { /* cap in bytes; pages in use; waiters */ }
pub struct DevicePcm<D: DeviceBackend> { /* s16 pages, base sample, per-consumer low watermarks */ }
impl<D: DeviceBackend> DevicePcm<D> {
    pub const PAGE_SAMPLES: usize = 480_000;                 // 30 s; 0.96 MB
    pub fn new(arena: &std::sync::Arc<PcmArena<D>>, consumers: &[ConsumerId]) -> Self;
    /// Stage a block in pinned memory and queue its upload. Waits while the arena is full.
    pub async fn append(&mut self, block: &[i16]) -> Result<(), GpuError>;
    /// The event that marks every sample appended so far as on the device (E_audio).
    pub fn uploaded(&self) -> (&D::Event, u64);
    /// Pages and offsets covering a sample range, or None if a page was already freed.
    pub fn view(&self, range: std::ops::Range<u64>) -> Option<PcmView<'_, D>>;
    /// A consumer is done with everything below `sample`; pages below every watermark are freed.
    pub fn advance(&mut self, consumer: ConsumerId, sample: u64);
}
```

- One H2D per sample, as s16 (115 MB per audio hour), through `PinnedPool`.
- A full arena makes `append` wait, which blocks the decode stage, which stops the child: the
  backpressure chain of [MP §3.11.2].
- Consumers on other streams order themselves after `E_audio` with `CudaStream::wait`, never
  with a host sync.
- **If S5 says two processes per card,** pages are shared with `cuIpcGetMemHandle` /
  `cuIpcOpenMemHandle` (raw driver calls; cudarc has no safe wrapper, F2). That is added to this
  branch then, behind `DeviceBackend`, and not otherwise: with one process there is nothing to
  share across a process boundary.

### 10.5 Tests (red first)

Part a, on `FakeDevice` and a fake `VramProbe`:

- `lease_refused_over_budget` and `lease_refused_when_device_has_less_free_than_declared`
  (red first: a ledger that only sums leases passes the first and fails the second).
- `leases_release_on_drop`; `snapshot_sums_by_kind`.
- Property `ledger_never_exceeds_budget`: any sequence of lease and drop operations keeps the
  leased total within the budget.
- `pool_applies_backpressure`: with 2 blocks, a third `acquire` completes only after a release.
- `upload_blocks_have_no_read_access` (a compile-fail doc test).
- `every_transfer_is_metered_as_pinned`.
- `identity_refuses_an_ambiguous_card`.

Part b, on `FakeDevice`:

- Property `each_sample_uploaded_exactly_once`: for any block sizes and any consumer advance
  pattern, the fake device's upload log covers `[0, n)` with no gap and no overlap.
  **Watch it fail** with a page boundary off by one.
- `ratio_of_uploaded_to_pcm_bytes_is_at_most_1_05` (page tails only).
- `full_arena_blocks_append` and `advance_frees_pages_below_every_watermark`.
- Property `arena_bytes_in_use_never_exceed_cap`, and `no_page_leaks_after_drop`.
- `view_of_a_freed_range_is_none`.

**Pending M1:** part a — NVML figures against `nvidia-smi` and the ledger's
`vram_lease_error_bytes` for speakrs (row E4). Part b — nothing in Wave 1; its GPU numbers are
taken in the wave it merges, and until then S12 is the evidence for pinned write-combined
throughput.

### 10.6 Commands

```bash
cd .claude/worktrees/L1-G2
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L1-G2
(cd engine && cargo test -p ot-engine-gpu --locked \
  && cargo build -p ot-engine-gpu --features cuda-rtx30 \
  && cargo clippy -p ot-engine-gpu --all-targets -- -D warnings)
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0...HEAD)
```

### 10.7 Commits

Part a: 1. `feat(engine): identify the GPU and sample NVML`
2. `feat(engine): add the VRAM ledger behind the governor trait`
3. `feat(engine): add pinned staging pools with metered transfers`

Part b (held branch): 4. `feat(engine): add the device PCM arena`

### 10.8 Acceptance

- Part a: tests green, the marked test watched red; every `unsafe` block has a `// SAFETY:`
  comment and the crate's public API is safe.
- Part b: tests green on the fake device; the branch is rebased and still green at each wave
  start; it merges only together with a commit that reads `DevicePcm`.

### 10.9 Metric and measurement

- **Moves (part a):** nothing by itself; it makes VRAM and transfers visible and bounded:
  `ot_engine_vram_bytes{kind}`, `ot_engine_vram_lease_error_bytes`, and
  `ot_engine_pcie_copies_total{memory}`.
- **Moves (part b, when it merges):** PCM crossings per sample (target 1.0, ≤ 1.05) and H2D
  bytes per audio hour (target ≤ 121 MB [MP §3.11.1]).
- **Measured in M1:** row E4 (ledger against NVML and S1); row E6 records the interim transfer
  picture the arena will replace: `h2d_bytes_total{kind="pcm"}` per audio hour and
  `pcie_copies_total` by `memory`, with `pinned` for the engine's own copies, `upstream` for
  speakrs', and `pageable` at 0. The gate values live in `parity_thresholds.json` under `eff.`.

### 10.10 Agent

opus / high.

---

## 11. L1-H: persisted stage records (#1171, trimmed) and `bench parity`

### 11.1 Why

#1170 shipped a log line and Prometheus metrics per stage. They do not survive log rotation and
cannot be queried per file. Wave 1 persists one record per stage, with RTF and device, fed by
the Python stages and by the engine's `stage_timings`, so every later wave's waterfall includes
the engine with no extra probes [MP §3.9]. It also gives the parity gate one command.

### 11.2 Read first

- Issue #1171 (`gh issue view 1171`) and [MP §10] (the trimmed scope: records, RTF, device
  labels, the bench CLI; the waterfall UI and Grafana may slip).
- `backend/app/core/stage_timing.py` (fixed stage names, `record`, `stage`, `bind`),
  `backend/tests/unit/test_stage_timing.py`.
- `backend/app/models/pipeline_timing.py`, `services/pipeline_timing_service.py`,
  `services/pipeline_timing_queries.py`, and the flush in
  `backend/app/tasks/transcription/postprocess.py:500-540`: the existing per-task row and
  **where the new records are flushed**.
- `backend/app/models/CLAUDE.md`, `backend/alembic/CLAUDE.md`, `backend/app/db/CLAUDE.md`,
  `~/.claude/rules/database.md`; `scripts/audit-session-lifetime.py`.
- An existing query-plan test (find one with `rg -l 'EXPLAIN' backend/tests`) for the pattern.
- `scripts/parity_gate.py`, `scripts/export_hypotheses.py`, `scripts/score_*_parity.py` (L0-B,
  L0-C) and the `bench)` arm of `opentr.sh`.

### 11.3 Files

- `backend/app/models/pipeline_stage_record.py`: table `pipeline_stage_record`.
- `backend/alembic/versions/vNNN_add_pipeline_stage_record.py` (the number is assigned at merge;
  one migration lane merges at a time [MP §14.1]).
- `backend/app/services/pipeline_timing_queries.py`: the insert and the waterfall query (SQL
  only in the repository layer).
- `backend/app/services/pipeline_timing_service.py`: `collect_stage_records(task_id)` and the
  engine mapping `engine_stage_records(stage_timings, audio_seconds)`.
- `backend/app/core/stage_timing.py`: `record()` also appends to the per-task buffer.
- `backend/app/tasks/transcription/postprocess.py`: one call in the existing flush.
- `backend/app/tasks/rediarize_task.py`: the two missing stage timers named in #1171.
- `scripts/engine_metrics_snapshot.py`: scrape an engine's `/metrics` text before and after a
  run and write `eff.*` values in the `ot-parity-score/v1` shape [W0 §3.0]. `--help`.
- `opentr.sh` + `scripts/lib/bench-parity.sh`: `./opentr.sh bench parity`.
- Tests: `backend/tests/unit/test_pipeline_stage_records.py`,
  `test_engine_metrics_snapshot.py`, `test_opentr_bench_parity.py`;
  `backend/tests/integration/test_pipeline_stage_record_plan.py` (pending wave).

### 11.4 Schema and behaviour

| Column | Type | Note |
|---|---|---|
| `id` | bigint PK | internal key |
| `uuid` | uuid, unique | public key |
| `task_id` | varchar(64), indexed | the Celery task id (= engine `job_id`) |
| `file_id` | int FK `media_file.id` ON DELETE CASCADE | |
| `stage` | varchar(32) | a value of the fixed stage set (Python names and engine `StageName`s) |
| `source` | varchar(8) | `python` or `engine` |
| `started_at` | timestamptz | |
| `duration_ms` | int | |
| `outcome` | varchar(16) | the `stage_timing` outcome set |
| `device` | varchar(8) null | `cpu`, `gpu` |
| `audio_seconds` | double null | RTF = `audio_seconds ÷ (duration_ms ÷ 1000)`, computed in the query |
| `extra` | jsonb null | `transfer{…}`, `decode{…}`, `batch_size`, engine version |

Indexes: `(file_id, started_at, id)` for the waterfall and `(task_id)`.

- **Written once per stage, in one batch.** `stage_timing.record()` appends to a per-task buffer
  in Redis (`stage_records:{task_id}`, capped length, same TTL as the timing hash). The existing
  flush in postprocess reads the buffer and inserts all rows with one statement, in its own
  short session (three-phase rule). A second flush for the same task inserts nothing (the buffer
  is consumed atomically).
- **Engine records.** `engine_stage_records` turns a `stage_timings` object (from the `/diarize`
  reply in Wave 1, from `JobResult` from Wave 2) into records with `source = engine`, and puts
  `transfer` and `decode` into `extra` of the matching stage.
- **Waterfall query.** By `file_id`, ordered by `(started_at, id)`, cursor-paged on that pair.
  No `OFFSET`.
- **`./opentr.sh bench parity --set <ami_test16|icsi_s8|ladder> --family <diar|…> --system
  <label> [--engine-metrics]`** runs export → score → gate for a finished run and prints the
  gate's table; with `--engine-metrics` it also runs `engine_metrics_snapshot.py` inside the
  engine container and gates the `eff.*` keys. It starts no stack.

### 11.5 Tests (red first)

- `test_records_written_once_per_stage`: three stages recorded, two flushes → three rows.
  **Watch it fail** with a non-atomic buffer read.
- `test_stage_name_is_from_the_fixed_set`: an unknown stage is stored as `other`, as
  `stage_label` does.
- `test_engine_timings_become_records`: a `stage_timings` fixture with `transfer` and `decode`
  yields the expected rows and `extra`.
- `test_rtf_is_null_without_audio_seconds`.
- `test_rediarize_emits_diarization_and_assignment_timings` (red first).
- `test_engine_metrics_snapshot`: two Prometheus text fixtures → the expected `eff.*` score
  JSON, byte-identical on a second run.
- `test_opentr_bench_parity` (static, the style of `test_opentr_bench_gates.py`): the arm exists
  and calls the three scripts in order.
- Pending wave (`integration`): migration up and down; the waterfall query's plan uses the
  `(file_id, started_at, id)` index (no sequential scan on a seeded table).

### 11.6 Commands

```bash
cd .claude/worktrees/L1-H
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_pipeline_stage_records.py \
  backend/tests/unit/test_engine_metrics_snapshot.py backend/tests/unit/test_opentr_bench_parity.py \
  backend/tests/unit/test_stage_timing.py
python3 scripts/audit-session-lifetime.py
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0...HEAD)
```

Database tests from a worktree use `scripts/run-backend-tests.sh --throwaway-db` only in the
sweep, not in the lane.

### 11.7 Commits

1. `feat(timing): persist one record per pipeline stage (#1171)`
2. `feat(timing): record engine stage timings and transfers`
3. `fix(timing): time diarization and speaker assignment in rediarize`
4. `feat(bench): add bench parity and the engine metrics snapshot`

### 11.8 Acceptance

Unit tests green with the two marked tests watched red; the migration applies and reverts; the
query-plan test passes in the sweep; `audit-session-lifetime` clean.

### 11.9 Metric and measurement

- **Moves:** none directly. It is the store for every per-stage number: after this lane, M1 and
  later waves read stage seconds, RTF, device, H2D/D2H and first-audio time per file from one
  table, and compare runs with one command.
- **Measured:** M1 uses `./opentr.sh bench parity` for rows E1 and E6, and checks that every
  file of row E2 has engine-sourced `diarization` records whose sum matches the engine's own
  `ot_engine_stage_seconds` within 5%.

### 11.10 Agent

sonnet / medium; the migration commit is reviewed by the coordinator before merge.

---

## 12. L1-I: upstream PRs and proposals

### 12.1 Why

Three owner rulings land here. **D6a:** the scriptrs cache-budget fix goes upstream now. **D16:**
the device-input PRs open in Wave 1 and move into pinned forks if they are not merged by the
start of Wave 3. **D18:** what we offer upstream is Apache-2.0. The content of each PR is §15;
this section is how the lane produces them.

### 12.2 Read first

- diar-native `docs/UPSTREAM_PRS.md` and `patches/`: the format that has already worked with
  this maintainer (motivation, evidence, change summary, "upstream may prefer…"), and its note
  that a design change is opened as an issue first.
- The upstream repositories at the tags we pin (speakrs `v0.8.1`, scriptrs `v0.5.1`,
  cudakit `v0.3.0`): `CONTRIBUTING`, CI workflow, the files named in §15, and their test
  conventions (host-only tests by default; GPU tests behind an environment variable).
- [MP §3.11.1] (S4, S5, P3), [CR §5.13] (the patch queue), [RC §2.4, §2.6].
- The rows of `go-no-go.md` each PR cites: S2 and S7 (cache), S5 (context, stream priorities),
  S6 (hooks), S12 (transfers), S1 (recipes).
- cudakit `src/gpu.rs`, `src/graph.rs` and cudarc's event tracking: what crossing a buffer
  between streams requires, inside and outside a graph capture.

### 12.3 Files

- `docs/design/v080_upstream_proposals.md`: every item of §15 and §15.5 with: the problem; the
  upstream code path (file and line at the tag); our measured need (with the M0 row); the
  proposed API; the tests; and **whether v0.8.0 works without it**.
- `engine/upstream/UPSTREAM_PRS.md`: the ledger. One row per patch: crate, base tag and commit,
  patch file, upstream issue or PR URL (filled when opened), status, the fork date that applies
  (Wave 2 start for U1; Wave 3 start for U2–U4).
- `engine/upstream/patches/scriptrs/0001-explicit-cache-budget.patch` (U1),
  `…/scriptrs/0002-device-ordinal.patch` and `…/speakrs/0001-device-ordinal.patch` (U2a),
  `…/draft/` for the prototype patches of U2b, U3 and U4.
- `engine/upstream/LICENSE` (Apache-2.0).

### 12.4 How the lane works

1. Clone the upstream repository at the tag into `<worktree>/.claude/tmp/upstream/<crate>`.
   This is a read of public source; it is scratch and is deleted at lane end.
2. Write the change on a branch there, with a host-only test in upstream's style. Run upstream's
   own gates as its CI runs them (for cudakit-family crates:
   `cargo clippy --workspace --all-targets --all-features -- -D warnings` and
   `cargo test --workspace`). Their GPU tests stay off; nothing in a lane touches a GPU.
3. `git format-patch` against the tag into `engine/upstream/patches/<crate>/`, and write the PR
   text into `v080_upstream_proposals.md`.
4. **The lane never pushes and never opens a PR.** Pushing a branch to the `attevon-llc` fork
   and opening the issue or PR on `avencera/*` reaches outside the repo: the coordinator does
   it, with the owner's approval, and writes the URL into the ledger.
5. GPU evidence comes from the coordinator: S7's third load order runs against the U1 branch
   in M0 ([W0 §6.2] asks for it), and M1 re-measures what each PR text quotes.

**Order.** U1 first and at once (before G0; S7 needs the branch). Then U2a (small). Then the
design issues for U2b, U3 and U4, each with its prototype patch and the S12 numbers. The other
proposals (§15.5) are written up; whether each is opened follows G0's go/no-go.

### 12.5 Tests

- Each patch applies to a clean checkout of its tag (`git apply --check`), recorded in the
  ledger with the patch's sha256.
- Each patch carries a host-only test that fails without the change (named in the ledger).
- The ledger parses under L1-J's schema (`cargo xtask upstream check --offline`).

### 12.6 Commits

1. `feat(upstream): add the scriptrs cache-budget patch` (now, before G0)
2. `docs(upstream): record upstream proposals with their evidence`
3. `feat(upstream): add the device-selection patches`
4. `docs(upstream): draft the device-input proposals`

### 12.7 Acceptance

Each item states the upstream code path, our measured need, and whether v0.8.0 works without it
[MP §9]. U1 is ready for the coordinator to open before M0's S7 leg. U2–U4 are ready to open
when G0's numbers are in.

### 12.8 Metric and measurement

- **U1 moves** Parakeet's resident VRAM: from half of the free memory at load to the profile's
  `cache_budget_mb`. Measured by S7 (three load orders; the patched branch is the third) and
  re-checked in G2.
- **U3 and U4 move** H2D bytes per audio hour for diarization and Parakeet towards the 121 MB
  budget, and remove the CPU front-end seconds S12 measured. Measured by
  `ot_engine_h2d_bytes_total` on the path once it lands (G3, G5).
- **U2 moves** nothing by itself; it removes the one-process-per-card constraint and lets the
  engine set stream priorities (Wave 4).

### 12.9 Agent

opus / high.

---

## 13. L1-J: fork ledger and the pin checker

### 13.1 Why

D6a allows a one-patch pinned fork of scriptrs if U1 is not merged by Wave 2, and D16 extends
that to the device-input patches at Wave 3. A fork is only safe if the pin provably equals an
upstream tag plus exactly the listed patches, each linked to its upstream PR. This lane builds
that proof before the first fork exists.

### 13.2 Read first

- The Cargo Book, "Overriding Dependencies" (`[patch]`, and the warning for an unused patch):
  https://doc.rust-lang.org/cargo/reference/overriding-dependencies.html
- cargo-deny `[sources]` (`allow-git`): https://embarkstudios.github.io/cargo-deny/checks/sources/cfg.html
- diar-native's `vendor/` and `patches/` arrangement and its lesson [MP §11 D6]: a fork adds
  rebase cost on a fast-moving, single-maintainer crate.
- `git` plumbing used by the check: `git apply`, `git write-tree`, `git rev-parse <rev>^{tree}`.

### 13.3 Files

- `engine/upstream/pins.toml`:

  ```toml
  [[crate]]
  name = "scriptrs"
  upstream_repo = "https://github.com/avencera/scriptrs"
  upstream_tag = "v0.5.1"
  upstream_commit = "<sha>"
  fork_repo = ""            # empty until a fork is active
  fork_rev = ""
  [[crate.patch]]
  file = "patches/scriptrs/0001-explicit-cache-budget.patch"
  sha256 = "<sha256>"
  upstream_pr = ""          # URL once opened
  fork_by = "wave-2"
  ```

- `engine/xtask/src/upstream.rs`: `cargo xtask upstream check [--offline]`.
- `.github/workflows/engine.yml`: the online check as a step.
- `engine/xtask/tests/upstream_check.rs`.

### 13.4 Behaviour

- **Offline check** (hooks, lanes): `pins.toml` parses; every listed patch file exists and
  matches its sha256; every patch file under `patches/<crate>/` (outside `draft/`) is listed;
  `engine/Cargo.toml` has a `[patch.crates-io]` entry for a crate **if and only if** its
  `fork_rev` is set, and the entry's `rev` equals it; `deny.toml` allows exactly the listed
  fork repositories as git sources.
- **Online check** (CI): for each active fork, clone upstream at `upstream_commit`, apply the
  listed patches in order, and compare the resulting tree hash with `fork_rev^{tree}`. Any
  difference fails with the paths that differ.
- **No fork is activated in Wave 1.** No crate in the workspace depends on scriptrs yet, and
  Cargo warns about a patch nothing uses. L2-A sets `fork_repo`, `fork_rev` and the `[patch]`
  entry in its first commit if U1 is still unmerged at the start of Wave 2; this checker is
  what makes that one-line change safe.

### 13.5 Tests (red first)

With two tiny git repositories created in a temporary directory by the test:

- `unlisted_patch_fails` (the acceptance test of [MP §9]): the "fork" carries one commit that is
  not in `pins.toml`. **Watch it fail** against a checker that compares only the listed files.
- `listed_patches_reproduce_the_fork_tree` passes; `patch_out_of_order_fails`;
  `patch_sha_mismatch_fails`; `patch_entry_without_fork_rev_fails`;
  `fork_rev_without_patch_entry_fails`; `draft_patches_are_ignored`.

### 13.6 Commands

```bash
cd .claude/worktrees/L1-J
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L1-J
(cd engine && cargo test -p xtask --locked && cargo xtask upstream check --offline)
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0...HEAD)
```

### 13.7 Commits

1. `chore(upstream): add the pin ledger and its checker`
2. `chore(ci): verify fork pins against upstream tags`

### 13.8 Acceptance

The unlisted-patch test was watched red and is green; the offline check passes on the tree with
no active fork; the CI step exists and is skipped cleanly when no fork is active.

### 13.9 Metric and measurement

**Moves** nothing at run time. It bounds a cost: the number of carried patches (reported by the
check; 0 in Wave 1, at most 1 at Wave 2, at most 4 at Wave 3) and that each has an upstream PR.
The count is a line in each wave's exit notes.

### 13.10 Agent

sonnet / medium.

---

## 14. L1-K: engine configuration and GPU profiles

### 14.1 Why

Model placement, batch sizes, queue bounds and budgets differ per card. They must be data, typed
and validated, with a misspelt key failing at start, and with the running configuration
identifiable from outside [MP §3.11.4]. Every other lane reads its numbers from here.

### 14.2 Read first

- [MP §3.11.4] and its sample profile; §2.4 of this plan; L0-G's provisional
  `rtx3080ti-12g` table in `go-no-go.md`.
- `figment` docs.rs: `Figment`, the `Toml`, `Env` and `Serialized` providers, merge order,
  `Env::prefixed(..).split("__")`, and how its errors name the source of a bad value. Also the
  `config` crate's docs, for the comparison. Recommended: `figment`, because its errors carry
  the provider and key path, which is what an operator needs when a layer is wrong.
- serde: container attributes (`deny_unknown_fields`, and that it cannot be combined with
  `flatten`): https://serde.rs/container-attrs.html
- `clap` derive docs for the subcommands.
- `backend/app/core/constants.py` and the root `CLAUDE.md` rule on DB-backed settings: which
  knobs are **not** engine config (anything user-facing).

### 14.3 Files

```text
engine/crates/ot-engine-config/src/
  lib.rs
  schema.rs      the structs of §2.4, each #[serde(deny_unknown_fields)], every field documented
  load.rs        layered loading
  profile.rs     profile table and auto-selection
  validate.rs    budget and range checks
  hash.rs        canonical serialisation and sha256
engine/config/defaults.toml
engine/config/profiles/{rtx3080ti-12g,a6000-48g,l4-24g,a10g-24g,t4-16g,cpu}.toml
engine/crates/ot-engine-server/src/config_cli.rs    `ot-engine config check <file>` and `config print --effective`
engine/crates/ot-engine-config/tests/{load.rs,validate.rs,profiles.rs,props.rs}
```

### 14.4 Behaviour

```rust
pub struct LoadInputs<'a> {
    pub operator_file: Option<&'a std::path::Path>,   // <models volume>/engine/engine.toml
    pub env: &'a dyn EnvSource,                        // OT_ENGINE__<SECTION>__<KEY>
    pub gpu: Option<GpuFacts>,                         // name and total MB, from ot-engine-gpu; None on CPU
}
pub struct Loaded { pub config: EngineConfig, pub profile: String, pub sha256: String,
                    pub sources: Vec<LayerInfo> }
pub fn load(inputs: &LoadInputs<'_>) -> Result<Loaded, ConfigError>;
pub fn check_file(path: &std::path::Path) -> Result<(), ConfigError>;
```

- **Precedence**, lowest first: compiled-in `defaults.toml` < the profile < the operator file <
  environment. Per-request fields are clamped by the config's maxima at the edge (L1-C); the
  config crate exposes the maxima, not the clamping.
- **Profile selection.** `gpu.profile = "auto"` matches `GpuFacts` against a table (a device
  name pattern and a total-memory range per profile). No GPU → `cpu`. A card that matches no
  row is an error that lists the known profiles and says how to name one explicitly. An
  explicit name always wins.
- **Validation.**
  - Σ over pinned models of `vram.weights_mb + vram.workspace_mb`, plus `pcm_arena_mb`,
    `headroom_mb` and `reserved_external_mb`, must be ≤ `vram_budget_mb`.
  - `vram_budget_mb` ≤ the card's total (when `GpuFacts` is present).
  - `shutdown.drain_s` is positive; every queue and edge capacity is ≥ 1; `backfill_min_share`
    is in `[0, 0.5]`; delays and timeouts are within documented ranges.
  - Every error names the key path, the value and the layer it came from.
- **Environment overrides address the fixed sections only.** Model ids contain `-` and `.`,
  which are not valid in environment variable names, so model tables are overridden in the
  operator file. An `OT_ENGINE__MODELS__…` variable is an error, never silently ignored.
- **The config crate has no NVML, CUDA, tokio or network dependency.** `GpuFacts` is passed in.
- **Identity.** `sha256` is over a canonical serialisation of the effective config (sorted
  keys). The profile name and the hash are in `/healthz`, in `Admin.Capacity` and in
  `ot_engine_config_info`. No secret is ever part of the config: `auth` holds a file path.
- **A key lands with its reader.** The Wave 1 schema is §2.4. The six profiles ship now with
  those sections; later lanes add their sections to the schema and to each profile in the same
  commit as the code that reads them (§21 V13). A profile therefore can never carry a key the
  engine ignores.
- **Values.** `rtx3080ti-12g` takes L0-G's table (S1 for the speakrs figures; S14 for the
  delays). The other five carry the same Wave 1 sections with values scaled by rule and marked
  `# provisional: not measured on this card` (they are measured in M5 and Wave 6).

### 14.5 Tests (red first)

- `unknown_key_is_rejected`, at the top level and inside a nested table. **Watch it fail**
  without `deny_unknown_fields`.
- `over_budget_profile_is_rejected`, and `budget_above_device_total_is_rejected`.
- Property `highest_layer_wins`: for any key and any subset of layers that set it, the effective
  value is the one from the highest layer.
- `env_override_parses_nested_keys` (`OT_ENGINE__GPU__HEADROOM_MB=500`,
  `OT_ENGINE__SERVER__RESULT_TTL_S=60`), and a malformed value names the variable.
- `env_cannot_address_model_tables`: `OT_ENGINE__MODELS__…` is rejected with a message that
  points to the operator file.
- `auto_selection_table`: each known card name and size picks its profile; no GPU picks `cpu`;
  an unknown card is an error.
- `every_shipped_profile_validates`: the test lists the directory, so a new profile file is
  covered without editing the test.
- `defaults_document_every_field`: every schema field appears in `defaults.toml` with a comment
  line above it.
- `hash_is_stable_under_reordering_and_changes_with_any_value` (property).
- Property: arbitrary TOML text never panics the loader.
- CLI: `config check` exits 0 on a good file, 2 on a bad one and prints the key path;
  `config print --effective` round-trips through `check`.

### 14.6 Commands

```bash
cd .claude/worktrees/L1-K
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/L1-K
(cd engine && cargo test -p ot-engine-config --locked \
  && cargo run -p ot-engine-server --features cpu -- config check config/profiles/rtx3080ti-12g.toml \
  && cargo clippy -p ot-engine-config --all-targets -- -D warnings)
scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0...HEAD)
```

### 14.7 Commits

1. `feat(engine): add the typed engine config with layered loading`
2. `feat(engine): validate VRAM budgets and select GPU profiles`
3. `feat(engine): ship the six GPU profiles`
4. `feat(engine): add config check and print commands`

### 14.8 Acceptance

G1's config rows hold as unit tests: `config check` rejects an unknown key and an over-budget
profile; precedence is as stated; every shipped profile validates.

### 14.9 Metric and measurement

- **Moves** nothing by itself; it is where each card's resident set and bounds are stated and
  checked. Exported as `ot_engine_config_info{profile,config_sha256,engine_version}`.
- **Measured:** M1 row E0 confirms that auto-selection picks `rtx3080ti-12g` on GPU 1 (and
  `a6000-48g` on GPU 2 if it is idle), that `/healthz` shows the profile and hash, and that the
  budget check's sum for the profile is within 10% of what row E4 measures. The M1 notes record
  the corrected `vram` figures for the profile.

### 14.10 Agent

sonnet / medium.

---

## 15. Upstream PRs to avencera opened in Wave 1

All are Apache-2.0 (D18), offered upstream first, written by L1-I, opened by the coordinator
with the owner's approval, and tracked in `engine/upstream/UPSTREAM_PRS.md`. If one is not
merged by its date it is carried in a pinned fork under L1-J's check.

### 15.1 U1 — scriptrs: explicit workspace-cache budget (D6a; fork by the start of Wave 2)

- **Problem.** scriptrs sizes its shape caches as half of the device memory that is free when
  the model loads, in two places: the model's `ShapeCache`
  (`src/cuda/model.rs:35` `CACHE_SHARE_DIVISOR`, `:235-237`
  `ShapeCache::new(free / CACHE_SHARE_DIVISOR)`) and the scheduler batcher's encoder cache
  (`src/cuda/batcher.rs:115-123`, `budget: free / CACHE_SHARE_DIVISOR`). `batch_size` and
  `decoder_rows` cap batch shapes but not how many shapes are cached. On an empty 12 GB card
  that is about 5 GB each time it is computed, and the result depends on load order.
- **Change.** A public `CacheBudget` (`ShareOfFree { divisor }`, the default and today's
  behaviour, or `Bytes(n)`), settable when the model is loaded and in `SchedulerConfig`, and
  used at both sites. The existing least-recently-used eviction is unchanged.
- **Tests.** Host-only: both caches honour `Bytes(n)` (a shape that would exceed it evicts the
  least recently used); the default equals the old formula.
- **Evidence in the PR.** S2 (free VRAM before load and after a sweep over six window shapes)
  and S7 (three load orders; resident VRAM with and without the patch).
- **v0.8.0 without it:** only through S7's load-order workaround (load scriptrs last), which is
  fragile once models are evicted and reloaded. This is why D6a permits the fork.

### 15.2 U2 — device selection: scriptrs and speakrs (D16 item S4; fork by the start of Wave 3)

- **U2a, device ordinal (a PR per crate, small).**
  - speakrs: its `CudaRuntime::new(ordinal)` already takes an ordinal
    (`src/inference/cuda/runtime.rs:38`), but the model loaders pass `0`
    (`src/inference/segmentation/cuda.rs:171`; the embedding loader likewise). Add
    `RuntimeConfig::with_cuda_device(ordinal)`, default 0, and pass it through.
  - scriptrs: `CudaRuntime::open(0, Options::default())` in `src/cuda/model.rs:231` and in the
    streaming model's load. Add the ordinal to the load options, default 0.
  - Tests: host-only, using cudakit's `test-support` fixtures (an ordinal beyond the device
    count returns `NoDevice`).
- **U2b, runtime or stream injection (a design issue first, with a prototype patch).** Accept an
  already-open `cudakit` runtime, or at least a caller-provided stream, when loading a model.
  That gives: buffers from our arena in the same context with ordering by our events (needed by
  U3 and U4); and a stream **priority** chosen by the caller, since cudakit creates its streams
  without one (F1) while cudarc can create them with one (F2).
- **Evidence.** S5 (one context shared, concurrent launches, the stream-priority finding).
- **v0.8.0 without it:** yes. One engine process per card with `CUDA_VISIBLE_DEVICES` is the
  design anyway [MP §3.3]. Priorities for upstream streams would not be available to L4-D.

### 15.3 U3 — speakrs: device-resident PCM inputs (D16 item P3; fork by the start of Wave 3)

- **Problem.** speakrs takes the whole recording as a host `&[f32]` and uploads, per batch, the
  audio span the batch covers, once for segmentation and once for the filterbank
  (`src/inference/cuda/segmentation.rs:330-352` `run_span`: `memcpy_htod` then
  `unfold_windows`; `src/inference/embedding/cuda.rs:222-269`). The copies come from the
  caller's pageable memory, and a caller that already has the audio on the device uploads it
  again.
- **Change (design issue with a prototype).** An audio source abstraction for the CUDA modes
  with two forms: the host slice (today), and a **device span provider**: for a sample range,
  the caller returns a device `f32` buffer in the same context and an event to wait on. The
  segmentation `run_span` and the filterbank `compute_span` then skip their own upload and start
  from that buffer (a device-to-device copy into the graph's input buffer outside the capture,
  so the graph contract of cudakit's `capture` is unchanged). CPU and CoreML modes are untouched.
- **Our side.** The DevicePcm arena (L1-G2b) and the `pcm_gather_f32` kernel (L2-M) produce the
  span for each batch from s16 pages.
- **Tests.** Host-only for the plumbing; a GPU test (theirs to run) that the device-input path
  gives bit-identical segmentation logits and embeddings to the host path on one file.
- **Evidence.** S12 (bytes per audio hour speakrs uploads today, pinned against pageable
  throughput) and M1 row E6.
- **v0.8.0 without it:** yes, on the interim path: diarization keeps uploading from the host,
  measured and reported as `memory = upstream`. The H2D ≤ 121 MB budget then applies only to
  the paths that have landed [MP §3.11.1].

### 15.4 U4 — scriptrs: device-resident features (D16 item S5; fork by the start of Wave 3)

- **Problem.** scriptrs computes log-mel on CPU threads (`src/frontend.rs`, `realfft`), stages
  it in pinned memory and uploads it (`src/cuda/encoder.rs`, `mel_host: HostStaging<f32>`). A
  caller with a device front end cannot hand over features that are already on the device, and
  the CPU front end is on the critical path.
- **Change (design issue with a prototype).** An entry point on the encoder batch path, and on
  `TranscriptionScheduler` and the long-form pipeline above it, that accepts prepared windows
  as **device features** (a device tensor view in the same context, its frame count, and an
  event to wait on) in place of audio. Bucketing, batching and the decode lane are unchanged.
- **Our side.** `logmel_parakeet` (L2-M), reading DevicePcm, matching scriptrs' own front end
  within the tolerance S12 records.
- **Tests.** Host-only for the plumbing; a GPU test that tokens are identical for device
  features copied from the CPU front end's output.
- **Evidence.** S12 (CPU front-end seconds per audio hour; feature bytes uploaded per audio
  hour).
- **v0.8.0 without it:** yes, on the interim path (CPU log-mel, host features), measured.

### 15.5 Proposals written in Wave 1, opened only as G0 decides

| # | Crate | Proposal | Trigger to open | v0.8.0 without it |
|---|---|---|---|---|
| U5 | scriptrs | request priority, deadline and per-request fairness in `TranscriptionScheduler` (it serves the oldest request first) | S2's fairness run shows head-of-line blocking, or D15's re-decode engines need live priority (S6b) | yes: L2-A submits bounded slices and rotates jobs |
| U6 | scriptrs, speakrs | an optional gate / step hook and a cancel check between batches | S6 red at G0, or M1 row E10 shows an interactive unit waiting behind a long file for longer than the Wave 4 live budget allows | yes for Wave 1; decides how L4-C shares the diarization models |
| U7 | scriptrs | a per-window result callback | Wave 2 progress events need it | yes (progress per job) |
| U8 | scriptrs | a public scan API over its native Silero VAD | Wave 2 (the Whisper path and live endpointing share one VAD) | no VAD in Rust without it or a second implementation: decide in the Wave 2 plan |
| U9 | scriptrs | pinned cubins for sm_80/86/89, as speakrs ships | G5 cold start with a cold kernel cache misses its target | yes: `CUDA_CACHE_PATH` on the models volume |
| U10 | speakrs | built-in tune recipes for the RTX 3080 Ti and A10G from S1 | S1 done (a data-only PR; open in Wave 1) | yes: the tune file ships on the models volume |
| U11 | speakrs | a batched CUDA path for `EmbeddingModel::embed_batch` (today a loop of single embeds, F7) | M1 row E3/E6 shows `Embed` throughput limits the Wave E migration | yes, slower |

---

## 16. Wave 1 merge order

The coordinator reviews each lane's diff and merges `--no-ff` into `release/v0.8.0`.

1. **L1-A.**
2. **L1-K** and **L1-B**, in either order.
3. **L1-I** commit 1 (any time after it is written; before M0's S7 leg) and **L1-J**.
4. **L1-C.**
5. **L1-G2a.**
6. **L1-D** and **L1-G** (source-only), in either order.
7. **L1-E.**
8. **L1-H**, when the Alembic queue reaches it (one migration lane at a time across all v0.8.0
   plans; `down_revision` is renumbered at merge [MP §14.1]).
9. **L1-F.**
10. **L1-I**'s remaining commits.

Then, before the sweep, three coordinator steps that need a builder container or the network but
no GPU, each a commit:

- `cargo xtask kernels build` in the pinned builder →
  `chore(kernels): build the top-k kernels` (artifact crates, manifest `built`, the `kernels`
  feature on in the GPU image).
- `ot-engine models pull --set diar` and `ot-engine models lock --set diar` in a one-shot
  container → `chore(engine): lock the speakrs model hashes`.
- `engine/tests/media/make_fixtures.sh` with the pinned ffmpeg →
  `test(engine): add the decoder media fixtures`.

**Held:** `v080/L1-G2b-device-pcm` (no worktree; rebased at each wave start; listed in the
tracker).

Review questions for every lane [MP §13]: is there a documented pattern or library for this, and
is it cited? Which metric does it export? Does any handler block? Is every queue bounded and
every network call timed? Who calls each new function? Was the cleanup pass done?

## 17. Wave 1 test sweep (coordinator, once, on the merged tree)

```bash
cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/release-v0.8.0
export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/w1

# 1. Hooks, both tiers, whole tree
scripts/safe-precommit.sh run --all-files
scripts/safe-precommit.sh run --all-files --hook-stage pre-push

# 2. Engine gates (the hooks above ran them on engine/; this is the model-backed and xtask part)
(cd engine && cargo xtask kernels check && cargo xtask upstream check --offline \
  && OT_ENGINE_TEST_MODELS=<models dir>/engine/speakrs/<revision> \
     cargo test --workspace --features cpu --locked -- --include-ignored)

# 3. Images: built ONCE here, reused by everything below
./opentr.sh build --with-engine
#    Trivy on the engine image (the command release.sh scan uses)

# 4. ONE stack, on GPU 1 (GPU 0 is never used); the dry run first, to read the overlay chain
./opentr.sh start dev --fresh v080w1 --gpu-device 1 --no-bindmount --with-engine --dry-run
./opentr.sh start dev --fresh v080w1 --gpu-device 1 --no-bindmount --with-engine

# 5. Backend: the full pre-merge gate, once, against that stack
./scripts/run-integration-tests.sh
python3 scripts/audit-tests.py backend/tests

# 6. The pending-wave tests of L1-D, L1-E, L1-F and L1-H, and the gpu-marked diarization tests
/mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v -m "gpu or integration" \
  backend/tests/integration/test_diarization_parity_gate.py \
  backend/tests/integration/test_diar_native_is_actually_used.py \
  backend/tests/integration/test_diar_native_smoke_live.py \
  backend/tests/integration/test_pipeline_stage_record_plan.py
#    engine-side pending tests run inside the engine container (sandbox, fixture matrix, GPU parity):
./opentr.sh engine --fresh v080w1 selftest --all
```

- **One build, one stack.** Steps 4–6 reuse the images of step 3 and the one `v080w1` fresh
  stack. `run-integration-tests.sh` is pointed at it (its header documents the variables); a
  second stack is not started, and nothing is rebuilt.
- `ot-engine selftest` is the one container-side entry for the pending tests the lanes listed
  (decoder sandbox and fixture matrix, kernel parity on the GPU). L1-C creates the command and
  its case registry; L1-D, L1-G and L1-E register their cases. It exits non-zero on any failure
  and prints one line per case.
- The CPU-only shape runs once: the same `start` without the GPU overlay, the engine on the
  `cpu` profile, `test_diarization_cpu_only.py`.
- A red goes back to **one** lane as code work; after its fix only the failing tests are re-run.
- The stack is left up for M1, then stopped with `./opentr.sh stop --fresh v080w1`.
- No frontend change is in this wave; the pre-push tier's frontend build is the frontend check.

## 18. M1: the coordinator measurement session (GPU 1; GPU 2 only if idle)

Preconditions as [W0 §8.1]: commit, `nvidia-smi` state, host load, **no other compute process on
GPU 1** (ask the owner before stopping the dev stack; never kill anything), one timed leg at a
time. The Python GPU worker of the fresh stack shares GPU 1 with the engine, as it will in
production until Wave 3; rows that isolate the engine say so. Every `ot-engine …` command below
runs as `./opentr.sh engine --fresh v080w1 …`. Results are committed under
`docs/benchmark-results/v080/wave1/`; large raw output goes to the main checkout's git-ignored
`benchmark/results/v080/`, with a sha256 manifest. Every results page quotes the CC BY 4.0
citation for AMI and ICSI.

| Row | What | How (Wave 0 tooling in bold) | Records | Gate |
|---|---|---|---|---|
| E0 | Smoke and identity | `docker inspect` device requests of the `otfresh-v080w1-*` GPU containers; `ot-engine client capacity`; `/healthz` | devices (no GPU 0), profile, config hash, contract version, models state | G1: profile and hash reported |
| E1 | Diarization accuracy, Tier S | upload AMI test-16 and ICSI s8 through the app with `--with-engine` ([W0 §8.3] procedure, `--run-label v080w1_*`); **`export_hypotheses.py`**, **`score_diar_parity.py`**, **`parity_gate.py --family diar`** (or `./opentr.sh bench parity`) | DER and JER at collar 0.25 and 0, per set; provenance `ot-engine/speakrs` for every file; `JobResult` bytes | G1: within +0.5 pp of `baseline/scores_tierS.json` |
| E2 | Diarization speed | **`./opentr.sh bench phase duration_curve --full`** with `BENCH_DIAR_ENGINE=engine`; then `ot-engine client diarize` over `parity_ladder.json` inside the container (the worker idle) | `diarization` stage seconds per file against B2; engine-only RTF per ladder file; stage records of L1-H | G1: ≥ 4× the baseline sidecar on the ladder |
| E3 | `Embed` parity and rate | `ot-engine client embed --windows <S4 list>`; **`spike-embed-drift`**'s comparison script against its vectors in the chosen math mode | min / p1 / p50 cosine over the 134 windows; vectors per second; `quality` distribution | G1: min cosine ≥ 0.999 |
| E4 | VRAM | NVML through the engine's sampler and `nvidia-smi`; engine alone (worker stopped through `./opentr.sh`, not killed) and with the worker | floor after warm-up, peak over the ladder, `vram_lease_error_bytes`, `external` | G1: floor ≤ S1 + 10% |
| E5 | Concurrency (#1180) | **`./opentr.sh bench phase ti_solo --quick`** at conc 1/2/4 with the engine, as B5 | `diarization` wait against `asr`; `model_queue_seconds`; rejections; stage overlap ratio; `edge_blocked_seconds` | recorded; closes #1180's question for the engine |
| E6 | Transfers and utilisation (interim) | **`engine_metrics_snapshot.py`** around the E2 engine-only leg; `nsys profile --trace=cuda` around one 0.5 h file | H2D and D2H bytes per audio hour by `kind`; `pcie_copies` by `memory` (`pageable` must be 0); the estimator against nsys; mean `gpu_utilization`; batch-size histograms; compute seconds by phase | G1: `pageable` = 0 and the estimator within 5% of nsys; values written to `eff.*` |
| E7 | Decode | diarization-only jobs by presigned URL on the four S13 video fixtures and the ladder | first-audio seconds, bytes read ÷ object bytes, audio s per wall s, peak `RssAnon` (engine + child), spool bytes | recorded against [MP §3.11.2] and S13 (the G2 gate) |
| E8 | Cold start and image | `up` → `/readyz` with a cold and a warm `CUDA_CACHE_PATH`; first-job latency on the 0.5 h file; `docker image ls` | seconds, bytes, against B6 | recorded (G5's gate) |
| E9 | `cosine_topk` | `ot-engine selftest --kernels`; `ot-engine client topk-bench` on the S10 grid | exact parity; p50/p95 beside S10's GEMM numbers | G1: parity exact |
| E10 | Head-of-line behind a long unit | a one-window `Embed` every 500 ms while the 4.7 h ladder file diarizes | `Embed` p50/p95/max; `deferred_release_audio_seconds` after a cancel | recorded; input to proposal U6 and to L4-C |
| E11 | GPU 2 (only if idle) | E0, E2 and E4 on the A6000 (`--gpu-device 2`) | the `a6000-48g` auto-selection; RTF and VRAM | recorded |

After M1: the coordinator writes `wave1/README.md` (every number with its command and commit),
updates `engine/config/profiles/rtx3080ti-12g.toml` with the measured `vram` figures, adds the
`eff.*` values to `parity_thresholds.json`, and ticks G1. Stop every stack M1 started; restart
the owner's dev stack only if it ran before, with their approval; delete
`.claude/tmp/cargo-target/w1`.

## 19. Gate G1 (exit of Wave 1)

From [MP §8.2], made checkable. Every item links to its evidence in `wave1/README.md`.

| # | Criterion | Evidence |
|---|---|---|
| 1 | Engine diarization, served through the diar-native-compatible routes, passes the existing behavioural tests with only the endpoint retargeted and the secret header added: `test_diar_native_is_actually_used.py`, `test_diar_native_smoke_live.py`, `test_diarization_parity_gate.py`, `test_diarization_cpu_only.py` (live), and unmodified `test_diar_native_handoff.py`, `test_diar_native_timeout_budget.py`, `test_diarizer_native_embed_window.py`, `test_diar_sidecar_retry_policy.py`, `test_diarizer_native_path_containment.py` (unit) | sweep |
| 2 | DER and JER on AMI test-16 and the ICSI subset within **+0.5 pp absolute** of baseline (collar 0.25, overlap included) | E1 |
| 3 | Engine `Embed` cosine **≥ 0.999** against the S4 reference on the 134 AMI windows | E3 |
| 4 | Diarization alone **≥ 4×** the baseline sidecar speed on the ladder | E2 |
| 5 | VRAM floor of the engine with speakrs only ≤ S1 + 10% | E4 |
| 6 | `ot-engine config check` rejects an unknown key and an over-budget profile; `/healthz` reports the profile and the config hash | L1-K unit tests; E0 |
| 7 | Rust gates (fmt, clippy `-D warnings`, doc, test, deny) green in CI; `xtask kernels check` and `xtask upstream check` green | CI run on the merged commit |
| 8 | Measurability: every metric of §2.5 is present on `/metrics`; H2D and D2H per audio hour are recorded; engine-issued pageable transfers are 0; `cosine_topk` GPU parity is exact | E6, E9 |
| 9 | Safety: no container of the sweep or of M1 reserved GPU 0; no process was killed; the decoder sandbox tests pass | E0; sweep |
| 10 | The upstream PR U1 is open (or its text and branch are with the owner for approval), and U2–U4 are written with their evidence | ledger |

The tests under item 1 that pin the **old sidecar's image wiring** (OpenBLAS bundling, arena
shrink, lite image pairing, overlay wiring) stay green because the sidecar is not removed; they
say nothing about the engine and are not part of the gate (§21 V10).

**On green:** annotated tag `v0.8.0-w1`. Then the coordinator's flip commit makes the engine
overlay auto-load for diarization (§8.4), followed by the targeted tests of L1-F only, and the
tracker and the affected issues (#1171, #1180, #1073, #572) get a comment.
**On red:** the failing rows go back to one lane; M1 re-runs only those rows.

## 20. Standards applied in Wave 1 and how each is checked

| Standard | Lanes | Check |
|---|---|---|
| Rust rules (gates, typed errors, no `unwrap`, `#[expect]`, bounded async, `// SAFETY:`) | every Rust lane | hooks scoped to `engine/**` and CI (L1-A); planted failures watched red; review |
| Layering: core has no transport or GPU types; only the server wires | all | `tests/layering.rs` |
| Kernels: compiled offline, artifacts committed, a host reference and a parity test each | L1-G | `xtask kernels check`; E9 |
| `rules/api.md`: thin handlers, nothing blocks, bounded queues, timeouts, contract generated | L1-B, L1-C, L1-E | drift hook; DAG backpressure test; timeout tests; review question "does any handler block?" |
| `rules/database.md` | L1-H | int key inside and uuid outside; SQL in the repository; one insert per flush; cursor paging; query-plan test; `audit-session-lifetime` |
| `rules/python.md` | L1-B, L1-F, L1-H | `scripts/safe-precommit.sh`, both tiers in the sweep |
| `rules/shell.md` | L1-A, L1-F, L1-H | shellcheck hook; `--help`; static `test_opentr_*` tests |
| `rules/docker.md`: multi-stage, pinned bases, non-root, read-only root, Trivy | L1-A, L1-F | `test_engine_gates_wired.py`; Trivy in the sweep |
| Configuration: typed, unknown keys rejected, infrastructure in TOML and user-facing choices in the DB | L1-K, every lane adding a knob | `config check`; "a key lands with its reader" (review) |
| Efficiency budgets [MP §3.11] | L1-C, L1-D, L1-E, L1-G2 | `eff.*` keys read by `parity_gate.py`; transfer metering tests; E6, E7 |
| Docs before hand-rolling | all | each brief's "Read first"; `Docs:` trailers; review |
| Tests that can fail | all | named red-first tests; `audit-tests.py` in the sweep; property tests for every queue, ledger and parser |
| One test wave per batch | all | §17 once; lanes run light checks only |
| Where files live | all | worktrees and cargo targets under `.claude/`; upstream clones in lane scratch; cleanup pass |
| GPU safety | L1-F, sweep, M1 | the L0-A guard extended to the engine; E0; no SIGKILL anywhere (tests in L1-C and L1-D) |
| Licences (D18, D2) | L1-A, L1-F, L1-G, L1-I | `cargo deny`; `test_notice_attribution.py`; per-crate `license`; no weights in git |

## 21. Deviations from the master plan

Each is a place where this plan differs from `v080_optimization_plan.md`, with the reason. The
master plan should take these as edits when it is next revised.

| # | Master plan says | This plan does | Reason |
|---|---|---|---|
| V1 | [MP §4.4]: `centroids[]`, row i = `SPEAKER_{i:02d}` | gRPC centroids are **keyed by label**; the compat `/diarize` route keeps dense rows and pads a missing label with zeros | speakrs 0.8.1 `speaker_centroids()` can omit a label (F11). A dense array would shift every later speaker's vector onto the wrong label. The Python client already skips a zero-norm row (F18) |
| V2 | [MP §4.5]: `Embed` request carries `math` | no per-request `math`; the mode is config (`embedding_math`) and is reported in the reply's provenance | math is fixed when the model is loaded (F15). Serving both modes means two weight copies |
| V3 | [MP §4.4]: `waveform{peaks, samples_per_peak}` | `waveform` is the three stored resolutions, each `{data, samples, duration, sample_rate}` | that is the shape `_save_waveform_data` stores (F19); one peaks array would need a second conversion in Python |
| V4 | [MP §4.2] has no duration on the request; [MP §4.1] has the version and feature list only on `Capacity` | `JobRequest.declared_duration_s` (optional) and `required_features` on every request | admission charges audio-seconds at submit, before decode knows the duration. `required_features` is what lets an **old** engine reject a newer request, which proto3 cannot do on its own (the G2 contract test) |
| V5 | [MP §3.11.3, L1-E]: per-model dynamic batchers for speakrs segmentation and embedding, formed by the engine | diarization is batched at **file** level (units of 1..N files through speakrs' own batch API); `Embed` requests are coalesced, but each window is one launch on CUDA | `InferenceArtifacts` cannot be built outside speakrs (F6), and `embed_batch` on CUDA is a loop (F7). Window-level cross-request batching needs upstream changes (U6, U11). S14's speakrs "knees" must be read with this: the embedding knee is 1 |
| V6 | [MP §3.4, §3.11.1]: `PcmSpool` is s16; "host RSS per job ≤ 300 MB" | the spool is s16 **or f32**, chosen per job from its consumers; f32 in Waves 1–2. The memory bound is on anonymous memory (engine + decoder child); the spool is file-backed and bounded by `scratch.spool_max_bytes` | speakrs and scriptrs take the whole recording as host f32 (F8). An s16 spool would force a second, f32 materialisation; choosing the format keeps it at one. A mapped file is reclaimable page cache, which a plain RSS number would count |
| V7 | [MP §3.11.1]: "pageable transfers = 0"; interim H2D "0.4–0.65 GB per audio hour" | the 0 applies to transfers the **engine issues** (enforced by type: the only upload path takes pinned memory). Uploads inside upstream crates are counted separately as `memory = upstream`, estimated from window geometry and validated once against nsys | speakrs uploads from the caller's slice, which is pageable (F10); the engine cannot change that without U3. The interim figure is taken from S12 and E6, not from the range in the master plan |
| V8 | [MP §3.8, L1-C]: cancel releases admission; the engine checks the token at window and stage boundaries | a job cancelled inside a diarization unit ends its stream at once (≤ 2 s), but its budget is released when the unit returns; the wait this can cause is measured (E10) | speakrs has no cancel or step hook (it runs a file to completion). Releasing early would over-admit the GPU |
| V9 | [MP §3.4]: the decoder child has "a separate UID" and no network | no separate UID and no network namespace. Instead: no-new-privileges, a seccomp allow-list without socket, open, exec, kill, ptrace or process_vm calls, Landlock with no filesystem access, rlimits, and one inherited channel | the engine container is non-root with every capability dropped (`rules/docker.md`); it cannot change UID or create namespaces. The allow-list removes what a same-UID child could do to its parent |
| V10 | [MP §8.2 G1]: the `test_diar_native_*` tests pass "unchanged (retargeted URL only)" | the compat routes require the internal secret, so the three Python clients send one header; G1 names the behavioural tests that count | an unauthenticated route that reads a path and spends GPU time would be the engine's only open entry point (security plan §1.2 T4). Several `test_diar_native_*` tests pin the old image's wiring and cannot be retargeted |
| V11 | L1-F: replace `native_provision.py`; remove the diar-native stage from `backend/Dockerfile*` "when flipped" | neither in Wave 1. Engine provisioning is `ot-engine models pull|verify|lock`. The sidecar stays buildable until L3-E | the v0.7.0 pipeline must stay runnable until its parity gates pass, and the bench baseline stack (L0-A) starts the sidecar from the backend image. L3-D1/L3-E own the deletion |
| V12 | L1-K depends on L1-C; L1-G2 depends on L1-G and merges with LN-C; NVML sampling and the governor are L2-C | L1-K merges **before** L1-C. L1-G2 is split: part a (NVML, the `Governor` trait with a static ledger, pinned staging) merges in Wave 1 before L1-G and L1-E; part b (DevicePcm) is held as the master plan says | the core reads its bounds from config; G1's VRAM row, the profile auto-selection and the load-time budget check need NVML and a ledger now. L2-C replaces the ledger behind the same trait |
| V13 | [MP §3.11.4]: profiles carry `[live]` and ASR model tables from L1-K on; the budget sums weights and workspaces the sample does not contain | a config key lands with the code that reads it; Wave 1 profiles hold the Wave 1 sections; each model has `vram = { weights_mb, workspace_mb }`; `reserved_external_mb` is set for the Python GPU worker during Waves 1–2 | with `deny_unknown_fields`, a key without a reader is a key the engine silently ignores in effect. The validator needs the per-model figures. The worker still holds Whisper on the same card until Wave 3 |
| V14 | [MP §4.1]: Rust uses `tonic-build`; generated code is committed | Rust types are generated in `build.rs` by `tonic-prost-build` from a `protox` descriptor set (no `protoc`); only the Python stubs are committed and drift-checked | tonic 0.14 moved prost codegen to `tonic-prost-build` (F16). Build-time generation cannot drift, and needs no toolkit |
| V15 | L1-A: driver-only **and `-ct2`** image flavours | one flavour in Wave 1; `-ct2` arrives with L2-B | there is nothing to put in a `-ct2` image before CTranslate2 is a dependency |
| V16 | `Jobs.Submit` orchestration is L2-E | Wave 1 serves `Jobs.Submit` for **diarization-only** requests (`asr.family = EXTERNAL`, no transcript) | L1-C's reattach, cancel and DAG, and L1-D's decode from object storage, would otherwise have no real path to run or to be measured on at G1. L2-E extends the same module |
| V17 | Measurement sessions are M0, M0-N and M5 | adds **M1**; kernel artifacts, model hashes and media fixtures are produced by the coordinator before the sweep | G1 is a measured gate. Lanes run no containers, so anything needing the builder image or the network is a coordinator step ([W0 §6A] precedent) |
| V18 | L1-C: sonnet / high | opus / high | the tracker's model policy puts the engine scheduler on opus; admission, reattach and drain are the concurrency core |
| V19 | [W0 §5.2]: Wave 1 moves the reusable spike parts to `engine/crates/ot-engine-bench/` and deletes the rest | `tools/engine-spikes/` stays as it is; the move happens with L5-A | L0-H (S11) still lives there, M1 re-uses three spike bins, and `ot-engine-bench` is created by L5-A |
| V20 | [MP §4.1], §4.4: `rpc Get(GetRequest) returns (JobEvent)` | `Get` is server-streaming, like `Submit` | a finished result above `result_chunk_bytes` must arrive as `ResultChunk` events there too; one `ResultAssembler` serves both calls (L1-B) |
| V21 | §4.4: `JobRequest` inlines `oneof source { s3; scratch_path; presigned_url }`; `EmbedRequest` names a `Source` | one `Source` message holds the oneof and is used by `JobRequest`, `EmbedRequest` and `RedactRequest` | one definition of where media comes from, and one set of path and host checks in the engine (L1-B) |
| V22 | §4.4: Wave 1 feature `embed`; `FEATURES` names match `^[a-z]+(\.[a-z_]+)+$` | the feature is `embed.windows`; `FEATURES` is the whole v1 vocabulary (adds `jobs.asr`, `jobs.assembly`, `jobs.external_transcript`, `jobs.gender`, `media.redact`), and an engine advertises the subset it serves | `embed` breaks the plan's own name pattern. The Python field table needs a name for every field that changes what the engine does; its test reads the vocabulary from `ot-engine-proto` (L1-B) |
| V23 | §4.4: `JobError { code, retryable, message, retry_after_ms }` | adds `ErrorReason reason`; `ErrorCode` numbers equal the gRPC codes; before the first event the status carries `google.rpc.ErrorInfo` (`reason`, domain `ot-engine.v1`) and `google.rpc.RetryInfo` | the backend keys user-facing messages (`no_audio_track` against `media_unreadable`) and retries off a machine reason, never off text. The richer error model is gRPC's documented one; `grpcio-status` is already pinned (L1-B) |
| V24 | [MP §4.4]: words carry `probability`; centroids `[256]` | `Word.probability` and `Gender.confidence` are `double`; `Centroid.vector` and `EmbedVector.vector` are `float`; `DiarizationOptions` adds `detect_overlap` and `overlap_min_duration_s`; `JobRequest.return_waveform` | Whisper probabilities and the gender confidence are not float32 values, so a float field would round what the mapper must copy; speakrs vectors are float32. Overlap and waveform are per-call choices the `config_snapshot` already holds (L1-B) |

Not deviations, but findings other plans should know:

- **Stream priorities.** cudakit creates its streams without a priority; cudarc can create one
  with a priority (F1, F2). So [MP §3.5] step 2 is available for the engine's own streams and,
  for upstream crates, only through U2b. This pre-answers part of S5.
- **One model runner per model set.** Diarization, `Embed` and, later, live diarization share
  one `&mut` model pair. A long file blocks the others for its whole inference (V8, E10). Wave 4
  must choose between U6 (a hook upstream) and a second, live-only copy through `clone_shared`
  (about 40 MB of weights plus a small workspace); E10 gives the number for that choice.
- **`Embed` throughput for Wave E** is one launch per window until U11; LE-B's throttle and its
  time estimate should use E3's measured vectors per second.

## 22. Carried into the Wave 2 plan

- L2-A's first commit activates the scriptrs fork if U1 is unmerged (L1-J makes it a one-line
  change), and sets the cache budget from the profile.
- L2-C replaces `StaticLedger` with the evicting governor behind `Governor`, and adds the ASR
  model tables and batching keys to the config schema and to each profile.
- L2-E extends `jobs/` from diarization-only to the full DAG; L2-F is the first production
  caller of `engine_client/mapping.py` (remove its vulture whitelist line then).
- L2-M and LN-C are the first consumers of DevicePcm: the lane that reads it merges
  `v080/L1-G2b-device-pcm` with its own first commit.
- The VAD question (U8): scriptrs' Silero is not a public API in 0.5.1; the Wave 2 plan decides
  between the upstream PR and another maintained Silero binding before L2-A and L2-B start.
- The memory bound of V6 and the transfer labels of V7 must be reflected in G2's wording when
  the master plan is revised.
