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

| Language | Format | Lint | Types and contracts | Dead code, duplicates, unused deps | Comments and docs |
|---|---|---|---|---|---|
| **Python** | ruff-format 0.17.6 | ruff 0.17.6, bandit 1.9.4 (`backend/`), ruff `S` for `scripts/`; ratchets for complexity, broad `except`, rule families | mypy 2.4.1, scripts and hidden-mypy ratchets, import-linter | vulture, deptry, jscpd | `guard-docstrings` (ruff `D`, Google) |
| **TypeScript, Svelte, JS** | prettier 3.1.0 with prettier-plugin-svelte 4.2.0 | eslint 10 (plain and type-aware), stylelint 18, style-literals ratchet | svelte-check, TypeScript 6, `noUncheckedIndexedAccess` ratchet | knip (and `--production`), svelte-unused, unused-css, madge cycles, jscpd | no JSDoc rule (see below) |
| **Rust** (`engine/`) | rustfmt | clippy `-D warnings` plus the workspace lint table | rustc | cargo-shear, `unreachable_pub`, `guard-rust-unused-pub`, jscpd | `missing_docs`, rustdoc broken links denied |
| **Rust** (`tools/engine-spikes/`) | rustfmt | clippy `-D warnings` | rustc | cargo-shear | rustdoc warnings denied |
| **Protobuf** | `buf format` 1.76.0 | `buf lint` (STANDARD, ratcheted) | `buf breaking`; generated stubs must match | n/a | n/a |
| **Shell** | shfmt 3.15.0, no excluded file | shellcheck (shellcheck-py 0.12.0.1, warning level) | n/a | shell dead-code and shared-helper guards, jscpd | header comment, `scripts-index-current` |
| **Dockerfile** | n/a | hadolint 2.17.0 (by digest) | n/a | jscpd | n/a |
| **Compose, YAML** | prettier (frontend only) | yamllint 1.38.0 ratchet, check-yaml | `docker compose config` goldens in tests | jscpd | n/a |
| **Helm chart** | n/a | `helm-lint` (chart-testing), `helm-static` (kubeconform, schema) | `values.schema.json` | n/a | `helm-docs-current` |
| **GitHub workflows** | n/a | actionlint 1.7.12, zizmor 1.31.1, check-jsonschema 0.39.0 | every `uses:` pinned to a SHA | n/a | n/a |
| **SQL** | n/a | sqlfluff 4.6.1 ratchet (postgres) | query files planned against the schema by a unit test | jscpd | n/a |
| **Markdown, docs site** | prettier (frontend only) | markdownlint-cli2 0.24.2 ratchet | Docusaurus build, `docs-typecheck` | `guard-doc-references`, `check-cited-paths`, `docs-vs-code` | page budget (`guard-docs-pages`), README budget |
| **CUDA** | none, see below | none | PTX and cubin freshness (`cargo xtask kernels check`) | n/a | n/a |
| **Everywhere** | whitespace, line endings, final newline | gitleaks 8.30.1 (staged and whole tree), conventional commits with one scope, large files | n/a | layout guards per tree | n/a |

## Baselines and allowlists

A baseline (`scripts/guards/baselines/`) freezes old findings and may only shrink; an allowlist
(`scripts/guards/allowlists/`) holds an exception with a written reason a review accepted. A baseline
that reaches zero is named in `baselines/ZERO`, and `guard-baseline-zero` keeps it empty. Every
ratchet guard takes `--empty`, which ignores the baseline and prints the true state. The live count of open entries,
per file, with the lane that empties each, is in
`docs/design/repo-hardening/inventory/convergence.md` (on 2026-12-18: 23 of 50 baselines on `ZERO`).

## Repository security posture

- Secret scanning: gitleaks on staged files and over the whole tree (`check_gitleaks_tree.py`); no
  `.gitleaksignore` entries. GitHub secret scanning and push protection are repository settings,
  switched on when the repository is public.
- OpenSSF Scorecard: `.github/workflows/scorecard.yml` runs on the default branch. No score is recorded
  yet: the workflow has not run on the default branch.
- Dependency audits block on fixable HIGH and CRITICAL (pip-audit, `npm audit`, cargo-deny, Trivy on
  images); an ignore lives in `security/dependency-audit-allowlist.yaml` (empty) or a VEX statement.

## Where each check runs

The hooks are tiered. The commit stage is the fast edit loop; the push stage carries the whole-tree
jobs (the frontend build, `bandit -r`, `docs-vs-code`, `check-cited-paths`, the eslint ratchet). CI runs
**both** tiers (`pre-commit.yml`), except the Rust gates of `engine/`, which `engine.yml` runs through
the same `scripts/engine/engine-cargo-hook.sh` arms (`test_engine_gates_wired.py` fails when they
drift). `scripts/dev/lane-check.sh` runs the fast guards in one command; it does not run the push
stage, so run `scripts/dev/safe-precommit.sh run --all-files --hook-stage pre-push` before a merge.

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
- `missing_debug_implementations` is `deny` in `engine/Cargo.toml`: every public type implements
  `Debug`, and `engine-clippy` fails on one that does not.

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

`shfmt -i 4 -ci` over every tracked shell file; the exclude list is empty. shfmt reads `[key]=` in an array literal as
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
    `ot-engine-core/src/admission.rs`). `engine-clippy` fails on a public type without `Debug`.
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
- **CUDA.** One `.cu` file, in a throwaway spike whose build records the source hash; the engine's own
  kernels are Rust. Reformatting would invalidate the recorded hash for no gain.
- **TypeScript and Svelte documentation rules.** `eslint-plugin-jsdoc` is not a dependency of the
  frontend. Adding it means a new devDependency and lockfile change, which needs an owner decision; until
  then comment quality in the SPA is a review question.
