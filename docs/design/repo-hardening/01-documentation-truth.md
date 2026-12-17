# 01 Documentation truth

- Status: planned
- Requirements: R1, R6, R10, R12, R14, R15 ([list](00-requirements.md))
- Depends on: 04, 06, 07, 10
- Work items: DOC-1a, DOC-1b, DOC-2, DOC-3a, DOC-3b, DOC-3c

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
| `docs/` | 575 files; 57 loose guides, many duplicating docs-site pages; 64 design plans, about half for shipped releases; one profile-data folder, `docs/diarization-vram-profile/`, holds 210 files and 61 MB |
| Markdown lint baseline (2026-12-17) | 242 entries: docs-site pages 91 and blog 18, `docs/` 95, READMEs 17, `CLAUDE.md` guides 10, others 11 (9 for DOC-1b, 2 in a file ROOT-3 deletes) |
| `guard-doc-references` | Exists. Checks paths under `backend/`, `frontend/src/`, `scripts/`, `docs/`, `docs-site/`. Does not check root files, `deploy/`, `engine/`, compose or Dockerfile names, or commands |

## Work items

### DOC-1a, DOC-1b User docs truth pass (R6, R10)

Two work items with separate folders, so they run side by side. Both start after XL-G has
merged: step 5 needs its extended guard. `PY` is `backend/venv/bin/python`.

| | DOC-1a | DOC-1b |
|---|---|---|
| Folders of `docs-site/docs/` | `operations/`, `installation/`, `getting-started/`, `configuration/` (50 pages) | `developer-guide/` (not `full-test-matrix.md`, which is REL-1's, and not the version row of `code-quality.md`, which is XL-B's), `user-guide/`, `features/`, `authentication/`, `compliance/`, `legal/`, `faq.md` (80 pages) |
| Also owns | The v0.7.0 section of `CHANGELOG.md`; the facts of the root `README.md` | The false statements in the root `CLAUDE.md`; `docs-site/blog/**` (18 lint entries); the 9 loose Markdown entries below |
| Markdown-lint entries to burn | 45 | 46 in the pages, 18 in the blog, 9 loose |

