# 08 Frontend structure and accessibility

- Status: in progress. Phase 1 done: FE-1 (`inventory/frontend.md`,
  `inventory/move-map.frontend.tsv`), verified by XL-3
- Requirements: R1, R2, R12, R13, R14, R15, R16, R17 ([list](00-requirements.md))
- Depends on: 04, the owner's UX audit
- Work items: FE-1, FE-2, FE-3, FE-4, FE-5, FE-6, FE-7, FE-8, FE-9

Issue #1404. Applies the maintainers' Svelte standards. Owns `frontend/`. Layout:
[L2](00-layout-standards.md). Contract: [C20](README.md#upgrade-and-compatibility).

Sources: the Svelte 5 docs on runes, snippets and component composition (<https://svelte.dev/docs/svelte>);
SvelteKit, "Project structure" (<https://svelte.dev/docs/kit/project-structure>); WCAG 2.2
(<https://www.w3.org/TR/WCAG22/>); the knip docs on production mode
(<https://knip.dev/features/production-mode>); the Vitest command line, `vitest list` and
`vitest related` (<https://vitest.dev/guide/cli>); typescript-eslint, linting with type
information (<https://typescript-eslint.io/getting-started/typed-linting/>); the TypeScript
option `noUncheckedIndexedAccess` (<https://www.typescriptlang.org/tsconfig/#noUncheckedIndexedAccess>).

## Goal

Components small enough to change safely, one shared design system, and an app that works by
keyboard and screen reader in every theme and in RTL.

## What waits for the UX audit

The owner's UX audit (#125) decides what the screens should be. Until it lands:

| Waits | Does not wait |
|---|---|
| FE-3, FE-4, FE-5: splitting the large screens | FE-1 inventory |
| Any change to layout, navigation or wording | FE-2 folder grouping (paths only) |
| New base components and new tokens in FE-6 | FE-6 token burn-down where a token of equal value exists, FE-7 accessibility fixes that change no layout, FE-8 type ratchets, FE-9 shared helpers |

**The held files are exactly these nine**, and nothing else:
`components/SettingsModal.svelte`, `components/UserManagementTable.svelte`,
`components/Navbar.svelte`, `components/FilterSidebar.svelte`,
`components/settings/PromptSettings.svelte`, `components/transcript/SpeakerEditorPanel.svelte`,
`routes/login/+page.svelte`, `routes/search/+page.svelte`, `routes/files/[id]/+page.svelte`.

| In a held file, before the audit | Rule |
|---|---|
| A move of the file, an import-path update | Allowed (FE-2): nothing rendered changes |
| A fix inside a doc comment, a type-only fix | Allowed (FE-8): nothing rendered changes |
| A style literal replaced by a token, a duplicated block pulled out, a split, a label or markup change | Waits |
| The test files of a held screen | Not held: a test is not a screen |

What stays in a baseline until the audit, measured: `style_literals` 8 entries in 5 held files,
`duplicates` 3 entries in 3 held files, and any accessibility entry whose node sits in a held
file (FE-1 says which). They are burned by FE-3, FE-4 or FE-5 when the audit lands. Every other
entry goes now; `eslint.txt` and `nuia.txt` reach zero without waiting.

**Decided 2026-12-17.** Comment-only and test-only fixes inside the nine held files happen now
(FE-8), so `eslint.txt` and `nuia.txt` reach zero in phase 3c. The entries that wait (8 style,
3 duplicate, the accessibility nodes in held files, style literals with no equal token) are
burned by FE-3 to FE-5 when the audit lands. Only if the audit is not in before the release
round do they ship, as allowlist entries with the reason "waits on #125" that the phase review
accepts; the release does not wait for the audit.

**Looking at the screen.** A work item starts no stack. Where a step says a screen must be
looked at, the work item lists the screens in its report (path, theme, direction) and the
coordinator opens them on the phase's fresh stack at the phase exit, once for the whole phase.

## Measured

Re-measured 2026-12-17 at 874949b7d.

| What | Count |
|---|---|
| `frontend/src` | 2,097 files: 1,084 source files (237K lines), 919 test files beside their source |
| `components/` shape | 147 files flat at the top level (62 sources, 84 tests, a guide), 31 folders (one kebab-case, `legal-hold`) |
| `stores/`, `lib/`, `src/` | 75 flat store files (34 sources, 40 tests); 30 loose files in `lib/` beside 40 folders; 15 loose files in `src/` (8 of them build-check tests) |
| Aliases | `$lib`, `$components`, `$stores`, `$styles`, `$assets`, `$testMocks` (`kit.config.js`). 10 relative `../` imports in 7 files |
| References a move must rewrite | Static imports; 1,598 `vi.mock` and `vi.importActual` string targets in 588 files; 1,147 dynamic `import('...')` in 510 files; 228 `readFileSync` calls in 100 test files that read a source file by path; 11 `import.meta.glob` patterns; paths in `vite.config.ts`, `knip.json` and `eslint.config.js`; 122 mentions of `frontend/src/` paths in 35 backend test files; 292 in 98 Markdown files; the path-keyed baselines below |
| Suppressions (2026-12-17) | `eslint-disable` 4, `svelte-ignore` 4, `stylelint-disable` 2, `@ts-expect-error` and its kin 8 |
| Largest components | `SettingsModal` 1,595 lines, `UserManagementTable` 1,392, `routes/login` 1,359, `SpeakerEditorPanel` 1,322, `Navbar` 1,295, `routes/search` 1,208, `PromptSettings` 1,192, `routes/files/[id]` 1,170, `FilterSidebar` 1,157 |
| `nuia.txt` (unchecked index access) | 193 entries, 835 findings, **all in test files**; production code is already at zero |
| `eslint.txt` | 90 entries, 268 findings in 72 files: 86 entries (261 findings) are doc-comment rules of `eslint-plugin-jsdoc`; 4 entries (7 findings) are `complexity` in `frontend/scripts/*.mjs` |
| `style_literals.txt` | 74 entries, 128 findings in 60 files: font size 23, spacing 17, shadow 12, colour 9, fallback 5, physical 5, weight 2, duration 1 |
| `duplicates.txt`, frontend part | 112 files: 80 test files, 32 source files |
| Other frontend baselines | `knip`, cycles, unused Svelte, stylelint and unused CSS are empty |
| Accessibility | An axe e2e test with an allowlist of 11 entries: 3 rules (`aria-input-field-name` 8, `nested-interactive` 2, `color-contrast` 1) on 5 screens (gallery, settings modal, search, file detail, upload). The entries name screens, not files |
| Wire types | Generated from the OpenAPI snapshot (`api-types-current`, `live-types-current`) |

## How each standard is checked

| Standard | Check |
|---|---|
| Format, lint, types | `prettier`, `eslint-typed` and `frontend-check` hooks (ESLint and svelte-check run inside `frontend-check`); `vite build` at push stage |
| No unused files, exports or cycles | `guard-knip` |
| Wire types come from the contract | `api-types-current` |
| One concern per component | `guard-file-size` (script block 600 lines) plus review |
| Tokens, not literals | `guard-style-literals`, `guard-stylelint` |
| Copy in 12 locales | `i18n-parity` |
| Layout | `guard-frontend-layout` (LAY-1) |
| One home per helper | `guard-duplicates`; the scan tests of FE-9 |
| Thin frontend | FE-1 lists business logic in components (`inventory/frontend.md` list 3); BE-10 step 7 (plan 06) adds each API field and deletes the frontend copy; FE-9 deletes the two client tag sorts the server already does and pins the takedown limits with a contract test |

**The commit hook is not proof for a move.** It runs `vitest related`, which follows static
imports only (Vitest: "but not the dynamic ones"), and 510 files here import dynamically. For a
move or a helper merge the proof is `npm run check`, an equal `vitest list`, and the full
frontend suite at the phase exit.

## Order and owned files

| Phase | Order | Why |
|---|---|---|
| 1 | FE-1 | Read-only |
| 2 | FE-2, alone, after BE-6. Its last commit formats every `.svelte` file once | A move rewrites references across the tree. The format commit lands before the UX screen work starts, so that work never rebases over it |
| 3b | FE-6, then FE-9, then FE-7, one at a time; all three merge before ENV-2a (plan 04) starts | Their file lists overlap (4 files hold both a style literal and a duplicate; a contrast fix edits the token file), and FE-7 adds copy to the locale files that ENV-2a and ENV-2b then own |
| 3b, after the UX audit, after ENV-2b and after BE-10 (plan 06, which edits one settings page) | FE-3, FE-4, FE-5 side by side | Separate screens; each owns its keys in the locale files one after the other |
| 3c | FE-8 | Test files and comments; if FE-3 to FE-5 have started, FE-8 leaves the nine held files and their tests to them |

## Work items

### FE-1 Inventory (R2)

- **Owns:** `inventory/frontend.md`, and its own ledger file
  `inventory/move-map.frontend.tsv` (columns as in ROOT-1's file). It does not write
  `inventory/move-map.tsv`.
- **Steps:**
  1. For each of the nine large components: its concerns, and a proposed container, parts and
     store or service split.
  2. A domain folder for each of the 147 flat components, the 75 stores, the 30 loose `lib/`
     files and the 8 build-check tests at the top of `src/`, from who imports it, with the
     domain words of the backend list where the concept is the same (L2). The ten
     `*.convention.test.ts` files in `components/` scan the whole tree: give them one folder.
     A test gets the row of its source. Every tracked path under `frontend/src` ends with a
     ledger row: `keep`, a new path or `DELETE` (L5).
  3. Business logic in components: sorting, filtering, aggregation or validation that repeats a
     backend rule. Each row names the API field that should carry it.
  4. Duplicated helpers and fetch wrappers across `lib/` and `stores/`, and for each of the 112
     files of the duplicates baseline: the block, the other file that holds it, and the one
     home (a `$lib` module for source code, a shared test helper for test code).
  5. The axe allowlist: for each of the 11 entries, the component file and the node that
     fails, whether that file is held, and whether a fix changes layout.
  6. Style literals: for each of the 128 findings, the token whose value is equal in both
     themes, or "none".
  7. knip's blind spots: exports used only by their own test.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** seven lists with evidence and an owner work item each.

### FE-2 Move every frontend file to its domain (R1, R17)

Phase 2, in the serial order, after BE-6. A move changes no screen, so it does not wait for the
UX audit. The owner's UX work is told the day it merges: git follows a pure move, but a branch
that edits a moved file should merge the phase branch before it continues.

- **Owns:** every path under `frontend/src` with a move row, and every reference to a moved
  path anywhere in the tree (it runs alone): imports and strings in `frontend/`, the config
  files that name a source path (`vite.config.ts`, `knip.json`, `eslint.config.js`,
  `frontend/scripts/`), the path-keyed baselines (`nuia`, `eslint`, `style_literals`,
  `duplicates`, the unused-CSS allowlist), backend tests and docs that name a frontend path.
  `src/routes/` does not move. Six modules do not move either, because the managed-edition
  overlay imports them by alias (contract C20): `lib/edition.ts`, `lib/axios.ts`,
  `stores/locale.ts`, `stores/capabilities.ts`, `stores/toast.ts` and
  `stores/settingsModalStore.ts`; their ledger rows are `keep`. For the format
  commit (step 4): every `.svelte` file under
  `frontend/src` (format only), `frontend/.prettierrc`, `frontend/package.json` and
  `frontend/package-lock.json` (one dev dependency), the `prettier` hook stanza in
  `.pre-commit-config.yaml`, `backend/tests/unit/test_prettier_hook_version_parity.py`, and
  new `.git-blame-ignore-revs` at the root (D1 allows it).
- **Steps:**
  1. Before the first move, save the output of `vitest list --json` (test file and title of
     every test; run the binary in `frontend/node_modules/.bin` with the `NODE_OPTIONS` of the
     `test` script, never a version `npx` fetches) and the entry count and total of each
     path-keyed baseline.
  2. Apply FE-1's rows (`inventory/move-map.frontend.tsv`) with `apply-move-map.py --rows FE-2`, one top-level folder per commit
     (`components`, `stores`, `lib`, `src`): pure moves; each test moves with its source;
     imports use the `$components`, `$stores` and `$lib` aliases; rename the one kebab-case
     folder.
  3. After each commit: `apply-move-map.py --check` finds no old path in any tracked file,
     string targets of `vi.mock`, dynamic `import()` and `readFileSync` included; every
     `import.meta.glob` pattern still matches the same number of files; `vitest list` gives
     the same titles, each under its moved file; the baselines have the same entry count and
     total, and `--tighten` changes nothing.
  4. **Format the Svelte files, as the last commits (decided 2026-12-17).** No hook formats
     the 567 `.svelte` files today (plan 15, "Where the hooks look").
     - Read the README of `prettier-plugin-svelte`
       (<https://github.com/sveltejs/prettier-plugin-svelte>) for the release that supports
       Prettier 3.1.0 and Svelte 5, and pin that exact version.
     - Add it as a dev dependency (`npm install --package-lock-only --save-dev --save-exact
       prettier-plugin-svelte@<version>` in `frontend/`: it edits `package.json` and the lock
       file and installs nothing), to the `additional_dependencies` of the `prettier` hook,
       and `svelte` to the hook's `types_or`. Add the plugin and the `.svelte` override to
       `frontend/.prettierrc` as the plugin's README shows.
     - The hook runs in its own environment, and CI has no `frontend/node_modules` when the
       hooks run. Prove the hook formats a `.svelte` file there: run it once with
       `frontend/node_modules` moved aside. If the plugin named in `.prettierrc` does not
       resolve, pass it on the hook's `entry` with `--plugin`.
     - One commit, format only: `scripts/safe-precommit.sh run prettier --all-files`, then
       commit exactly what it rewrote, with the message `style(frontend): format svelte files
       with prettier-plugin-svelte`. No other change rides in it.
     - A next commit adds `.git-blame-ignore-revs` at the root with the full hash of the
       format commit and a comment line above it, so `git blame` and the hosting site's blame
       view skip it (<https://git-scm.com/docs/git-blame#Documentation/git-blame.txt---ignore-revs-fileltfilegt>,
       <https://docs.github.com/en/repositories/working-with-files/using-files/viewing-and-understanding-files#ignore-commits-in-the-blame-view>).
       The phase branch merges with `--no-ff`, so the hash stays valid.
     - Extend `test_prettier_hook_version_parity.py`: the plugin pin in the hook equals the
       one in `frontend/package.json`.
     - The coordinator runs `npm ci` in the main checkout's `frontend/` at the merge (the
       lock file changed), and tells the UX work the same day: its branches merge the phase
       branch before any screen work starts.
- **Checks:** `npm run check`; `guard-knip`; `i18n-parity` (no key changes); after step 4,
  `scripts/safe-precommit.sh run prettier --all-files` rewrites nothing and `vitest list` still
  gives the same titles. The full vitest
  suite and `vite build` are pending the full test run: the commit hook's related run does not
  cover a move (see above).
- **Guard:** `guard-frontend-layout`, baseline empty and on the `ZERO` list.
- **Done:** no flat file at the top of `components/`, `stores/` or `lib/` (252 today); no test
  title lost; no baseline total changed; every `.svelte` file is formatted by the hook and the
  format commit is in `.git-blame-ignore-revs`.

### FE-3, FE-4, FE-5 Split the large screens (R2, R12)

After the UX audit, and after ENV-2b has merged.

- **Owns:** **FE-3** settings (`SettingsModal`, `PromptSettings`, `UserManagementTable`);
  **FE-4** navigation and search (`Navbar`, `FilterSidebar`, `routes/search`); **FE-5** auth and
  transcript (`routes/login`, `SpeakerEditorPanel`, `routes/files/[id]`). Each also owns the
  test files of its three screens, the new parts it creates, and its keys in the 12 locale
  files (FE-3, then FE-4, then FE-5 for those files).
- **Steps:** read the Svelte 5 docs on runes, snippets and composition; add a render test for
  the current behaviour first; split into a container, presentational parts and a store or
  `$lib` service, writing each part into the folder L2 gives it; burn the held baseline
  entries of its screens; list the screens for the coordinator in light, dark and RTL.
- **Checks:** `npm run check`; `vitest list` keeps every title or a parity-ledger row explains
  it; `i18n-parity`. Visual and e2e are pending the full test run.
- **Guard:** each file leaves the size report's list.
- **Done:** no listed component mixes concerns; no script block over 600 lines; no baseline
  entry names a held file.

### FE-6 Design tokens and base components (R2)

Phase 3b, first of the frontend chain.

- **Owns:** `frontend/src/styles/**`; the 60 files named in `style_literals.txt` except the 5
  held ones; the base components (buttons, inputs, modals, tables, pagers);
  `scripts/guards/allowlists/unused_css.txt`; `frontend/stylelint.config.mjs` (SUP-1b: its two
  ignores stay, each with its reason beside it).
- **Steps:**
  1. Read `frontend/src/styles/CLAUDE.md` ("Design tokens and the style-literal guard").
  2. Replace each literal with the token FE-1 found to be equal in both themes; `--tighten`
     per folder. A literal with no equal token is **not** snapped to the nearest one and gets
     no new token: both are design decisions. It goes on the list for the UX audit.
  3. Record each base component with light, dark and RTL examples (render tests now; the
     screenshots come from the coordinator's pass). New base components wait for the UX audit.
  4. Apply SUP-1b's verdict to the 2 `stylelint-disable` comments and the 10 unused-CSS
     allowlist entries.
- **Checks:** `npm run check`; the token tests under `frontend/src/styles/`; the screens to
  look at, listed in the report.
- **Guard:** `guard-style-literals` baseline shrinks to empty.
- **Done:** the baseline holds only entries of held files or entries waiting on the UX audit
  for a token; every base component has its three examples.

### FE-7 Accessibility (R1)

Phase 3b, last of the frontend chain (after FE-6 and FE-9), before ENV-2a.

- **Owns:** the component files FE-1 named for the 11 allowlist entries, except held ones;
  `backend/tests/e2e/a11y-allowlist.txt`; its new keys in the 12 locale files.
- **Steps:** fix by rule: a name for each unnamed input (`aria-input-field-name`, 8 entries),
  the nested interactive control on the file page, the contrast pair on the search page (a
  token value in `styles/theme.css`, which changes a colour: list it for the coordinator's
  look). An accessible name is user-facing text: add it in all 12 locales. Keyboard-only walk
  of upload, transcript, search and settings is done by the coordinator at the phase exit;
  focus is trapped in and returned from modals. Target WCAG 2.2 AA.
- **Checks:** component tests for labels and focus (each watched failing first); `i18n-parity`.
  The axe e2e is pending the full test run; the allowlist line is deleted in the commit that
  fixes its node, and the wave proves it.
- **Guard:** the allowlist only shrinks.
- **Done:** allowlist empty, or each remaining line names a held file or a UX decision.

### FE-8 Type and lint ratchets (R2)

Phase 3c.

- **Owns:** `scripts/guards/baselines/{nuia,eslint}.txt` and the files they list (193 test
  files; 72 files, 4 of them under `frontend/scripts/`); `frontend/tsconfig.json` and
  `frontend/tsconfig.ratchets.json`; the knip production baseline and
  `frontend/knip.production.json`; `frontend/eslint.config.js`.
- **Steps:**
  1. Doc comments: `npm run lint:fix` in `frontend/` repairs most of the 261
     `eslint-plugin-jsdoc` findings; fix the rest by hand. These are comment-only changes, so
     the held files are included. Commit the automatic fixes apart from the hand fixes.
  2. Split the 7 over-complex functions in `frontend/scripts/*.mjs`; each script keeps its
     output (run it before and after).
  3. Unchecked index access, all in tests: replace `arr[i]` with a checked read (a guard, `at()`
     with an assertion, or destructuring with a check). Never a non-null `!` and never a cast:
     both silence the finding. `--tighten` each commit.
  4. When `nuia.txt` is empty, move `noUncheckedIndexedAccess` into `frontend/tsconfig.json`,
     as the guard's own header plans, so `npm run check` enforces it.
  5. Apply SUP-1b's verdict to each `eslint-disable`, `svelte-ignore` and `@ts-expect-error`.
     `eslint.config.js` turns `no-explicit-any` off for test files: fix the `any` in the test
     files (8 in `segmentSync.test.ts` and `idleQueue.test.ts`), then turn the rule on for
     tests and delete the override.
  6. Burn the knip production-mode baseline that XL-G adds (exports only tests use). First,
     the 39 files it reports are test hosts and fixtures, not dead code: exclude them by name
     in `knip.production.json` (`*Host.svelte`, `*TestStub.svelte`, `*Fixture.svelte`,
     `*Probe.svelte`, `*.testHelpers.ts`, `*Fixtures.ts`, `fake*.ts`) and never delete them,
     with a planted check that a production component named `*Host.svelte` is still reported.
     Then for each export: if production code should call it, that is a finding for the phase
     review; else delete the export and its tests, with a parity-ledger row per deleted test.
     An export used only inside its own file becomes file-local; it is not deleted (120 of the
     141 used only by their own test).
- **Checks:** `npm run check`; `npm run lint`; `vitest list` equal but for ledger rows; the
  tests of each touched file.
- **Guard:** the three baselines and the frontend suppression counts.
- **Done:** `nuia.txt`, `eslint.txt` and the knip production baseline are empty and on the
  `ZERO` list.

### FE-9 One home for each helper; duplicates to zero (R2, R15)

Phase 3b, after FE-6.

- **Owns:** the files on FE-1's duplicated-helper list and the `frontend/src` files in the
  duplicates baseline (112 today: 80 tests, 32 sources), except the 3 held files; new shared
  modules and test helpers; new scan tests beside the helpers.
- **Steps:**
  1. Source code: for each repeated helper (formatting, fetch wrapping, polling, dialog
     behaviour) compare behaviour first, keep one module, re-point the callers, delete the
     copies. Add a source-scan test per helper that fails on a second copy, with a
     negative-control case that shows the pattern matches each spelling.
  2. Test code (most of the baseline): move repeated set-up into a shared test helper under
     `src/test-mocks/` or beside the tests of one component, or fold repeated cases into
     `it.each`. Every test title stays, or gets a parity-ledger row.
  3. `guard-duplicates --tighten` after each group.
  4. Business logic of `inventory/frontend.md` list 3 that is FE-9's: delete the client sorts
     of tags by use in `TagsEditor.svelte` and `TagBulkSummary.svelte` (the server already
     sorts them, `tag_catalog.py`), and add the contract test that pins the takedown limits of
     `lib/takedownBasis.ts` to the OpenAPI schema. The other rows are BE-10's (plan 06).
- **Checks:** `npm run check`; the tests of each touched file; `vitest list` equal but for
  ledger rows; the screens to look at, listed in the report.
- **Guard:** the duplicates baseline; the scan tests.
- **Done:** no `frontend/src` entry in the duplicates baseline outside the held files.

## Depends on

The UX audit for FE-3 to FE-5. ENV-2a and ENV-2b of plan 04 add settings fields in
`components/settings/` and keys to the locale files; they start after FE-6, FE-9 and FE-7 have
merged and finish before FE-3 starts. BE-10 (plan 06) changes the custom vocabulary page after
ENV-2b and before FE-3.
