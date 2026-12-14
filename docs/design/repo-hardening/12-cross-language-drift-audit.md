# 12 Cross-language drift audit

- Status: planned
- Requirements: R2 ([list](00-requirements.md))
- Depends on: none
- Lanes: XL-G1, XL-G2, XL-G3, XL-1, XL-2, XL-3, XL-4, XL-5, SH-1

Tracked in this file only. The repo was written by many agents across three rewrites. This plan looks for what
that leaves behind (repeated code, parallel implementations, abandoned paths, helpers that should
be one abstraction) in **every** language, and extends the guards so it cannot return.

## Division of work

Each directory has one auditing lane, so nothing is audited twice.

| Area | Audit lane | Fix lanes |
|---|---|---|
| Python backend | BE-1 (plan 06) | BE-2 to BE-8 |
| Celery tasks | JOB-1 (plan 07) | JOB-2 to JOB-4 |
| TypeScript and Svelte | FE-1 (plan 08) | FE-2 to FE-8 |
| Rust | RS-1 (plan 10) | RS-2 to RS-5 |
| Dockerfiles | CTR-1 (plan 11) | CTR-2, CTR-3 |
| Shell and Python tooling under `scripts/` | **XL-1** (here) | **SH-1** (here) |
| Facts repeated across languages | **XL-2** (here) | **XL-4** (here) |
| Verification of every audit | **XL-3** (here) | |
| Guards for all languages | | **XL-G1 to XL-G3** (here) |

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
| Queue names | `celery_routing.py`, worker command lines in compose | Nothing: plan 07 JOB-4 |
| Ports, service names, image names | compose, shell, docs, dashboards, tests | Nothing: XL-2 |
| Shipped file list | `release-manifest.txt`, the offline package builder | Partly (manifest tests): XL-2 |

## Lanes

### XL-G1 Duplicate ratchet for Rust and shell (Sonnet, medium; phase 0; R2)

- **Owns:** `scripts/guards/check_duplicates.py`, `scripts/guards/baselines/duplicates.txt`, its
  tests.
- **Steps:** add `engine/crates`, `engine/xtask` (format `rust`) and the shell trees (format
  `bash`) to the scan; record today's clones as baseline entries; keep the 100-token threshold.
- **Checks:** the guard's tests; plant a clone in a Rust file and in a shell file.
- **Guard:** itself; add it to the engine and shell paths of the hook's `files` pattern.
- **Done:** a new clone in any of the four languages fails a commit.

### XL-G2 Layout guards (Sonnet, medium; phase 0; R4)

- **Owns:** new `scripts/guards/check_layout.py`, its allowlists and baselines, the hook entries
  `guard-root-entries` and `guard-scripts-layout`.
- **Steps:** one script, two rules, each with a shrinking list: tracked root entries (82 today)
  and loose files at the top of `scripts/` (178 today). Fail closed on unreadable input.
- **Checks:** its tests; plant a new root file.
- **Guard:** itself, in `lane-check.sh`.
- **Done:** a new root entry or loose script fails a commit.

### XL-G3 Shell helper guard (Sonnet, medium; phase 0; R2)

- **Owns:** new `scripts/guards/check_shell_helpers.py`, its baseline, the hook entry.
- **Steps:** count definitions of the logging and exit helpers (`die`, `log`, `print_*`, `info`,
  `ok`, `fail`, `bad`) outside `scripts/lib/`; baseline per file; the count only shrinks. The
  single-file installer is exempt, with the reason in the allowlist.
- **Checks:** its tests; plant a new `die()`.
- **Done:** a script cannot define its own copy of a library helper.

### XL-1 Shell and tooling audit (Opus, high, read-only; phase 1; R2)

- **Owns:** `inventory/shell.md`.
- **Steps:**
  1. Concepts written more than once: GPU detection, compose chain building, health waits, port
     checks, secret generation, version comparison, `.env` reading. Search by concept, not name.
  2. The three root CLIs: what the two user-shipped files must each carry by design, and what
     can come from `scripts/lib/` through the manifest.
  3. The 6 shell files in the file-size baseline: concerns of each.
  4. Python tooling under `scripts/`: modules that duplicate a backend helper.
- **Done:** a list of duplicated concepts with the one home for each.

### XL-2 Facts repeated across languages (Opus, high, read-only; phase 1; R2)

- **Owns:** `inventory/cross-language.md`.
- **Steps:** for ports, service names, image names, queue names, status words and the shipped
  file list: find every place each is written; name the source of truth; say whether the others
  should be generated from it or checked against it.
- **Done:** one row per fact with its source and its check.

### XL-3 Adversarial verification (Opus, high, read-only; end of phase 1; R2, R11)

- **Owns:** a `verified` column in each `inventory/*.md` findings table.
- **Steps:** with no access to the auditors' reasoning, try to refute each finding in source:
  dynamic dispatch, decorators, string lookups, test-only use, generated files. Re-count every
  number with a command.
- **Done:** every finding is confirmed, corrected or struck before S1.

### SH-1 Shell fixes (Sonnet, medium; phase 3; R2)

- **Owns:** `scripts/**/*.sh` helper definitions and the concepts on XL-1's list. Not `opentr.sh`
  (CLI-1) and not the release-test harness files of UPG lanes.
- **Steps:** replace each private helper with the `scripts/lib/` one; move each duplicated
  concept to its home; split the oversize files by concern.
- **Checks:** `shellcheck`; `shfmt`; each script's `--help`; self-tests where they exist.
- **Guard:** the XL-G3 baseline and the shell duplicates baseline shrink to empty.
- **Done:** XL-1's list is done; 5 of the 6 shell entries leave the file-size baseline.

### XL-4 One source per repeated fact (Sonnet, medium; phase 3; R2)

- **Owns:** the generators and tests XL-2 calls for (new files), and the single lines they
  replace in files no other lane owns at the time.
- **Steps:** per fact: add a check that compares the copies with the source, or generate them.
  Use an existing drift hook as the model.
- **Guard:** one drift test per fact.
- **Done:** the table above has a check in every row.

### XL-5 Converge (Opus, high; phase 6; R2, R12)

- **Owns:** `inventory/convergence.md`; the standards page
  `docs-site/docs/developer-guide/code-quality.md` (final numbers).
- **Steps:** fresh agents that have not seen the plans repeat every audit; run each guard with an
  empty baseline; compare with phase 1; list anything new. Repeat until two passes in a row find
  nothing new.
- **Done:** every metric in the README's starting table has an end value, at target or with a
  smaller, reasoned baseline.

## Depends on

Nothing for the guards. Fix lanes follow the phase 2 moves.
