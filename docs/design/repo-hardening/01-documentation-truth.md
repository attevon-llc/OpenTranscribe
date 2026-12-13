# 01 Documentation truth

## Goal
Every doc describes the app as it is: the docs site, the READMEs and the agent `CLAUDE.md` files.
After three rewrites, a reader (or an agent) who follows a doc must get a working result.

## Evidence
- The root `CLAUDE.md` still names WhisperX and PyAnnote as the engine, and tells readers to install
  `requirements-nodeps.txt`. That file no longer exists.
- 35 docs-site pages mention WhisperX, faster-whisper or PyAnnote. Some are deliberate history; each needs checking.
- There are 100 `CLAUDE.md` files with 13.5K lines. Agents load the relevant ones at the start of a
  session, so stale or duplicated text costs every session tokens and sends it the wrong way.
- The repo root holds `README.md`, `README-OFFLINE.md`, `TELEMETRY.md` and others. `docs/` holds about 60
  loose files: design plans, results, guides and notes, all mixed together.

## Scope
- **Part 1, user-facing, this release:** the docs site, `README.md`, the install, upgrade and offline
  guides, and the configuration reference.
- **Part 2, agent docs, last phase:** the `CLAUDE.md` tree, `docs/agent-workflow/` and `scripts/notes/`.
- **Part 3, `docs/` layout:** split it into `design/`, `results/`, `operations/` and `archive/`, and move
  history out of the way.

## Approach
1. Inventory every claim that names a component, command, file path or setting. Check each one against
   the code. A script can find the paths and commands that no longer exist.
2. Fix it or delete it. Kept history goes under an "archive" heading or folder, never in a how-to.
3. Agent docs: one fact in one place. The root `CLAUDE.md` holds only what applies everywhere, and
   each nested file holds only its own directory. Remove duplication, cut incident stories down to the rule
   plus a link, and set a line budget per file.
4. Add a guard: a docs-link and path checker in pre-commit, so a moved file breaks the docs build, not
   the reader. Docusaurus already fails on broken links; extend that to the code paths and commands docs cite.

## Lanes
- DOC-1: the user docs truth pass (this release).
- DOC-2: the `docs/` folder layout.
- DOC-3: the `CLAUDE.md` consolidation (after 04, 06 and 07).
- DOC-4: the path and command checker hook.

## Done when
- Every install path in the docs works on a fresh machine (the release rehearsal proves it).
- No doc names a removed component except under an archive heading.
- The checker hook is green and would fail on a moved file.
- The `CLAUDE.md` total is measurably smaller, with no lost rules (each removal is listed with where it went).

## Related
Issues #566 and #1206 (settings docs follow 04).