- **Owns:** as the table says. Content only, no file moves.
- **Steps:**
  1. Take the flagged pages of your folders from `inventory/docs-pages.tsv` (35 name a removed
     component). For each mention decide: wrong (fix), deliberate history (move under a
     "Version notes" page), or a model name that is still correct (keep).
  2. Do not re-check by hand every command, flag, port and setting of every page here: the
     pages are rewritten to their budget in phase 5 (AUD-4 to AUD-7), when paths and settings
     are final, and that is where the full read happens. In phase 0 fix what a tool reports
     (steps 4 and 5) and what step 1 finds.
  3. **DOC-1a:** put the release-note text of
     [plan 04](04-repo-root-scripts-and-config.md#release-note-text) on
     `operations/upgrading-to-0-7-0`, replacing the section headed "Update with `update-full`,
     not `update`" (it tells a 0.6.x user to run the old `update-full`, the path that fails),
     and in the changelog. Keep the heading "Common Upgrade Issues" of `operations/upgrading`
     (the 0.6.x script prints its anchor, `#common-upgrade-issues`) and add the recovery line
     under it (C14). **DOC-1b:** fix the project overview of the root `CLAUDE.md`, and its GPU
     section, which says a second card is usable by default: the rule is one card unless a
     second is reserved, and the fresh-install scenario and the chart's GPU test both default
     to one.
  4. Fix the markdown-lint findings of your files: first
     `markdownlint-cli2 --fix` through the guard's own tool, then by hand (most are a code
     fence with no language or a second top heading), then `$PY
     scripts/guards/check_markdown_lint.py --tighten`. Put any URL that contains a
     `<placeholder>` in a code span: a bare one breaks the MDX build.
  5. Fix what the extended docs guard (XL-G part 3) reports for your files: a path, a route, a
     command or a setting name that does not exist. Then `--tighten` its baseline.
  6. **DOC-1b, the 9 loose entries:** `.claude/skills/docker-build-push/SKILL.md`,
     `backend/app/services/chat/notes/english-only.md` and `excerpt-budget-and-citations.md`,
     `backend/app/services/search/notes/fusion.md`, `scripts/notes/test-overlays.md`,
     `windows-installer/INSTALL-WINDOWS.md` are fixed. The three files under
     `backend/app/legal/documents/` (`operator-acknowledgment.md`, `privacy-notice.md`,
     `terms-of-use.md`, rule MD025) are **not edited**: the app identifies a legal text by the
     hash of its bytes (`MANIFEST.json`, `app/legal/registry.py`), so any edit makes every user
     accept it again. Add a `.markdownlint.jsonc` beside them that turns MD025 off for that
     folder, with this reason in a comment (a configuration file in a folder applies to that
     folder, <https://github.com/DavidAnson/markdownlint-cli2>).
- **Red, then green:** `$PY scripts/guards/check_markdown_lint.py --empty` lists the entries of
  your files before and none after; the extended docs guard the same.
- **Checks:** `scripts/lane-check.sh`; `$PY scripts/guards/check_doc_references.py`; `$PY
  scripts/guards/check_markdown_lint.py`; `scripts/safe-precommit.sh run --files <touched>`.
  The docs build (broken links fail it) is a push-stage hook and is pending the full run.
  DOC-1b also runs `$PY -m pytest backend/tests/unit -k "legal" -n 4` to show the legal
  documents' hashes did not move.
- **Guard:** the extended docs path guard (XL-G, plan 12); `guard-markdown`.
- **Done:** no page of your folders names a removed component outside a version-notes page; no
  markdown-lint or docs-guard entry is left for your files; the upgrade steps on the page are
  the ones Scenario B-doc runs.

### DOC-2 The `docs/` folder (R1, R6)

Phase 2, after ROOT-3. The three decisions it needs are taken: shipped-release plans and
superseded guides are deleted (git history keeps them); the profile data leaves the tree
without a history rewrite; `docs/market-research/` stays.

- **Owns:** `docs/**` except `docs/design/repo-hardening/`; new `inventory/move-map.docs.tsv`
  (its own ledger file: one row per file that stays, moves or goes); new
  `inventory/docs-carryover.md`; new `backend/tests/unit/test_docs_folder_layout.py`.
- **Steps:**
  1. For each of the 57 loose guides: if a docs-site page covers it, delete it; if it holds
     something the site lacks, copy that text into `inventory/docs-carryover.md` under the
     name of the docs-site section it belongs to (the phase-5 item for that section places
     it), then delete the guide; if it is history, delete it.
  2. Delete design plans whose work shipped. Keep plans for open work and any file a code
     comment, test or doc cites (`rg -n "<file name>"` over the tree first; a hit outside
     `docs/` keeps the file or moves the reference).
  3. Group what remains: `design/`, `results/`, `research/`, `agent-workflow/`, `whitepaper/`,
     `upstream-patches/`, `security/`, `releases/`. Write the rows into `move-map.docs.tsv` and
     apply them with `apply-move-map.py --rows DOC-2`.
  3a. References to scripts and compose files that no longer exist, found by the phase-1
     audits: `docs/diarization-boundary-results/cloud-comparison.md` names
     `compare_cloud_boundaries` (gone); `docs/diarization-vram-profile/README.md` names
     `docker-compose.benchmark.yml` (no such file; the folder is archived in step 4, so record
     it in the archive note, not in the tree). A guide that stays has each such reference fixed
     or removed. `docs/CROSS_PLATFORM_README.md`, `docs/PROMPT_ENGINEERING_README.md` and
     `docs/PROMPT_ENGINEERING_GUIDE.md` are loose guides like the others (step 1); the
     docstring of `backend/app/services/topic_extraction_service.py` cites the guide and changes
     with it. `guard-doc-references --empty` lists nothing under `docs/` at the end.
  4. `docs/diarization-vram-profile/` (210 files, 61 MB): pack it into one archive under
     `.claude/work/` (not tracked), record its SHA-256 and file count in
     `docs/results/README.md`, and `git rm` the folder. The coordinator attaches the archive to
     the release; nothing is uploaded from a work item.
- **Red, then green:** `test_docs_folder_layout.py` fails on today's tree (57 loose files) and
  passes at the end.
- **Checks:** `$PY scripts/guards/check_doc_references.py`; `$PY scripts/dev/apply-move-map.py
  --check`; `$PY scripts/guards/check_markdown_lint.py --tighten`; `$PY -m pytest
  backend/tests/unit/test_docs_folder_layout.py -n 0`; `scripts/safe-precommit.sh run --files
  <touched>`.
- **Guard:** the test: `docs/` has no loose file except `CONTRIBUTING.md` and
  `CODE_OF_CONDUCT.md`, and no folder outside the eight; the 95 `docs/` entries leave the
  markdown-lint baseline, by deletion or by a fix.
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

DOC-1a and DOC-1b start after XL-G (plan 12) has merged. DOC-2 runs in the serial move phase.
DOC-3 is last: paths settle only after plans 04, 06, 07, 10.
