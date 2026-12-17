# 15 Clean-up to zero, whole-repo gates and the release round

- Status: in progress. Phase 1 done: SUP-1a (`inventory/suppressions-backend.tsv`) and SUP-1b
  (`inventory/suppressions-tooling.tsv`), verified by XL-3
- Requirements: R2, R13, R15, R16, R17, R18 ([list](00-requirements.md))
- Depends on: 02, 12
- Work items: RED-1, XL-B, PY-1a, PY-1b, XL-S, XL-N, XL-H, LAY-1, XL-W, REL-1, SUP-1a, SUP-1b,
  SCR-1, CMP-1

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
| `docstrings.txt` | `guard-docstrings` | 1,580 | 3,244 | BE-8c, BE-8d (`services`, 456); BE-8b (`api`, 218); BE-8a (458: the other `backend/app` packages 299, `backend/alembic` 136, `backend/scripts` 23; in a shipped revision only the docstring is edited, never the code); JOB-5 (`tasks`, 88); SCR-1 (`scripts`, 360) | 3c; SCR-1 in 3a |
| `duplicates.txt` | `guard-duplicates` | 266 | 430 | TST-4 (`backend/tests`, 134); FE-9 (`frontend/src`, 112, of which 80 are tests; less 3 entries in held files: FE-3 to FE-5); BE-7 (`backend/app`, 20) | 3c; 3b; 3a |
| `eslint.txt` | `guard-eslint-ratchet` | 90 | 268 | FE-8 (`frontend/src` 86, `frontend/scripts` 4) | 3c |
| `file_size.txt` | `guard-file-size` | 6 | 6 files | CLI-1 (`opentr.sh`); SH-2 (`update-visual-baselines.sh`, `fetch-rag-eval-data.sh`, `release-tests/lib/guardrails.sh`, `release-tests/test-upgrade.sh`); CTR-4 (`docker-build-push.sh`) | 3a; 4 |
| `hidden_mypy.txt` | `guard-hidden-mypy` | 0 | 0 | Frozen at zero | 0 |
| `knip.txt`, `madge_cycles.txt` | `guard-knip` | 0 | 0 | Frozen at zero | 0 |
| `markdown_lint.txt` | `guard-markdown` | 242 | 553 | DOC-1a and DOC-1b (`docs-site/docs` 91 and `docs-site/blog` 18); DOC-1b (9 loose files, listed in its card; the 3 legal documents are exempted by configuration, not edited); ROOT-3 (2, in the old release plan it deletes); DOC-2 (`docs/`, 95, mostly by deleting the file); AUD-2 (READMEs, 17); DOC-3a to DOC-3c (`CLAUDE.md` guides, 10) | 0; 2; 5 |
| `migration_safety.txt` | `guard-migration-safety` | 0 | 0 | Frozen at zero | 0 |
| `nuia.txt` | `guard-nuia` | 193 | 835 | FE-8 (all 193 are test files; then the flag moves into `frontend/tsconfig.json`) | 3c |
| `plan_coverage.txt` | `plan-coverage` | 40 | 201 | BE-9a, BE-9b (`services`, 34); BE-9c (`db`, 6). The count rises while the SQL work items move statements: every new repository function needs a plan test in the same work item | 3b |
| `process_ids.txt` | `guard-process-ids` | 0 | 0 | Frozen at zero | 0 |
| `query_bounds.txt` | `guard-query-bounds` | 57 | 97 | BE-9a, BE-9b (`services`, 51); BE-9c (4); JOB-4 (`tasks`, 2) | 3b |
| `raw_env.txt` | `guard-raw-env` | 0 | 0 | Frozen at zero | 0 |
| `rust_lints.txt` | `engine-lint-ratchet` | 8 | 61 | RS-4 | 3a |
| `scripts_mypy.txt` | `guard-scripts-mypy` | 3 | 39 | SCR-1 | 3a |
| `size_stats.json` | `guard-size-report` | snapshot | | Not a debt list: a size snapshot. Regenerated at each phase exit; the target is `over_hard` 0 in every group at phase 6 (XL-5) | each |
| `sql_layer.txt` | `guard-sql-layer` | 433 | 1,409 | BE-9a, BE-9b (`services`, 266, less the 3 entries of `system_settings_service.py`, which ENV-1 removes last); BE-9c (the rest of `backend/app` but tasks, 94); JOB-4 (`tasks`, 73). `scim_queries.py` pages by index as its protocol requires (RFC 7644): 2 `offset` sites get a reasoned exemption | 3b |
| `style_literals.txt` | `guard-style-literals` | 74 | 128 | FE-6, less 8 entries in 5 held files (FE-3 to FE-5) and literals with no equal token (the UX audit) | 3b |
| `stylelint.txt` | `guard-stylelint` | 0 | 0 | Frozen at zero | 0 |
| `suppressions.txt`, `type_ignore.txt` | `guard-suppressions` | 0 | 0 | Frozen at zero | 0 |
| `svelte_unused.txt` | `guard-svelte-unused` | 0 | 0 | Frozen at zero | 0 |
| `vulture.txt` | `guard-vulture` | 0 | 0 | Frozen at zero | 0 |
| **Total with entries: 14 files** | | **3,010** | | | |

Baselines that the new guards of this work create also end empty:

