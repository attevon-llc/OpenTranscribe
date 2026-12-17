# 15 Clean-up to zero, whole-repo gates and the release round

- Status: planned
- Requirements: R2, R13, R15, R16, R17, R18 ([list](00-requirements.md))
- Depends on: 02, 12
- Work items: RED-1, XL-B, PY-1, XL-S, XL-N, XL-H, LAY-1, XL-W, REL-1, SUP-1, SCR-1, CMP-1

Tracked in this file only. This plan holds what the owner added on 2026-12-17: every baseline
ends at zero (R15), the hooks pass on the whole repo at every phase exit (R16), the layout is
enforced (R17, [layout standards](00-layout-standards.md)), and what is broken today is fixed
and the app is proven to work (R18). It also folds in the lessons of a sister project that
finished the same kind of clean-up and release round ([README](README.md#lessons-adopted)).

Work items that burn a baseline in one area live in that area's plan. This plan owns the table
that names them, the guards and gates that are not specific to one area, and the release round.

Sources: pre-commit, `run --all-files` and `--hook-stage`
(<https://pre-commit.com/#pre-commit-run>,
<https://pre-commit.com/#confining-hooks-to-run-at-certain-stages>); the tool pages cited in
"Coverage per language" below; Trivy filtering and VEX
(<https://trivy.dev/latest/docs/configuration/filtering/>,
<https://trivy.dev/latest/docs/supply-chain/vex/>).

## Measured (2026-12-17, commit 874949b7d)

Read-only counts with `git ls-files`, `rg` and the baseline files. No suite was run.

### Ratchet baselines: every one ends empty (R15)

28 files under `scripts/guards/baselines/`, 3,118 lines. 13 are empty. "Entries" is lines;
"findings" is the sum of the values.

| Baseline file | Hook id | Entries | Findings | Emptied by | Phase |
|---|---|---|---|---|---|
| `api_boundary.txt` | `guard-api-boundary` | 0 | 0 | Frozen at zero (XL-W) | 0 |
| `broad_except.txt` | `guard-ruff-ratchet` | 2 | 2 | BE-7 | 3a |
| `buf_lint.txt` | `buf-lint-ratchet` | 0 | 0 | Frozen at zero | 0 |
| `complexity.txt` | `guard-ruff-ratchet` | 16 | 336 | SCR-1 (all 16 are under `scripts/`) | 3a |
| `docstrings.txt` | `guard-docstrings` | 1,580 | 3,244 | BE-8c, BE-8d (`services`, 456); BE-8b (`api`, 218); BE-8a (the other `backend/app` packages and `backend/alembic`, 458); JOB-5 (`tasks`, 88); SCR-1 (`scripts`, 360) | 3c; SCR-1 in 3a |
| `duplicates.txt` | `guard-duplicates` | 266 | 430 | TST-4 (`backend/tests`, 134); FE-9 (`frontend/src`, 112, less the nine held screens: FE-3 to FE-5); BE-7 (`backend/app`, 20) | 3c; 3b; 3a |
| `eslint.txt` | `guard-eslint-ratchet` | 90 | 268 | FE-8 | 3c |
| `file_size.txt` | `guard-file-size` | 6 | 6 files | CLI-1 (`opentr.sh`); SH-2 (`update-visual-baselines.sh`, `fetch-rag-eval-data.sh`, `release-tests/lib/guardrails.sh`, `release-tests/test-upgrade.sh`); CTR-3 (`docker-build-push.sh`) | 3a; 4 |
| `hidden_mypy.txt` | `guard-hidden-mypy` | 0 | 0 | Frozen at zero | 0 |
| `knip.txt`, `madge_cycles.txt` | `guard-knip` | 0 | 0 | Frozen at zero | 0 |
| `markdown_lint.txt` | `guard-markdown` | 242 | 553 | DOC-1 (`docs-site/docs` and `docs-site/blog`, 109); DOC-2 (`docs/`, 95, mostly by deleting the file); AUD-2 (READMEs, 17); DOC-3a to DOC-3c (`CLAUDE.md` guides, 10); ROOT-3 (the 11 others, among them a file it deletes) | 0; 2; 5 |
| `migration_safety.txt` | `guard-migration-safety` | 0 | 0 | Frozen at zero | 0 |
| `nuia.txt` | `guard-nuia` | 193 | 835 | FE-8 | 3c |
| `plan_coverage.txt` | `plan-coverage` | 40 | 201 | BE-9a, BE-9b (`services`, 34); BE-9c (`db`, 6) | 3b |
| `process_ids.txt` | `guard-process-ids` | 0 | 0 | Frozen at zero | 0 |
| `query_bounds.txt` | `guard-query-bounds` | 57 | 97 | BE-9a, BE-9b (`services`, 51); BE-9c (4); JOB-4 (`tasks`, 2) | 3b |
| `raw_env.txt` | `guard-raw-env` | 0 | 0 | Frozen at zero | 0 |
| `rust_lints.txt` | `engine-lint-ratchet` | 8 | 61 | RS-4 | 3a |
| `scripts_mypy.txt` | `guard-scripts-mypy` | 3 | 39 | SCR-1 | 3a |
| `size_stats.json` | `guard-size-report` | snapshot | | Not a debt list: a size snapshot. Regenerated at each phase exit; the target is `over_hard` 0 in every group at phase 6 (XL-5) | each |
| `sql_layer.txt` | `guard-sql-layer` | 433 | 1,409 | BE-9a, BE-9b (`services`, 266); BE-9c (the rest of `backend/app` but tasks, 94); JOB-4 (`tasks`, 73) | 3b |
| `style_literals.txt` | `guard-style-literals` | 74 | 128 | FE-6 | 3b |
| `stylelint.txt` | `guard-stylelint` | 0 | 0 | Frozen at zero | 0 |
| `suppressions.txt`, `type_ignore.txt` | `guard-suppressions` | 0 | 0 | Frozen at zero | 0 |
| `svelte_unused.txt` | `guard-svelte-unused` | 0 | 0 | Frozen at zero | 0 |
| `vulture.txt` | `guard-vulture` | 0 | 0 | Frozen at zero | 0 |
| **Total with entries: 14 files** | | **3,010** | | | |

Baselines that the new guards of this work create also end empty:

| New baseline | Created by | Starts at | Emptied by | Phase |
|---|---|---|---|---|
| Rust and shell clones in `duplicates.txt` | XL-G part 1 | 105 and 11 clones | RS-4; SH-1 | 3a |
| YAML, SQL, Dockerfile and Markdown clones | XL-G part 1 | Measured by XL-G | CMP-1 (compose); CTR-3; DOC-1 and AUD-4 to AUD-7 (docs pages) | 3a; 4; 5 |
| Shell helper definitions | XL-G part 2 | Measured by XL-G | SH-1 | 3a |
| Doc paths, commands, routes and setting names | XL-G part 3 | Measured by XL-G | DOC-1, then DOC-3a to DOC-3c | 0; 5 |
| knip production mode | XL-G part 4 | Measured by XL-G | FE-8 | 3c |
| Unused Rust `pub` items | XL-G part 5 | Measured by RS-1 | RS-4 | 3a |
| Endpoint and task usage | XL-G part 6 | Measured by BE-1, JOB-1 | BE-7; JOB-3 | 3a |
| Layout (five rules) | LAY-1 | See [L6](00-layout-standards.md#l6-the-layout-guard) | ROOT-2, ROOT-3, BE-6, FE-2, TST-8 | 2 |
| Suppression counts per kind and tree | XL-S | The table below | The owner of each tree | 3a to 3c |
| Unconditional skips and `xfail` | TST-7 | 16 sites (1 skip decorator, 15 `xfail` mentions) | TST-3, TST-5 | 3a; 3b |
| Lint in the language gaps (YAML, SQL, shell dead code, docs-site scripts) | XL-H | Measured by XL-H | CMP-1; SCR-1; SH-1; DOC-1 | 3a; 0 |
| New ruff rule families | PY-1 | Measured by PY-1 | PY-1 itself (auto-fix), else the tree owners in 3c | 0; 3c |
| README budget, docs page length, screen pages without an image | AUD-2, AUD-3 | 52 READMEs; 55 pages; 31 pages | AUD-2; AUD-4 to AUD-7; AUD-8 | 5 |

**A baseline that reaches zero stays there.** XL-W adds `scripts/guards/baselines/ZERO`, a list
of baseline files that must be empty, and the hook `guard-baseline-zero`, which fails when a
listed file has an entry. The list starts with the 13 empty files and only grows: the work item
that empties a baseline adds its name in the same commit.

### Allowlists: each surviving entry has a reason a review accepted (R15)

| Allowlist | Entries | Audited by | Rule for a survivor |
|---|---|---|---|
| `scripts/guards/allowlists/migration_safety.txt` | 162 | MIG-1 | Applied history only: a revision a release has shipped. No new entry |
| `backend/pyproject.toml` `ignore_imports` | 145 (105 marked for removal) | BE-2 | The 105 go; each of the 40 others states why the edge is by design |
| `scripts/guards/vulture_whitelist.py` | 105 | SUP-1, then BE-7 | The name is reached by a decorator, a string or a framework; checked with `git grep -w`, since the list matches by name |
| `backend/tests/audit-allowlist.txt` | 60 | TST-1, then TST-3 and TST-5 | The test is fixed, or the entry says why the pattern is correct there |
| `.gitleaksignore` | 37 | SUP-1 | A fixture or a documented example; never a live value |
| `scripts/guards/allowlists/doc_references.txt` | 31 | DOC-1 | A deliberate mention of a removed thing, under a version-notes heading |
| `backend/tests/unit/overload_swallow_allowlist.txt` | 23 | BE-7 | The fallback is the feature |
| `backend/tests/e2e/a11y-allowlist.txt` | 11 rules in 98 lines | FE-7 | Waits on a named UX decision |
| `scripts/guards/allowlists/unused_css.txt` | 10 | FE-6 | The class is set from script |
| `scripts/licenses-allowlist.txt` | 9 | DEP-3 | Licence reviewed, with the reviewer's reason |
| `scripts/guards/allowlists/file_size.txt` | 3 | SH-2 | Generated or vendored |
| `scripts/session-lifetime-allowlist.txt` | 1 | JOB-2 | Stated in the entry |
| `security/dependency-audit-allowlist.yaml` | 0 | DEP-5 | Advisory id, reason, expiry (the file enforces it) |
| Tool-level ignores: `.hadolint.yaml` (4 rules), bandit `skips` (5), ruff `ignore` and per-file ignores, mypy `ignore_errors` overrides (2), `deny.toml` ignores, `.dockleignore`, `.github/zizmor.yml` | | CTR-3; PY-1; BE-8a; DEP-5; TST-6 | Each line carries its reason beside it, or the rule is turned on |

### Suppressions in source (R15)

| Kind | Count | Where | Checked today | Audited and burned by |
|---|---|---|---|---|
| `# noqa` | 158 in 88 files | `backend/app` 72, `backend/tests` 79, `scripts` 7 | `guard-suppressions`: needs a code and a reason; ruff `RUF100` removes unused ones | BE-8a to BE-8d, JOB-5, TST-4, SCR-1 |
| `# type: ignore` | 39 in 8 files | `backend/tests` 27, `scripts` 12; none in `backend/app` | `guard-suppressions`, `guard-hidden-mypy`; mypy `warn_unused_ignores` | TST-4, SCR-1 |
| `# nosec` | 122 in 71 files | `backend/app` 53, other `backend` 47, `scripts` 22 | Needs a bandit id; a reason is not required | XL-S (reason required), then the tree owners |
| `# fmt: skip` or `off` | 320 in 113 files | Python | Not checked | XL-S, then the tree owners |
| `pragma: no cover` | 7 in 5 files | Python | Not checked | XL-S, BE-8a to BE-8d |
| `eslint-disable` | 5 | `frontend/src` 4, `docs-site` 1 | Needs a rule name | FE-8 |
| `@ts-expect-error`, `@ts-ignore`, `@ts-nocheck` | 8 in 5 files | frontend | `@ts-ignore` is refused | FE-8 |
| `svelte-ignore` | 4 | `frontend/src` | Needs a rule | FE-8 |
| `stylelint-disable` | 4 | frontend | Not checked | FE-6 |
| Rust `#[allow]` | 0 in `engine/` | | Denied by `clippy::allow_attributes` | None needed |
| Rust `#[expect(..., reason)]` | 343 in 239 files | `engine/crates` and `engine/xtask` 295 (139 outside tests), `engine/kernels` and `engine/fuzz` 48 | A reason is required by `clippy::allow_attributes_without_reason` | RS-4: each outside tests is fixed or its reason is confirmed |
| Rust `#[ignore]` tests | 85 in 39 files | `engine/` | Not counted | TST-7 (tier and count), RS-4 |
| `shellcheck disable` | 114 in 42 files | shell | Not checked | XL-S, then SH-1 and SH-2 |
| `hadolint ignore` | 1 | Dockerfiles | Not checked | CTR-3 |
| `gitleaks:allow` | 39 in 22 files | all | Not checked | SUP-1 |
| Conditional test skips | 346 sites | `pytest.skip(` 187, `skipif` 92, `importorskip` 67 | `audit-tests` (`conditional-skip`, `skipped-test`) | TST-7: the count only falls and every site states a reason |
| `TODO`, `FIXME`, `HACK`, `XXX` | 26 | `backend/tests` 13, `docs/` 6, `scripts` 3, `backend/app` 2, shell 1, `docs-site/docs` 1; none in `frontend/src` or `engine/` | Rust: `clippy::todo` denied | RED-1 lists them; each is done or deleted by its tree owner |

### Where the hooks look

98 hook entries. 70 run at the commit stage by default, 4 are pinned to it, 23 run at the push
stage, 1 at `commit-msg`. 73 set `pass_filenames: false` and scan the whole tracked tree whenever
they are triggered; the other 25 receive the staged files (`ruff`, `ruff-format`, `mypy`,
`prettier`, `shellcheck`, `shfmt`, `hadolint`, `gitleaks`, `actionlint`, the `bandit` commit
leg, `guard-stylelint-staged` and the stock file checks). For those 25, only `--all-files` shows
the whole repo, which is why the phase exit runs it (R16).

Two findings from this measurement:

- **No gate script runs the push stage on all files.** Leg 1.1 of `scripts/test-matrix.sh` runs
  `scripts/safe-precommit.sh run --all-files` only. CI runs both stages
  (`.github/workflows/pre-commit.yml`). REL-1 adds the missing leg.
- **Some code is outside a tool's scope.** `bandit` looks at `backend/` only, so the 511 Python
  files under `scripts/` are not scanned. `mypy` checks `scripts/` in five packages only.
  `guard-vulture` skips `backend/alembic` and `backend/scripts`. Two Python files under
  `engine/crates` are outside every Python hook. The 8 TypeScript files of `docs-site/` have no
  format or lint hook. PY-1 and XL-H close these.

### Drift against the shared standards kit

The maintainers keep one shared kit of standards: hook templates, guard scripts, a scan gate,
migration tests, and a drift report (`standards_drift.py --target <repo> --strict`) that compares
a repo with it. Run on this tree on 2026-12-17 it printed 29 findings. Each is settled here: port
the kit's part, or keep ours and say why.

| Finding | Decision | Work item |
|---|---|---|
| Stock hooks missing: `check-hooks-apply`, `check-useless-excludes` (pre-commit's meta hooks, <https://pre-commit.com/#meta-hooks>), `check-case-conflict`, `detect-private-key` | Add all four | XL-B |
| Hook pins behind the kit: pre-commit-hooks v4.5.0 (kit v6.0.0), gitleaks v8.18.1 (v8.30.1), conventional-pre-commit v3.0.0 (v4.5.0), bandit 1.7.7 (1.9.4), ruff v0.17.5 (v0.17.6), shellcheck-py v0.9.0.6 (v0.11.0.1) | Bump, first thing in phase 0, so later work does not touch the same files twice. Ruff alone in its own commit | XL-B |
| `ruff-check` missing | Ours is the same hook under its old id `ruff`. Rename the id | XL-B |
| `python-use-type-annotations` missing | Add (pygrep-hooks, <https://github.com/pre-commit/pygrep-hooks>) | XL-B |
| `python-check-blanket-noqa`, `python-check-blanket-type-ignore`, `noqa-needs-reason`, `check-suppressions` missing | **Keep ours.** `guard-suppressions` reads Python with `tokenize`, so a string that looks like a comment does not match, and its baseline is already zero. XL-S ports the kinds the kit's copy has and ours lacks | XL-S |
| `check-test-skips`, `check-parity-ledger`, `check-tier-matrix` missing; no `tiers.toml`; no `test_skips.txt` | Port the three guards and the tier file | TST-7 |
| `check-test-assertions` and `test_assertions.txt` missing | **Keep ours.** `audit-tests` has the `no-assertion` and `bare-return` detectors and 19 more | None |
| `docs-vs-code` and `guards.toml` missing | Port `check_docs_vs_code.py` for links, setting names and routes; keep `guard-doc-references` for paths, module paths and CLI commands | XL-G part 3 |
| `max-file-size`, `check-ruff-ratchet` missing | **Keep ours** under their ids, `guard-file-size` and `guard-ruff-ratchet`: same job, and ours also caps a Svelte script block and every `CLAUDE.md` | None |
| `ts-typecheck` missing | **Keep ours.** `frontend-check` runs svelte-check; `guard-nuia` and `guard-svelte-unused` run the stricter TypeScript settings | None |
| `cargo-fmt`, `cargo-clippy`, `cargo-test` missing | **Keep ours** under `engine-fmt`, `engine-clippy`, `engine-test`, which also cover the kernel and fuzz workspaces | None |
| `markdownlint-cli2` missing | **Keep ours.** `guard-markdown` runs markdownlint-cli2 as a ratchet; at zero it is the same gate | None |
| Guards that differ from the kit copy: `_baseline.py`, `check_file_size.py`, `check_suppressions.py`, `check_ruff_ratchet.py` | Compare each with the kit copy. Port what ours lacks, above all one way to run a guard with an empty baseline (`--empty`); keep the rules only ours has | XL-B (`_baseline.py`, `check_file_size.py`), XL-S, PY-1 |
| Alembic with no `test_migrations.py` | Port the kit's template, adapted | MIG-1 |

After phase 0 the drift report must print only the "keep ours" rows above. The coordinator runs
it at every phase exit; a new finding is a work item. Lessons this work teaches go back to the
kit as a rule, a guard or a skill, at each phase exit.

## Coverage per language (R16)

Each language has a formatter, a linter, a dead-code check and a duplication check. "Have" names
the hook id. A gap names the tool, its official page, and the work item.

| Language (tracked files) | Formatter | Linter and types | Dead code | Duplication | Complexity |
|---|---|---|---|---|---|
| Python (5,622) | `ruff-format` | `ruff`, `mypy`, `bandit`, `guard-ruff-ratchet`, `guard-docstrings` | `guard-vulture`, `guard-deptry` | `guard-duplicates` | `guard-ruff-ratchet` (`C901` at 15) |
| TypeScript and Svelte (2,044) | `prettier` | `frontend-check` (ESLint and svelte-check), `eslint-typed`, `guard-eslint-ratchet`, `guard-nuia`, `guard-stylelint` | `guard-knip` (with madge), `guard-svelte-unused`, `guard-unused-css` | `guard-duplicates` | ESLint `complexity` 15, `max-depth` 4, `max-lines-per-function` 150 |
| Rust (1,329) | `engine-fmt` | `engine-clippy`, `engine-lint-ratchet`, `engine-doc` | rustc `dead_code` and `unreachable_pub`, `engine-shear` | **Gap** | clippy `too_many_lines`; `guard-file-size` |
| Shell (254) | `shfmt` | `shellcheck` | **Gap** | **Gap** | `guard-file-size` |
| Dockerfiles (10) | **None exists** | `hadolint` | **Gap** | **Gap** | n/a |
| Compose and YAML (76) | **Gap** | `check-yaml`, `actionlint`, `zizmor`, `check-github-workflows`, `check-dependabot`; `scripts/validate-deployments.sh` | **Gap** | **Gap** | n/a |
| SQL (23 files) and 149 Alembic revisions | **Gap** for `.sql`; revisions are Python | `guard-migration-safety`, `test_alembic_chain.py`; **gap** for `.sql` | **Gap** | **Gap** | n/a |
| Markdown (625) | **Gap** | `guard-markdown` | `guard-doc-references`; the docs build fails on broken links | **Gap** | Page budget (plan 13) |
| Protobuf | `buf-format` | `buf-lint-ratchet`, `buf-breaking` | n/a | n/a | n/a |

How each gap is filled:

| Gap | Tool and official page | Work item |
|---|---|---|
| Duplication in Rust, shell, YAML, SQL, Dockerfiles, Markdown | jscpd, formats `rust`, `bash`, `yaml`, `sql`, `docker`, `markdown` (<https://github.com/kucherenko/jscpd/blob/master/supported_formats.md>). A format jscpd does not list is recorded as not covered, with the reason | XL-G part 1 |
| Rust: `pub` items no other crate uses | The tool RS-1 picks and cites (plan 10) | XL-G part 5 |
| Rust: unused dependencies | Have: `engine-shear` (cargo-shear, <https://github.com/Boshen/cargo-shear>), also for the kernel and fuzz workspaces | XL-H checks every workspace is covered |
| Shell: dead code | ShellCheck SC2329, "this function is never invoked", and SC2317, unreachable command (<https://www.shellcheck.net/wiki/SC2329>, <https://www.shellcheck.net/wiki/SC2317>). SC2329 needs ShellCheck 0.11; the hook pins 0.9 | XL-B bumps the pin; XL-H measures; XL-W wires the baseline |
| Dockerfile: formatter | None is published by Docker or hadolint. The style rules stay with `hadolint` (<https://github.com/hadolint/hadolint>). Stated as a departure from R16 | None |
| Dockerfile: dead code | Docker build checks, `docker build --check` (<https://docs.docker.com/reference/build-checks/>), plus a test that every named stage is used and every `ARG` is read | CTR-3 (`test_dockerfile_rules.py`); the build check runs in the image tier, since it needs Docker |
| YAML: formatter | Prettier, which formats YAML (<https://prettier.io/docs/>). The `prettier` hook is limited to `frontend/` today | XL-H |
| YAML: linter | yamllint (<https://yamllint.readthedocs.io/en/stable/rules.html>), config under `scripts/guards/config/` so the root gains no file | XL-H |
| Compose: dead code | Every overlay is in the overlay table (`test_overlay_table.py`, ROOT-2); every `${NAME}` is documented and read (ENV-3) | ROOT-2, ENV-3 |
| Compose: repeated blocks | Compose fragments and extension fields (<https://docs.docker.com/reference/compose-file/fragments/>, <https://docs.docker.com/reference/compose-file/extension/>) | CMP-1 |
| SQL files: formatter and linter | SQLFluff, `postgres` dialect, `lint` and `format` (<https://docs.sqlfluff.com/en/stable/>) | XL-H |
| SQL files: dead code | ROOT-1 lists each `.sql` file with its caller; one with none is deleted | ROOT-1, ROOT-3 |
| Markdown: formatter | markdownlint-cli2 `--fix` (<https://github.com/DavidAnson/markdownlint-cli2>). Not Prettier: two tools must not reformat the same file | XL-H |
| Markdown: dead pages and images | `guard-docs-pages` (AUD-3) and the unreferenced-image test (AUD-8) | Plan 13 |
| `docs-site/` TypeScript | The frontend's ESLint and Prettier configs, extended to `docs-site/src` | XL-H |
| Windows scripts (5 files) | Not covered. The files are an install contract (C16) and are exercised only by hand. ROOT-1 records this; a linter is added only if a Windows runner is available | Stated exemption |

**No established complexity tool exists for bash.** The Google Shell Style Guide's advice
(functions, a `main`, scripts that stay short) and `guard-file-size` stand in. clippy's
`cognitive_complexity` is in the nursery group and is not adopted
(<https://rust-lang.github.io/rust-clippy/master/index.html#cognitive_complexity>).

## Configuration decisions

A sister project's standards use different settings in places. Each is decided here by the
tool's own docs and this repo's standing rules.

| Topic | Here today | Decision | Why (official page) |
|---|---|---|---|
| Ruff rule set | Two configs: root `pyproject.toml` (10 families, used for `scripts/`) and `backend/pyproject.toml` (12 families) | One config. The root file is the base; `backend/pyproject.toml` uses `extend`. Add families one at a time, by measured count: `C4`, `PT`, `RET`, `PERF`, `DTZ`, `T10`, `ERA`, `ARG`, `PTH`, `RUF`. A family is selected only when its findings are zero | Ruff, "Rule selection": prefer explicit families over `ALL`; config discovery and `extend` (<https://docs.astral.sh/ruff/linter/#rule-selection>, <https://docs.astral.sh/ruff/configuration/#config-file-discovery>) |
| Ruff families not added | | `TID251` (the raw-environment ban) and `BLE`, `C90`, `D`: `guard-raw-env`, `guard-ruff-ratchet` and `guard-docstrings` already own them | One check per concern |
| `[tool.black]` in the root file | Present; black is not installed or run | Deleted | Dead configuration |
| mypy hook environment | `mirrors-mypy` with pinned `additional_dependencies`; `test_precommit_mypy_env_parity.py` keeps the pins equal to the requirements; `guard-hidden-mypy` | Kept. Not switched to a `language: system` hook | pre-commit: a `system` hook gets no environment and depends on what is installed (<https://pre-commit.com/#system>). The risk the sister project hit, a hook that passes because a dependency is missing, is closed here by the parity test. XL-W adds the proof: a type error only a real dependency reveals fails the hook |
| mypy strictness | `check_untyped_defs`, `warn_return_any`, `warn_unused_ignores`, `strict_equality` on; `disallow_untyped_defs` and `disallow_incomplete_defs` off | Turn both on per package, last, in phase 3c, until they are global for `backend/app` | mypy, "Using mypy with an existing codebase" (<https://mypy.readthedocs.io/en/stable/existing_code.html>) |
| mypy on Alembic revisions | `ignore_errors = true` | Kept for shipped revisions; new revisions are checked, through an override that lists only the shipped ones | A shipped revision is frozen |
| Bandit skips | `B101`, `B404`, `B601`, `B607`, `B608` skipped for every file; the hook scans `backend/` only | Keep `B101` and `B404`. Turn `B601`, `B607` and `B608` back on and review each site: fix, or `# nosec <id>` with a reason. Scan `scripts/` too | Bandit, configuration: a `skips` entry turns a test off everywhere; a reviewed site uses `# nosec` (<https://bandit.readthedocs.io/en/latest/config.html>) |
| pytest timeout | `--timeout=300`, about five times the slowest test measured (54.6 s) | Kept; re-measured from `--durations` in the first full run and tightened by TST-5 | pytest-timeout (<https://github.com/pytest-dev/pytest-timeout>) |
| Coverage floor | `fail_under = 86`, enforced | Kept: stricter than the sister project's | coverage.py, `fail_under` (<https://coverage.readthedocs.io/en/latest/config.html#report-fail-under>) |
| File size caps | 1,000 lines for code, 1,500 for tests, 600 for a Svelte script block, 400 for a `CLAUDE.md` | Kept; the `CLAUDE.md` cap steps down (D9) | The cap is a smoke alarm; the rule is one concern per file |
| Complexity cap | 15, Python and TypeScript | Kept | ESLint `complexity` (<https://eslint.org/docs/latest/rules/complexity>); ruff `C901` |
| Constraint names in migrations | No SQLAlchemy `naming_convention` (`backend/app/db/base.py`: adding one would rename existing constraints) | Kept. The sister project's "wrap names in `op.f()`" rule applies only under a convention, so it is not copied. Instead every constraint and index a new revision creates has an explicit name (MIG-1) | Alembic, "The Importance of Naming Constraints" and `Operations.f` (<https://alembic.sqlalchemy.org/en/latest/naming.html>, <https://alembic.sqlalchemy.org/en/latest/ops.html#alembic.operations.Operations.f>) |
| Dependency audit as a hook | CI on every pull request, a weekly scan and the release `verify` stage (`scripts/dependency-audit.py`) | Not a pre-commit hook: it needs the network, and "could not run" is a failure by design. It is a line of every phase exit instead | A departure from R13's "pre-commit, test scripts and CI alike", stated here |
| Image scan gate | Blocks on critical findings; reports from medium; exceptions as OpenVEX (`security/vex/`) | Block on high and critical. Each exception is an OpenVEX statement with a justification | Trivy, filtering by severity and VEX (links above). DEP-6 |

## Work items

### RED-1 What is red or broken today (R18)

- **Owns:** `inventory/known-red.tsv`, `inventory/functional-proof.tsv`.
- **Steps:**
  1. Before phase 0 starts, the first full test run (both hook stages on all files, the
     backend, frontend and engine suites, the browser suite) is taken on the untouched tree.
     From its reports list every failing test, every skipped test with its reason, and every
     hook finding.
  2. Add what does not show in a run: each baseline group from the tables above; each
     allowlist entry class; the 26 `TODO` and `FIXME` markers; the known-broken paths. Known
     today: the 0.6.x updater cannot upgrade to 0.7.0 (README); the throwaway-database runner
     with `-n 4` reports "no tests ran" (plan 02); the upgrade scenario records a skipped row
     (plan 04, UPG-1); the installed manager waits on `/health`, which answers before the
     schema is ready, not on `/health/ready`; no gate script runs the push-stage hooks.
  3. Give each row the work item that **fixes** it and the phase. A row whose only answer is a
     guard is not closed. A row no work item covers is reported before phase 1 ends.
  4. Write the functional-proof map: for each path of R18 (stack start from a clean checkout,
     upload, transcript, speakers, search, export, admin, sign-in, sign-in through an identity
     provider) the test ids that prove it today. A path with no test goes to TST-9.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** every row has an owner and a phase; the map has no empty path, or TST-9 has the list.

### XL-B Hook pins, stock hooks and the baseline module (R16)

First in phase 0, alone: a pin bump can reformat files, and the baseline module is imported by
every guard the other authors write.

- **Owns:** `.pre-commit-config.yaml` (until it merges; XL-W owns it at the end of the phase);
  the tool pins in `backend/requirements-dev.txt` that `test_precommit_tool_pin_parity.py`
  compares; `scripts/guards/_baseline.py` and `check_file_size.py`.
- **Steps:**
  1. Read `pre-commit autoupdate` (<https://pre-commit.com/#pre-commit-autoupdate>) and the
     release notes of each hook repo between the two pins.
  2. Bump every pin in the drift table except ruff, in one commit, in the config's existing pin
     style; move the matching venv pins in the same commit. Fix what the new versions report;
     a finding that needs more than a mechanical fix is baselined with a reason and an owner.
  3. Bump ruff in a second commit, with its fixes. If it reformats more than 300 files, stop
     and report.
  4. Rename the hook id `ruff` to `ruff-check` and update every `SKIP` list and test that
     names it. Add the four stock hooks and `python-use-type-annotations`.
  5. Compare `_baseline.py` and `check_file_size.py` with the kit copies. Give every guard that
     uses the module an `--empty` run (ignore the baseline, report the true state) and an
     `--init-baseline` that requires a reason, without changing the format of the existing
     baseline files.
- **Checks:** `scripts/safe-precommit.sh run --files <touched>`; `test_precommit_tool_pin_parity.py`,
  `test_tooling_config_paths.py`, `test_superseded_hook_skips.py`; the guards' own tests.
- **Guard:** the pin parity test; `check-hooks-apply` and `check-useless-excludes`.
- **Done:** the drift report shows no pin behind the kit and no missing stock hook.

### PY-1 One Python lint configuration; rule families; scopes (R15, R16)

- **Owns:** `pyproject.toml` and `backend/pyproject.toml` (the `[tool.ruff*]`, `[tool.bandit]`
  and `[tool.black]` tables only, in phase 0); `scripts/guards/check_ruff_ratchet.py` and its
  baselines; a new `backend/tests/unit/test_tool_scope_complete.py`.
- **Steps:**
  1. Read the Ruff and Bandit pages cited above for the pinned versions.
  2. Compare `check_ruff_ratchet.py` with the shared kit's copy and port what ours lacks. Make
     the root file the one ruff config; `backend/pyproject.toml` keeps only what differs,
     through `extend`. Delete `[tool.black]`. The resolved rule set for `backend/` must not
     lose a rule (`ruff check --show-settings` before and after).
  3. Measure each candidate family with `ruff check --isolated --select <family> --statistics`.
     Where every finding has a safe fix, apply it in one commit per family and select the
     family. If one family would touch more than 300 files, stop and report. Where findings
     need hand work, add the family to `check_ruff_ratchet.py` with a baseline and name the
     tree owners that burn it in phase 3c. A family that would need more than 200 hand fixes is
     recorded as not adopted, with its count.
  4. Bandit: turn `B601`, `B607` and `B608` on; fix or reason each site; hand XL-W the wider
     `files` pattern that adds `scripts/` to the hook. Record the finding counts.
  5. Scope test: every tracked `.py` file is inside the scope of ruff, mypy or its ratchet,
     bandit and vulture, or is on a short list with the reason (generated code, test trees for
     bandit and vulture).
  6. Never use `ruff check --fix --select RUF100` to remove unused `noqa` comments: `--select`
     replaces the configured rules, so every other rule's `noqa` looks unused. Use `--fixable`.
- **Checks:** `scripts/safe-precommit.sh run --files <touched>`; the unit tests of the files
  auto-fixed; `test_tooling_config_paths.py`.
- **Guard:** the scope test; the ratchet baselines.
- **Done:** one ruff config; no dead tool table; no Python file outside a scope without a reason.

### XL-S Suppressions carry a reason, in every language (R15)

- **Owns:** `scripts/guards/check_suppressions.py`, new `baselines/suppression_counts.txt`, new
  `allowlists/suppressions.txt`, the guard's tests.
- **Steps:**
  0. Compare with the shared kit's `check_suppressions.py` and port the kinds it has; keep the
     tokenised Python reader.
  1. Add the kinds the guard does not see: `shellcheck disable`, `hadolint ignore`,
     `stylelint-disable`, `# fmt: skip` and `off`, `pragma: no cover`, `gitleaks:allow`,
     `@ts-expect-error`, `markdownlint-disable`. Each needs a rule and a written reason.
  2. Require a reason on `# nosec` and on `eslint-disable`.
  3. Add a count per kind and tree (`suppression_counts.txt`), which only falls. A new
     suppression fails unless it is in the allowlist with a reason a phase review accepted.
  4. Rust is counted from `#[expect(` outside test code; clippy already requires the reason.
- **Checks:** the guard's tests: a planted suppression of each kind fails; a string that only
  looks like a comment does not; unreadable input fails closed.
- **Guard:** hook `guard-suppressions` (wired by XL-W).
- **Done:** a new suppression of any kind, in any language, fails a commit unless reasoned and
  accepted; the counts in the table above are the baseline.

### XL-N One naming-leak scan (R13)

- **Owns:** new `scripts/guards/check_naming_leaks.py` and its allowlist;
  `scripts/check-lan-hostnames.sh` (replaced, then deleted);
  `.github/workflows/seam-guard.yml` (calls the same script).
- **Steps:** fold the two scans that exist (internal host and user names, a hook; names of the
  commercial edition's vendors, CI only) into one script with one pattern file. The patterns
  are stored encoded, so neither the tree nor its history spells them. No directory is exempt
  from the private-name scan. Keep `guard-process-ids` as it is: it is a different rule.
- **Checks:** a planted name in each scan fails; an allowlisted path with no hit left fails as
  stale.
- **Guard:** hook `guard-naming-leaks`; the workflow runs the same entry.
- **Done:** one script, one hook, the same result in pre-commit and CI; the old script is gone.

### XL-H Fill the language gaps (R16)

- **Owns:** new config files under `scripts/guards/config/` (yamllint, SQLFluff); new
  `scripts/guards/check_yaml_lint.py`, `check_sql_lint.py` and their baselines and tests;
  `frontend/.prettierignore` and the ESLint config lines that add `docs-site/src`.
- **Steps:**
  1. Read each tool page in "How each gap is filled" for the version it pins. Cite the pages in
     the commit message.
  2. For each tool: run it over the whole tree; record the count; write the check as a ratchet
     (the same baseline module as every guard) and name the owner that burns it.
  3. Hand XL-W the hook stanzas, the SC2329 count, and the wider `files`
     patterns for `prettier` (YAML, `docs-site/src`).
  4. Check that `engine-shear` runs for every Rust workspace (`engine`, its kernel workspaces,
     `engine/fuzz`), not only the main one.
- **Checks:** each check fails on a planted finding; each fails closed when its tool is missing.
- **Guard:** hooks `guard-yaml-lint`, `guard-sql-lint` (wired by XL-W).
- **Done:** the coverage table has no gap except the stated Dockerfile-formatter and Windows
  exemptions.

### LAY-1 The layout guard (R17)

- **Owns:** new `scripts/guards/check_layout.py`, its five baselines and tests.
- **Steps:** implement the rules of [L6](00-layout-standards.md#l6-the-layout-guard) from the
  layout standards; write each baseline from today's tree; allow the fixed top-level lists of
  L1, L2 and D1.
- **Checks:** a planted flat module, a planted root file, a kebab-case module in a package and
  a new top-level folder each fail; `--tighten` repairs a stale entry.
- **Guard:** hooks `guard-root-entries`, `guard-scripts-layout`, `guard-backend-layout`,
  `guard-frontend-layout`, `guard-tests-layout` (wired by XL-W).
- **Done:** a file in the wrong place fails a commit in all three trees and at the root.

### XL-W Wire every phase-0 guard (R13, R16)

Runs last in phase 0, alone. XL-B edits the hook config first and XL-W last; in between, the
guard authors (XL-G, XL-S, XL-N, XL-H, LAY-1, TST-7, MIG-1, PY-1) write checks only and never
meet in one file.

- **Owns:** `.pre-commit-config.yaml`, `scripts/lane-check.sh`,
  `.github/workflows/pre-commit.yml` and the CI steps for the new guards, new
  `scripts/guards/baselines/ZERO`, new `scripts/guards/check_baseline_zero.py`,
  `backend/tests/unit/test_precommit_stage_ci_parity.py` (expectations only), and the
  `markers` lists of both pytest tables (after PY-1 has merged).
- **Steps:**
  1. Add each guard's hook stanza as its author handed it over, one commit per guard, with the
     right stage: fast guards at commit, whole-tree jobs over about two minutes at push.
  2. For each hook: plant the violation, run `pre-commit run <id> --all-files`, paste the
     failing output into the commit message, remove the plant.
  3. Add `guard-baseline-zero` and seed `ZERO` with the 13 empty baselines.
  4. Prove the mypy hook is not vacuous: a planted error that only a third-party type reveals
     fails it.
  5. Turn on ShellCheck SC2329 with the count XL-H measured as its baseline (XL-B bumped the
     pin).
  6. Confirm the hooks are installed for all three stages in the main checkout
     (`git rev-parse --git-path hooks`). Never run the install from a worktree.
  7. Run the shared kit's drift report: it prints only the "keep ours" rows of the drift table.
- **Checks:** both stages on all files, run by the coordinator at the phase-0 exit.
- **Guard:** `test_precommit_stage_ci_parity.py`: no hook sits in a stage CI does not run.
- **Done:** every phase-0 guard runs in pre-commit, CI and `lane-check.sh`, each with a recorded
  failing plant.

### REL-1 The gated round: every tier, one pinned commit, one verdict (R16, R18)

- **Owns:** `scripts/test-matrix.sh`,
  `docs-site/docs/developer-guide/full-test-matrix.md` (DOC-1 leaves this page alone),
  `scripts/release/10-preflight.sh` (the account check only).
- **Steps:**
  1. Add leg 1.1b, `scripts/safe-precommit.sh run --all-files --hook-stage pre-push`, and its
     doc row in the same commit.
  2. Add `--expect-head <sha>`: the run refuses a dirty tree or another commit, and writes the
     commit into its report.
  3. Add the dependency audit and the migration tests (MIG-1) to stage 1 if they are not legs.
  4. Make the report one verdict file per run (`status.tsv`: leg, verdict, commit), which the
     release `verify` stage reads. A red leg is never retried into green; a fix round reruns
     only the legs a fix touched, on the new pinned commit.
  5. The release preflight checks the active account with `gh auth status --active`: with
     several accounts stored, the plain form succeeds when any one is signed in.
- **Checks:** the matrix's own tests (`test_test_matrix_execution.py` and its siblings): a doc
  leg with no matrix row still fails; `--expect-head` refuses a dirty tree.
- **Guard:** those tests.
- **Done:** one command runs G0 with both hook stages; the verdict file names the commit and
  every leg.

### SUP-1 Suppression and allowlist audit (R15)

- **Owns:** `inventory/suppressions.tsv`.
- **Steps:** for every suppression in the table above and every allowlist entry: read the code
  and decide `fix` (name the change) or `keep` (write the reason that will sit beside it). Check
  each vulture whitelist name with `git grep -w`: the list matches by name, so one entry can
  hide a dead symbol of the same name elsewhere. Run each guard with an empty baseline to see
  what the committed baseline hides. Assign each row to the work item that owns the file in
  phase 3.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** every row has a verdict and an owner; counts per kind equal the table above.

### SCR-1 Python tooling under `scripts/` (R15, R16)

- **Owns:** `scripts/**/*.py` except `scripts/guards/` (its phase-0 authors) and the files of
  TST-5; the `complexity`, `scripts_mypy` and `scripts/` part of the `docstrings` baselines;
  the scope of `guard-scripts-mypy`.
- **Steps:** split the 16 functions over the complexity cap; fix the 39 mypy errors; widen the
  mypy scope from five packages to all of `scripts/`, fixing what it finds; write the missing
  docstrings; apply SUP-1's rows for these files. Each script keeps its `--help` output.
- **Checks:** each script's tests and self-tests; `--help` before and after.
- **Guard:** the three baselines; `--tighten` after each group.
- **Done:** `complexity.txt` and `scripts_mypy.txt` are empty and on the `ZERO` list; no
  `scripts/` entry is left in `docstrings.txt`.

### CMP-1 Compose and YAML hygiene (R15, R16)

Runs in phase 3a: no other work item edits compose content there.

- **Owns:** the compose files (content, not paths), `monitoring` YAML, the YAML lint and YAML
  duplicate baselines.
- **Steps:**
  1. Read the Compose pages on fragments and extension fields.
  2. Replace repeated blocks with an `x-` extension field and an anchor, where the golden
     config test shows the resolved configuration is unchanged.
  3. Fix the yamllint findings; format with the Prettier hook.
  4. Pin each third-party image by digest, keeping the tag (`postgres`, `redis` and the search
     image are tag-only today). The golden file changes in that commit and only by the digest.
- **Checks:** `test_compose_config_golden.py`; `scripts/validate-deployments.sh`.
- **Guard:** the two baselines; a rule in `test_dockerfile_rules.py` (CTR-3) that every
  external compose image carries a digest.
- **Done:** both baselines empty; every chain resolves as before.

## Phase exit gates (R16, R18)

Run by the coordinator on the integration branch of the phase, once per phase, on one pinned
commit. A work item never runs these.

**Part A, every phase: the whole repo is clean.**

```bash
scripts/safe-precommit.sh run --all-files
scripts/safe-precommit.sh run --all-files --hook-stage pre-push
python3 scripts/dependency-audit.py
```

Then, for each baseline the phase emptied: run its guard with `--empty` and confirm no finding,
and confirm the file is on the `ZERO` list. Then the shared kit's drift report: no finding
beyond the accepted rows.

**Part B, every phase: the app works.** On a stack started from a clean checkout of the same
commit (`./opentr.sh start dev --fresh <name>`; never the stack that holds real data):

| Path | Suite that proves it |
|---|---|
| The stack starts and the schema is at head | `./opentr.sh start dev --fresh <name>`; `./opentr.sh engine healthcheck --ready`; `scripts/e2e/run-e2e-first-run.sh --fresh <name>` |
| Upload, transcript, speakers, search, export | The golden-path test (TST-9), and the integration and GPU tiers of `scripts/run-integration-tests.sh` |
| Admin and sign-in | The browser suite, `scripts/e2e/run-e2e.sh` |
| Sign-in through an identity provider | `scripts/run-auth-e2e.sh --cleanup --skip-pki` |
| Browser smoke | `scripts/e2e/run-e2e-smoke.sh` |

`scripts/run-dev-tests.sh --full --fresh <name>` chains the backend gate, the browser suite and
the frontend check with one report; it is the default command for part B.

| Exit of | Part A | Part B | Also |
|---|---|---|---|
| Phase 0 | Yes | `run-dev-tests.sh --full`; golden path | Engine gates (in the push stage) |
| Phase 1 (read-only) | Yes | Smoke and golden path: no code changed | |
| Phase 2 | Yes | `run-dev-tests.sh --full`; golden path; identity-provider leg | Every image built once; the golden compose test; fresh install, upgrade (both variants, both sources) and offline scenarios, because the layout moved |
| Phases 3a, 3b, 3c | Yes | `run-dev-tests.sh --full`; golden path; the identity-provider leg after 3b (settings moved) | |
| Phase 4 | Yes | `run-dev-tests.sh --full`; golden path; identity-provider leg | Golden config for each footprint chain; one development proof of the `home` chain and of the chart CPU install |
| Phase 5 | Yes | Smoke and golden path | The docs build; link, route and redirect checks |
| Phase 6 | Yes | The release round below | Every guard against an empty baseline |

A red in part A or B goes back to one work item as code work. Only the failing tests are rerun
after the fix; the next phase exit covers the rest.

## The release round (R18)

After phase 6, in this order. Each step runs on one pinned commit (`--expect-head`) and writes
the verdict file.

| Step | Content | Command |
|---|---|---|
| G0 | Hooks on all files, both stages; the release checks; every image built once and scanned; the database tier | `scripts/test-matrix.sh 1 --expect-head <sha>`; `scripts/release.sh preflight <v>`, then its `verify`, `build` and `scan` stages (`scripts/release.sh explain <stage>` prints each contract); the backend suite on a throwaway database with the migration tests (MIG-1) |
| R | The full round: fresh install, the upgrade from the last release (B-doc and B-legacy, from v0.6.1 and v0.6.0), lite, offline, a measured row per footprint, the Helm leg (static, CPU, GPU), the GPU tiers, the full browser suite | `scripts/test-matrix.sh all --expect-head <sha>` and its `pre-release` stage |
| C1 | One fix round: reds go back as code work to one work item each; only the legs the fixes touched are rerun, on the new pinned commit | `scripts/test-matrix.sh --only <leg>` |
| C6 | The final build on the last commit; a fresh install and an upgrade from it; hand-off | The `build`, `scan` and `rehearse` stages of `scripts/release.sh` |

**Nothing is tagged until the owner has driven the app** on the C6 build. The `tag`, `publish`,
`promote` and `finish` stages of `scripts/release.sh` stay behind that.

## Owned files per phase

A work item writes only the paths its "Owns" line lists. The files below are wanted by more than
one work item; each has one owner at a time. Before a phase starts, the coordinator expands every
"Owns" line of the phase with `git ls-files` and confirms no path has two owners in the same
step.

| File or tree | Phase 0 | Phase 2 | Phase 3a | Phase 3b | Phase 3c | Phase 4 | Phase 5 |
|---|---|---|---|---|---|---|---|
| `.pre-commit-config.yaml`, `scripts/lane-check.sh`, the pre-commit workflow | XL-B first, XL-W last | ROOT-3 (paths), then RS-2 | The coordinator (JOB-3's stanza) | The coordinator (ENV-3's stanza) | | The coordinator (DEP-3, DEP-4, DEP-6, K8S-3) | The coordinator (AUD-2, AUD-3, AUD-9) |
| `pyproject.toml` | PY-1 | | | | BE-8a | | |
| `backend/pyproject.toml` | PY-1 | BE-6 (contract paths) | BE-2 | DEP-2 | | | |
| `opentranscribe.sh`, `setup-opentranscribe.sh` | UPG-2 | ROOT-2 | | ENV-3 | | FP-4 | |
| `opentr.sh` | | ROOT-2 | CLI-1 | | | FP-4 | |
| Compose files | | ROOT-2 | CMP-1 | ENV-3 (defaults) | | FP-2 | |
| `release-manifest.txt` | | ROOT-2, then ROOT-3 | | | | FP-4 | |
| `scripts/release-tests/**` | UPG-1 | ROOT-3 (paths) | SH-2 | | | FP-5 | |
| `scripts/test-matrix.sh` and its doc page | REL-1 | ROOT-3 (paths) | | | | K8S-3 | |
| `backend/app` except `tasks` | | BE-6 | BE-3, then BE-7, then BE-2, then BE-4 and BE-5 | BE-9a, BE-9b, BE-9c; then ENV-1 | BE-8a to BE-8d | | |
| `backend/app/tasks` | | BE-6 | JOB-2, then JOB-3 | JOB-4 | JOB-5 | | |
| `backend/tests` | TST-9 (one new file) | TST-8 | TST-3; each item edits the tests of its own code | TST-5 (plumbing) | TST-4 | | |
| `frontend/src` | | FE-2 | | ENV-2a, then ENV-2b; FE-3 to FE-5 after the UX audit; FE-6, FE-7, FE-9 by their file lists | FE-8 | DEP-4 (credits only) | |
| The 12 locale files | | | | ENV-2a, then ENV-2b, then FE-3, FE-4, FE-5 | | DEP-4 | |
| `scripts/**/*.sh` | | ROOT-3 (paths) | SH-1; SH-2 its four files; CLI-1 `scripts/cli/` | TST-5 its two files | | | |
| `scripts/**/*.py` | The guard authors, each its own files | ROOT-3 (paths) | SCR-1 | XL-4 (new files) | | | |
| Dockerfiles | | ROOT-3 (paths) | | DEP-2 (install lines) | | CTR-3 | |
| `docs-site/docs/**` | DOC-1, except REL-1's page | | | ENV-3 (the reference page) | | FP-5, K8S-4, DEP-4 (their new pages) | AUD-4 to AUD-9 |
| `CHANGELOG.md` | DOC-1 | | | | | | AUD-2 |

Rules that come with the table:

- Outside phase 0 and phase 2, a work item that adds a hook hands in its stanza; the
  coordinator adds it at the merge, with the planted-violation proof.
- A step that rewrites references across the tree (ROOT-2, ROOT-3, BE-6, FE-2, TST-8, BE-3) runs
  alone. Phase 2 is serial for that reason, and phase 3a opens with BE-3.
- Conflicts at a merge: keep both deletions in a baseline, then run `--tighten`; never raise a
  value by hand.
- `git commit` and `git merge` are never wrapped in `timeout`: a killed merge leaves a
  half-merged tree.

## Depends on

Plan 12 (the guards of XL-G) and plan 02 (the test-integrity guards). Every other plan burns the
baselines this plan lists for it.
