# 01 Documentation truth

- Status: planned
- Requirements: R1, R6, R10, R12, R14, R15 ([list](00-requirements.md))
- Depends on: 04, 06, 07, 10
- Work items: DOC-1, DOC-2, DOC-3a, DOC-3b, DOC-3c

Issue #1397. Decisions: [D6, D9](00-structural-decisions.md). Contract:
[C14](README.md#upgrade-and-compatibility).

Sources: Diátaxis (<https://diataxis.fr/>); Keep a Changelog (<https://keepachangelog.com/>); the Claude Code
memory docs (<https://code.claude.com/docs/en/memory>).

## Goal

Every doc describes the app as it is. A reader or a contributor who follows a doc gets a working
result. Structure and density of the docs site are [plan 13](13-audience-paths.md); this plan
owns whether the statements are true, the `docs/` folder, and the `CLAUDE.md` tree.

## Measured

| What | Count |
|---|---|
| Docs-site pages naming a removed component (WhisperX, faster-whisper, PyAnnote) | 35 of 130 |
| `CLAUDE.md` files naming one | 19 of 100 |
| Root `CLAUDE.md` | 399 lines; still presents the old Python engine as the product |
| `CLAUDE.md` tree | 13,534 lines; 24 files over 200 lines; 13 at the 400-line cap; none under `engine/` |
| `docs/` | 575 files; 57 loose guides, many duplicating docs-site pages; 64 design plans, about half for shipped releases |
| Markdown lint baseline (2026-12-17) | 242 entries: docs-site pages 109, `docs/` 95, READMEs 17, `CLAUDE.md` guides 10, others 11 |
| `guard-doc-references` | Exists. Checks paths under `backend/`, `frontend/src/`, `scripts/`, `docs/`, `docs-site/`. Does not check root files, `deploy/`, `engine/`, compose or Dockerfile names, or commands |

## Work items

### DOC-1 User docs truth pass (R6, R10)

- **Owns:** `docs-site/docs/**` (content only, no moves), `README.md` facts, the false statements
  in the root `CLAUDE.md`, the v0.7.0 section of `CHANGELOG.md`.
- **Steps:**
  1. Take the 35 flagged pages from `inventory/docs-pages.tsv`. For each mention decide: wrong
     (fix), deliberate history (move under a "Version notes" page), or a model name that is still
     correct (keep).
  2. For every command, flag, path, port and setting a page cites, check it against the code.
  3. Fix the root `CLAUDE.md` project overview.
  4. Put the release-note text of [plan 04](04-repo-root-scripts-and-config.md#release-note-text)
     on `operations/upgrading-to-0-7-0` and in the changelog. Keep the
     `operations/upgrading#common-upgrade-issues` anchor and add the recovery line there (C14).
  5. After ROOT-2: update every page that tells a reader to pass a compose file with `-f` (C6).
  6. Fix the 109 markdown-lint findings in the pages (most are a code fence with no language
     or a second top heading), with the guard's `--tighten`. Put any URL that contains a
     `<placeholder>` in a code span: a bare one breaks the MDX build.
  7. Fix what the extended docs guard reports for these pages: a route, a command or a setting
     name that does not exist.
  8. `developer-guide/full-test-matrix.md` belongs to REL-1 in this phase and is left alone.
- **Checks:** `guard-doc-references`; `guard-markdown`; the docs build (broken links fail it).
- **Guard:** the extended docs path guard (XL-G, plan 12).
- **Done:** no page names a removed component outside a version-notes page; every cited command
  exists; the upgrade steps on the page are the ones Scenario B-doc runs.

### DOC-2 The `docs/` folder (R1, R6)

- **Owns:** `docs/**` except `docs/design/repo-hardening/`.
- **Steps:**
  1. For each of the 57 loose guides: if a docs-site page covers it, delete it; if it holds
     something the site lacks, hand that text to plan 13's work item for the section and then delete
     it; if it is history, delete it (maintainer decision pending).
  2. Delete design plans whose work shipped. Keep plans for open work and any file a code
     comment, test or doc cites (search first).
  3. Group what remains: `design/`, `results/`, `research/`, `agent-workflow/`, `whitepaper/`,
     `upstream-patches/`, `security/`, `releases/`. Rows go through the move ledger.
  4. The profile-data folder follows a pending maintainer decision.
- **Checks:** `guard-doc-references`; `apply-move-map.py --check`.
- **Guard:** a test that `docs/` has no loose file except `CONTRIBUTING.md` and
  `CODE_OF_CONDUCT.md`; the 95 `docs/` entries leave the markdown-lint baseline, by deletion or
  by a fix.
- **Done:** every file under `docs/` is in one of the eight folders and is live.

### DOC-3a, DOC-3b, DOC-3c `CLAUDE.md` consolidation (R1, R12)

Three work items by tree, so no two write the same file: **3a** root, `scripts/`, `.github/`,
`docs-site/`; **3b** `backend/` (42 files); **3c** `frontend/` (48 files).

- **Owns:** the `CLAUDE.md` files of its tree; 3a also owns new `.claude/rules/*.md`.
- **Steps:**
  1. List every rule in each file with its target: stays, moves to the root, moves to a
     `.claude/rules/<language>.md` file with `paths`, moves to `docs/agent-workflow/`, or is
     deleted because the code or a guard now enforces it. Commit this list first.
  2. Rewrite each file to the D9 shape: purpose, key files, rules, traps, checks.
  3. Step the cap in `check_file_size.py`: 300 when the tree is under it, then 200.
- **Checks:** `guard-doc-references`; `guard-file-size`; the path audit over every backtick path.
- **Guard:** the stepped cap; a total-lines ratchet (start 13,534); the last markdown-lint and
  doc-reference baseline entries of these files go, so both baselines join the `ZERO` list.
- **Done:** root at most 200 lines; every nested file at most 200; total at most 9,000; the list
  from step 1 shows where each removed rule went.

## Depends on

DOC-2 runs in the serial move phase. DOC-3 is last: paths settle only after plans 04, 06, 07, 10.