| New baseline | Created by | Starts at | Emptied by | Phase |
|---|---|---|---|---|
| Rust and shell clones in `duplicates.txt` | XL-G part 1 | 105 and 11 clones | RS-4; SH-1 | 3a |
| YAML, SQL, Dockerfile and Markdown clones | XL-G part 1 | Measured by XL-G | CMP-1 (compose); CTR-3; DOC-1a, DOC-1b and AUD-4 to AUD-7 (docs pages) | 3a; 4; 5 |
| Shell helper definitions | XL-G part 2 | Measured by XL-G | SH-1 | 3a |
| Doc paths, commands, routes and setting names | XL-G part 3 | Measured by XL-G | DOC-1a and DOC-1b, then DOC-3a to DOC-3c | 0; 5 |
| knip production mode | XL-G part 4 | Measured by XL-G | FE-8 | 3c |
| Unused Rust `pub` items (`rust_unused_pub.txt`) | XL-G5, written after RS-1 reports and wired by the coordinator at the phase-1 exit | Measured by RS-1 | RS-4 | 3a |
| Endpoint and task usage | XL-G part 6 | Measured by BE-1, JOB-1 | BE-7; JOB-3 | 3a |
| Layout (five rules, five files `layout_*.txt`) | LAY-1 | See [L6](00-layout-standards.md#l6-the-layout-guard) | ROOT-2, ROOT-3, BE-6, FE-2, TST-8. The root list keeps two reasoned entries after phase 2: the offline README (AUD-2, phase 5) and `tools/` (RS-2, held until the paper benchmark has run) | 2; 5; RS-2 when its hold lifts |
| Suppression counts per kind and tree (`suppression_counts.txt`) | XL-S | The table below | The owner of each tree | 3a to 3c |
| Suppressions with no written reason, by file (`suppression_reasons.txt`) | XL-S | 556 sites (`# nosec` 122, `# fmt:` 320, `shellcheck disable` 114) | The owner of each tree | 3a to 3c |
| Unconditional skips and `xfail` (`test_skips.txt`, the name the shared kit checks for) | TST-7 | 16 sites (1 skip decorator, 15 `xfail` mentions) | TST-3, TST-5 | 3a; 3b |
| Lint in the language gaps: `yaml_lint.txt`, `sql_lint.txt`, `shell_dead_code.txt` | XL-H | Measured by XL-H | CMP-1 (YAML); ROOT-3 by deleting dead `.sql` files, then SCR-1 (SQL); SH-1 (shell) | 3a |
| New ruff rule families | PY-1b | Measured by PY-1b | PY-1b itself (auto-fix), else the tree owners in 3c | 0; 3c |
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
| `scripts/guards/vulture_whitelist.py` | 105 | SUP-1b, then BE-7 | The name is reached by a decorator, a string or a framework; checked with `git grep -w`, since the list matches by name |
| `backend/tests/audit-allowlist.txt` | 60 | TST-1, then TST-3 and TST-5 | The test is fixed, or the entry says why the pattern is correct there |
| `.gitleaks.toml` allowlists (it replaced `.gitleaksignore` on phase 0) | 9 | SUP-1b, then SCR-1 | Each allowlist has a description, a target rule and the exact value shape; never a live value |
| `scripts/guards/allowlists/doc_references.txt` | 31 | DOC-1a, DOC-1b | A deliberate mention of a removed thing, under a version-notes heading |
| `backend/tests/unit/overload_swallow_allowlist.txt` | 23 | BE-7 | The fallback is the feature |
| `backend/tests/e2e/a11y-allowlist.txt` | 11 entries (3 rules, 5 screens) in 98 lines | FE-7 | Waits on a named UX decision |
| `scripts/guards/allowlists/unused_css.txt` | 10 | FE-6 | The class is set from script |
| `scripts/licenses-allowlist.txt` | 9 | DEP-3 | Licence reviewed, with the reviewer's reason |
| `scripts/guards/allowlists/file_size.txt` | 3 | XL-1, then SH-1 (numbers lowered to today's sizes; `scripts/common.sh` leaves after its split) | A single-file installer, with a reason the phase-3a review accepted |
| `scripts/guards/allowlists/suppressions.txt` | 0 | SH-1, SH-2 (a row per kept SC2329 directive, 22) | A ShellCheck false positive (a trap handler in a script that calls `exit`, a function called by name, a test stub), with its reason |
| `scripts/session-lifetime-allowlist.txt` | 1 | JOB-2 | Stated in the entry |
| `security/dependency-audit-allowlist.yaml` | 0 | DEP-5 | Advisory id, reason, expiry (the file enforces it) |
| Tool-level ignores: `.hadolint.yaml` (4 rules), bandit `skips` (5), ruff `ignore` and per-file ignores, mypy `ignore_errors` overrides (2), `deny.toml` ignores, `.dockleignore` (read by nothing: CTR-3 deletes it), the Dockle flags of `scripts/lib/scan-dockle.sh` (SH-1), `frontend/eslint.config.js` (FE-8), `frontend/stylelint.config.mjs` (FE-6), `.github/zizmor.yml` | | CTR-3; PY-1a; BE-8a; DEP-5; TST-6; SH-1; FE-8; FE-6 | Each line carries its reason beside it, or the rule is turned on |

### Suppressions in source (R15)

| Kind | Count | Where | Checked today | Audited and burned by |
|---|---|---|---|---|
| `# noqa` | 158 in 88 files | `backend/app` 72, `backend/tests` 79, `scripts` 7 | `guard-suppressions`: needs a code and a reason; ruff `RUF100` removes unused ones | BE-8a to BE-8d, JOB-5, TST-4, SCR-1 |
| `# type: ignore` | 39 in 8 files | `backend/tests` 27, `scripts` 12; none in `backend/app` | `guard-suppressions`, `guard-hidden-mypy`; mypy `warn_unused_ignores` | TST-4, SCR-1 |
| `# nosec` | 122 in 71 files | `backend/app` 53, other `backend` 47, `scripts` 22 | Needs a bandit id; a reason is not required | XL-S (reason required; today's sites baselined), then the tree owners |
| `# fmt: skip` or `off` | 320 in 113 files | Python | Not checked | XL-S, then the tree owners |
| `pragma: no cover` | 7 in 5 files | Python | Not checked | XL-S, BE-8a to BE-8d |
| `eslint-disable` | 5 | `frontend/src` 4, `docs-site` 1 | Needs a rule name | FE-8 |
| `@ts-expect-error`, `@ts-ignore`, `@ts-nocheck` | 8 in 5 files | frontend | `@ts-ignore` is refused | FE-8 |
| `svelte-ignore` | 4 | `frontend/src` | Needs a rule | FE-8 |
| `stylelint-disable` | 2 | frontend | Not checked | FE-6 |
| Rust `#[allow]` | 0 in `engine/` | | Denied by `clippy::allow_attributes` | None needed |
| Rust `#[expect(..., reason)]` | 342 | `engine/crates` and `engine/xtask` 294 (138 outside tests), `engine/kernels` and `engine/fuzz` 48 | A reason is required by `clippy::allow_attributes_without_reason` | RS-4: each outside tests is fixed or its reason is confirmed |
| Rust `#[ignore]` tests | 68 | `engine/` | Not counted; 55 run in no gate | The coordinator's `tiers.toml` lines (engine-gpu 21, engine-models 23, engine-oracle 21, engine-manual 3); RS-5 wires the runner |
| `shellcheck disable` | 114 in 42 files | shell | Not checked | XL-S, then SH-1 and SH-2 |
| `hadolint ignore` | 1 | Dockerfiles | Not checked | CTR-3 |
| `gitleaks:allow` | 39 in 22 files | all | Not checked | SUP-1b; the 18 inert ones (no finding left under `.gitleaks.toml`) are deleted by their tree's owner, TST-4 in `backend/tests` |
| Conditional test skips | 346 sites | `pytest.skip(` 187, `skipif` 92, `importorskip` 67 | `audit-tests` (`conditional-skip`, `skipped-test`) | TST-7: the count only falls and every site states a reason |
| `TODO`, `FIXME`, `HACK`, `XXX` | 26 | `backend/tests` 13, `docs/` 6, `scripts` 3, `backend/app` 2, shell 1, `docs-site/docs` 1; none in `frontend/src` or `engine/` | Rust: `clippy::todo` denied | RED-1 lists them; each is done or deleted by its tree owner |

### Where the hooks look

98 hook entries. 70 run at the commit stage by default, 4 are pinned to it, 23 run at the push
stage, 1 at `commit-msg`. 73 set `pass_filenames: false` and scan the whole tracked tree whenever
they are triggered; the other 25 receive the staged files (`ruff`, `ruff-format`, `mypy`,
`prettier`, `shellcheck`, `shfmt`, `hadolint`, `gitleaks`, `actionlint`, `check-dependabot`,
`check-github-workflows`, `check-lan-hostnames`, `conventional-pre-commit`, the `bandit` commit
leg, `guard-stylelint-staged` and the ten stock file checks). For those 25, only `--all-files`
shows the whole repo, which is why the phase exit runs it (R16).

Five findings from this measurement:

- **No gate script runs the push stage on all files.** Leg 1.1 of `scripts/test-matrix.sh` runs
  `scripts/safe-precommit.sh run --all-files` only. CI runs both stages
  (`.github/workflows/pre-commit.yml`). REL-1 adds the missing leg.
- **Some code is outside a tool's scope.** `bandit` looks at `backend/` only, so the 511 Python
  files under `scripts/` are not scanned. `mypy` checks `scripts/` in five packages only.
  `guard-vulture` skips `backend/alembic` and `backend/scripts`. Two Python files under
  `engine/crates` are outside every Python hook. The 8 TypeScript files of `docs-site/` have no
  format or lint hook. PY-1a and XL-H close these.
- **Svelte files have no formatter.** The `prettier` hook lists `types_or: [javascript, jsx, ts,
  tsx, json, yaml, html, css, scss, markdown]` and `frontend/.prettierrc` loads no plugin, so
  the 567 `.svelte` files under `frontend/src` are never formatted. See "How each gap is
  filled".
- **The `prettier` hook comes from an archived repository.** `pre-commit/mirrors-prettier` was
  archived on 2024-04-11 and gets no further releases
  (<https://github.com/pre-commit/mirrors-prettier>). The hook stays at 3.1.0, equal to
  `frontend/package.json` (`test_prettier_hook_version_parity.py`). XL-B replaces it with a local
  hook that installs the same pinned version itself.
- **ShellCheck's dead-code findings are filtered out today.** The `shellcheck` hook runs with
  `--severity=warning`; SC2329 and SC2317 are `info` findings, so a newer ShellCheck alone
  does not report them. XL-H adds a separate ratchet for those two codes.

### Drift against the shared standards kit

The maintainers keep one shared kit of standards: hook templates, guard scripts, a scan gate,
migration tests, and a drift report (`standards_drift.py --target <repo> --strict`) that compares
a repo with it. Run on this tree on 2026-12-17 it printed 29 findings. Each is settled here: port
the kit's part, or keep ours and say why.

| Finding | Decision | Work item |
|---|---|---|
| Stock hooks missing: `check-hooks-apply`, `check-useless-excludes` (pre-commit's meta hooks, <https://pre-commit.com/#meta-hooks>), `check-case-conflict`, `detect-private-key` | Add all four | XL-B |
| Hook pins behind the kit: pre-commit-hooks v4.5.0 (kit v6.0.0), gitleaks v8.18.1 (v8.30.1), conventional-pre-commit v3.0.0 (v4.5.0), bandit 1.7.7 (1.9.4), ruff v0.17.5 (v0.17.6), shellcheck-py v0.9.0.6 (v0.11.0.1-1) | Bump, first thing in phase 0, so later work does not touch the same files twice. Ruff alone in its own commit | XL-B |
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
| Guards that differ from the kit copy: `_baseline.py`, `check_file_size.py`, `check_suppressions.py`, `check_ruff_ratchet.py` | Compare each with the kit copy. Port what ours lacks, above all one way to run a guard with an empty baseline (`--empty`); keep the rules only ours has. **Keep `--write-baseline --reason TEXT`:** it already does the job of the kit's `--init-baseline` and is stricter (it refuses a placeholder reason), so no second flag is added. The report compares bytes, so these four lines stay | XL-B (`_baseline.py`, `check_file_size.py`), XL-S, PY-1a |
| Alembic with no `test_migrations.py` | Port the kit's template, adapted | MIG-1 |

The report has no accept list, so "only the keep-ours rows" is checked against this fixed
list. After phase 0 (and after XL-G5 at the phase-1 exit) the report prints exactly these
lines and nothing else:

```text
hooks missing from the config (20-guards.yaml): max-file-size, check-suppressions
hooks missing from the config (30-python.yaml): python-check-blanket-noqa, python-check-blanket-type-ignore, noqa-needs-reason, check-ruff-ratchet, check-test-assertions
hooks missing from the config (40-typescript.yaml): ts-typecheck
hooks missing from the config (50-rust.yaml): cargo-fmt, cargo-clippy, cargo-test
hooks missing from the config (90-docs.yaml): markdownlint-cli2
guard differs from the kit (older or edited): scripts/guards/_baseline.py
guard differs from the kit (older or edited): scripts/guards/check_file_size.py
guard differs from the kit (older or edited): scripts/guards/check_suppressions.py
guard differs from the kit (older or edited): scripts/guards/check_test_skips.py
guard differs from the kit (older or edited): scripts/guards/check_parity_ledger.py
guard differs from the kit (older or edited): scripts/guards/check_tier_matrix.py
guard differs from the kit (older or edited): scripts/guards/check_docs_vs_code.py
guard differs from the kit (older or edited): scripts/guards/check_ruff_ratchet.py
guard differs from the kit (older or edited): scripts/guards/check_cited_paths.py
guard differs from the kit (older or edited): scripts/guards/check_actions_pinned.py
guard missing: scripts/guards/check_test_assertions.py
baseline missing: scripts/guards/baselines/test_assertions.txt
```

The six ported guards (`check_test_skips.py`, `check_parity_ledger.py`, `check_tier_matrix.py`,
`check_docs_vs_code.py`, and `check_cited_paths.py` and `check_actions_pinned.py`, which the kit gained on
2026-12-17 and KIT-2 ported) show as "differs" because they import this repo's `_baseline.py`, whose
functions differ from the kit's; a port that needs no change shows no line, which is also
accepted. Every pin line, the stock-hook lines, `guards.toml`, `tiers.toml`, `test_skips.txt`
and the migration-test line must be gone. The coordinator diffs the output with this list at
every phase exit; any other line is a work item. Lessons this work teaches go back to the kit as
a rule, a guard or a skill, at each phase exit: an accept list for the drift report is the first
one to propose.

## Coverage per language (R16)

Each language has a formatter, a linter, a dead-code check and a duplication check. "Have" names
the hook id. A gap names the tool, its official page, and the work item.

| Language (tracked files) | Formatter | Linter and types | Dead code | Duplication | Complexity |
|---|---|---|---|---|---|
| Python (5,622) | `ruff-format` | `ruff`, `mypy`, `bandit`, `guard-ruff-ratchet`, `guard-docstrings` | `guard-vulture`, `guard-deptry` | `guard-duplicates` | `guard-ruff-ratchet` (`C901` at 15) |
| TypeScript and Svelte (2,044) | `prettier` for TypeScript, JavaScript, CSS, JSON and Markdown under `frontend/`; **gap** for the 567 `.svelte` files | `frontend-check` (ESLint and svelte-check), `eslint-typed`, `guard-eslint-ratchet`, `guard-nuia`, `guard-stylelint` | `guard-knip` (with madge), `guard-svelte-unused`, `guard-unused-css` | `guard-duplicates` | ESLint `complexity` 15, `max-depth` 4, `max-lines-per-function` 150 |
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
| Rust: `pub` items no other crate uses | The tool RS-1 picks and cites (plan 10) | XL-G5 |
| Rust: unused dependencies | Have: `engine-shear` (cargo-shear, <https://github.com/Boshen/cargo-shear>), also for the kernel and fuzz workspaces | XL-H checks every workspace is covered |
| Shell: dead code | ShellCheck SC2329, "this function is never invoked", and SC2317, unreachable command (<https://www.shellcheck.net/wiki/SC2329>, <https://www.shellcheck.net/wiki/SC2317>). SC2329 needs ShellCheck 0.11; the hook pins 0.9. Both codes are `info` findings and the `shellcheck` hook runs with `--severity=warning`, and ShellCheck has no baseline of its own. So they get their own ratchet, `check_shell_dead_code.py`, which runs `shellcheck --severity=info --include=SC2329,SC2317 --format=json1` over the tracked shell files; the main hook keeps its severity | XL-B bumps the pin; XL-H writes the ratchet; XL-W wires it |
| Dockerfile: formatter | None is published by Docker or hadolint. The style rules stay with `hadolint` (<https://github.com/hadolint/hadolint>). Stated as a departure from R16 | None |
| Dockerfile: dead code | Docker build checks, `docker build --check` (<https://docs.docker.com/reference/build-checks/>), plus a test that every named stage is used and every `ARG` is read | CTR-3 (`backend/tests/unit/tooling/test_dockerfile_rules.py`, which ROOT-3 creates with the path rule); the build check runs in the image tier, since it needs Docker |
| YAML: formatter | Prettier, which formats YAML (<https://prettier.io/docs/>). The `prettier` hook is limited to `frontend/` today. A formatter is not a ratchet: the commit that widens its `files` pattern must also format the tree, or the next whole-repo run fails. The 76 YAML files are formatted in one format-only commit by the item that owns compose content and has the golden config test to prove nothing changed | CMP-1 (phase 3a); the coordinator widens the pattern at that merge |
| Svelte: formatter | `prettier-plugin-svelte`, the plugin the Svelte team maintains (<https://github.com/sveltejs/prettier-plugin-svelte>). It needs a plugin line in `frontend/.prettierrc`, the package in `frontend/package.json`, `svelte` in the hook's `types_or`, and one format-only commit over 567 files | FE-2, as its last commit, after the moves (decided 2026-12-17: one format-only commit, listed in `.git-blame-ignore-revs`, before the UX screen work starts) |
| YAML: linter | yamllint (<https://yamllint.readthedocs.io/en/stable/rules.html>), config under `scripts/guards/config/` so the root gains no file | XL-H |
| Compose: dead code | Every overlay is in the overlay table (`test_overlay_table.py`, ROOT-2); every `${NAME}` is documented and read (ENV-3) | ROOT-2, ENV-3 |
| Compose: repeated blocks | Compose fragments and extension fields (<https://docs.docker.com/reference/compose-file/fragments/>, <https://docs.docker.com/reference/compose-file/extension/>) | CMP-1 |
| SQL files: formatter and linter | SQLFluff, `postgres` dialect, `lint` and `fix` (<https://docs.sqlfluff.com/en/stable/>). The whole set is 23 files and 366 lines: 20 query files under `scripts/perf/query-review/queries/` and 3 one-off scripts at the top of `scripts/`. A file with bind placeholders is parsed with the `placeholder` templater (<https://docs.sqlfluff.com/en/stable/configuration/templating/placeholder.html>), never excluded | XL-H |
| SQL files: dead code | ROOT-1 lists each `.sql` file with its caller; one with none is deleted | ROOT-1, ROOT-3 |
| Markdown: formatter | markdownlint-cli2 `--fix`, which "updates files to resolve fixable issues" (<https://github.com/DavidAnson/markdownlint-cli2>). Not Prettier: two tools must not reformat the same file. No new hook: `guard-markdown` already runs this tool, and the items that burn its baseline run `--fix` first. At zero the guard is the format gate | DOC-1a, DOC-1b, DOC-2, AUD-2, DOC-3a to DOC-3c |
| Markdown: dead pages and images | `guard-docs-pages` (AUD-3) and the unreferenced-image test (AUD-8) | Plan 13 |
| `docs-site/` TypeScript (8 files: `docusaurus.config.ts`, `sidebars.ts`, 6 under `src/`) | Format: the `prettier` hook, with a `docs-site/.prettierrc` equal to the frontend's. Types: `npm run typecheck` (`tsc`), which `docs-site/package.json` already has. The frontend's ESLint config is not reused: it is a Svelte config and these files are React. With 8 files, `tsc` plus the docs build is the lint; stated here as the reason no ESLint config is added | XL-H formats the 8 files and adds the typecheck hook |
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
| Ruff rule set | Two configs: root `pyproject.toml` (10 families, used for `scripts/`, single quotes) and `backend/pyproject.toml` (12 families, double quotes, `force-single-line` imports). The comment above the `ruff` hook says the two are deliberate and must not be merged by deleting one | One base, no reformat. The root file is the base; `backend/pyproject.toml` uses `extend = "../pyproject.toml"` and keeps what differs: its quote style, its isort settings, its per-file ignores, its excludes. **Neither tree is reformatted:** `ruff format --check` reports no change in both trees after the change (PY-1a). Then add families one at a time, by measured count, to the shared base: `C4`, `PT`, `RET`, `PERF`, `DTZ`, `T10`, `ERA`, `ARG`, `PTH`, `RUF` (PY-1b). A family is selected only when its findings are zero | Ruff, "Rule selection": prefer explicit families over `ALL`; config discovery and `extend` (<https://docs.astral.sh/ruff/linter/#rule-selection>, <https://docs.astral.sh/ruff/configuration/#config-file-discovery>) |
| Ruff families not added | | `TID251` (the raw-environment ban) and `BLE`, `C90`, `D`: `guard-raw-env`, `guard-ruff-ratchet` and `guard-docstrings` already own them | One check per concern |
| `[tool.black]` in the root file | Present; black is not installed or run | Deleted | Dead configuration |
| mypy hook environment | `mirrors-mypy` with pinned `additional_dependencies`; `test_precommit_mypy_env_parity.py` keeps the pins equal to the requirements; `guard-hidden-mypy` | Kept. Not switched to a `language: system` hook | pre-commit: a `system` hook gets no environment and depends on what is installed (<https://pre-commit.com/#system>). The risk the sister project hit, a hook that passes because a dependency is missing, is closed here by the parity test and by `scripts/mypy-hook-negative-control.sh`, which feeds the real hook mistyped code and must see it rejected. XL-W runs it and records the output; nothing is added |
| mypy strictness | `check_untyped_defs`, `warn_return_any`, `warn_unused_ignores`, `strict_equality` on; `disallow_untyped_defs` and `disallow_incomplete_defs` off | Turn both on per package, last, in phase 3c, until they are global for `backend/app` | mypy, "Using mypy with an existing codebase" (<https://mypy.readthedocs.io/en/stable/existing_code.html>) |
| mypy on Alembic revisions | `ignore_errors = true` | Kept for shipped revisions; new revisions are checked, through an override that lists only the shipped ones | A shipped revision is frozen |
| Bandit skips | `B101`, `B404`, `B601`, `B607`, `B608` skipped for every file (root `pyproject.toml`, the file both `bandit` hooks read with `-c`); the hooks scan `backend/` only. Ruff's `S` family is the same rule set (flake8-bandit) and is selected for `backend/` today: `S601`, `S607` and `S608` are those three bandit tests, and their sites already carry `# noqa: S608` with a reason. Measured 2026-12-17: `ruff check --isolated --select S scripts` reports 340 (`S603` 95, `S607` 62, `S311` 54, `S608` 52, 77 others) | Keep the five skips, and write the reason beside the line: ruff's `S601`, `S607`, `S608` own those checks; turning the bandit copies on would report each site twice and need a second suppression on the same line. `scripts/` gets the checks through ruff, not through a second bandit scan: PY-1b adds `S` to the shared base by measured count, with a per-file ignore that carries its reason where tooling starts `git`, `docker` or `cargo` by name (`S603`, `S607`). Bandit keeps scanning `backend/` | One check per concern. Ruff, flake8-bandit rules and per-file ignores (<https://docs.astral.sh/ruff/rules/#flake8-bandit-s>, <https://docs.astral.sh/ruff/settings/#lint_per-file-ignores>); Bandit, configuration: a `skips` entry turns a test off everywhere, and bandit has no per-path setting (<https://bandit.readthedocs.io/en/latest/config.html>) |
| pytest timeout | `--timeout=300`, about five times the slowest test measured (54.6 s) | Kept; re-measured from `--durations` in the first full run and tightened by TST-5 | pytest-timeout (<https://github.com/pytest-dev/pytest-timeout>) |
| Coverage floor | `fail_under = 86`, enforced | Kept: stricter than the sister project's | coverage.py, `fail_under` (<https://coverage.readthedocs.io/en/latest/config.html#report-fail-under>) |
| File size caps | 1,000 lines for code, 1,500 for tests, 600 for a Svelte script block, 400 for a `CLAUDE.md` | Kept; the `CLAUDE.md` cap steps down (D9) | The cap is a smoke alarm; the rule is one concern per file |
| Complexity cap | 15, Python and TypeScript | Kept | ESLint `complexity` (<https://eslint.org/docs/latest/rules/complexity>); ruff `C901` |
| Constraint names in migrations | No SQLAlchemy `naming_convention` (`backend/app/db/base.py`: adding one would rename existing constraints) | Kept. The sister project's "wrap names in `op.f()`" rule applies only under a convention, so it is not copied. Instead every constraint and index a new revision creates has an explicit name (MIG-1) | Alembic, "The Importance of Naming Constraints" and `Operations.f` (<https://alembic.sqlalchemy.org/en/latest/naming.html>, <https://alembic.sqlalchemy.org/en/latest/ops.html#alembic.operations.Operations.f>) |
| Dependency audit as a hook | CI on every pull request, a weekly scan and the release `verify` stage (`scripts/dependency-audit.py`) | Not a pre-commit hook: it needs the network, and "could not run" is a failure by design. It is a line of every phase exit instead | A departure from R13's "pre-commit, test scripts and CI alike", stated here |
| Image scan gate | Blocks on critical findings; reports from medium; exceptions as OpenVEX (`security/vex/`) | Block on high and critical. Each exception is an OpenVEX statement with a justification | Trivy, filtering by severity and VEX (links above). DEP-6 |

## Work items

Each card is complete on its own: the files it owns, the steps, the commands, the test that
must be seen failing first, and the check that decides "done". Every command runs from the
root of the work item's worktree. `PY` is `backend/venv/bin/python`.

### RED-1 What is red or broken today (R18)

- **Owns:** `inventory/known-red.tsv`, `inventory/functional-proof.tsv` (both new, under
  `docs/design/repo-hardening/`).
- **Input:** the report folder of the first full run, taken by the coordinator on the untouched
  tree before phase 0 and named in the brief: the output of both hook stages on all files, the
  JUnit files of the backend, frontend and browser suites, the engine gate output and
  `scripts/test-matrix.sh --list`. RED-1 runs no suite itself.
- **Steps:**
  1. From the reports list every failing test, every skipped test with its reason, and every
     hook finding. Columns of `known-red.tsv`: `id`, `kind` (`test-fail`, `test-skip`, `hook`,
     `baseline`, `allowlist`, `marker`, `broken-path`), `where`, `evidence` (report file and
     line), `fixed by` (work item id), `phase`.
  2. Add what does not show in a run: one row per baseline file and tree from the tables above;
     one row per allowlist; the 26 `TODO` and `FIXME` markers
     (`rg -n "\b(TODO|FIXME|HACK|XXX)\b" -g '!docs/design/**'`); the known-broken paths. Known
     today: the 0.6.x updater cannot upgrade to 0.7.0 (README); the throwaway-database runner
     with `-n 4` reports "no tests ran" (plan 02); the upgrade scenario records a skipped row
     (`scripts/release-tests/test-upgrade.sh`, the `as_record SKIP` for the source release's
     `update-full`; UPG-1); the installed manager waits on `/health`, which answers before the
     schema is ready, not on `/health/ready` (`perform_phased_restart` in `opentranscribe.sh`;
     UPG-2); no gate script runs the push-stage hooks (REL-1); Svelte files have no formatter
     (FE-2); integer ids on the wire, 7 sites (BE-10); 81 operations that answer 2xx with no
     response schema (BE-1 triages them: a 204 or a file response is fine); the global
     `ignore_missing_imports` of mypy (BE-6 for `app.*`, BE-8a for the rest); the re-export
     module `tasks/speaker_tasks.py` (JOB-3); shipped scripts that run `busybox:latest` and
     `alpine:3` (CTR-3).
  3. Give each row the work item that **fixes** it and the phase. A row whose only answer is a
     guard is not closed. A row no work item covers is reported before phase 1 ends.
  4. Write the functional-proof map, `functional-proof.tsv`: for each path of R18 (stack start
     from a clean checkout, upload, transcript, speakers, search, export, admin, sign-in,
     sign-in through an identity provider) the test ids that prove it today and the script that
     runs them. Start from `backend/tests/e2e/test_full_pipeline_smoke.py` (upload to completed
     to search, opt-in today), `test_upload.py`, `test_search.py`, `test_ldap_oidc.py`. A path
     with no test that runs by default goes to TST-9.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** every row has an owner and a phase; the map has no empty path, or TST-9 has the list.

### XL-B Hook pins, stock hooks and the baseline module (R16)

First in phase 0, alone: a pin bump can reformat files, and the baseline module is imported by
every guard the other authors write. Because it runs alone, XL-B is the one phase-0 item that
may run a single hook over the whole tree (`scripts/safe-precommit.sh run <hook-id> --all-files`;
`--all-files` does not stash).

- **Owns:** `.pre-commit-config.yaml` (until it merges; XL-W owns it at the end of the phase);
  `backend/requirements-dev.txt` (the `ruff==` line); the `PINNED_RUFF` constant in
  `scripts/guards/check_ruff_ratchet.py`; the version row of
  `docs-site/docs/developer-guide/code-quality.md`; `scripts/guards/_baseline.py`; the argument
  parser of every `scripts/guards/check_*.py` and `_svelte_check.py` (the `--empty` flag only);
  `backend/tests/unit/test_guard_baseline_lib.py`, `test_guard_*.py` (one `--empty` case each),
  `test_precommit_tool_pin_parity.py`, `test_prettier_hook_version_parity.py`; any file a
  bumped hook reformats or reports.
- **Steps:**
  1. Read `pre-commit autoupdate` (<https://pre-commit.com/#pre-commit-autoupdate>) and the
     release notes of each hook repo between the two pins. Three need care: `pre-commit-hooks`
     4 to 6 (two major versions), `conventional-pre-commit` 3 to 4 (its arguments; the hook
     passes `--force-scope`), `gitleaks` 8.18 to 8.30 (new rules).
  2. Bump every pin in the drift table except ruff, one commit per hook repo, in the config's
     existing pin style. After each bump run that hook on all files and fix what it reports.
     These hooks have no baseline, so a finding is fixed here. Stop rule: if one hook reports
     more than 30 sites that need hand work, stop and report the count; do not add a
     suppression. A new gitleaks hit is triaged: a real secret is reported to the coordinator
     at once and not committed to a list; a fixture gets a scoped `[[allowlists]]` entry
     (rule, value shape, description) in `.gitleaks.toml`, never a line number.
  3. Bump ruff in its own commit: the hook `rev`, `ruff==` in `backend/requirements-dev.txt`,
     the `additional_dependencies` of `guard-ruff-ratchet`, and `PINNED_RUFF`. If it reformats
     more than 300 files, stop and report.
  4. Rename the hook id `ruff` to `ruff-check` (the `ruff` id is the upstream legacy alias,
     <https://github.com/astral-sh/ruff-pre-commit>). No `SKIP` list names the id today
     (`rg -n "\bruff\b" .github/workflows scripts/lane-check.sh`); update any test that does.
  5. Add `check-hooks-apply` and `check-useless-excludes` (`repo: meta`), `check-case-conflict`
     and `detect-private-key` (pre-commit-hooks), and `python-use-type-annotations`
     (pygrep-hooks at the kit's pin). Run each on all files. `detect-private-key` will meet the
     test certificates: each `exclude` carries a comment with its reason, as the existing ones
     do.
  6. Replace the archived `mirrors-prettier` repo with a local hook: `language: node`,
     `entry: prettier --write --ignore-unknown`, `additional_dependencies: ['prettier@3.1.0']`,
     the same `files`, `exclude` and `types_or`. Point `test_prettier_hook_version_parity.py` at
     the new pin. The formatted output must not change:
     `scripts/safe-precommit.sh run prettier --all-files` leaves the tree clean.
  7. `--empty`. Add the flag once in `_baseline.py` (`add_baseline_args`, `run_scan_guard`) and
     to each guard that builds its own parser: with `--empty` the guard compares against no
     baseline, prints every finding, and never writes. Keep `--write-baseline --reason TEXT
     [--force]` as the one way to create a baseline; add no `--init-baseline`. The baseline
     file format does not change.
- **Red, then green:** a new test in `test_guard_baseline_lib.py`: a guard run with `--empty`
  over a tree whose only finding is in the baseline exits 1 and names the finding (fails before
  step 7, passes after). `test_precommit_tool_pin_parity.py` fails after the ruff `rev` moves and
  passes when the three other pins follow.
- **Checks:** `scripts/safe-precommit.sh run --files <touched>`; `$PY -m pytest
  backend/tests/unit/test_guard_baseline_lib.py backend/tests/unit/test_precommit_tool_pin_parity.py
  backend/tests/unit/test_tooling_config_paths.py backend/tests/unit/test_superseded_hook_skips.py
  backend/tests/unit/test_prettier_hook_version_parity.py -n 0`; `scripts/lane-check.sh`.
- **Guard:** the pin parity tests; `check-hooks-apply` and `check-useless-excludes`.
- **Done:** the drift report shows no pin line and no stock-hook line; every guard accepts
  `--empty`.

### PY-1a One Python lint base; scopes (R15, R16)

In the phase-0 batch. It changes no rule and reformats no file.

- **Owns:** the `[tool.ruff*]`, `[tool.bandit]` and `[tool.black]` tables of `pyproject.toml`
  and `backend/pyproject.toml`; `scripts/guards/check_ruff_ratchet.py` and its baselines; new
  `backend/tests/unit/test_tool_scope_complete.py`.
- **Steps:**
  1. Read the Ruff pages on `extend` and config discovery for the pinned version
     (<https://docs.astral.sh/ruff/settings/#extend>,
     <https://docs.astral.sh/ruff/configuration/#config-file-discovery>).
  2. Capture the resolved settings of one file per tree before any change:
     `$PY -m ruff check --show-settings backend/app/main.py` and the same for
     `scripts/dependency-audit.py`. Keep both outputs.
  3. In `backend/pyproject.toml` set `extend = "../pyproject.toml"` under `[tool.ruff]`. The
     child keeps its own `select`, `ignore`, `per-file-ignores`, `isort`, `flake8-quotes`,
     `pydocstyle`, `extend-exclude` and `force-exclude`. **Add an explicit `[tool.ruff.format]`
     table to the child with the defaults it has today** (double quotes): the root file sets
     `quote-style = "single"`, and without the table the backend would inherit it and every
     backend file would be rewritten. Delete from the child only a line that is equal in the
     base (`line-length`, `target-version`).
  4. Delete `[tool.black]` from the root file and the two "handled by black" comments. Delete
     the `[tool.bandit]` table of `backend/pyproject.toml` if nothing reads it (both bandit
     hooks pass `-c pyproject.toml` from the repo root; check with
     `rg -n "bandit" .pre-commit-config.yaml scripts .github`), moving its comment about the
     mutation tree beside the hook's `-x backend/mutants`. Write the reason beside the bandit
     `skips` line (configuration decisions, above).
  5. Compare `check_ruff_ratchet.py` with the shared kit's copy
     (`templates/guards/check_ruff_ratchet.py`) and port what ours lacks; keep ours where it
     does more.
  6. Scope test: for every tracked `.py` file, the `files` and `exclude` patterns of the hooks
     `ruff-check`, `ruff-format`, `mypy` or `guard-scripts-mypy`, `bandit` and `guard-vulture`
     either match it, or the file is in a table in the test with a reason and the work item
     that closes the gap. Known gaps to list: the 2 files under `engine/crates`; `scripts/`
     outside the five mypy packages (SCR-1); `backend/alembic` and `backend/scripts` for
     vulture; `scripts/` for bandit (covered by ruff's `S` family after PY-1b). Hand XL-W any
     wider `files` pattern.
- **Red, then green:** `test_tool_scope_complete.py` fails with an empty exemption table (it
  names the uncovered files), and passes with the table filled.
- **Checks:** the two `--show-settings` outputs are equal before and after, except the config
  path lines; `$PY -m ruff format --check backend scripts` and `$PY -m ruff check backend
  scripts` report nothing new; `$PY -m pytest backend/tests/unit/test_tool_scope_complete.py
  backend/tests/unit/test_tooling_config_paths.py backend/tests/unit/test_guard_ruff_ratchet.py
  -n 0`; `scripts/safe-precommit.sh run --files <touched>`.
- **Guard:** the scope test.
- **Done:** one ruff base with a child that extends it; no dead tool table; no Python file
  outside a tool's scope without a reason; no file reformatted.

### PY-1b Rule families, measured and adopted (R15, R16)

Runs alone, after every other phase-0 item but XL-W has merged: a new rule family changes what
passes for every Python file, so it lands when no one else is writing Python, and it fixes the
files the other items added.

- **Owns:** the `select` and `per-file-ignores` lines of both `pyproject.toml` files;
  `scripts/guards/check_ruff_ratchet.py` and new baselines for a ratcheted family; any Python
  file an automatic fix touches.
- **Steps:**
  1. Measure each candidate per tree:
     `$PY -m ruff check --isolated --select <family> --statistics backend` and the same for
     `scripts`. Candidates: `C4`, `PT`, `RET`, `PERF`, `DTZ`, `T10`, `ERA`, `ARG`, `PTH`, `RUF`
     for both trees; `N`, `A`, `S`, `PIE` for `scripts/` (the backend has them); `C4`, `ARG` for
     the backend (`scripts/` has them). Record the table in the commit message.
  2. Where every finding of a family has a safe fix, apply it, one commit per family, and add
     the family to the base `select`. If one family would touch more than 300 files, stop and
     report.
  3. Where findings need hand work: up to 200, add the family to `check_ruff_ratchet.py` with
     a baseline written by `--write-baseline --reason`, and name the tree owners of phase 3c
     that burn it. Over 200, record the family as not adopted, with its count.
  4. `S` for `scripts/`: 340 findings today. Tooling that starts `git`, `docker` or `cargo` by
     name gets a per-file ignore for `S603` and `S607` on `scripts/**`, with the reason in a
     comment. The rest (`S608` 52, `S311` 54, the others) follow steps 2 and 3.
  5. When the backend's `select` holds every family of the base, replace it with
     `extend-select` for the families only the backend has, so each family is named once.
  6. Never use `ruff check --fix --select RUF100` to remove unused `noqa` comments: `--select`
     replaces the configured rules, so every other rule's `noqa` looks unused. Use `--fixable`.
- **Red, then green:** for one adopted family, a planted violation in a scratch file under
  `.claude/tmp/` fails `$PY -m ruff check <file>` with the new config and passed with the old.
- **Checks:** `$PY -m ruff check backend scripts`; `$PY -m ruff format --check backend scripts`;
  `scripts/lane-check.sh --only ruff-ratchet`; the unit tests of each file an automatic fix
  touched (`$PY -m pytest <those test files> -n 0`); `scripts/safe-precommit.sh run --files
  <touched>`.
- **Guard:** the ratchet baselines; `guard-suppressions` (no new `noqa`).
- **Done:** each candidate family is selected, ratcheted with an owner, or recorded as not
  adopted with its count.

### XL-S Suppressions carry a reason, in every language (R15)

- **Owns:** `scripts/guards/check_suppressions.py`, new
  `scripts/guards/baselines/suppression_counts.txt` and `suppression_reasons.txt`, new
  `scripts/guards/allowlists/suppressions.txt`, `backend/tests/unit/test_guard_suppressions.py`.
- **Steps:**
  1. Compare with the shared kit's `templates/guards/check_suppressions.py` and port the kinds
     it has; keep the tokenised Python reader.
  2. Add the kinds the guard does not see: `shellcheck disable`, `hadolint ignore`,
     `stylelint-disable`, `# fmt: skip` and `off`, `pragma: no cover`, `gitleaks:allow`,
     `@ts-expect-error`, `markdownlint-disable`, `# trivy:ignore` (the Helm chart of plan 14
     may carry one), and the Dockerfile exemption comment that `test_dockerfile_rules.py`
     reads (plan 11). Each needs a rule and a written reason on the same line or the line
     above.
  3. Require a reason on `# nosec` and on `eslint-disable`.
  4. Add a count per kind and tree (`suppression_counts.txt`, key `<kind>::<tree>`, trees as in
     the table above), which only falls. A new suppression fails unless it is in the allowlist
     with a reason a phase review accepted.
  5. Rust is counted from `#[expect(` outside test code; clippy already requires the reason.
  6. Sites that lack the reason today (the 122 `# nosec`, the 320 `# fmt:` comments, the 114
     `shellcheck disable`) go into a new per-file baseline, `suppression_reasons.txt`, so the
     existing `suppressions.txt` and `type_ignore.txt` stay empty and on the `ZERO` list. It is
     written with `--write-baseline --reason`; XL-S adds no reason text itself. The tree
     owners burn that baseline in phase 3.
  7. Hand XL-W the hook stanza: the `guard-suppressions` entry with its wider `files` pattern.
- **Red, then green:** in `test_guard_suppressions.py`, one case per new kind: a planted
  suppression with no reason fails and names the file and kind; the same line with a reason
  passes; a string that only looks like a comment does not match; unreadable input exits 2.
- **Checks:** `$PY -m pytest backend/tests/unit/test_guard_suppressions.py -n 0`;
  `$PY scripts/guards/check_suppressions.py`; `$PY scripts/guards/check_suppressions.py --empty`
  (prints the true counts for the report); `scripts/safe-precommit.sh run --files <touched>`.
- **Guard:** hook `guard-suppressions` (wired by XL-W).
- **Done:** a new suppression of any kind, in any language, fails a commit unless reasoned and
  accepted; the counts in the table above are the baseline.

### XL-N One naming-leak scan (R13)

- **Owns:** new `scripts/guards/check_naming_leaks.py`, new
  `scripts/guards/allowlists/naming_leaks.txt`, new
  `backend/tests/unit/test_guard_naming_leaks.py`; `scripts/check-lan-hostnames.sh` and
  `backend/tests/unit/test_lan_hostname_guard.py` (replaced, then deleted);
  `.github/workflows/seam-guard.yml` (its scan step calls the new script).
- **Steps:**
  1. Fold the two scans that exist into one script with two rule sets: the private-name rules
     of `scripts/check-lan-hostnames.sh` (a literal identifier, and `user@<private address>`
     with its documented placeholders), over every tracked file; and the vendor-name rule of
     `seam-guard.yml`, over `backend/app` and `frontend/src` only, as today. Read
     `git ls-files`; take no file arguments.
  2. Store the literal private identifier encoded (base64 in the script), so the tree stops
     spelling it. Git history still holds it; no history is rewritten. The vendor names stay
     plain text: the import contract in `backend/pyproject.toml` and the guides name them by
     design.
  3. No directory is exempt from the private-name scan. A path that must hold a match is a
     line of the allowlist with a reason; an allowlisted path with no match left fails as
     stale.
  4. Keep `guard-process-ids` as it is: it is a different rule. Delete the old script and its
     test in the same commit as the new ones. Hand XL-W the hook stanza `guard-naming-leaks`
     (it replaces `check-lan-hostnames`).
- **Red, then green:** in `test_guard_naming_leaks.py`, the plant is built at run time from the
  encoded form: a temp tree holding the identifier fails; a vendor name under `backend/app`
  fails and the same name under `docs/` passes; a stale allowlist line fails; the real tree
  passes.
- **Checks:** `$PY -m pytest backend/tests/unit/test_guard_naming_leaks.py
  backend/tests/unit/test_workflows_pinned.py -n 0`; `$PY scripts/guards/check_naming_leaks.py`;
  `scripts/safe-precommit.sh run --files <touched>` (runs `actionlint` and `zizmor` on the
  workflow).
- **Guard:** hook `guard-naming-leaks`; the workflow runs the same entry.
- **Done:** one script, one hook, the same result in pre-commit and CI; the old script is gone.

### XL-H Fill the language gaps (R16)

- **Owns:** new `scripts/guards/config/yamllint.yaml` and `scripts/guards/config/sqlfluff.cfg`;
  new `scripts/guards/check_yaml_lint.py`, `check_sql_lint.py`, `check_shell_dead_code.py` with
  baselines `yaml_lint.txt`, `sql_lint.txt`, `shell_dead_code.txt` and tests
  `backend/tests/unit/test_guard_yaml_lint.py`, `test_guard_sql_lint.py`,
  `test_guard_shell_dead_code.py`; new `docs-site/.prettierrc`; the 8 TypeScript files of
  `docs-site/` (format only); three new pin lines in `backend/requirements-dev.txt` (`yamllint`,
  `sqlfluff`, `shellcheck-py`).
- **Tools:** a work item installs nothing. Before XL-H starts, the coordinator installs the
  newest stable `yamllint` and `sqlfluff`, and `shellcheck-py` at the version XL-B pinned for
  the `shellcheck` hook, into the main checkout's environment and gives the three versions in
  the brief. XL-H pins exactly those versions in `backend/requirements-dev.txt` and in the
  `additional_dependencies` of the hook stanzas it hands over (the pattern of `guard-vulture`),
  so the guards run the same tool in the hook and in `scripts/lane-check.sh`.
- **Steps:**
  1. Read each tool page in "How each gap is filled" for the pinned version; cite the pages in
     the commit message.
  2. One guard per tool, each on `scripts/guards/_baseline.py` (`run_scan_guard`), key
     `<file>::<rule>`: `check_yaml_lint.py` runs `yamllint -f parsable -c
     scripts/guards/config/yamllint.yaml` over the tracked YAML; `check_sql_lint.py` runs
     `sqlfluff lint --dialect postgres --format json` over the tracked `.sql` files;
     `check_shell_dead_code.py` runs `shellcheck --severity=info --include=SC2329,SC2317
     --format=json1` over the tracked shell files. Each refuses any tool version but its pin
     and exits 2 when the tool is missing. Write each baseline with `--write-baseline --reason`
     and record the three counts.
  3. yamllint config: start from the `default` preset; turn off only what Prettier owns
     (`line-length`, `indentation`, `comments-indentation`), each with its reason. Compose
     files use custom tags, so keep the tool's default of not resolving tags.
  4. `docs-site/` TypeScript: add `docs-site/.prettierrc` equal to `frontend/.prettierrc`; format
     the 8 files once (`frontend/node_modules/.bin/prettier --write`); hand XL-W the wider
     `files` pattern for the `prettier` hook
     (`^(frontend/|docs-site/(src/|docusaurus\.config\.ts$|sidebars\.ts$))`) and a
     `docs-typecheck` stanza (`cd docs-site && npm run typecheck`, push stage, `files:
     ^docs-site/.*\.tsx?$`).
  5. Do **not** widen `prettier` to YAML here: formatting the 76 YAML files is CMP-1's
     format-only commit in phase 3a.
  6. Check that `engine-shear` runs for every Rust workspace (`engine`, the three kernel
     workspaces, `engine/fuzz`): read the hook's entry script; if one is missing, hand XL-W
     the corrected stanza.
  7. Hand XL-W the stanzas `guard-yaml-lint`, `guard-sql-lint`, `guard-shell-dead-code`.
- **Red, then green:** in each guard's test: a planted finding in a temp tree fails and names
  file and rule; the clean tree passes; a stale baseline line fails and `--tighten` repairs it;
  with the tool missing from `PATH` the guard exits 2.
- **Checks:** `$PY -m pytest backend/tests/unit/test_guard_yaml_lint.py
  backend/tests/unit/test_guard_sql_lint.py backend/tests/unit/test_guard_shell_dead_code.py
  -n 0`; each guard run once on the real tree; `scripts/safe-precommit.sh run --files <touched>`.
- **Guard:** hooks `guard-yaml-lint`, `guard-sql-lint`, `guard-shell-dead-code`,
  `docs-typecheck` (wired by XL-W).
- **Done:** the coverage table has no gap except the stated ones: the Dockerfile formatter, the
  Windows scripts, YAML formatting until CMP-1, and Svelte formatting until its decision.

### LAY-1 The layout guard (R17)

- **Owns:** new `scripts/guards/check_layout.py`; new baselines `layout_root.txt`,
  `layout_scripts.txt`, `layout_backend.txt`, `layout_frontend.txt`, `layout_tests.txt`; new
  `backend/tests/unit/test_guard_layout.py`.
- **Steps:**
  1. One script with a `--rule` argument (`root`, `scripts`, `backend`, `frontend`, `tests`),
     on `_baseline.py`; it reads `git ls-files` and nothing else. Key: the offending path;
     value 1.
  2. Implement the rules exactly as [L6](00-layout-standards.md#l6-the-layout-guard) lists
     them, with the allowed lists written as constants that cite L1, L2, L3, L4 and D1. In a
     layer folder a guide is `CLAUDE.md` or `README.md`; a domain folder with no `__init__.py`
     fails; a `base.py` at the top of `tasks/` fails (L1 rule 1). The root list is D1's 33
     names, `.git-blame-ignore-revs` among them.
  3. Write each baseline from today's tree with `--write-baseline --reason`. Expected sizes:
     root 50; scripts 177 loose files plus the mixed-style names; backend 531 (`services` 289,
     `api/endpoints` 154, `tasks` 88); frontend 252 plus 1 folder; tests 2,290 plus 82. A count
     that differs is reported, not forced.
  4. Hand XL-W the five hook stanzas, one per rule (`guard-root-entries`,
     `guard-scripts-layout`, `guard-backend-layout`, `guard-frontend-layout`,
     `guard-tests-layout`), each `always_run: true`, `pass_filenames: false`.
- **Red, then green:** in `test_guard_layout.py`, on a temp git tree: a new flat module in
  `backend/app/services/`, a new root file, a kebab-case module in a Python package and a new
  top-level folder under `backend/app/` each fail and name the path; a stale baseline line
  fails; `--tighten` repairs it; an unreadable baseline exits 2.
- **Checks:** `$PY -m pytest backend/tests/unit/test_guard_layout.py -n 0`; the script run once
  per rule on the real tree; `scripts/safe-precommit.sh run --files <touched>`.
- **Guard:** the five hooks (wired by XL-W).
- **Done:** a file in the wrong place fails a commit in all three trees and at the root.

### XL-W Wire every phase-0 guard (R13, R16)

Runs last in phase 0, alone. XL-B edits the hook config first and XL-W last; in between, the
guard authors (XL-G, XL-S, XL-N, XL-H, LAY-1, TST-7, MIG-1, PY-1a) write checks only and never
meet in one file. Their reports carry the hook stanzas; the coordinator pastes them into
XL-W's brief.

- **Owns:** `.pre-commit-config.yaml`, `scripts/lane-check.sh`,
  `.github/workflows/pre-commit.yml`, new `scripts/guards/baselines/ZERO`, new
  `scripts/guards/check_baseline_zero.py`, new `backend/tests/unit/test_guard_baseline_zero.py`,
  `backend/tests/unit/test_precommit_stage_ci_parity.py` and `test_lane_check.py` (expectations
  only), `backend/tests/unit/test_precommit_tool_pin_parity.py` (the new tool pins).
- **Steps:**
  1. Add each guard's hook stanza as its author handed it over, one commit per guard, with the
     right stage: fast guards at commit, whole-tree jobs over about two minutes at push. Add
     each fast one to `HOOK_GUARDS` in `scripts/lane-check.sh`.
  2. For each hook: plant the violation, run `scripts/safe-precommit.sh run <id> --all-files`,
     paste the failing output into the commit message, remove the plant, run again and see it
     pass.
  3. Add `guard-baseline-zero`: `check_baseline_zero.py` fails when a file named in `ZERO` is
     missing or has an entry, and when a name in `ZERO` is not a baseline file. Seed `ZERO`
     with the 13 empty baselines: `api_boundary.txt`, `buf_lint.txt`, `hidden_mypy.txt`,
     `knip.txt`, `madge_cycles.txt`, `migration_safety.txt`, `process_ids.txt`, `raw_env.txt`,
     `stylelint.txt`, `suppressions.txt`, `svelte_unused.txt`, `type_ignore.txt`, `vulture.txt`.
  4. The mypy hook's negative control exists: `scripts/mypy-hook-negative-control.sh` (it must
     print "caught 3/3"). Run it and record the output. Add nothing.
  5. Confirm the hooks are installed for all three stages in the main checkout
     (`git rev-parse --git-path hooks`, then `ls` the three files). Never run the install from
     a worktree.
  6. Run the shared kit's drift report: it prints only the lines listed under "Drift against
     the shared standards kit".
- **Red, then green:** step 2 for every hook; in `test_guard_baseline_zero.py`: an entry added
  to a listed baseline fails, an unknown name in `ZERO` fails, the real tree passes.
- **Checks:** `$PY -m pytest backend/tests/unit/test_precommit_stage_ci_parity.py
  backend/tests/unit/test_lane_check.py backend/tests/unit/test_guard_baseline_zero.py
  backend/tests/unit/test_precommit_tool_pin_parity.py backend/tests/unit/test_engine_gates_wired.py
  -n 0`; `scripts/lane-check.sh`; both stages on all files are run by the coordinator at the
  phase-0 exit.
- **Guard:** `test_precommit_stage_ci_parity.py`: no hook sits in a stage CI does not run.
- **Done:** every phase-0 guard runs in pre-commit, CI and `lane-check.sh`, each with a recorded
  failing plant.

### REL-1 The gated round: every tier, one pinned commit, one verdict (R16, R18)

- **Owns:** `scripts/test-matrix.sh`; `docs-site/docs/developer-guide/full-test-matrix.md`
  (DOC-1b leaves this page alone); `backend/tests/unit/test_test_matrix_execution.py` and its
  three siblings (`test_test_matrix_pre_release.py`, `test_test_matrix_stage3_sequencing.py`,
  `test_test_matrix_auto_stop_stack.py`); one new `preflight` criterion in
  `scripts/release/release-criteria.yaml` with its check in `scripts/release/10-preflight.sh`
  and its case in `backend/tests/unit/test_release_criteria_wiring.py`. The criterion and leg
  `1.10` are a second session, after UPG-1 (it edits the criteria file first) and MIG-1 have
  merged.
- **Steps:**
  1. Add leg `1.1b` to the `LEGS` table,
     `scripts/safe-precommit.sh run --all-files --hook-stage pre-push`, and its row in the doc
     page in the same commit (the script refuses a leg that is in one and not the other).
  2. Add leg `1.9`, `python3 scripts/dependency-audit.py`, and leg `1.10`, the migration tests
     of MIG-1 on a throwaway database:
     `scripts/run-backend-tests.sh --throwaway-db tests/integration/test_migrations.py -m integration`.
     Leg `1.10` is added in its own commit after MIG-1 has merged.
  3. Add `--expect-head <sha>`: before any leg, the run refuses a dirty tree
     (`git status --porcelain` not empty) or a `HEAD` that is not `<sha>`, with exit 3.
  4. Beside `REPORT.md` in `.test-matrix/<timestamp>/`, write `status.tsv`: one line per leg,
     `leg<TAB>verdict<TAB>commit<TAB>seconds`, with the verdict words the script already uses
     (`PASS`, `FAIL`, `SKIP`, `BLOCKED`, `ABORT`). A red leg is never retried into green; a fix
     round reruns only the legs a fix touched (`--only <leg>`), on the new pinned commit.
     Nothing else reads the file yet: the release round reads it by hand.
  5. New blocking `preflight` criterion `gh-active-account`:
     `gh auth status --active --hostname github.com` must exit 0, and the login it reports is
     printed into the ledger. The plain form reports every stored account, so its result is
     not about the account a release would run as
     (<https://cli.github.com/manual/gh_auth_status>).
- **Red, then green:** in `test_test_matrix_execution.py`: a `LEGS` entry with no doc row still
  fails; `--expect-head` with a wrong commit exits 3 and runs no leg; with a dirty tree exits 3;
  a dry run lists `1.1b`. In `test_release_criteria_wiring.py`: the new criterion is declared
  and checked.
- **Checks:** `$PY -m pytest backend/tests/unit/test_test_matrix_execution.py
  backend/tests/unit/test_test_matrix_pre_release.py
  backend/tests/unit/test_test_matrix_stage3_sequencing.py
  backend/tests/unit/test_test_matrix_auto_stop_stack.py
  backend/tests/unit/test_release_criteria_wiring.py -n 0`; `scripts/test-matrix.sh --list`;
  `scripts/test-matrix.sh 1 --dry-run`; `scripts/safe-precommit.sh run --files <touched>`.
- **Guard:** those tests.
- **Done:** one command runs G0 with both hook stages; the verdict file names the commit and
  every leg.

### SUP-1a, SUP-1b Suppression and allowlist audit (R15)

Two read-only work items with separate output files. **SUP-1a:** `backend/` (application,
Alembic, scripts and tests). **SUP-1b:** `scripts/`, shell, Dockerfiles, `frontend/`,
`docs-site/`, the secret-scan lists and the vulture whitelist. Rust is not repeated here: RS-1
audits the `#[expect]` and `#[ignore]` attributes. Conditional test skips and the test-audit
allowlist are TST-1's.

- **Owns:** `inventory/suppressions-backend.tsv` (SUP-1a); `inventory/suppressions-tooling.tsv`
  (SUP-1b).
- **Steps:**
  1. List the sites with the guard itself: `$PY scripts/guards/check_suppressions.py --empty`
     (XL-S made it see every kind). Columns: `path`, `line`, `kind`, `rule`, `verdict` (`fix` or
     `keep`), `change or reason`, `work item`.
  2. For each site read the code and decide `fix` (name the change) or `keep` (write the reason
     that will sit beside it). Where every site of one kind in one file has the same verdict,
     one row covers the file.
  3. SUP-1b: check each of the 105 vulture whitelist names with `git grep -w <name>`: the list
     matches by name, so one entry can hide a dead symbol of the same name elsewhere. Check
     each `.gitleaksignore` line and each `gitleaks:allow` is a fixture or a documented example.
  4. Run each guard of the area with `--empty` to see what its committed baseline hides; note
     any finding the baseline table of this plan does not count.
  5. Assign each row to the work item that owns the file in phase 3 (the owned-files table).
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** every row has a verdict and an owner; counts per kind equal `--empty`'s output.

### SCR-1 Python tooling under `scripts/` (R15, R16)

- **Owns:** `scripts/**/*.py` except `scripts/guards/` (its phase-0 authors) and the files of
  TST-5; in `scripts/guards/`, the guards SUP-1b gives it a `nosec` or `fmt` row
  (`check_buf_lint.py`, `check_file_size.py`, `check_hidden_mypy.py`,
  `check_markdown_lint.py`, `check_process_ids.py`, `check_ruff_ratchet.py`,
  `check_rust_lint_ratchet.py`, `check_suppressions.py`, `check_vulture.py`) and
  `check_gitleaks_tree.py`; `.gitleaks.toml`; the `complexity`, `scripts_mypy` and `scripts/`
  part of the `docstrings` baselines; the scope of `guard-scripts-mypy` (the `PACKAGES` tuple
  in `scripts/guards/check_scripts_mypy.py`; the hook's `files` pattern is handed to the
  coordinator).
- **Steps:** one commit per group, `--tighten` after each: split the 16 functions over the
  complexity cap (`complexity.txt` names each); fix the 39 mypy errors (`scripts_mypy.txt`:
  37 are in `scripts/audit_tests/vacuous.py`); widen the mypy scope from five packages to all
  of `scripts/`, fixing what it finds; write the missing docstrings (360 entries); fix the
  `sql_lint.txt` entries that are left after ROOT-3's deletions; apply SUP-1b's rows for these
  files, the guards above included (a `nosec` fixed or given its reason, the `fmt: skip` of
  the hand-packed table in `check_suppressions.py` kept with its reason). Each script keeps
  its `--help` output. Two producers under `scripts/speaker_bank/producers/`
  (`v070_pyannote.py`, `v070_native.py`) import modules this tree no longer has **by design**:
  they run inside the v0.7.0 image (`scripts/speaker_bank/CLAUDE.md`). Mark them so the import
  and type checks skip them with that reason (a per-file entry in the checks' configuration,
  not a blanket ignore), and check that each guard reports nothing else for them.
- **Red, then green:** each guard run with `--empty` for `scripts/` shows the findings before
  and none after; a bug found while splitting gets its own failing test first.
- **Checks:** each script's tests and self-tests (`$PY -m pytest
  backend/tests/unit/test_audit_tests_selftest.py -n 0`, `python3 scripts/audit-tests.py
  --selftest`); `--help` captured before and after for each script touched;
  `scripts/lane-check.sh --only ruff-ratchet,docstrings`; `scripts/safe-precommit.sh run
  --files <touched>`.
- **Guard:** the three baselines; `--tighten` after each group.
- **Done:** `complexity.txt` and `scripts_mypy.txt` are empty and on the `ZERO` list; no
  `scripts/` entry is left in `docstrings.txt`.

### CMP-1 Compose and YAML hygiene (R15, R16)

Runs in phase 3a: no other work item edits compose content there. Image references are not
CMP-1's: every digest pin, in Dockerfiles and compose files, is CTR-3 (plan 11), because an
existing test (`test_compose_image_pins_watched.py`) requires the proxy overlay's nginx to
equal the frontend base, so both change in one commit.

- **Owns:** the compose files (content, not paths), the `deploy/monitoring` YAML, every other
  tracked YAML file for the format-only commit (not `.pre-commit-config.yaml`), `yaml_lint.txt`
  and the YAML part of `duplicates.txt`.
- **Steps:**
  1. Read the Compose pages on fragments and extension fields.
  2. Format-only commit first: run Prettier over the tracked YAML files with the frontend's
     pinned version; the golden config test must pass unchanged. Hand the coordinator the wider
     `types_or` and `files` pattern for the `prettier` hook; it widens the hook in the merge.
  3. Replace repeated blocks with an `x-` extension field and an anchor, where the golden
     config test shows the resolved configuration is unchanged.
  4. Fix the yamllint findings.
- **Red, then green:** `yaml_lint.txt` and the YAML clone entries shown by `--empty` before, none
  after.
- **Checks:** `$PY -m pytest backend/tests/unit/test_compose_config_golden.py -n 0`;
  `scripts/validate-deployments.sh`; `scripts/lane-check.sh`.
- **Guard:** the two baselines.
- **Done:** both baselines empty and on the `ZERO` list; every chain resolves as before.

## Phase exit gates (R16, R18)

Run by the coordinator on the integration branch of the phase, once per phase, on one pinned
commit. A work item never runs these.

**Part A, every phase: the whole repo is clean.**

```bash
git status --porcelain                      # must print nothing: the gate runs on a clean tree
scripts/safe-precommit.sh run --all-files
scripts/safe-precommit.sh run --all-files --hook-stage pre-push
git status --porcelain                      # still nothing: a hook that rewrote a file is a red
python3 scripts/dependency-audit.py
```

The first command without `--hook-stage` runs the commit-stage hooks only
(`default_stages: [pre-commit]`), which is why the second is needed. From phase 0 on, the same
three checks are legs `1.1`, `1.1b` and `1.9` of `scripts/test-matrix.sh 1 --expect-head <sha>`
(REL-1), and the coordinator may run that instead.

Then, for each baseline the phase emptied: run its guard with `--empty` and confirm no finding,
and confirm the file is on the `ZERO` list. Then the shared kit's drift report
(`python3 <kit>/scripts/standards_drift.py --target . --strict`): its output equals the fixed
list under "Drift against the shared standards kit".

**Part B, every phase: the app works.** On a stack started from a clean checkout of the same
commit (`./opentr.sh start dev --fresh <name>`; never the stack that holds real data):

| Path | Suite that proves it |
|---|---|
| The stack starts and the schema is at head | `./opentr.sh start dev --fresh <name>`; `./opentr.sh engine healthcheck --ready`; `scripts/e2e/run-e2e-first-run.sh --fresh <name>` |
| Upload, transcript, speakers, search, export | The golden-path test (TST-9): `scripts/e2e/run-e2e.sh --fresh <name> -m golden_path`; and the integration and GPU tiers of `scripts/run-integration-tests.sh` |
| Admin and sign-in | The browser suite, `scripts/e2e/run-e2e.sh` |
| Sign-in through an identity provider | `scripts/run-auth-e2e.sh --cleanup --skip-pki` |
| Browser smoke | `scripts/e2e/run-e2e-smoke.sh` |

`scripts/run-dev-tests.sh --full --fresh <name>` chains the backend gate, the browser suite and
the frontend check with one report; it is the default command for part B. The golden-path test
is part of the browser suite, so a `--full` run includes it; the exits that run only "smoke and
golden path" use the two commands of the table. The golden path has no opt-in variable: on a
stack whose engine is not ready it fails, it never skips. A work item starts no stack: at the
exits of phases 3a to 3c the coordinator opens, once, the screens the frontend work items
listed, in light, dark and RTL.

| Exit of | Part A | Part B | Also |
|---|---|---|---|
| Phase 0 | Yes | `run-dev-tests.sh --full`; golden path | Engine gates (in the push stage) |
| Phase 1 (inventories) | Yes | Smoke and golden path: only inventory files and one guard (XL-G5) changed | The ledger coverage check of XL-3 |
| Phase 2 | Yes | `run-dev-tests.sh --full` (its frontend phase is the whole vitest suite and `vite build`: FE-2 cannot prove a move with the related run); golden path; identity-provider leg | Every image built once; the golden compose test; fresh install, upgrade (both variants, both sources) and offline scenarios, because the layout moved |
| Phases 3a, 3b, 3c | Yes | `run-dev-tests.sh --full`; golden path; the identity-provider leg after 3b (settings moved) | |
| Phase 4 | Yes | `run-dev-tests.sh --full`; golden path; identity-provider leg | Golden config for each footprint chain; one development proof of the `home` chain (a `--fresh` stack) and of the chart CPU install (a throwaway k3d cluster; conditional on `k3d` being on the host, plan 14) |
| Phase 5 | Yes | Smoke and golden path | The docs build; link, route and redirect checks |
| Phase 6 | Yes | The release round below | Every guard against an empty baseline |

A red in part A or B goes back to one work item as code work. Only the failing tests are rerun
after the fix; the next phase exit covers the rest.

## The release round (R18)

After phase 6, in this order. Each step runs on one pinned commit (`--expect-head`) and writes
the verdict file.

| Step | Content | Command |
|---|---|---|
| G0 | Hooks on all files, both stages; the release checks; every image built once and scanned, the six engine legs included (no engine image has ever been scanned into the tree); the database tier | First the backend suite on a throwaway database, `scripts/run-backend-tests.sh --throwaway-db` (leg `1.2` only re-reports that run and refuses one from another commit). Then `scripts/test-matrix.sh 1 --expect-head <sha>` (legs `1.1` to `1.11`: both hook stages, the dependency audit, the migration tests of MIG-1, the chart's static step); `scripts/release.sh preflight <v>`, then its `verify`, `build` and `scan` stages (`scripts/release.sh explain <stage>` prints each contract) |
| R | The full round: fresh install, the upgrade from the last release (B-doc and B-legacy, from v0.6.1 and v0.6.0), lite, offline, a measured row per footprint (Scenario A three times: `tiny` with `--cpu`, `small`, `standard`), Scenario H of the rehearsal (the chart's CPU and GPU installs; the static step is leg `1.11` of G0), the GPU tiers, the full browser suite | `scripts/test-matrix.sh all --expect-head <sha>` and its `pre-release` stage |
| C1 | One fix round: reds go back as code work to one work item each; only the legs the fixes touched are rerun, on the new pinned commit | `scripts/test-matrix.sh --only <leg>` |
| C6 | The final build on the last commit; a fresh install and an upgrade from it; hand-off | The `build`, `scan` and `rehearse` stages of `scripts/release.sh` |

**Nothing is tagged until the owner has driven the app** on the C6 build. The `tag`, `publish`,
`promote` and `finish` stages of `scripts/release.sh` stay behind that.

## Owned files per phase

A work item writes only the paths its "Owns" line lists. The files below are wanted by more than
one work item; each has one owner at a time. Before a phase starts, the coordinator expands every
"Owns" line of the phase with `git ls-files` and confirms no path has two owners in the same
step. The coordinator keeps the owned paths and the start order of every work item as one
machine-readable list and runs a script over it that prints any path two work items could
write at the same time; it must print nothing before a phase starts.

| File or tree | Phase 0 | Phase 2 | Phase 3a | Phase 3b | Phase 3c | Phase 4 | Phase 5 |
|---|---|---|---|---|---|---|---|
| `.pre-commit-config.yaml`, `scripts/lane-check.sh`, the pre-commit workflow | XL-B first, XL-W last | The move item whose turn it is (path rewrites by the move tool); ROOT-3 also the `files:` patterns that name `scripts/`; FE-2 the `prettier` stanza (Svelte); RS-2, when its hold lifts, deletes 11 hooks | The coordinator (JOB-3's stanza; CMP-1's wider `prettier` pattern) | The coordinator (ENV-3's stanza; RS-5's changed `entry:` lines) | | The coordinator (DEP-3, DEP-4, DEP-6, K8S-2, K8S-3, K8S-4; CTR-3's hadolint line) | The coordinator (AUD-2, AUD-3, AUD-9) |
| `pyproject.toml` (root) | PY-1a, then PY-1b | BE-6 (one mypy override) | | | BE-8a, in its last commit, after BE-8b to BE-8d and JOB-5 | | |
| `backend/pyproject.toml` | PY-1a, then PY-1b | BE-6 (contract paths, per-file ignores, coverage paths) | BE-2 (the ignore lists) | DEP-2 (dependency tables), then TST-5 (the pytest timeout, its last commit) | | | |
| `backend/requirements-dev.txt` | XL-B (the ruff pin), then XL-H (three new pins) | ROOT-2 (one `libcst` line) | | DEP-2 | | | |
| `backend/tests/e2e/pytest.ini` | TST-9 (one marker line) | | | | | | |
| `scripts/guards/tiers.toml` | TST-7 creates it; then the coordinator adds the lines of MIG-1 and TST-9 | | | | | | |
| `scripts/guards/check_*.py` | XL-B (the `--empty` flag); after it merges, each guard author its own file | The move item whose turn it is (path rewrites) | BE-3 (`check_vulture.py`, the stale-whitelist check), then SCR-1 (the guards of its card); JOB-3 (`check_usage.py`, the task-no-test detector) | | BE-8a, second session (`check_suppressions.py`, the guard follow-up) | | |
| `opentranscribe.sh`, `setup-opentranscribe.sh` | UPG-2 (`opentranscribe.sh`) | ROOT-2 | | ENV-3 | | CTR-3 (image names in `docker run` lines of `opentranscribe.sh`), then FP-4 | |
| `opentr.sh` | | ROOT-2 | CLI-1 | | | CTR-3 (one image name), then FP-4 | |
| Compose files | | ROOT-2 | CMP-1 | ENV-3 (defaults) | | CTR-3 (`image:` lines only), then FP-2 (the new home overlay and its table row, no existing file) | |
| `test_compose_config_golden.py` and its golden files | | ROOT-2 (creates them) | CMP-1 (unchanged output is its proof) | ENV-3 | | CTR-3 (digests), then FP-2 (the home chains) | |
| `release-manifest.txt` | UPG-1 (only a row its closure test finds missing) | ROOT-2, then ROOT-3 | SH-1 | | | FP-2 (three rows), then FP-4 (one row) | |
| `.github/dependabot.yml` | | ROOT-2 (compose directories); ROOT-3 (Dockerfile and pip directories, the root npm entry); RS-2, when its hold lifts (the two spike entries) | | | | K8S-3 (one entry) | |
| `scripts/release-tests/**` | UPG-1 | ROOT-3 (paths) | SH-2 (its two files); SH-1 (helper lines of the rest) | | | FP-5 | |
| `scripts/test-matrix.sh` and its doc page | REL-1 | ROOT-3 (paths) | | | | K8S-3 (leg `1.11`) | |
| `scripts/release/release-criteria.yaml`, `scripts/release/65-rehearse.sh`, the scenario list in `scripts/release/CLAUDE.md` | UPG-1 (Scenario B, both sources), then REL-1 (one `preflight` criterion, with `10-preflight.sh`) | | | | | DEP-6 (the `scan` criteria), then FP-5 (footprint criteria), then K8S-3 (Scenario H) | |
| `scripts/release/20-bump.sh`, `scripts/release/check-version-consistency.py` | | | | | | K8S-2 | |
| `backend/tests/unit/**/test_dockerfile_rules.py` | | ROOT-3 (creates it, the path rule) | | | | CTR-3 (every other rule) | |
| `backend/app` except `tasks` | | BE-6 | BE-3, then BE-7, then BE-2, then BE-4, then BE-5 | BE-9a, BE-9b, BE-9c (separate trees); then ENV-1; BE-10 after ENV-2b | BE-8a to BE-8d (separate trees) | | |
| `backend/app/tasks` | | BE-6 | JOB-2, then BE-2 (import lines of 16 edges), then BE-4 (import lines), then BE-5 (import lines of four modules), then JOB-3 | JOB-4 | JOB-5 | | |
| The five Celery wiring modules under `core/` | | BE-6 (`include=`) | JOB-2, then JOB-3 | | | | |
| `backend/openapi.json`, `frontend/src/lib/api/generated/` | | | BE-7 | ENV-1, then BE-10 | | | |
| `backend/alembic/versions` | | | | ENV-1 (one new revision), then BE-10 (one new revision) | BE-8a (docstrings of shipped revisions) | | |
| `backend/tests` | TST-9 (`e2e/test_golden_path.py`, `e2e/test_full_pipeline_smoke.py`); each item the tests its card names | TST-8 | BE-3 (import lines); then TST-3, merged before BE-4 starts; BE-4 (import lines); each item edits the tests of its own code | TST-5 (plumbing); each item the tests of its own code | TST-4 | | |
| `frontend/src` | | FE-2 | BE-7 (generated types only) | FE-6, then FE-9, then FE-7; then ENV-2a, then ENV-2b; then BE-10 (the vocabulary page and the API callers); FE-3 to FE-5 after the UX audit, ENV-2b and BE-10 | FE-8 | DEP-4 (credits only) | |
| The 12 locale files | | | | FE-7, then ENV-2a, then ENV-2b, then FE-3, FE-4, FE-5 | | DEP-4 | |
| `frontend/package.json`, `frontend/package-lock.json`, `frontend/.prettierrc`, `.git-blame-ignore-revs` | | FE-2 (the Svelte formatter) | | | | | |
| `scripts/**/*.sh` | UPG-2 (`scripts/install-offline-package.sh`); XL-N (deletes `check-lan-hostnames.sh`) | ROOT-2 (the offline manager and installer, the overlay libraries), then ROOT-3 (paths) | SH-1; SH-2 its four files; CLI-1 `scripts/cli/` | TST-5 its two files; RS-5 `scripts/engine/` | | CTR-3 (`scripts/common.sh`, image names); CTR-4 (the build script and its libraries); DEP-6 (the scan scripts); FP-2, then FP-4, then FP-5 (the files their cards name) | AUD-2 (the README lines of the two offline scripts) |
| `scripts/**/*.py` | The guard authors, each its own files; PY-1b last (automatic fixes) | ROOT-2 (the move tool), then ROOT-3 (paths) | BE-3 (one new tool), then SCR-1, then BE-4 (import lines in two files) | XL-4 (new files) | | New files only (FP-5, K8S-3, DEP-3, DEP-4) | New files only (AUD-2, AUD-3, AUD-9) |
| Tracked YAML (not compose, not the hook config) | XL-N (`seam-guard.yml`) | | CMP-1 (one format-only commit) | RS-5 (`engine.yml`); DEP-2 (install steps of the other workflows) | | DEP-6 (the scan action); K8S-3 (new `helm.yml`) | |
| `engine/crates/ot-engine-server/tests/layering.rs` | | | RS-3, then RS-4 | | | | |
| `monitoring/**` [`deploy/monitoring/**`] | | ROOT-3 (paths) | CMP-1 (YAML format) | | | FP-2 (worker targets, rules, rule tests) | |
| Dockerfiles | | ROOT-3 (paths) | | DEP-2 (install lines) | | CTR-3; K8S-3 (one new test-image file) | |
| `docs-site/sidebars.ts`, the redirect list in `docs-site/docusaurus.config.ts` | | | | | | The coordinator (one line each for FP-5, K8S-4, DEP-4) | AUD-3, then AUD-10, then AUD-9 |
| `docs-site/docs/**` | DOC-1a and DOC-1b by folder (their cards); REL-1 its one page; XL-B one version row | Path rewrites by the move tool | JOB-3 (the generated queue-map page) | ENV-3 (the reference page) | | FP-5, K8S-4, DEP-4 (their new pages); CTR-3 (one section of `releasing.md`); K8S-3 (one row of the matrix page) | AUD-2 (appends only) beside AUD-3 (one new page), then AUD-10 (structure), then AUD-4 to AUD-7 (text), then AUD-9, then AUD-8 (image references) |
| Every tracked `README*.md` | | | RS-3 (`engine/README.md`) | | | K8S-4 (the chart README) | AUD-2 |
| `CLAUDE.md` guides | DOC-1b (facts of the root guide); UPG-1 (the Scenario B lines of `scripts/release/CLAUDE.md`) | | RS-3 (new `engine/CLAUDE.md`) | | | FP-5, then K8S-3 (the scenario list of `scripts/release/CLAUDE.md`) | DOC-3a to DOC-3c by tree, after AUD-8 |
| `docs-site/` TypeScript and `.prettierrc` | XL-H | | | | | | |
| `CHANGELOG.md` | DOC-1a | | The coordinator, at the exit (the removed endpoints and task names BE-7 and JOB-3 hand in) | BE-10 (one line) | | | AUD-2 (one line) |

Phase 1 writes only `inventory/`, one file per work item, with one exception: XL-G5 writes
one new guard, its baseline and its test, and the coordinator wires its hook at the phase-1
exit. The move ledger is one file per
tree for that reason: `move-map.tsv` (ROOT-1), `move-map.backend.tsv` (BE-1),
`move-map.tasks.tsv` (JOB-1), `move-map.frontend.tsv` (FE-1), and in phase 2
`move-map.tests.tsv` (TST-8). The move tool reads them as one ledger
([L5](00-layout-standards.md#l5-the-move-ledger-is-complete)).

Rules that come with the table:

- Outside phase 0 and phase 2, a work item that adds a hook hands in its stanza; the
  coordinator adds it at the merge, with the planted-violation proof.
- A formatter is not a ratchet. The commit that widens a formatter's scope also formats the
  files it now covers, in one format-only commit, or the next whole-repo run is red.
- A phase-0 item starts only after XL-B has merged, and branches from that tip.
- A step that rewrites references across the tree (ROOT-2, ROOT-3, BE-6, FE-2, TST-8, BE-3,
  BE-4) runs alone among the work items of the trees it rewrites. Phase 2 is serial for that
  reason, phase 3a opens with BE-3, and BE-4 runs alone among the backend and tasks items.
- Two kinds of file are shared line by line, and are the only exceptions to one owner per
  file: a ratchet baseline (each work item removes the lines of its own tree with
  `--tighten`), and the `ignore_imports` lists of `backend/pyproject.toml` (a work item whose
  change removes an ignored edge deletes that one line in the same commit).
- Conflicts at a merge: keep both deletions in a baseline, then run `--tighten`; never raise a
  value by hand.
- A work item that works in two sessions on files with different owners in between (REL-1,
  BE-8a, XL-G) starts the second session only when the named work items have merged.
- `git commit` and `git merge` are never wrapped in `timeout`: a killed merge leaves a
  half-merged tree.

## Depends on

Plan 12 (the guards of XL-G) and plan 02 (the test-integrity guards). Every other plan burns the
baselines this plan lists for it.
