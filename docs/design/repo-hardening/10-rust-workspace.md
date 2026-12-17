# 10 Rust workspace

- Status: planned
- Requirements: R1, R2, R4, R13, R14, R15, R16 ([list](00-requirements.md))
- Depends on: 12
- Work items: RS-1, RS-2, RS-3, RS-4, RS-5

Tracked in this file only. Decisions: [D7, D4, D9](00-structural-decisions.md). Applies the maintainers' Rust standards.
Owns `engine/` and `tools/engine-spikes/`.

Sources: the Cargo reference on workspaces (<https://doc.rust-lang.org/cargo/reference/workspaces.html>); the
Rust API Guidelines (<https://rust-lang.github.io/api-guidelines/>); the rustc lint listing for
`unreachable_pub` and `dead_code` (<https://doc.rust-lang.org/rustc/lints/listing/>).

## Goal

The engine is the newest and largest single part of the repo and has had no organisation pass.
A contributor should find the crate that does a job from one table, and a contributor should have a
short guide for it.

## Measured

| What | Count |
|---|---|
| `engine/` | 33 crates plus `xtask`; 1,206 Rust files, 278K lines |
| Largest crates | `ot-engine-server` 44.7K lines, `ot-whisper` 42.4K, `ot-engine-live` 22.2K, `ot-engine-asr` 18.3K |
| Name families | 13 `ot-engine-*`; 12 model and numeric crates; 8 kernel-artefact holders |
| Other workspaces | `engine/kernels` (own toolchain), `engine/fuzz`, `tools/engine-spikes` (8 crates) and `tools/engine-spikes/whisper-native`: 20.8K lines, 11 pre-commit hooks |
| Layering | `ot-engine-server/tests/layering.rs` reads `cargo metadata`. The crate map it mirrors is in a design note that is not in the repo |
| Lints | `unwrap_used`, `expect_used`, `panic`, `allow_attributes` denied workspace-wide; 0 `#[allow]`; 343 `#[expect]` attributes, each with a reason (295 in `crates` and `xtask`, 139 of those outside tests; 48 in the kernel and fuzz workspaces); 85 `#[ignore]` tests; 81 unsafe sites, 81 `SAFETY:` comments; 22 crates forbid unsafe code |
| Lint baseline | 8 lines, all `missing_debug_implementations` (61 findings) |
| Duplicates | jscpd, 100 tokens: 105 clones (0.64%); 36 outside tests; 24 across crates, most between `ot-whisper`, `ot-encoder`, `ot-nn` and `ot-engine-asr` |
| Largest source files | 13 between 860 and 1,214 lines |
| Committed binaries | 24 MB model weights and 6 MB compiled kernels, mostly test fixtures |
| `CLAUDE.md` guides | No `CLAUDE.md` under `engine/`; `engine/README.md` 121 lines |
| Engine scripts outside `engine/` | 9 loose `scripts/engine-*`, plus `kernel-builder.sh`, a proto generator, a catalog generator and `scripts/engine_fixtures/` |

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
| Duplicates across crates | Not checked today: plan 12, XL-G |
| Bounded channels, timeouts on network calls | Not checked today: RS-1 lists them |

## Work items

### RS-1 Audit (R1, R2)

- **Owns:** `inventory/engine.md`.
- **Steps:**
  1. Write the crate map: each crate, its family, its one-line purpose, what it may depend on.
     Compare with `layering.rs` and with the real dependency graph.
  2. Read the 24 cross-crate clones and the 12 in-crate source clones: shared helper, generated
     code, or a coincidence. Name the crate a shared helper belongs in.
  3. Same-named public functions and error enums across crates.
  4. Unbounded channels and queues, spawned tasks with no handle, network calls with no timeout,
     blocking work on the async runtime.
  5. `tools/engine-spikes`: which binaries the paper benchmark and any script still run; which
     code already has a copy in `ot-engine-bench`.
  6. The 13 large files: one concern or several.
  7. Engine scripts: which need only cargo (candidates for `cargo xtask`).
  8. Public items a library crate exports that no other workspace crate uses. `unreachable_pub`
     is already denied, but rustc cannot see across crates. Evaluate an established tool for
     this (or rustdoc JSON with `cargo metadata`), cite it, and record the count.
  9. The 139 `#[expect]` attributes outside tests: which lint, and whether the code can be
     fixed so the attribute goes. The 85 `#[ignore]` tests: why each is ignored and which gate
     leg runs it (for TST-7's tier map).
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** nine lists with evidence, each row with an owner work item.

### RS-2 Remove the spikes (R1, R4)

- **Owns:** `tools/**`, the 11 `engine-spikes-*` and `whisper-native-*` hooks,
  `scripts/engine-spikes-gate.sh`, the matching CI steps, references in benchmark scripts.
- **Steps:** move each harness RS-1 found still in use into `ot-engine-bench` (pure move, then
  adapt); re-point the scripts that ran spike binaries; delete `tools/`, the hooks and the gate
  script in one commit.
- **Checks:** `cargo test -p ot-engine-bench`; `engine-shear`; `test_engine_gates_wired.py`.
- **Guard:** `guard-root-entries` (no `tools/`).
- **Done:** one product workspace; 11 fewer hooks. If the decision is "keep for now", this work item waits and
  nothing else in the plan depends on it.

### RS-3 Crate map and engine `CLAUDE.md` guide (R1)

- **Owns:** `engine/README.md`, new `engine/CLAUDE.md`, `ot-engine-server/tests/layering.rs`
  (only the part that reads the map).
- **Steps:** put RS-1's crate map in `engine/README.md` as a table; make the layering test fail
  when a workspace member is missing from the table; write `engine/CLAUDE.md` in the D9 shape
  (families and where a change goes, build and test with a build directory outside the repo, the kernel
  workflow, the upstream patch workflow, GPU test rules).
- **Checks:** `cargo test -p ot-engine-server --test layering`; `guard-doc-references`.
- **Guard:** the layering test.
- **Done:** adding a crate without a map row fails a test; `engine/CLAUDE.md` is at most 200 lines.

### RS-4 Duplicates, lint baseline, large files (R2)

- **Owns:** the crates named in RS-1's clone and split lists.
- **Steps:** move each real shared helper to the crate RS-1 named, respecting the layering;
  split the files RS-1 found to mix concerns; add `Debug` to the 61 public types (a manual
  implementation where a field cannot derive it); narrow each unused exported item from RS-1 to
  `pub(crate)`, so `dead_code` fires, then delete what it reports; remove each `#[expect]`
  RS-1 marked fixable by fixing the code.
- **Checks:** `cargo test -p <crate>` for each touched crate; clippy; the layering test. GPU
  tests are pending the full test run.
- **Guard:** the Rust duplicates baseline (XL-G), the unused-`pub` baseline, `rust_lints.txt` and
  the Rust suppression count.
- **Done:** `rust_lints.txt`, the Rust duplicates baseline and the unused-`pub` baseline are
  empty and on the `ZERO` list. A clone that is generated code or cannot be shared across the
  layering is an allowlist entry with a reason the phase review accepted, not a baseline line.

### RS-5 Engine tasks and fixtures (R1, R2)

- **Owns:** `engine/xtask/**`, the engine scripts under `scripts/engine/`, the hook entries that
  call them.
- **Steps:** turn each cargo-only script from RS-1's list into an `xtask` subcommand and delete
  the script; add a size ratchet over committed binaries under `engine/` (start at today's total).
- **Checks:** `cargo test -p xtask`; `shellcheck` on what remains.
- **Guard:** the fixture-size ratchet; `test_engine_gates_wired.py`.
- **Done:** every remaining engine script needs Docker or the stack.

## Depends on

Phase 0 guards. RS-3 to RS-5 run beside plans 06, 07 and 08. Plan 09 (OBS-3) follows RS-4.
