# 12 Cross-language drift audit

- Status: planned
- Requirements: R2, R4, R11, R12, R13, R14, R15, R16 ([list](00-requirements.md))
- Depends on: none
- Work items: XL-G, XL-1, XL-2, XL-3, XL-4, XL-5, SH-1, SH-2

Tracked in this file only. The repo was written in many hands across three rewrites. This plan looks for what
that leaves behind (repeated code, parallel implementations, abandoned paths, helpers that should
be one abstraction) in **every** language, and extends the guards so it cannot return.

Sources: the jscpd docs (<https://github.com/kucherenko/jscpd>); the knip docs on production mode
(<https://knip.dev/features/production-mode>); the Google Shell Style Guide
(<https://google.github.io/styleguide/shellguide.html>); the Google engineering practices review
guide (<https://google.github.io/eng-practices/review/>).

## Division of work

Each directory has one auditing work item, so nothing is audited twice.

| Area | Audit work item | Fix work items |
|---|---|---|
| Python backend | BE-1 (plan 06) | BE-2 to BE-8 |
| Celery tasks | JOB-1 (plan 07) | JOB-2, JOB-3 |
| TypeScript and Svelte | FE-1 (plan 08) | FE-2 to FE-8 |
| Rust | RS-1 (plan 10) | RS-2 to RS-5 |
| Dockerfiles | CTR-1 (plan 11) | ROOT-3 (renames), CTR-3 |
| Shell under `scripts/` and the root | **XL-1** (here) | **SH-1**, **SH-2** (here) |
| Python tooling under `scripts/` | **XL-1** (here) | SCR-1 (plan 15) |
| Compose and YAML | ROOT-1 (plan 04) | CMP-1 (plan 15) |
| Suppressions and allowlists, every language | SUP-1 (plan 15) | The owner of each tree |
| Facts repeated across languages | **XL-2** (here) | **XL-4** (here) |
| Verification of every audit | **XL-3** (here) | |
| Guards for all languages | | **XL-G** (here); XL-S, XL-N, XL-H, LAY-1, XL-W (plan 15); TST-7 (plan 02); MIG-1 (plan 06) |

## Measured

| Language | Size | Duplicate check today | jscpd at 100 tokens |
|---|---|---|---|
| Python (`backend/app`, `backend/tests`, `scripts`) | 358K + 714K lines | `guard-duplicates` | 154 baseline files (134 in tests) |
| TypeScript and Svelte | 237K lines | `guard-duplicates` | 112 baseline files |
| Rust | 278K lines | none | 105 clones, 24 across crates |
| Shell | 254 files, 68.8K lines | none | 11 clones |

Shell: 103 function names are defined in more than one file. `usage` 39 times and `main` 19 are
normal. `die` 10, `print_error`, `print_info`, `print_warning` and `print_header` 8 each, `log` 6
are the same helper written again, although `scripts/lib/log.sh` exists.

Facts kept in more than one language, by hand or generated:

| Fact | Where it lives | Kept equal by |
|---|---|---|
| API shapes | Pydantic, `openapi.json`, frontend types | `openapi-snapshot`, `api-types-current` |
| Engine contract | proto, generated Python stubs | `engine-proto-drift`, `buf-breaking` |
| Model catalog | engine manifest, backend catalog | `engine-model-catalog-drift` |
| Version | `VERSION`, manifests | `version-consistency` |
| Setting defaults | settings classes, 415 compose defaults, `.env.example` | Nothing (3 conflicts today): plan 04 ENV-3 |
| Queue names | `celery_routing.py`, worker command lines in compose | Nothing: plan 07 JOB-3 |
| Ports, service names, image names | compose, shell, docs, dashboards, tests | Nothing: XL-2 |
| Shipped file list | `release-manifest.txt`, the offline package builder | Partly (manifest tests): XL-2 |

## Work items

### XL-G Phase-0 guards (R2, R4, R6, R13, R15, R16)

Six parts, each a separate commit, each proven on a planted defect by the script's own tests.
XL-G writes the checks, their baselines and their tests. It does **not** edit
`.pre-commit-config.yaml`: XL-W (plan 15) wires every phase-0 guard, so the guard authors never
meet in one file. The layout rules that were part of this work item are LAY-1 (plan 15).

- **Owns:** `scripts/guards/check_duplicates.py`, `check_doc_references.py`, `check_knip.py`,
  new `check_shell_helpers.py`, `check_usage.py`, `check_docs_vs_code.py`, `guards.toml` and
  the unused-`pub` check, with their baselines and tests. Not the other files under
  `scripts/guards/`.
- **Steps:**
  1. **Duplicates in every language jscpd reads.** Add `engine/crates`, `engine/xtask` (format
     `rust`) and the shell trees (format `bash`) to `check_duplicates.py`; record today's 105
     and 11 clones as baseline entries; keep the 100-token threshold. Then add the compose and
     YAML files (`yaml`), the `.sql` files (`sql`), the Dockerfiles (`docker`) and
     `docs-site/docs` (`markdown`), each only if the format is in jscpd's supported-formats
     list; a format that is not is recorded as not covered. Each new baseline names the work
     item that empties it ([plan 15](15-cleanup-to-zero-and-gates.md)).
  2. **Shell helpers.** New `check_shell_helpers.py`: definitions of the logging and exit helpers
     (`die`, `log`, `print_*`, `info`, `ok`, `fail`, `bad`) outside `scripts/lib/`, per file,
     only shrinking. The single-file installer is exempt, with the reason in the allowlist.
  3. **Docs checked against code.** Extend `check_doc_references.py`: the prefixes `engine/`,
     `deploy/`, `nginx/`, `security/` and root file names; a fenced `./opentr.sh <sub>` or
     `./opentranscribe.sh <sub>` must name a real subcommand; an API route a page names must be
     in `backend/openapi.json`; a setting name a page names must be a settings field or a name
     a compose file reads. For links, setting names and routes, port the shared standards
     kit's `check_docs_vs_code.py` with a `scripts/guards/guards.toml` (the setting prefixes;
     `backend/openapi.json` as the route source) instead of writing those checks again; keep
     `check_doc_references.py` for repo paths, module paths and CLI commands, which the kit's
     script does not cover. New findings start as a shrinking baseline that DOC-1 and DOC-3
     empty.
  4. **knip production mode.** A second run of `check_knip.py` with `--production` and its own
     shrinking baseline: exports that only tests use.
  5. **Unused Rust `pub` items across crates.** A ratchet on the count RS-1 measures, with the
     tool RS-1 chose.
  6. **Endpoint and task usage.** New `check_usage.py`. It builds on
     `scripts/audit-route-coverage.py`, which already resolves the URLs tests call, and does
     not repeat it. Endpoints come from the app's route
     table; a caller is the generated frontend client, a script, a documented external API or a
     recorded exception; a test is a route hit in the test suite. Tasks come from the registered
     task table; a caller is an `apply_async`, `delay` or `send_task` site, a beat entry or a
     chain. Today's gaps start as a shrinking baseline that BE-7 and JOB-3 burn.
- **Checks:** each guard's own tests; one planted violation per part; fail closed on unreadable
  input.
- **Guard:** the six checks themselves, wired by XL-W.
- **Done:** a new clone in any covered language, a private shell helper, a dead doc path,
  command, route or setting name, a test-only export, an unused exported Rust item or an
  uncalled endpoint each fails the check. Part 5 lands after RS-1; the coordinator wires it then.

### XL-1 Shell and tooling audit (R2)

- **Owns:** `inventory/shell.md`.
- **Steps:**
  1. Concepts written more than once: GPU detection, compose chain building, health waits, port
     checks, secret generation, version comparison, `.env` reading. Search by concept, not name.
  2. The three root CLIs: what the two user-shipped files must each carry by design, and what
     can come from `scripts/lib/` through the manifest.
  3. The 6 shell files in the file-size baseline: concerns of each.
  4. Python tooling under `scripts/`: modules that duplicate a backend helper.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** a list of duplicated concepts with the one home for each.

### XL-2 Facts repeated across languages (R2)

- **Owns:** `inventory/cross-language.md`.
- **Steps:** for ports, service names, image names, queue names, status words and the shipped
  file list: find every place each is written; name the source of truth; say whether the others
  should be generated from it or checked against it.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** one row per fact with its source and its check.

### XL-3 Adversarial verification (R2, R11)

- **Owns:** a `verified` column in each `inventory/` findings table.
- **Steps:** without the auditors' reasoning, try to refute each finding in source: dynamic
  dispatch, decorators, string lookups, test-only use, generated files. Re-count every number
  with a command. Audits that already ran their own adversarial round (BE-1) get the re-count
  only.
- **Checks and guard:** n/a, read-only.
- **Done:** every finding is confirmed, corrected or struck before anything moves.

### SH-1 Shell fixes (R2)

- **Owns:** `scripts/**/*.sh` helper definitions and the concepts on XL-1's list. Not `opentr.sh`
  and `scripts/cli/` (CLI-1), not the four files of SH-2, not `run-backend-tests.sh` and
  `scripts/lib/throwaway-pg.sh` (TST-5), not the manager and installer (UPG-2, ENV-3, FP-4).
- **Steps:** replace each private helper with the `scripts/lib/` one; move each duplicated
  concept to its home, comparing behaviour first (two helpers that look alike may print
  different things); delete the functions ShellCheck SC2329 reports as never invoked; apply
  SUP-1's verdict to each `shellcheck disable` in these files (114 in the tree): fix the code,
  or keep the directive with its reason. Follow the Google Shell Style Guide for function
  layout, `main` and quoting.
- **Checks:** `shellcheck`; `shfmt`; each script's `--help`; self-tests where they exist.
- **Guard:** the shell-helper, shell-duplicates and shell-suppression baselines.
- **Done:** XL-1's list is done; the three baselines are empty for the files this work item
  owns, and on the `ZERO` list once SH-2 and CLI-1 have emptied theirs.

### SH-2 Split the oversize shell files (R15)

- **Owns:** `scripts/e2e/update-visual-baselines.sh` (1,022 lines),
  `scripts/fetch-rag-eval-data.sh` (1,219), `scripts/release-tests/lib/guardrails.sh` (1,112),
  `scripts/release-tests/test-upgrade.sh` (2,820), the new modules they split into, and
  `scripts/guards/allowlists/file_size.txt`. Runs in phase 3a, after UPG-1 has merged.
- **Steps:** capture `--help` and the dry-run output of each; split by concern into sourced
  modules beside the file (`scripts/release-tests/lib/` already holds the pattern); move code
  verbatim first, then re-point callers; point tests that read a script's text at the module
  that now holds it; apply SUP-1's verdicts for these files.
- **Checks:** the captures are equal before and after; `shellcheck`; `shfmt`; the release-test
  self-tests (`selftest-cleanup.sh`, `selftest-feature-checks.sh`); the unit tests that read
  these scripts. The scenario runs are pending the full test run.
- **Guard:** `guard-file-size`: the four entries leave the baseline.
- **Done:** no shell file is over the cap; with CLI-1 and CTR-3 done, `file_size.txt` is empty.

### XL-4 One source per repeated fact (R2)

- **Owns:** only new files: one generator or drift test per fact, under `scripts/guards/` and
  `backend/tests/unit/`. Where a fact's copy must change, the change is made by the work item
  that owns that file (named per row in `inventory/cross-language.md`).
- **Steps:** per fact: a check that compares the copies with the source, or a generator. Use an
  existing drift hook as the model.
- **Checks:** each drift test fails on a planted difference.
- **Guard:** one drift test per fact.
- **Done:** the table above has a check in every row.

### XL-5 Converge (R2, R12, R13)

- **Owns:** `inventory/convergence.md`; the standards page
  `docs-site/docs/developer-guide/code-quality.md` (final numbers, the Scorecard result before
  and after, the secret-scanning state).
- **Steps:** reviewers who have not seen the plans repeat every audit; run each guard with an
  empty baseline; compare with phase 1; list anything new. Stop when a pass finds nothing new,
  and after three passes at most; what is still open then goes to the maintainer as a list.
  Check the two tables of [plan 15](15-cleanup-to-zero-and-gates.md): every baseline file is
  empty and on the `ZERO` list, every allowlist entry has a reason a phase review accepted,
  every row of `inventory/known-red.tsv` is closed by a fix.
- **Checks and guard:** every guard green on the final tree, with its committed baseline and
  with an empty one; `guard-baseline-zero`.
- **Done:** every metric in the README's starting table has an end value; no baseline has an
  entry (R15). The release round of plan 15 follows.

## Depends on

Nothing for the guards. Fix work items follow the phase 2 moves. XL-W (plan 15) wires XL-G's
checks.
