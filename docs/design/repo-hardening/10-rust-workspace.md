# 10 Rust workspace

- Status: in progress. Phase 1 done: RS-1 (`inventory/engine.md`) and the unused-`pub` guard
  of XL-G5 (plan 12), verified by XL-3. RS-2 is held
- Requirements: R1, R2, R4, R13, R14, R15, R16 ([list](00-requirements.md))
- Depends on: 12
- Work items: RS-1, RS-2, RS-3, RS-4, RS-5

Tracked in this file only. Decisions: [D7, D4, D9](00-structural-decisions.md). Applies the maintainers' Rust standards.
Owns `engine/` and `tools/engine-spikes/`.

Sources: the Cargo reference on workspaces (<https://doc.rust-lang.org/cargo/reference/workspaces.html>) and
on the lints table (<https://doc.rust-lang.org/cargo/reference/manifest.html#the-lints-section>); the
Rust API Guidelines (<https://rust-lang.github.io/api-guidelines/>, `Debug` on public types is
C-DEBUG); the rustc lint listing for `unreachable_pub` and `dead_code`
(<https://doc.rust-lang.org/rustc/lints/listing/>); cargo-shear (<https://github.com/Boshen/cargo-shear>);
cargo-deny (<https://embarkstudios.github.io/cargo-deny/>).

**Paths and commands.** Paths are written as they are at commit 874949b7d. A work item in
phase 3 resolves script paths through the move ledger (`inventory/move-map*.tsv`) first (the engine scripts move to
`scripts/engine/` in phase 2). Every cargo gate goes through `scripts/engine-cargo-hook.sh`
(`fmt`, `clippy`, `shear`, `test`, `doc`, `deny`, `ratchet`, `kernels`), the one entry the hooks
and CI use. A work item exports its own build directory first,
`CARGO_TARGET_DIR=<main checkout>/.claude/tmp/cargo-target/<work item id>`, and the coordinator
removes it at the merge. A work item runs `fmt`, `clippy`, `shear` and `cargo test -p <crate>
--locked` for the crates it touched. The workspace-wide `test` and `doc` arms, the feature legs
and every GPU test are pending the full test run.

## Goal

The engine is the newest and largest single part of the repo and has had no organisation pass.
A contributor should find the crate that does a job from one table, and a contributor should have a
short guide for it.

## Measured

| What | Count |
|---|---|
| `engine/` | 33 crates plus `xtask`; 1,206 Rust files, 278K lines |
| Largest crates | `ot-engine-server` 44.7K lines, `ot-whisper` 42.4K, `ot-engine-live` 22.2K, `ot-engine-asr` 18.3K |
| Name families | 15 `ot-engine-*`; 11 model and numeric crates; 7 kernel-artefact holders (`ot-*-ptx-sm*`) |
| Other workspaces | `engine/kernels` (three crates, own toolchain), `engine/fuzz`, `tools/engine-spikes` (8 crates) and `tools/engine-spikes/whisper-native`: 20.8K lines, 11 pre-commit hooks |
| Layering | `ot-engine-server/tests/layering.rs` reads `cargo metadata` and holds the allowed edges in `allowed_internal()`; a crate missing from it already fails. The crate map the workspace manifest refers to is in a design note that is not in the repo |
| Lints | `unwrap_used`, `expect_used`, `panic`, `allow_attributes` denied workspace-wide; all 34 members inherit the workspace lints; the kernel and fuzz workspaces have no lints table; 0 `#[allow]`; 342 `#[expect]` attributes, each with a reason (294 in `crates` and `xtask`, 138 of those outside tests; 48 in the kernel and fuzz workspaces); 68 `#[ignore]` tests (engine-gpu 21, engine-models 23, engine-oracle 21, engine-manual 3; 55 run in no gate); in `crates` and `xtask`, 92 `unsafe` blocks in 38 files with 94 `SAFETY:` comments; 23 crate roots forbid unsafe code |
| Lint baseline | 8 lines, all `missing_debug_implementations` (61 findings) |
| Duplicates | jscpd, 100 tokens: 105 clones (0.64%); 24 across crates (11 source, 13 with a test side), most between `ot-whisper`, `ot-encoder`, `ot-nn` and `ot-engine-asr`; 18 in-crate source clones |
| Largest source files | 12 of 860 lines or more; the largest is a test of 1,214 lines. None is over the size cap |
| Committed binaries | 24 MB model weights and 6 MB compiled kernels, mostly test fixtures |
| Tracing | The workspace pins `tracing` and `tracing-subscriber`; there is no OpenTelemetry crate |
| `CLAUDE.md` guides | No `CLAUDE.md` under `engine/`; `engine/README.md` 121 lines |
| Engine scripts outside `engine/` | 9 loose `scripts/engine*` files, plus `kernel-builder.sh`, a proto generator, a catalog generator and `scripts/engine_fixtures/` |

The gates are already strong (fmt, clippy, test, doc, deny, shear, a lint ratchet, licence and
upstream checks, all in CI). This plan is about organisation, not about adding lint tools.

## How each standard is checked

| Standard | Check |
|---|---|
| fmt, clippy with warnings denied, doc, test, deny | `engine-fmt`, `engine-clippy`, `engine-doc`, `engine-test`, `engine-deny` hooks and the engine workflow |
| No `unwrap`, `expect` or `panic` outside tests | workspace clippy lints |
| Silencing only with `#[expect(..., reason)]` | `allow_attributes = "deny"` |
| Unsafe behind a documented safe API | `undocumented_unsafe_blocks = "deny"` |
| Exact pins, committed lock; no unused dependency | workspace dependencies; `engine-shear` (cargo-shear) |
| Crate dependency direction | `layering.rs` |
| Every crate inherits the workspace lints | Not checked today: RS-3 adds it to `layering.rs` |
| Duplicates across crates | Not checked today: plan 12, XL-G |
| Bounded channels, timeouts on network calls | Not checked today: RS-1 lists them |

## Work items

### RS-1 Audit (R1, R2)

Phase 1, read-only.

- **Owns:** `docs/design/repo-hardening/inventory/engine.md`.
- **Steps:**
  1. Write the crate map: each crate, its family, its one-line purpose, what it may depend on.
     Compare with `allowed_internal()` in `layering.rs` and with the real dependency graph
     (`cargo metadata --format-version 1 --no-deps`, which compiles nothing).
  2. Read the 24 cross-crate clones and the 12 in-crate source clones: shared helper, generated
     code, or a coincidence. Name the crate a shared helper belongs in, and check that the
     layering allows the new edge.
  3. Same-named public functions and error enums across crates.
  4. Unbounded channels and queues, spawned tasks with no handle, network calls with no timeout,
     blocking work on the async runtime.
  5. `tools/engine-spikes`: which binaries a script still runs, and which code already has a
     copy in `ot-engine-bench`. Known today: the paper benchmark runs `spike-speakrs-diarize`
     (`scripts/paper_bench/programme_legs.py`), and `test_paper_bench_flag_contract.py` reads
     the spike's source. List every other caller, or state there is none.
  6. The 12 large files: one concern or several.
  7. Engine scripts: which need only cargo (candidates for `cargo xtask`).
  8. Public items a library crate exports that no other workspace crate uses. `unreachable_pub`
     is already denied, but rustc cannot see across crates. Evaluate an established tool for
     this (or rustdoc JSON with `cargo metadata`), cite it, and record the count and the list.
  9. The 139 `#[expect]` attributes outside tests: which lint, and whether the code can be
     fixed so the attribute goes. The 85 `#[ignore]` tests: why each is ignored and which gate
     leg runs it (for TST-7's tier map: the coordinator adds the tier lines to
     `scripts/guards/tiers.toml` from this list). RS-1 is the only audit of these two
     attributes: SUP-1a and SUP-1b (plan 15) leave Rust out.
  10. The kernel and fuzz workspaces: which workspace lints they can inherit, and whether
      `engine-shear` and `engine-deny` cover them.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** ten lists with evidence, each row with an owner work item.

### RS-2 Remove the spikes (R1, R4)

**Held (decided 2026-12-17).** The paper benchmark still runs a spike binary, so RS-2 is
skipped in the phase-2 order and waits until the benchmark has run (decision O4). Nothing else
in the plan depends on it. Until then `tools/` stays as one entry of `layout_root.txt` with
that reason, and `guard-root-entries` stays off the `ZERO` list. When the hold lifts, RS-2 runs
alone, between two test waves, on the phase branch that is active then: it edits the hook
config, a workflow and the Dependabot file, which have one owner at a time.

- **Owns:** `tools/**` (deleted); `scripts/engine-spikes-gate.sh` (deleted); in
  `.pre-commit-config.yaml` the 11 `engine-spikes-*` and `whisper-native-*` hooks and the
  `tools/engine-spikes` part of two `files:` patterns near the top; the spike toolchain step in
  `.github/workflows/pre-commit.yml`; the two `tools/engine-spikes` entries of
  `.github/dependabot.yml` and of `scripts/dependency-audit.py`; the `tools/engine-spikes` lines
  of `.gitignore`, `scripts/orphan_check.py` and `scripts/orphan-check.sh`;
  `scripts/paper_bench/programme_legs.py`, `run.py` and `cli.py` (the spike binary directory);
  `backend/tests/unit/test_paper_bench_flag_contract.py`, `test_paper_bench_programme.py` (the
  leg order names the binary) and `test_engine_gates_wired.py` (the spike paths);
  `tools/engine-spikes/whisper-native/py/make_fixtures.py`, moved to `scripts/engine_fixtures/`
  before `tools/` goes (it writes the fixtures of `ot-engine-asr/tests/whisper_words.rs`); the
  spike commands of `engine/upstream/UPSTREAM_PRS.md`, re-pointed at the engine workspace; the
  `tools/engine-spikes/**` per-file ignores of the root `pyproject.toml` and the matching
  entry of `scripts/guards/check_ruff_ratchet.py`; the `tools/engine-spikes/**` line of
  `scripts/guards/tiers.toml`; the spike lines of `scripts/guards/baselines/ruff_families.txt`
  and `test_skips.txt`; the three `Gap` rows that name RS-2 in
  `backend/tests/unit/tooling/test_tool_scope_complete.py`; the spike rows of `docs-site/docs/developer-guide/code-quality.md`; the spike
  build lines of `docs/whitepaper/RUNBOOK.md`; `engine/crates/ot-engine-bench/**` (the moved
  harness); the root allowlist entry for `tools/`. Comments in `engine/` that cite a spike path
  as history are reworded to name the commit, not the path.
- **Steps:**
  1. Move each harness RS-1 found still in use into `ot-engine-bench` as a binary target: a
     pure move first, then the changes that make it build there, in a second commit. Add its
     dependencies to `[workspace.dependencies]` with exact pins.
  2. Re-point the scripts and tests that ran or read the spike: the default binary directory
     becomes the engine's build output, and the flag keeps its name.
  3. Delete `tools/`, the gate script, the hooks (the 11 `engine-spikes-*` and
     `whisper-native-*` stanzas), the CI step, the Dependabot and audit entries, the
     `tiers.toml` line, the ruff ignores and their ratchet entry, the two baseline lines and the
     `Gap` rows in one commit, with `scripts/paper_bench/programme_legs.py` (the spike binary
     path of leg U) re-pointed in step 2.
  4. `rg -n 'engine-spikes|tools/engine' --hidden -g '!.git'` returns only history notes under
     `docs/` and `CHANGELOG.md`.
- **Checks:** `scripts/engine-cargo-hook.sh fmt`, `clippy` and `shear`;
  `cargo test -p ot-engine-bench --locked`; `test_engine_gates_wired.py`,
  `test_paper_bench_flag_contract.py`, `test_dependency_audit.py`; `guard-doc-references`.
- **Guard:** `guard-root-entries` (no `tools/`); `test_engine_gates_wired.py` no longer names a
  spike toolchain.
- **Done:** one product workspace; 11 fewer hooks; the paper benchmark's diarization leg runs
  from the engine workspace.

### RS-3 Crate map and engine `CLAUDE.md` guide (R1)

Phase 3a. RS-4 starts after it has merged: both touch `layering.rs`.

- **Owns:** `engine/README.md`, new `engine/CLAUDE.md`,
  `engine/crates/ot-engine-server/tests/layering.rs`, the comment at the top of
  `engine/Cargo.toml` that points at the missing design note.
- **Steps:**
  1. Put RS-1's crate map in `engine/README.md` as one table between the markers
     `<!-- BEGIN CRATE MAP -->` and `<!-- END CRATE MAP -->`: crate, family, purpose, may
     depend on. The README budget guard of plan 13 does not count the lines between them.
  2. In `layering.rs`, add a test that reads the table and fails when a workspace member is
     missing from it, when a row names a crate that is not a member, or when a row's "may
     depend on" differs from `allowed_internal()`. Watch it fail on a row removed by hand.
  3. Add a test that every member's manifest has `[lints] workspace = true`. Watch it fail on a
     copy of one manifest with the line removed (a fixture, not the real file).
  4. Write `engine/CLAUDE.md` in the D9 shape, at most 200 lines: the three families and where
     a change goes, how to build and test with a build directory outside the tree, the kernel
     workflow, the upstream patch workflow, the GPU test rules. Nothing the README table says.
  5. Point the manifest comment at `engine/README.md`.
- **Checks:** `cargo test -p ot-engine-server --test layering --locked`;
  `scripts/engine-cargo-hook.sh fmt` and `clippy`; `guard-doc-references`; `guard-file-size`.
- **Guard:** the two new layering tests.
- **Done:** adding a crate without a map row fails a test; `engine/CLAUDE.md` is at most 200
  lines.

### RS-4 Duplicates, lint baseline, unused exports (R2, R15)

Phase 3a, after RS-3. One commit per step; each step ends with `--tighten` on its baseline.

- **Owns:** the crates named in RS-1's lists; the rows of `allowed_internal()` and of the README
  crate map for an edge a moved helper adds; `scripts/guards/baselines/rust_lints.txt`; the
  Rust part of the duplicates baseline; the unused-`pub` baseline.
- **Steps:**
  1. `Debug` on the 61 public types of `rust_lints.txt`, crate by crate: derive it, or write a
     manual implementation where a field cannot derive it (a channel, a GPU handle, a trait
     object). A manual implementation never prints a secret or a buffer.
  2. Move each real shared helper to the crate RS-1 named. If the layering does not allow the
     edge, the clone becomes an allowlist entry with that reason; the layering is not loosened
     to remove a clone.
  3. Narrow each unused exported item from RS-1 to `pub(crate)`, so `dead_code` fires, then
     delete what it reports.
  4. Remove each `#[expect]` RS-1 marked fixable by fixing the code.
  5. Split the files RS-1 found to mix concerns: tests first, then the code moved verbatim.
- **Checks:** `cargo test -p <crate> --locked` for each touched crate;
  `scripts/engine-cargo-hook.sh fmt`, `clippy`, `shear` and `ratchet`; the layering test. The
  feature legs and the GPU tests are pending the full test run.
- **Guard:** the Rust duplicates baseline (XL-G), the unused-`pub` baseline, `rust_lints.txt` and
  the Rust suppression count.
- **Done:** `rust_lints.txt`, the Rust duplicates baseline and the unused-`pub` baseline are
  empty and on the `ZERO` list. A clone that is generated code or cannot be shared across the
  layering is an allowlist entry with a reason the phase review accepted, not a baseline line.
- **Stop and report if:** a fix changes a public type of `ot-engine-proto` or a wire format.

### RS-5 Engine tasks and fixtures (R1, R2)

Phase 3b.

- **Owns:** `engine/xtask/**`; the engine scripts under `scripts/engine/`;
  `scripts/run-diarization-gpu-tests.sh`, `scripts/voiceprint-short-clip-eval.sh` and
  `scripts/speaker_bank/run-bank.sh` (the lines that call a removed script); the command line of
  `engine/README.md` that names it; `backend/tests/unit/test_engine_patched_cargo_paths.py`;
  `.github/workflows/engine.yml` and `backend/tests/unit/tooling/test_engine_gates_wired.py`
  (the lines that name a script it removes). It hands the coordinator the changed `entry:`
  lines of the hook config.
- **Steps:**
  1. Turn each cargo-only script from RS-1's list into an `xtask` subcommand with the same
     arguments and exit codes, then delete the script and re-point its callers.
     `scripts/engine-cargo-hook.sh` stays: it is the hooks' and CI's one entry.
  2. Add `cargo xtask fixtures check`: the total size of committed binaries under `engine/`
     may not exceed the number recorded in `engine/xtask/fixtures-budget.txt` (today's total).
     The number only goes down. Watch it fail on a planted file in a test directory.
  3. The 55 ignored engine tests that run in no gate (`inventory/engine.md` list 9): extend
     `scripts/run-diarization-gpu-tests.sh` into one runner for the `engine-gpu` and
     `engine-models` tiers of `scripts/guards/tiers.toml` (`cargo test -- --ignored` per tier),
     and hand the coordinator the test-matrix leg that calls it. The `engine-oracle` tests run
     with their Python oracle; the three `engine-manual` tests follow the actions of list 9
     (the fixture writer becomes an `xtask` subcommand or a script under
     `scripts/engine_fixtures/`).
  4. `scripts/lib/engine-patched-cargo.sh` becomes `cargo xtask patched <cargo args>`; re-point
     every caller: `scripts/run-diarization-gpu-tests.sh`, `scripts/voiceprint-short-clip-eval.sh`,
     `scripts/speaker_bank/run-bank.sh`, `engine/README.md` and
     `backend/tests/unit/test_engine_patched_cargo_paths.py`.
- **Checks:** `cargo test -p xtask --locked`; `shellcheck` on what remains;
  `test_engine_gates_wired.py`.
- **Guard:** the fixture-size check, as an arm of `scripts/engine-cargo-hook.sh kernels` or its
  own arm, wired in CI and the hook; `test_engine_gates_wired.py`.
- **Done:** every remaining engine script needs Docker, the stack, a GPU or a Python oracle
  (the `scripts/engine_fixtures/*.py` generators and the two fixture scripts beside their
  fixtures need neither Docker nor the stack, and stay scripts); every ignored engine test runs
  in a named tier.

## Depends on

Phase 0 guards. RS-3 to RS-5 run beside plans 06, 07 and 08. Plan 09 (OBS-3) follows RS-4.
