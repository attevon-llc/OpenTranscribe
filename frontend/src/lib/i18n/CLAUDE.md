# frontend/src/lib/i18n — locales and translation rules

Moved intact from `frontend/CLAUDE.md`.

## Locales and loading

i18next, **12** locales in `src/lib/i18n/locales`: ar de en es fr it ja ko nl pt ru zh. `ar` is RTL, driven by
`document.documentElement.dir` from `stores/locale.ts`.
Locales are **code-split, one chunk per language** — `src/lib/i18n/index.ts` globs them
non-eagerly and `ensureLocaleLoaded()` fetches only the active one. Never static-import a
locale JSON: that puts all ~6 MB (12 locales) back into the entry chunk. Only the active language is
loaded (not the `en` fallback), which is safe because `npm run check:i18n` enforces exact
key parity — keep it green. Plural keys (`_one`/`_other` in `en.json`) are held to each locale's own CLDR
categories (`ru` needs `_few`/`_many`, `ja`/`ko`/`zh` only `_other`): a missing form falls back to English.
**A link or badge inside a sentence is ONE translated string with a named placeholder**, rendered
with `$lib/i18n/slots` (`$t(key, { link: SLOT })` then `splitAtSlot`); never a `*Suffix` key or a
value that starts with a space, dash or punctuation (`lib/i18n/sourceCopy.test.ts`). Accents are
part of the word: `lib/i18n/accents.test.ts` fails on es/fr/pt/de words written without them
(#1222).

- **i18n is a requirement of EVERY release, not a task in one of them.** Any change that adds or
  edits user-facing copy must land the string in all **12** locales
  (`frontend/src/lib/i18n/locales`: ar de en es fr it ja ko nl pt ru zh), and `ar` is RTL — check
  it renders, don't assume. Two traps:

  - **`npm run check:i18n` also fails on a key in `en.json` that nothing in `src/` references**
    (`scripts/check-i18n-unused.mjs`). It understands full-key literals, template-literal families
    (`chat.trace.stage.${stage}`); settings-search namespaces get no exemption, so a key there that no
    component renders fails too (it would be a search hit for text no page shows). Anything else built at runtime
    needs a prefix and a reason in `scripts/i18n-dynamic-prefixes.json`. Delete a dead key from all
    12 locales rather than allowlisting it. Test files do not count as a reference.
  - **Untranslated copy is caught by vitest, not `check:i18n`.** `lib/i18n/untranslated.test.ts`
    fails when a locale repeats English: any Latin word in the non-Latin locales (ar ru ja ko zh),
    prose-length strings in the Latin ones. Brands and protocol terms go in
    `SAME_IN_EVERY_LANGUAGE` (`untranslatedCheck.ts`) with a reason.
  - **`npm run check:i18n` enforces key PARITY, not translation.** A key copied into all 12 files
    with English text passes the gate and ships untranslated. Parity is the floor, not the goal.
  - **It runs in three places.** (1) CI runs it explicitly (`.github/workflows/pre-commit.yml`,
    step "Check i18n key parity"). (2) `scripts/dev/frontend-check.sh` calls it, and that script is
    the `frontend-check` pre-commit hook, so a commit touching frontend code runs it. (3) That
    hook's `types_or` has no `json` (locale files are tagged `json` by `identify`), so a commit
    touching ONLY locale JSON used to fire nothing and fail only in CI; the `i18n-parity` hook
    (commit stage, `files: ^frontend/src/lib/i18n/locales/`, `types: [json]`) now covers exactly
    that case. `backend/tests/unit/tooling/test_precommit_i18n_locale_hook.py` pins both filters.

  This bites hardest on releases that touch a lot of copy at once, and on any long-lived branch:
  every locale file is a shared edit surface, so a branch that sits unmerged collects conflicts in
  all 12 at the same time.
