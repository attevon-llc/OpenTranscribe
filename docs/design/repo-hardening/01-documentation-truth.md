# 01 Documentation truth

- Status: planned
- Requirements: R1, R6, R12 ([list](00-requirements.md))
- Depends on: 04, 06, 07, 10
- Lanes: DOC-1, DOC-2, DOC-3a, DOC-3b, DOC-3c, DOC-4

Issue #1397. Decisions: [D6, D9](00-structural-decisions.md). Contract:
[C14](README.md#upgrade-and-compatibility).

## Goal

Every doc describes the app as it is. A reader or an agent who follows a doc gets a working
result. Structure and density of the docs site are [plan 13](13-audience-paths.md); this plan
owns whether the statements are true, the `docs/` folder, and the `CLAUDE.md` tree.

## Measured

| What | Count |
|---|---|
| Docs-site pages naming a removed component (WhisperX, faster-whisper, PyAnnote) | 35 of 130 |
| `CLAUDE.md` files naming one | 19 of 100 |
| Root `CLAUDE.md` | 399 lines; tells readers to install a requirements file that no longer exists; names the old engine as the product |
| `CLAUDE.md` tree | 13,534 lines; 24 files over 200 lines; 13 at the 400-line cap; none under `engine/` |
| `docs/` | 566 files; 57 loose guides, many duplicating docs-site pages; 64 design plans, about half for shipped releases |
| `guard-doc-references` | Exists. Checks paths under `backend/`, `frontend/src/`, `scripts/`, `docs/`, `docs-site/`. Does not check root files, `deploy/`, `engine/`, compose or Dockerfile names, or commands |

## Lanes

### DOC-1 User docs truth pass (Sonnet, medium; phase 0; R6)

- **Owns:** `docs-site/docs/**` (content only, no moves), `README.md` facts, the false statements
  in the root `CLAUDE.md`.
- **Steps:**
  1. Take the 35 flagged pages from `inventory/docs-pages.tsv`. For each mention decide: wrong
     (fix), deliberate history (move under a "Version notes" page), or a model name that is still
     correct (keep).
  2. For every command, flag, path, port and setting a page cites, check it against the code.
  3. Fix the root `CLAUDE.md` project overview and the venv instructions.
- **Checks:** `guard-doc-references`; `guard-markdown`; the docs build (broken links fail it).
- **Guard:** DOC-4.
- **Done:** no page names a removed component outside a version-notes page; every cited command
  exists.

### DOC-4 Extend the docs path guard (Sonnet, medium; phase 0; R6)

- **Owns:** `scripts/guards/check_doc_references.py`, its allowlist and tests.
- **Steps:**
  1. Add the prefixes `engine/`, `deploy/`, `nginx/`, `security/` and root file names
     (`docker-compose*.yml`, `Dockerfile*`, `*.sh` at the root) to the path pattern.
  2. Add a command check: a fenced `./opentr.sh <sub>` or `./opentranscribe.sh <sub>` must name a
     subcommand the script has (read from the C2 snapshot of plan 04).
  3. Record today's new findings as a shrinking baseline; do not allowlist them.
- **Checks:** the guard's own tests; plant a dead path and a dead subcommand.
- **Guard:** itself, in `lane-check.sh`.
- **Done:** phase 2 moves cannot leave a stale path in a living doc.

### DOC-2 The `docs/` folder (Sonnet, medium; phase 2; R1, R6)

- **Owns:** `docs/**` except `docs/design/repo-hardening/`.
- **Steps:**
  1. For each of the 57 loose guides: if a docs-site page covers it, delete it; if it holds
     something the site lacks, hand that text to plan 13's lane for the section and then delete
     it; if it is history, delete it (owner decision O5).
  2. Delete design plans whose work shipped. Keep plans for open work and any file a code
     comment, test or doc cites (search first).
  3. Group what remains: `design/`, `results/`, `research/`, `agent-workflow/`, `whitepaper/`,
     `upstream-patches/`, `security/`, `releases/`. Rows go through the move ledger.
  4. The profile-data folder follows owner decision O6.
- **Checks:** `guard-doc-references`; `apply-move-map.py --check`.
- **Guard:** a test that `docs/` has no loose file except `CONTRIBUTING.md` and
  `CODE_OF_CONDUCT.md`.
- **Done:** every file under `docs/` is in one of the eight folders and is live.

### DOC-3a, DOC-3b, DOC-3c `CLAUDE.md` consolidation (Sonnet, medium; phase 5; R1, R12)

Three lanes by tree, so no two write the same file: **3a** root, `scripts/`, `.github/`,
`docs-site/`; **3b** `backend/` (42 files); **3c** `frontend/` (48 files).

- **Owns:** the `CLAUDE.md` files of its tree; 3a also owns new `.claude/rules/*.md`.
- **Steps:**
  1. List every rule in each file with its target: stays, moves to the root, moves to a
     `.claude/rules/<language>.md` file with `paths`, moves to `docs/agent-workflow/`, or is
     deleted because the code or a guard now enforces it. Commit this list first.
  2. Rewrite each file to the D9 shape: purpose, key files, rules, traps, checks.
  3. Step the cap in `check_file_size.py`: 300 when the tree is under it, then 200.
- **Checks:** `guard-doc-references`; `guard-file-size`; the path audit over every backtick path.
- **Guard:** the stepped cap; a total-lines ratchet (start 13,534).
- **Done:** root at most 200 lines; every nested file at most 200; total at most 9,000; the list
  from step 1 shows where each removed rule went.

## Depends on

DOC-2 runs in the serial move phase. DOC-3 is last: paths settle only after plans 04, 06, 07, 10.
