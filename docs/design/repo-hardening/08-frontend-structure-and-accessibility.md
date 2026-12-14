# 08 Frontend structure and accessibility

- Status: planned
- Requirements: R1, R2, R12, R13, R14 ([list](00-requirements.md))
- Depends on: 04, the owner's UX audit
- Work items: FE-1, FE-2, FE-3, FE-4, FE-5, FE-6, FE-7, FE-8

Issue #1404. Applies the maintainers' Svelte standards. Owns `frontend/`.

Sources: the Svelte 5 docs on runes, snippets and component composition (<https://svelte.dev/docs/svelte>);
WCAG 2.2 (<https://www.w3.org/TR/WCAG22/>); the knip docs on production mode
(<https://knip.dev/features/production-mode>).

## Goal

Components small enough to change safely, one shared design system, and an app that works by
keyboard and screen reader in every theme and in RTL.

## What waits for the UX audit

The owner's UX audit (#125) decides what the screens should be. Until it lands:

| Waits | Does not wait |
|---|---|
| FE-3, FE-4, FE-5: splitting the large screens | FE-1 inventory |
| Any change to layout, navigation or wording | FE-2 folder grouping (paths only) |
| New base components in FE-6 | FE-6 token burn-down, FE-7 accessibility fixes that change no layout, FE-8 type ratchets |

## Measured

| What | Count |
|---|---|
| `frontend/src` (no tests) | 1,084 files, 237K lines; 919 test files |
| `components/` shape | 147 files flat at the top level, 31 folders |
| Largest components | `SettingsModal` 1,595 lines, `UserManagementTable` 1,392, `routes/login` 1,359, `SpeakerEditorPanel` 1,322, `Navbar` 1,295, `routes/search` 1,208, `PromptSettings` 1,192, `routes/files/[id]` 1,170, `FilterSidebar` 1,157 |
| Ratchet baselines | `nuia` 193 lines, `eslint` 90, `style_literals` 74, duplicates 112 files; `knip`, cycles, unused Svelte, stylelint and unused CSS are empty |
| Accessibility | An axe e2e test with an allowlist of 98 lines |
| Wire types | Generated from the OpenAPI snapshot (`api-types-current`, `live-types-current`) |

## How each standard is checked

| Standard | Check |
|---|---|
| Format, lint, types | `prettier`, `eslint`, `eslint-typed`, `frontend-check` (svelte-check) hooks; `vite build` at push stage |
| No unused files, exports or cycles | `guard-knip` |
| Wire types come from the contract | `api-types-current` |
| One concern per component | `guard-file-size` (script block 600 lines) plus review |
| Tokens, not literals | `guard-style-literals`, `guard-stylelint` |
| Copy in 12 locales | `i18n-parity` |
| Thin frontend | FE-1 lists business logic in components; each item becomes an API field (plan 06 work item) |

## Work items

### FE-1 Inventory (R2)

- **Owns:** `inventory/frontend.md`.
- **Steps:**
  1. For each of the nine large components: its concerns, and a proposed container, parts and
     store or service split.
  2. A folder for each of the 147 flat components, from who imports it.
  3. Business logic in components: sorting, filtering, aggregation or validation that repeats a
     backend rule. Each row names the API field that should carry it.
  4. Duplicated helpers and fetch wrappers across `lib/` and `stores/`.
  5. The axe allowlist by rule and by screen; which entries a fix without a layout change removes.
  6. knip's blind spots: exports used only by their own test.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** five lists with evidence and an owner work item each.

### FE-2 Group flat components (R1)

- **Owns:** the 147 flat files (paths only).
- **Steps:** apply FE-1's list through the move ledger; imports use the `$components` alias.
- **Checks:** `npm run check`; `guard-knip`; related vitest.
- **Guard:** a ratchet on flat files in `components/`.
- **Done:** at most 20 flat components.

### FE-3, FE-4, FE-5 Split the large screens (R2, R12)

- **Owns:** **FE-3** settings (`SettingsModal`, `PromptSettings`, `UserManagementTable`);
  **FE-4** navigation and search (`Navbar`, `FilterSidebar`, `routes/search`); **FE-5** auth and
  transcript (`routes/login`, `SpeakerEditorPanel`, `routes/files/[id]`).
- **Steps:** read the Svelte 5 docs on runes, snippets and composition; add a render test for
  the current behaviour first; split into a container, presentational parts and a store or
  `$lib` service; open the screen in a browser in light, dark and RTL.
- **Checks:** `npm run check`; related vitest; `i18n-parity`. Visual and e2e are pending the full test run.
- **Guard:** each file leaves the size report's list.
- **Done:** no listed component mixes concerns; no script block over 600 lines.

### FE-6 Design tokens and base components (R2)

- **Owns:** `frontend/src/styles/**`, base components (buttons, inputs, modals, tables, pagers).
- **Steps:** burn the `style_literals` baseline with the guard's `--tighten`; record each base
  component with light, dark and RTL examples. New base components wait for the UX audit.
- **Guard:** `guard-style-literals` baseline shrinks to empty.
- **Done:** baseline empty; every base component has the three screenshots.

### FE-7 Accessibility (R1)

- **Owns:** the files named in the axe allowlist; `backend/tests/e2e/a11y-allowlist.txt`.
- **Steps:** fix by rule (labels, roles, contrast, focus order); keyboard-only walk of upload,
  transcript, search and settings; focus is trapped in and returned from modals. Target WCAG 2.2
  AA.
- **Checks:** component tests for labels and focus. The axe e2e is pending the full test run.
- **Guard:** the allowlist only shrinks.
- **Done:** allowlist empty, or each remaining line waits on a named UX decision.

### FE-8 Type and lint ratchets (R2)

- **Owns:** `scripts/guards/baselines/{nuia,eslint}.txt` and the files they list that no other FE
  work item owns at the time.
- **Steps:** fix unchecked index access and lint warnings file by file; `--tighten` each commit.
- **Also:** burn the knip production-mode baseline that XL-G adds (exports only tests use).
- **Guard:** the three baselines shrink.
- **Done:** all three empty.

## Depends on

The UX audit for FE-3 to FE-5. ENV-2a and ENV-2b of plan 04 add settings fields in
`components/settings/`; it runs before FE-3 or hands its files over to it.
