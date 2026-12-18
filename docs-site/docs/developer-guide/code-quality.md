---
---

# Code Quality by Language

Every language in the repository has a formatter, a linter and a dead-code check, or a written reason
why it has none. This page is the inventory; `.pre-commit-config.yaml` is the source of truth, and the
[Contributing](contributing.md#pre-commit-hook-pipeline) page covers how to run the hooks.

Two rules hold everywhere:

- **Fix the finding, never silence it.** No `noqa`, `eslint-disable`, `#[allow]` or loosened gate. The
  one exception in Rust is `#[expect(lint, reason = "...")]`, which fails the build when it stops being
  needed.
- **A ratchet may only shrink.** Where a rule already has findings, they are counted in a baseline file
  under `scripts/guards/baselines/` (one line per file and rule, with a written reason). A new finding
  fails, and a fixed one has to be removed from the baseline (`--tighten` does it). New code is
  therefore held to the full rule set.

## The table

| Language | Format | Lint | Types and contracts | Dead code and unused dependencies | Comments and docs |
|---|---|---|---|---|---|
| **Python** | ruff-format 0.17.6 | ruff 0.17.6 (`E F W I N UP B A S SIM PIE`), bandit 1.7.7, ratchets for complexity and broad `except` | mypy 2.4.1, scripts and hidden-mypy ratchets, import-linter | vulture, deptry | Google docstrings: `guard-docstrings` ratchet over ruff `D` |
| **TypeScript, Svelte, JS** | prettier 3.1.0 | eslint (plain and type-aware), stylelint, a11y via svelte | svelte-check, `noUncheckedIndexedAccess` ratchet | knip, svelte-unused, unused-css, madge cycles | no JSDoc rule (see below) |
| **Rust** (`engine/`) | rustfmt | clippy `-D warnings` plus the workspace lint table in `engine/Cargo.toml` | rustc | cargo-shear 1.14.1, `unreachable_pub`, `unused_qualifications` | `missing_docs`, `missing_errors_doc`, `missing_panics_doc`, rustdoc broken links denied |
| **Rust** (`tools/engine-spikes/`) | rustfmt | clippy `-D warnings` | rustc | cargo-shear 1.14.1 | rustdoc warnings denied |
| **Protobuf** (`engine/proto/`) | `buf format` 1.76.0 | `buf lint` (STANDARD, ratcheted) | `buf breaking` (FILE) against the merge base; generated Python stubs must match | n/a | n/a |
| **Shell** | shfmt 3.15.0 | shellcheck 0.9.0 (warning level) | n/a | n/a | n/a |
| **Dockerfile** | n/a | hadolint 2.14.0 | n/a | n/a | n/a |
| **GitHub workflows** | n/a | actionlint 1.7.12, zizmor 1.31.1, check-jsonschema | n/a | n/a | n/a |
| **Markdown** | prettier (frontend only) | markdownlint-cli2 0.24.2, narrow rule set, ratcheted | docusaurus build checks links | `guard-doc-references` (paths that no longer exist) | n/a |
| **TOML, YAML, JSON** | prettier (frontend only) | check-toml, check-yaml, check-json | cargo-deny for `Cargo.toml` sources and licences | n/a | n/a |
| **SQL** | none, see below | none | each query file is planned against the live schema by a unit test | n/a | n/a |
| **CUDA** | none, see below | none | PTX and cubin freshness checked by `cargo xtask kernels check` | n/a | n/a |
| **Everywhere** | trailing whitespace, line endings, final newline | gitleaks, conventional commits, large files, merge markers | n/a | n/a | n/a |

## Where each check runs

The hooks are tiered. The commit stage is the fast edit loop; the push stage carries the whole-tree
jobs. CI runs **both** tiers (`pre-commit.yml`), except the Rust gates of `engine/`, which `engine.yml`
runs through the same `scripts/engine/engine-cargo-hook.sh` arms (`backend/tests/unit/test_engine_gates_wired.py`
fails when a hook and its CI step drift apart). `scripts/dev/lane-check.sh` runs the fast Python and
frontend guards in one command; the guards that need a toolchain pre-commit provisions (buf, markdownlint,
cargo) are run by their hooks.

| Check | Hook id | Stage |
|---|---|---|
| shfmt | `shfmt` | commit |
| buf format, buf lint ratchet | `buf-format`, `buf-lint-ratchet` | commit |
| buf breaking | `buf-breaking` | push (needs history; CI checks out all of it) |
| cargo-shear | `engine-shear`, `engine-spikes-shear`, `whisper-native-shear` | commit |
| Rust lint ratchet | `engine-lint-ratchet` | push |
| docstring ratchet | `guard-docstrings` | commit |
| Markdown ratchet | `guard-markdown` | commit |
| eslint ratchet (now includes `frontend/scripts/`) | `guard-eslint-ratchet` | push |

## Rust

`engine/Cargo.toml` holds the lint table every engine crate inherits (`[lints] workspace = true`):

- clippy: `unwrap_used`, `expect_used`, `panic`, `undocumented_unsafe_blocks`, `await_holding_lock`,
  `allow_attributes` and `allow_attributes_without_reason` (together they make `#[expect]` with a
  reason the only silencer), `dbg_macro`, `todo`, `unimplemented`, `derive_partial_eq_without_eq`, all
  denied; `missing_errors_doc`, `missing_panics_doc` and `too_many_lines` warn, and `-D warnings` makes
  them errors in the gates.
- rustc: `unsafe_op_in_unsafe_fn`, `unreachable_pub`, `unused_qualifications`, `unused_lifetimes`,
  `redundant_lifetimes`, `single_use_lifetimes`, `unused_import_braces`, `unit_bindings` denied;
  `missing_docs` warns.
- `unreachable_pub` is the dead-API check: a `pub` item nothing outside its crate can name is
  `pub(crate)`, and once it is private rustc's dead-code lint reports it when nothing uses it.
- cargo-shear (`cargo shear --locked --deny-warnings`) finds dependencies no source line uses, and ones
  only tests use. Exceptions are `[package.metadata.cargo-shear] ignored` entries with a comment
  saying why the tool cannot see the use (generated code `include!`d from `OUT_DIR`, macro expansions,
  zlib backend selection).
- `engine-lint-ratchet` counts `missing_debug_implementations` per crate (69 public types today) in
  `baselines/rust_lints.txt`.

Evaluated and not adopted: `clippy::pedantic` and `clippy::nursery` as groups (about 2,900 findings,
mostly `missing_const_for_fn`, `doc_markdown`, `must_use_candidate` and numeric `cast_*` lints that need a
judgment each), `trivial_casts` (its own suggestion may need a temporary variable and the unsizing
`as Arc<dyn Trait>` casts it flags are idiomatic), `redundant_pub_crate` (contradicts
`unreachable_pub`) and `print_stdout`/`print_stderr` (the CLI and bench crates print by design).

The `engine/kernels/` sources are outside the lint table on purpose: their text is hashed into the
committed PTX and cubins, and any edit invalidates them until they are rebuilt on a GPU host.

## Protobuf

`engine/proto/buf.yaml` configures buf. `buf lint` (STANDARD) reports no findings on contract v1: the
services, requests and responses were renamed to the STANDARD names (`JobsService`, `SubmitRequest`,
`SubmitResponse`, one response type per RPC) before the contract was first published, so the baseline
`baselines/buf_lint.txt` is empty and any new finding fails. `buf:lint:ignore` comments are deliberately
not used: they hide the next finding of the same rule too.

The wire contract is first published with v0.7.0, so a rename made before then is not a compatibility
concern. `scripts/guards/buf-breaking.sh` therefore compares the proto with its merge base only once a release
tag carries `engine/proto`; before that it reports that and passes. The base is `$BUF_BREAKING_BASE`
(which also skips that check), else `origin/$GITHUB_BASE_REF` on a pull request, else the branch upstream,
else `origin/master`.

## Shell

`shfmt -i 4 -ci`. 29 scripts are excluded in `.pre-commit-config.yaml`, each for a measured reason: unit
tests read their text with regexes (the `case` arms of `opentr.sh`, indentation-anchored function bodies),
or formatting would push them past their `file_size` baseline. To bring one in, update the tests that
parse it or split it, then delete it from the exclude list. shfmt reads `[key]=` in an array literal as
an arithmetic subscript, so an unquoted hyphenated key (`[mock-asr]=`) is rewritten into a different
key; quote such keys.

## Python docstrings

`guard-docstrings` runs ruff's `D` rules with the Google convention over `backend/app`, `backend/scripts`,
`scripts` and `backend/alembic` (tests excluded) and counts findings per file and rule in
`baselines/docstrings.txt`. `noqa` comments cannot hide a finding. Lists a file's findings:

```bash
backend/venv/bin/ruff check --isolated --select D --config 'lint.pydocstyle.convention="google"' path/to/file.py
```

D212, D209, D202, D403 and D416 have a ruff auto-fix; the rest need a written docstring. The generated
gRPC stubs under `backend/app/engine_client/_gen/` are not counted: they copy each proto comment into
a docstring in a layout that breaks D200, D205 and D415 whatever the comment says.

## Markdown

`.markdownlint-cli2.jsonc` enables only rules whose violation is a rendering or navigation defect:
unlabelled code fences, several H1s, a heading with no space after `#`, spaces inside emphasis or code,
malformed tables, links to a heading that does not exist, and empty or undefined links. Blank-line and
line-length style is off: it is thousands of findings of taste.

## Bringing a branch onto these gates

A branch that started before the gates existed meets them when it merges. The findings below are the
ones merging the code that landed after the lint-parity branch's base (the encoders, the Text service, Parakeet, the oracle scripts) produced; fix them in the
code, never in a baseline (a baseline freezes what existed when the gate arrived, nothing newer).

- **Rust.** Run `cargo clippy --fix --allow-dirty --workspace --all-targets` once (it narrows every
  unreachable `pub` to `pub(crate)` and adds `Eq` where it can), then `cargo fmt --all`. A test helper
  module (`tests/common/mod.rs`) takes `pub(crate)` too: a test binary is one crate.
  - `derive_partial_eq_without_eq` added `Eq` to a parent struct on a branch whose child later gained an
    `f64`: remove `Eq` from the parent, the lint does not fire when a field cannot be `Eq`.
  - A type holding a trait object cannot derive `Debug`; write `impl fmt::Debug` with
    `debug_struct(..).finish_non_exhaustive()` and the fields worth printing (see
    `ot-engine-core/src/admission.rs`). `engine-lint-ratchet` fails when a crate's count grows.
  - A new `ignored` entry for cargo-shear needs a reason in a comment, and `cargo shear` reports an
    entry that is no longer needed: delete it. A dependency only `[features]` name is such a case.
  - Generated prost code is `include!`d under a `#![expect(.., reason)]` in `ot-engine-proto`; a new
    message can trip another clippy lint there, and that list is where it is acknowledged.
  - Never run a fixer over `engine/kernels/`; `cargo xtask kernels check` hashes those sources.
- **Protobuf.** New services and messages follow the buf naming rules (`FooService`, `FooRequest` and
  `FooResponse`, one response type per RPC); the baseline is empty and stays so. Regenerate the stubs with `scripts/build/gen-engine-proto.sh`.
- **Shell.** `shfmt -i 4 -ci -w <file>` after quoting any hyphenated `[key-with-dash]=` array key, then
  compare the `[...]=` keys before and after.
- **Python scripts.** Every public function, class and module needs a Google docstring: a summary line
  ending in a period, a blank line, then the description. A module docstring with a backslash is a raw
  string (`r"""`).
- **Markdown.** Two adjacent bracket tags (`[S][M]`) read as a reference link; write `[S] [M]`.

## Decided against

- **TOML formatting (taplo).** It rewrites the hand-aligned, commented arrays in `pyproject.toml`,
  `backend/deptry.toml` and a few others (about 800 changed lines in five files even with every
  auto-expand option off) and adds nothing `check-toml` does not already prove.
- **SQL (sqlfluff).** There are 23 `.sql` files: 20 are replayable perf queries that
  `test_query_review_sql_files.py` plans against the current schema, and 3 are superseded one-offs.
  Migrations are Python (ruff) with raw SQL strings (bandit and the migration-safety guard).
- **CUDA.** One `.cu` file, in a throwaway spike whose build records the source hash; the engine's own
  kernels are Rust. Reformatting would invalidate the recorded hash for no gain.
- **TypeScript and Svelte documentation rules.** `eslint-plugin-jsdoc` is not a dependency of the
  frontend. Adding it means a new devDependency and lockfile change, which needs an owner decision; until
  then comment quality in the SPA is a review question.
