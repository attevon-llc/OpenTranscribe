# 13 Audience paths: READMEs and the docs site

- Status: planned
- Requirements: R3, R6, R7, R10, R14, R15 ([list](00-requirements.md))
- Depends on: 01, 04
- Work items: AUD-1, AUD-2, AUD-3, AUD-4, AUD-5, AUD-6, AUD-7, AUD-8, AUD-9

Tracked in this file only. Decisions: [D6](00-structural-decisions.md). Contract:
[C14](README.md#upgrade-and-compatibility). Whether statements are true is
[plan 01](01-documentation-truth.md); this plan owns structure, length and pictures.

Sources: Diátaxis (<https://diataxis.fr/start-here/>, <https://diataxis.fr/how-to-use-diataxis/>); Docusaurus
multiple sidebars (<https://docusaurus.io/docs/sidebar/multiple-sidebars>).

## Goal

Each reader finds their path in one click and each page gives what its section needs, briefly,
with a screenshot wherever a screen is involved.

## Targets

| What | Today | Target | Guard |
|---|---|---|---|
| Root `README.md` | 230 lines, 24 headings | at most 80 lines: one line on what it is, one neutral image, three strengths, a quickstart of three steps or fewer, links out | `guard-readme-budget` |
| `README-OFFLINE.md` | 622 lines at the root | Content on `installation/offline-installation`; one pointer line in the README; the root file deleted | `guard-root-entries` |
| All 52 tracked READMEs | `scripts/` 986 lines, `backend/` 509, `backend/app/api/` 493, `scripts/perf/load/` 423, `backend/tests/e2e/` 421 | Top-level directory READMEs at most 60 lines; every other README in a shrinking baseline; `scripts/` index generated | same guard |
| Docs site | 130 pages, 279K words, median 174 lines | Nine sections and a "Run it for a team" path (D6); every hand-written page at most 200 lines | page-length ratchet |
| Pages over 200 lines | 55 (27 over 400) | 0 outside generated reference | same ratchet |
| Screen pages without an image | 31 of 47 | 0 | image check |
| Screenshots | 119 files | Every one current and neutral | provenance check |

Per page: [`inventory/docs-pages.tsv`](inventory/docs-pages.tsv) (lines, words, images, flags,
target section, first-pass verdict).

## Density standard

1. One task or one topic per page; the title names it.
2. At most 200 lines. Generated reference pages are exempt.
3. The first screen says what the page is for and what the reader needs first.
4. Numbered steps and tables before prose. No history: changes belong in the changelog.
5. Facts that are reference (settings, flags, ports) move to the Reference section and are linked.
6. A page about a screen shows the screen, with a current, neutral screenshot.
7. Nothing is said twice: a second page links to the first.

## Work items

### AUD-1 Page-by-page triage (R6)

- **Owns:** `inventory/docs-pages.tsv` (adds `verdict`, `merge_into`, `screenshots_needed`).
- **Steps:**
  1. Read every page. Confirm or correct its `target_section`.
  2. Give each a verdict: keep; trim; split (name the parts); merge (name the target); cut; move
     to Developers; move to Reference.
  3. For pages over 400 lines, name what leaves: reference tables, history, repeated text.
  4. List the screenshots each screen page needs, and which of the 119 existing ones are stale.
  5. List the redirects needed (C14): only for a page that is merged, cut or moved.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** every row has a verdict.

### AUD-2 Root README and directory READMEs (R3, R7)

- **Owns:** `README.md`, `backend/README.md`, `frontend/README.md`, `engine/README.md` (the part
  above the crate map), `scripts/README.md`, `docs-site/README.md`, new `deploy/README.md`; new
  `scripts/guards/check_readme_budget.py`; the offline package builder's README step.
- **Steps:**
  1. Write the root README to the target. The image comes from the demo-seeded stack.
  2. Move what the old README and `README-OFFLINE.md` said and the site lacks to the work items that
     own those pages, then delete `README-OFFLINE.md`. The offline package builder renders its
     bundled README from the docs page.
  3. Add one line pointing to the acknowledgements page (plan 03, DEP-4).
  4. Cut each directory README to purpose plus links. Generate the `scripts/` index.
- **Checks:** `guard-doc-references`; the offline builder's unit tests; `guard-markdown`.
- **Guard:** `guard-readme-budget`: root at most 80 lines; top-level directory READMEs at most 60;
  every other tracked README in a baseline that only shrinks, so none can grow.
- **Done:** budgets hold for all 52 READMEs, so the budget baseline is empty (R15); the 17
  README entries leave the markdown-lint baseline; every link resolves; a planted 81st line
  fails the hook.

### AUD-3 Sections, sidebars and guards (R6, R10)

- **Owns:** `docs-site/sidebars.ts`, the navbar and redirect lists in
  `docs-site/docusaurus.config.ts`, new `scripts/guards/check_docs_pages.py` and its baselines.
- **Steps:**
  1. Read the Docusaurus docs on multiple sidebars and on the redirects plugin for the pinned
     version.
  2. Define the nine sections under four navbar entries. No file moves in this work item.
     Add the "Run it for a team" landing page in Administer: sizing and footprints, single
     sign-on, backups and recovery, retention and legal holds, compliance, upgrades, each a link
     into its section.
  3. Snapshot the routes of the published site. The guard fails when a route disappears with no
     redirect.
  4. Add the page-length ratchet (hand-written pages over 200 lines, baseline 55, only shrinks)
     and the image check (a page in a screen section has an image; baseline 31).
- **Checks:** the docs build; the guard's tests with planted violations.
- **Guard:** `guard-docs-pages` (routes, length, images).
- **Done:** the site shows the nine sections; every old URL answers. Row C14.

### AUD-4 to AUD-7 Density pass (R6)

Four work items with separate page sets, by `target_section`:

| Work item | Sections | Pages | Over budget |
|---|---|---|---|
| AUD-4 | Get started; Using the app | 41 | 20 |
| AUD-5 | Administration; Authentication; Privacy, legal and compliance | 38 | 8 |
| AUD-6 | Deploy and operate; Models and integrations; Reference | 28 | 15 |
| AUD-7 | Developers | 23 | 12 |

- **Owns:** the pages of its sections. Redirect entries are collected in `inventory/redirects.tsv`,
  which AUD-3 applies, since it owns the config file.
- **Steps:** apply AUD-1's verdict to each page, in the order cut, merge, split, trim; apply the
  density standard; mark each place a screenshot is needed with its shot id from AUD-1.
- **Checks:** the docs build; `guard-docs-pages --tighten`; `guard-doc-references`.
- **Guard:** the length baseline and the docs-page part of the duplicates baseline (XL-G).
- **Done:** no page of the work item's sections is over budget; every verdict is applied; no
  block of text is repeated across its pages (density rule 7).

### AUD-8 Screenshot pass (R6)

- **Owns:** `docs-site/static/img/screenshots/**`, the shot list.
- **Steps:**
  1. Use the repo's `docs-screenshots` skill and its capture scripts. Do not write a second tool.
  2. Capture from a throwaway stack seeded with the public demo data, never from a stack with
     real data.
  3. Replace stale images, add the missing ones, delete images no page uses.
  4. Look at every image: no real names, people or personal data; light theme unless the page is
     about themes.
- **Checks:** the image check of `guard-docs-pages`; a test that every image file is referenced.
- **Guard:** the image baseline at 0; the unreferenced-image test.
- **Done:** every screen page shows its screen; each image has a provenance entry.

### AUD-9 Missing pages for features that exist (R6)

- **Owns:** new pages `authentication/scim.md`, `authentication/mfa.md`, an API overview in
  Models and integrations, a CLI reference in Reference (generated from the C2 snapshot).
- **Steps:** write each to the density standard from the code and the nested `CLAUDE.md` guides; link
  the generated OpenAPI contract instead of describing routes by hand.
- **Guard:** the CLI reference has a `--check` generator hook.
- **Done:** each page exists, is under budget, and has its screenshot where a screen is involved.

Pages for features this program adds are written by their own plans: footprints (05),
observability (09), Kubernetes (14), acknowledgements (03).

## Depends on

Phase 5: paths, commands and settings are final. AUD-1 runs in phase 1. Plan 01's DOC-1 fixes
false statements earlier, in place.
