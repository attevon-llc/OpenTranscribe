# 12 Cross-language drift audit

- Status: in progress. Phase 1 done: XL-1 (`inventory/shell.md`), XL-2
  (`inventory/cross-language.md`), XL-G5 (`scripts/guards/check_unused_pub.py`) and XL-3 (a
  `verified` column in every inventory)
- Requirements: R2, R4, R6, R11, R12, R13, R14, R15, R16 ([list](00-requirements.md))
- Depends on: 15 (XL-B, for XL-G)
- Work items: XL-G, XL-G5, XL-1, XL-2, XL-3, XL-4, XL-5, SH-1, SH-2

Tracked in this file only. The repo was written in many hands across three rewrites. This plan looks for what
that leaves behind (repeated code, parallel implementations, abandoned paths, helpers that should
be one abstraction) in **every** language, and extends the guards so it cannot return.

Sources: the jscpd docs (<https://github.com/kucherenko/jscpd>); the knip docs on production mode
(<https://knip.dev/features/production-mode>); the Celery guide on calling a task by name
(<https://docs.celeryq.dev/en/stable/userguide/calling.html>); the Google Shell Style Guide
(<https://google.github.io/styleguide/shellguide.html>); the Google engineering practices review
guide (<https://google.github.io/eng-practices/review/>).

## Division of work

Each directory has one auditing work item, so nothing is audited twice.

| Area | Audit work item | Fix work items |
|---|---|---|
| Python backend | BE-1 (plan 06) | BE-2 to BE-10 |
| Celery tasks | JOB-1 (plan 07) | JOB-2 to JOB-5 |
| TypeScript and Svelte | FE-1 (plan 08) | FE-2 to FE-9 |
| Rust | RS-1 (plan 10) | RS-2 to RS-5 |
| Dockerfiles | CTR-1 (plan 11) | ROOT-3 (renames), CTR-3 |
| Shell, every tracked file (239 under `scripts/`, 3 at the root, 12 elsewhere) | **XL-1** (here) | **SH-1**, **SH-2** (here); CLI-1 for `opentr.sh`; CTR-3 for scripts an image runs; CTR-4 for the build script |
| Python tooling under `scripts/` | **XL-1** (here) | SCR-1 (plan 15) |
| Compose and YAML | ROOT-1 (plan 04) | CMP-1 (plan 15) |
| Suppressions and allowlists, every language | SUP-1a, SUP-1b (plan 15); RS-1 for Rust; TST-1 for test skips | The owner of each tree |
| Facts repeated across languages | **XL-2** (here) | **XL-4** (here) |
| Verification of every audit | **XL-3** (here) | |
| Guards for all languages | | **XL-G**, **XL-G5** (here); XL-B, PY-1a, PY-1b, XL-S, XL-N, XL-H, LAY-1, XL-W (plan 15); TST-7 (plan 02); MIG-1 (plan 06) |

## Measured

| Language | Size | Duplicate check today | jscpd at 100 tokens |
|---|---|---|---|
| Python (`backend/app`, `backend/tests`, `scripts`) | 358K + 714K lines | `guard-duplicates` | 154 baseline files (134 in tests) |
| TypeScript and Svelte | 237K lines | `guard-duplicates` | 112 baseline files |
| Rust | 278K lines | none | 105 clones, 24 across crates |
| Shell | 254 files, 68.8K lines | none | 11 clones |

Shell: 103 function names are defined in more than one file. `usage` 39 times and `main` 19 are
normal. `die` 10, `print_error`, `print_info`, `print_warning` and `print_header` 8 each, `log` 6
are the same helper written again, although `scripts/lib/log.sh` exists. XL-1 re-counts these
with its own command and records the command.

Every baseline of this plan is keyed by file path. The phase-2 moves rewrite those keys with the
files (plans 04, 06, 08); a move must leave each baseline's entry count and total unchanged.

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

Five parts in phase 0 (parts 1 to 4 and 6), each a separate commit, each proven on a planted
defect by the script's own tests. Part 5 needs RS-1's report, so it is its own short work item,
XL-G5, in phase 1. XL-G starts after XL-B has merged: the `--empty` flag XL-B adds is in the
files XL-G owns. It writes the checks, their baselines and their tests. It does **not** edit
`.pre-commit-config.yaml`: XL-W (plan 15) wires every phase-0 guard, so the guard authors never
meet in one file. The layout rules that were part of this work item are LAY-1 (plan 15). The
work is large: parts 1 and 2 are one session, parts 3, 4 and 6 a second one on the same branch.

- **Owns:** `scripts/guards/check_duplicates.py`, `check_doc_references.py`, `check_knip.py`,
  new `check_shell_helpers.py`, `check_usage.py`, `check_docs_vs_code.py` and
  `scripts/guards/guards.toml`, with their baselines and tests; new
  `frontend/knip.production.json`. Not the other files under `scripts/guards/`.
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
     script does not cover. The hook stanza handed to XL-W uses the kit's hook id,
     `docs-vs-code`; with that id and `guards.toml` present, two lines of the kit's drift
     report go away. New findings start as a shrinking baseline that DOC-1a and DOC-1b
     (phase 0), then DOC-3a to DOC-3c (phase 5), empty.
  4. **knip production mode.** A second run of `check_knip.py` with `--production` and its own
     shrinking baseline: exports that only tests use. Production mode reads only the `entry`
     and `project` patterns that end in `!` (knip docs), and `frontend/knip.json` has none, so
     a bare `--production` run would analyse nothing. Add `frontend/knip.production.json` with
     the route entries and the source patterns marked `!` and the test files and
     `src/test-mocks/` left out; the planted test is an export that only a test imports. The
     `@internal` tag, which hides an export from this mode, is not used as an escape: the
     guard fails on it.
  5. **Unused Rust `pub` items across crates.** Not in phase 0: see XL-G5 below.
  6. **Endpoint and task usage.** New `check_usage.py`. It builds on
     `scripts/audit-route-coverage.py`, which already resolves the URLs tests call, and does
     not repeat it. It reads committed files and syntax trees only and imports nothing from
     the app, so the hook needs no backend environment. Endpoints come from
     `backend/openapi.json` (kept current by `openapi-snapshot`); a caller is the generated
     frontend client, a script, a documented external API or a recorded exception; a test is a
     route hit in the test suite. Tasks come from the `name=` of each task decorator under
     `backend/app/tasks`, read with `ast` (all 143 are explicit; nine use a module constant,
     which is resolved in the same module); a task whose name cannot be resolved fails closed.
     A caller is an `apply_async`, `delay` or `send_task` site, a signature by name, an entry
     of `core/celery_beat.py` or a chain. Today's gaps start as a shrinking baseline that BE-7
     and JOB-3 burn.
- **Checks:** each guard's own tests; one planted violation per part; fail closed on unreadable
  input.
- **Guard:** the five checks themselves, wired by XL-W.
- **Done:** a new clone in any covered language, a private shell helper, a dead doc path,
  command, route or setting name, a test-only export or an uncalled endpoint each fails the
  check.

### XL-G5 Unused Rust `pub` items (R2, R13, R15)

Phase 1, after RS-1 has reported. The one phase-1 work item that is not read-only.

- **Owns:** new `scripts/guards/check_unused_pub.py`, new
  `scripts/guards/baselines/rust_unused_pub.txt`, new
  `backend/tests/unit/test_guard_unused_pub.py`. Nothing else.
- **Steps:** read the tool RS-1 chose and its page (`inventory/engine.md`); write the ratchet
  on `scripts/guards/_baseline.py` (`run_scan_guard`), key `<crate>::<item path>`; write the
  baseline from RS-1's list with `--write-baseline --reason`; the guard refuses any tool
  version but its pin and exits 2 without the tool. Hand the coordinator the hook stanza
  `guard-rust-unused-pub` (push stage if the tool needs a build).
- **Red, then green:** in the test, a planted `pub` item no other crate uses fails and names
  it; the same item used from a second crate passes; a stale baseline line fails.
- **Checks:** `$PY -m pytest backend/tests/unit/test_guard_unused_pub.py -n 0`; the guard run
  once on the real tree if the tool is installed, else listed as pending the phase exit;
  `scripts/safe-precommit.sh run --files <touched>`.
- **Guard:** `guard-rust-unused-pub`, wired by the coordinator at the phase-1 exit with the
  planted-violation proof. It takes about 7 minutes (it builds a SCIP index), so it is not a
  plain pre-push hook: it runs as a CI job and in every wave's part A, and as a pre-push hook
  only when the push changes `engine/**` (`files: ^engine/`).
- **Done:** an exported Rust item no other crate uses fails the check; RS-4 empties the
  baseline in phase 3a.

### XL-1 Shell and tooling audit (R2)

- **Owns:** `inventory/shell.md`.
- **Steps:**
  1. Concepts written more than once: GPU detection, compose chain building, health waits, port
     checks, secret generation, version comparison, `.env` reading. Search by concept, not name.
  2. The three root CLIs: what the two user-shipped files must each carry by design, and what
     can come from `scripts/lib/` through the manifest.
  3. The 6 shell files in the file-size baseline: concerns of each, and the modules each
     should split into (SH-2, CLI-1 and CTR-4 use the list). The 3 files on the file-size
     allowlist (`opentranscribe.sh`, `setup-opentranscribe.sh`, `scripts/common.sh`): is
     "one self-contained file" still the reason? `scripts/common.sh` ships through
     `release-manifest.txt`, so it could ship as several files.
  4. Python tooling under `scripts/`: modules that duplicate a backend helper.
  5. The 15 shell files outside `scripts/` (`frontend/` 6, the root 3, `backend/` 2, `tools/`
     2, `benchmark/` 1, `.claude/` 1): the fixing work item for each.
  6. For each helper to be replaced: every script that defines it, whether that script is a
     row of `release-manifest.txt` (a shipped script may source only shipped files), and
     whether the copies print the same text.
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
  only. Check the move ledger ([L5](00-layout-standards.md)), reading every
  `inventory/move-map*.tsv` as one ledger: the first columns together equal `git ls-files`
  for the four trees, no new path is another row's old path, no two rows share a new path, and no entry point named in compose, a Dockerfile or a shell script has a move
  row (plan 06 lists them).
- **Checks and guard:** n/a, read-only. XL-3 verifies the phase-1 inventories; the three
  phase-4 notes (FP-1, K8S-1, OBS-1) are verified by the phase-4 review.
- **Done:** every finding is confirmed, corrected or struck before anything moves.

### SH-1 Shell fixes (R2)

- **Owns:** `scripts/**/*.sh` helper definitions and the concepts on XL-1's list; the shell
  files outside `scripts/` that XL-1 gave it; `release-manifest.txt` in phase 3a, for rows a
  shipped script newly needs; `scripts/guards/allowlists/file_size.txt`; its lines of
  `scripts/guards/allowlists/suppressions.txt`; `scripts/lib/scan-dockle.sh` (SUP-1b rows). Not `opentr.sh` and `scripts/cli/` (CLI-1), not the four files of
  SH-2, not `run-backend-tests.sh` and `scripts/lib/throwaway-pg.sh` (TST-5), not the manager
  and installer (UPG-2, ENV-3, FP-4).
- **Steps:**
  1. First commit: `scripts/lib/log.sh` becomes a shipped file: a `release-manifest.txt` row
     and an offline-package file, `die` and `print_error` on stderr (a test pins it), its
     header no longer forbids shipped scripts from sourcing it, and `test_release_manifest.py`
     agrees. Only then do shipped scripts move onto it.
  2. Replace each private helper with the `scripts/lib/` one; move each duplicated concept to
     its home, comparing behaviour first (two helpers that look alike may print different
     things). Split `scripts/common.sh` by concern into shipped `scripts/lib/` rows
     (`inventory/shell.md` section 6), and remove its entry from the file-size allowlist.
  3. **SC2329 is not proof of dead code.** ShellCheck 0.12 reports a trap handler as never
     invoked when the script also calls `exit`, and cannot see a function called by name
     (`phase NN fn`, a callback, `export -f`) or a test stub. None of the 109 findings is dead
     (`inventory/shell.md` section 7). Delete nothing on SC2329 alone. Apply SUP-1b's verdict
     to each: a `# shellcheck disable=SC2329 -- <reason>` directive (or a restructure, such as
     dropping a final `exit` that only repeats the status), and a row in
     `scripts/guards/allowlists/suppressions.txt` for the phase review. 22 such directives:
     SH-1 writes its files' rows, SH-2 the rows of its four files. `run-mutation-tests.sh`
     `port_open` is live (a sourced library calls it).
  4. Apply SUP-1b's verdict to each other `shellcheck disable` in these files (114 in the
     tree): fix the code, or keep the directive with its reason. In
     `scripts/lib/scan-dockle.sh`, write the reason of each Dockle ignore beside its flag (the
     reasons sit today in `.dockleignore`, which nothing reads; CTR-3 deletes it in phase 4).
  5. Lower the numbers of `scripts/guards/allowlists/file_size.txt` to today's sizes
     (`setup-opentranscribe.sh` 2,723, 345 below its entry; `opentranscribe.sh` 2,591, 322
     below), so neither can regrow unseen.
  Follow the Google Shell Style Guide for function layout, `main` and quoting.
- **Checks:** `shellcheck`; `shfmt`; each touched script's `--help` and one failing call,
  captured before and after and equal (tests and users read this output); self-tests where
  they exist; the manifest unit tests (a shipped script sources only shipped files).
- **Guard:** the shell-helper, shell-duplicates and shell-suppression baselines.
- **Done:** XL-1's list is done; the three baselines are empty for the files this work item
  owns, and on the `ZERO` list once SH-2 and CLI-1 have emptied theirs.

### SH-2 Split the oversize shell files (R15)

- **Owns:** `scripts/e2e/update-visual-baselines.sh` (1,022 lines),
  `scripts/fetch-rag-eval-data.sh` (1,219), `scripts/release-tests/lib/guardrails.sh` (1,112),
  `scripts/release-tests/test-upgrade.sh` (2,820), the new modules they split into, and the
  four lines of those files in `scripts/guards/baselines/file_size.txt`; its lines of
  `scripts/guards/allowlists/suppressions.txt`. Not `scripts/guards/allowlists/file_size.txt`
  (SH-1's in phase 3a). Runs in phase 3a, after UPG-1 has merged.
- **Steps:** capture `--help` and the dry-run output of each; split by concern into sourced
  modules beside the file (`scripts/release-tests/lib/` already holds the pattern); move code
  verbatim first, then re-point callers; point tests that read a script's text at the module
  that now holds it; apply SUP-1b's verdicts for these files. The SC2329 findings of
  `test-upgrade.sh` (31, phase functions called by name) and `fetch-rag-eval-data.sh` (a
  callback) are kept with a reasoned directive and a row in
  `scripts/guards/allowlists/suppressions.txt`, never deleted (SH-1 step 3).
- **Checks:** the captures are equal before and after; `shellcheck`; `shfmt`; the release-test
  self-tests (`selftest-cleanup.sh`, `selftest-feature-checks.sh`); the unit tests that read
  these scripts. The scenario runs are pending the full test run.
- **Guard:** `guard-file-size`: the four entries leave the baseline.
- **Done:** none of the four files is over the cap; with CLI-1 and CTR-4 done,
  `baselines/file_size.txt` is empty, and the only shell files over the cap are the ones left
  on the allowlist (the two installers once SH-1 has split `scripts/common.sh`), each with a
  reason the phase review accepted.

### XL-4 One source per repeated fact (R2)

- **Owns:** only new files: one generator or drift test per fact, under `scripts/guards/` and
  `backend/tests/unit/tooling/`. Where a fact's copy must change, the change is made by the work item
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

XL-G needs XL-B merged (plan 15). XL-G5 needs RS-1's report (plan 10). Fix work items follow
the phase 2 moves. XL-W (plan 15) wires XL-G's checks; the coordinator wires XL-G5's.
