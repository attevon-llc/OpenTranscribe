# 13 Audience paths: READMEs and the docs site

- Status: in progress. Phase 1 done: AUD-1 (`inventory/docs-pages.tsv`,
  `inventory/docs-structure.tsv`, `inventory/readmes.tsv`, `inventory/screenshots.tsv`),
  verified by XL-3
- Requirements: R3, R6, R7, R10, R14, R15 ([list](00-requirements.md))
- Depends on: 01, 04
- Work items: AUD-1, AUD-2, AUD-3, AUD-10, AUD-4, AUD-5, AUD-6, AUD-7, AUD-9, AUD-8

Tracked in this file only. Decisions: [D6](00-structural-decisions.md). Contract:
[C14](README.md#upgrade-and-compatibility). Whether statements are true is
[plan 01](01-documentation-truth.md); this plan owns structure, length and pictures.

Sources: Diátaxis (<https://diataxis.fr/start-here/>, <https://diataxis.fr/how-to-use-diataxis/>); Docusaurus
multiple sidebars (<https://docusaurus.io/docs/sidebar/multiple-sidebars>), the client redirects
plugin (<https://docusaurus.io/docs/api/plugins/@docusaurus/plugin-client-redirects>) and the
broken-link settings (<https://docusaurus.io/docs/api/docusaurus-config#onBrokenLinks>).

**Paths.** Paths are written as they are at commit 874949b7d. Phase 5 runs after every move, so
each work item resolves a path outside `docs-site/` through the move ledger (`inventory/move-map*.tsv`) first.
`inventory/` means `docs/design/repo-hardening/inventory/`. New unit tests go in
`backend/tests/unit/tooling/` (L4).

## Goal

Each reader finds their path in one click and each page gives what its section needs, briefly,
with a screenshot wherever a screen is involved.

## Targets

| What | Today | Target | Guard |
|---|---|---|---|
| Root `README.md` | 230 lines, 24 headings | at most 80 lines: one line on what it is, one neutral image, three strengths, a quickstart of three steps or fewer, links out | `guard-readme-budget` |
| `README-OFFLINE.md`, `TELEMETRY.md` | 622 and 51 lines at the root | Content on `installation/offline-installation` and `operations/telemetry`; one pointer line in the README; the root files deleted | `guard-root-entries` |
| All 52 tracked READMEs | `scripts/` 986 lines, `backend/` 509, `backend/app/api/` 493, `scripts/perf/load/` 423, `backend/tests/e2e/` 421 | Every README but the root at most 60 lines; `scripts/` index generated | same guard |
| Docs site | 130 pages, 279K words, median 174 lines | Nine sections and a "Run it for a team" path (D6); every hand-written page at most 200 lines | page-length ratchet |
| Pages over 200 lines | 55 (27 over 400) | 0 outside generated reference | same ratchet |
| Screen pages without an image | 31 of 47 | 0 | image check |
| Screenshots | 119 files | Every one current, neutral, referenced, with a provenance row | provenance test |

Per page: [`inventory/docs-pages.tsv`](inventory/docs-pages.tsv) (lines, words, images, flags,
target section, first-pass verdict).

## Density standard

1. One task or one topic per page; the title names it.
2. At most 200 lines. Generated reference pages are exempt.
3. The first screen says what the page is for and what the reader needs first.
4. Numbered steps and tables before prose. No history: changes belong in the changelog.
5. Facts that are reference (settings, flags, ports) live in the Reference section and are linked.
6. A page about a screen shows the screen, with a current, neutral screenshot.
7. Nothing is said twice: a second page links to the first.

## How the docs work is kept collision-free

The site build fails on any broken link or anchor, and the sidebar is one explicit file. So a
page that is cut, moved, merged or split changes files that other pages and the sidebar name.
That work is therefore done **once, by one work item, before the pages are edited** (the same
rule as code: move first, then change).

| Step | Work items | What they may change |
|---|---|---|
| 1 | AUD-3 and AUD-2, side by side | AUD-3: sidebar, navbar, redirect list, the guards. AUD-2: READMEs, and text appended to docs pages |
| 2 | AUD-10, alone | The set of pages: cut, move, merge, split; redirects; sidebar entries; links |
| 3 | AUD-4, AUD-5, AUD-6, AUD-7, side by side | The text inside their own pages only. No file is created, deleted or renamed |
| 4 | AUD-9, alone | Two new pages, the two pages AUD-10's splits created, and their sidebar entries |
| 5 | AUD-8, alone | Image files and image references |

`docs-site/sidebars.ts` and the redirect list in `docs-site/docusaurus.config.ts` have one owner
at a time: AUD-3, then AUD-10, then AUD-9. `operations/upgrading` is never moved, merged or
split: a published script prints its anchor (C14).

**Links to a heading use the slug Docusaurus generates from the heading text.** No work item
adds an explicit `{#id}` to a heading; a test already fails on one. When a heading's text
changes, the inbound links change with it.

## Work items

### AUD-1 Triage of pages and READMEs (R3, R6)

Phase 1, read-only.

- **Owns:** `inventory/docs-pages.tsv` (adds `verdict`, `merge_into`, `owner`,
  `screenshots_needed`); new `inventory/docs-structure.tsv`, `inventory/readmes.tsv`,
  `inventory/screenshots.tsv`.
- **Steps:**
  1. Read every page. Confirm or correct its `target_section`.
  2. Give each a verdict: keep; trim; split; merge; cut; move. Give each an `owner`: the one of
     AUD-4 to AUD-7 that edits it after the structural pass. A merged page belongs to the owner
     of its target.
  3. Write `docs-structure.tsv`, the exact operations AUD-10 applies, one per row: `cut` (page,
     where its inbound links go); `move` (page, new path); `merge` (page, target page); `split`
     (page, the headings that leave, the new file name and title for each part); `block` (page,
     the heading of a reference table that moves, the Reference page that receives it).
  4. For pages over 400 lines, name what leaves: reference tables, history, repeated text.
  5. Write `screenshots.tsv`: a shot id per screenshot a screen page needs (page, screen, state,
     crop), and for each of the 119 existing files: current, stale or unreferenced. Record which
     theme the existing set uses; the whole site uses one.
  6. Write `readmes.tsv`: every tracked README with its line count and a verdict (keep, trim,
     delete), and for each block of text the docs site lacks, the page and heading that
     receive it.
  7. The redirects needed (C14) follow from `docs-structure.tsv`: every `cut`, `move` and
     `merge` row. Check no row touches `operations/upgrading`.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** every page row has a verdict and an owner; the owners' page sets are disjoint and
  cover all pages; every README has a verdict.

### AUD-2 Root README and every other README (R3, R7)

Phase 5, step 1.

- **Owns:** every tracked `README*.md` outside `docs/design/`; `TELEMETRY.md`; new
  `deploy/README.md`; new `scripts/guards/check_readme_budget.py`, its baseline and its tests;
  the `scripts/README.md` index generator; in `scripts/build-offline-package.sh` and
  `scripts/install-offline-package.sh` the lines that copy or name `README-OFFLINE.md`; the
  references to the two deleted root files in `backend/app/legal/documents/data-flows-annex.md`,
  `backend/tests/unit/test_telemetry_deployment_modes.py`, `test_no_stale_gated_model_docs.py`
  and, if DOC-2 kept it, `docs/BUILD_PIPELINE.md`; the lines of `backend/app/db/CLAUDE.md` and
  `scripts/CLAUDE.md` that point at README text it cuts (re-pointed in the same commit); one
  line in `CHANGELOG.md` under v0.7.0 for the two moved files. In step 1 only, it may **append** text to the docs pages `readmes.tsv`
  names.
- **Steps:**
  1. Write the guard first: root at most 80 lines; every other tracked README at most 60;
     lines between `<!-- BEGIN GENERATED -->` and `<!-- END GENERATED -->`, and between the
     crate-map markers of `engine/README.md` (plan 10), are not counted; a missing end marker
     fails. The baseline starts with every README over its budget and only shrinks. Watch it
     fail on a planted 81st line in the root file.
  2. For each `readmes.tsv` block the site lacks: append it, verbatim, to the page and heading
     named there. AUD-10 and the density work items shorten it later.
  3. Write the root README to the target. The image comes from the demo-seeded stack; until
     AUD-8 has captured it, reuse an existing neutral screenshot.
  4. Delete `README-OFFLINE.md` and `TELEMETRY.md`; re-point every reference above to the docs
     page. The offline package builder copies `docs-site/docs/installation/offline-installation.md`
     into the package as its README, without the front matter. If a test pins the hash or
     version of the legal annex, follow that test's procedure for a text change.
  5. Add one line pointing to the acknowledgements page (plan 03, DEP-4).
  6. Cut each other README to its purpose plus links. Text that repeats a `CLAUDE.md` guide or
     a docs page is deleted, not moved. Generate the `scripts/` index between the generated
     markers; its `--check` mode is the hook `scripts-index-current`.
  7. Hand the coordinator the two hook stanzas.
- **Checks:** `guard-doc-references`; `guard-markdown`; the guard's tests; the tests named in
  "Owns"; `bash -n` and `shellcheck` on the two offline scripts.
- **Guard:** `guard-readme-budget`; `guard-root-entries`.
- **Done:** budgets hold for all READMEs, so the budget baseline is empty and on the `ZERO`
  list (R15); the 17 README entries leave the markdown-lint baseline; every link resolves; the
  offline README entry leaves `layout_root.txt` (`guard-root-entries --tighten`). That file
  joins the `ZERO` list here if RS-2 has run, otherwise when RS-2 removes `tools/`.

### AUD-3 Sections, sidebars and guards (R6, R10)

Phase 5, step 1.

- **Owns:** `docs-site/sidebars.ts`; the navbar and the `movedPages` list in
  `docs-site/docusaurus.config.ts`; new `scripts/guards/check_docs_pages.py`, its baselines and
  tests; new `docs-site/docs/operations/run-it-for-a-team.md` (no new folder: sections are sidebar
  groups, not directories). It edits no other page.
- **Steps:**
  1. Read the Docusaurus pages above for the pinned version (3.10).
  2. Snapshot first: write every route of the site as it is published today into the guard's
     route file, from the page list and the existing `movedPages`. Do this before any change.
  3. Regroup the existing entries of `sidebars.ts` into the nine sections under four navbar
     entries, from the `target_section` column. No file moves and no page id changes here.
  4. Add the "Run it for a team" landing page in Administer: sizing and footprints, single
     sign-on, backups and recovery, retention and legal holds, compliance, upgrades, each one
     line and a link.
  5. The guard, three checks, each a ratchet on the shared baseline module: a route of the
     snapshot answers (a page or a redirect); a hand-written page is at most 200 lines
     (baseline 55); a page in a screen section has an image (baseline 31). Partials (names
     starting with `_`) and generated pages are exempt by rule, not by listing.
  6. Hand the coordinator the hook stanza.
- **Checks:** the docs build (`cd docs-site && npm run build`, with the shared `node_modules`);
  the guard's tests with a planted missing route, a planted long page and a planted page with
  no image.
- **Guard:** `guard-docs-pages` (routes, length, images).
- **Done:** the site shows the nine sections; every route of the snapshot answers. Row C14.

### AUD-10 Apply the structural verdicts (R6, R10)

Phase 5, step 2, alone. It changes which pages exist; it does not shorten or reword them.

- **Owns:** every file under `docs-site/docs/` (create, delete, rename, and moving blocks of
  text verbatim); `docs-site/sidebars.ts`; the `movedPages` list; link targets inside any page.
- **Steps:** apply `inventory/docs-structure.tsv` in this order, one commit per kind.
  1. `cut`: delete the page, add its redirect, point inbound links at the page the row names.
  2. `move`: `git mv`, add the redirect, fix inbound links and the sidebar entry.
  3. `merge`: append the source page's body to the target under a heading with the source's
     title, delete the source, add the redirect, fix inbound links.
  4. `split`: move the named headings, verbatim, into the new files; add sidebar entries; link
     the parts to each other.
  5. `block`: move the named reference table, verbatim, to the Reference page the row names;
     leave a one-line link behind.
  5a. A row ENV-3 already applied (the `Task Recovery` split of
     `configuration/environment-variables.md`, if ENV-3 regenerated that page first) is
     skipped and recorded as done.
  6. Carry-over: place each block of `inventory/docs-carryover.md` (text DOC-2 saved from
     `docs/` in phase 2), verbatim, on the page its heading names. The density work items
     shorten it afterwards.
  7. Run the docs build after each commit. It must pass before the next kind starts.
- **Checks:** the docs build; `guard-docs-pages` (the route check); `guard-doc-references`.
- **Guard:** the route check: a route that disappears with no redirect fails. Plant: delete a
  page with no redirect.
- **Done:** every row of `docs-structure.tsv` is applied; the build is green; no route of the
  snapshot is lost; `docs-pages.tsv` lists the pages as they now are, each with its owner.
- **Stop and report if:** a row cannot be applied as written (the heading is gone, the target
  does not exist). Do not improvise a structure.

### AUD-4 to AUD-7 Density pass (R6)

Phase 5, step 3. Four work items with separate page sets, by the `owner` column:

| Work item | Sections | Pages | Over budget |
|---|---|---|---|
| AUD-4 | Get started; Using the app | 41 | 20 |
| AUD-5 | Administration; Authentication; Privacy, legal and compliance | 38 | 8 |
| AUD-6 | Deploy and operate; Models and integrations; Reference | 28 | 15 |
| AUD-7 | Developers | 23 | 12 |

The counts are before AUD-10; the `owner` column after it is the list that binds.

- **Owns:** the text of its own pages. It creates, deletes and renames nothing, and does not
  edit `sidebars.ts`, the config or another work item's page.
- **Steps:** apply the density standard to each page, longest first. This is also the full
  manual read that phase 0 left out (plan 01, DOC-1a and DOC-1b step 2): check every command,
  flag, port and setting on the page against the code as it is now, and fix what is wrong.
  Apply the `trim` notes of AUD-1; mark each place a screenshot is needed with its shot id as an MDX comment
  (`{/* shot: <id> */}`); keep the text of any heading that a page outside the work item links
  to (the build names them).
- **Checks:** the docs build; `guard-docs-pages --tighten`; `guard-doc-references`;
  `guard-markdown`.
- **Guard:** the length baseline and the docs-page part of the duplicates baseline (XL-G).
- **Done:** no page of the work item is over budget; no block of text is repeated across its
  pages (density rule 7); its entries are gone from both baselines.
- **Stop and report if:** a page cannot reach 200 lines without a split. That is a row for
  the coordinator to add to the structure list, not a file to create here.

### AUD-9 Missing pages for features that exist (R6)

Phase 5, step 4, alone.

- **Owns:** `authentication/scim.md` and `authentication/mfa.md`, which AUD-10's split rows
  create from the overview and admin settings pages (AUD-9 rewrites them to the standard; it
  does not create them); new pages: an API overview in Models and integrations, a CLI
  reference in Reference with its generator `scripts/build/generate-cli-reference.py`; their
  entries in `docs-site/sidebars.ts`.
- **Steps:** write each to the density standard from the code and the nested `CLAUDE.md` guides
  (SCIM and MFA: `backend/app/auth/`); link the generated OpenAPI contract instead of describing
  routes by hand; generate the CLI reference from the C2 snapshot of
  `backend/tests/unit/snapshots/contracts/`; hand the coordinator the hook stanza
  (`cli-reference-current`).
- **Checks:** the docs build; `guard-docs-pages`; the generator's `--check` and its test.
- **Guard:** the generator hook. Plant: add a subcommand to the snapshot; `--check` fails.
- **Done:** each page exists, is under budget, is in the sidebar, and names the shot ids it
  needs.

### AUD-8 Screenshot pass (R6)

Phase 5, step 5, alone. The coordinator starts and seeds the throwaway stack and gives its
address; this work item never starts a stack and never reads `.env`.

- **Owns:** `docs-site/static/img/screenshots/**`; new
  `docs-site/static/img/screenshots/provenance.tsv`; the image references in pages (replacing
  the shot-id comments); new `backend/tests/unit/tooling/test_docs_screenshots.py`.
- **Steps:**
  1. Use the repo's `docs-screenshots` skill and its capture script. Do not write a second tool.
  2. Capture every shot of `inventory/screenshots.tsv` and of the comments the density pass
     left, from the demo-seeded stack only.
  3. Replace stale images, add the missing ones, delete images no page uses.
  4. Look at every image: no real names, people or personal data; one theme across the site.
  5. Write a provenance row per image: file, page, capture date, commit, seed bundle.
- **Checks:** the image check of `guard-docs-pages --tighten`; the new test; the docs build.
- **Guard:** the image baseline at 0; the test: every image file has a provenance row and a
  page that references it, and every row's file exists. Plant: an image no page uses.
- **Done:** every screen page shows its screen; the image baseline is empty and on the `ZERO`
  list.

Pages for features this program adds are written by their own plans: footprints (05, FP-5),
Kubernetes (14, K8S-4), acknowledgements (03, DEP-4). Each lands in phase 4 with one sidebar
line the coordinator adds; AUD-1's triage does not cover them, so AUD-3 places them and the
density pass includes them. Observability keeps its existing page (plan 09).

## Depends on

Phase 5: paths, commands and settings are final. AUD-1 runs in phase 1. Plan 01's DOC-1a and
DOC-1b fix earlier, in place, what a tool reports; the full manual read is AUD-4 to AUD-7.
