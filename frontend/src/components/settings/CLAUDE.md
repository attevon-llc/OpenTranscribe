# frontend/src/components/settings

## Purpose

The settings panels rendered inside `SettingsModal.svelte` (about 150 `.svelte` files here — panels plus
their forms, cards and modals). Covers user prefs
(transcription, download, redaction, language…), admin config (ASR, engine, auth, retention,
embedding migration…), and dashboards (UserProfileSettings, SystemStatisticsPanel,
AdminTaskHealthPanel).

## Key files

- `SettingsModal.svelte` is the shell/router: sidebar nav plus one panel at a time; it owns `activeSection`
  (from `settingsModalStore`) and the shared modals. Panels own their own load/save against `$lib/api/*`.
- **Sections are lazy.** A new section is a loader in `$lib/settings/sectionLoaders` (and `LEAD_LOADER`), never a
  static import in the modal; keep `settingsModalLoader.ts` free of component imports (root layout budget).
- **Never register system statistics, index health or anything a worker computes** in the idle prefetch
  (`PREFETCHERS` in `$lib/settings/sectionData`); section data is stale-while-revalidate and never overwrites edits.
- Loading looks the same everywhere: `ui/SettingsSkeleton`. Every tab strip is `<Tabs sticky>`.
- LLM connection UI (`llm/`): no component compares a provider with a string literal
  (`llmNoProviderLiterals.test.ts`); the key is write-only.
- Panel-by-panel detail (modal opening, LLM, ASR, Transcription, Speaker, data and storage tabs, privacy
  controls, legal holds, audit screens, search spaces): `notes/panels-reference.md`.
- Settings panels split into `asr/`, `audit/`, `llm/`, `localModels/`, `modal/`, `transcription/` and
  `watchSources/`; user-management rows live in `components/users/` and `$lib/users/`, section logic in `$lib/settings/`.

## Conventions / patterns

- Each panel is self-contained: owns its own load/save against `$lib/api/*`; the shell only
  routes and passes `activeSection`. Import panels via `$components/settings/...`.
- Button styling uses the global `.btn`/`.btn-primary`/`.btn-secondary` classes (form-elements.css);
  cancel/reset buttons must hover grey, never blue. i18n via `$t`; light/dark parity required.
  User-facing settings prose must read plainly: no env var names, badge values or internal engine
  names in it. If an admin needs the env var, put it in a separate admin-detail string
  (`settings.engineSettings.intro.overrideAdmin`). Interpolate defaults, never hardcode them in a
  value string (`languageDefaultsValue` takes `{{source}}`/`{{translate}}`) (#1220).
- Keep panels under ~300 lines; split large ones into nested modals.

## Settings type and density (the settings standard)

One size per role from the `--settings-*` tokens (`theme.css`); cards are `transcription/SettingsCard`.
Table, selection-control rules and sources: `notes/settings-standard.md`. Every panel follows it.

## How it connects

- Parent: `SettingsModal.svelte`, opened via `$stores/settingsModalStore`. Backend admin/user
  settings endpoints through `$lib/api/*`.

## Authentication panels

`AuthenticationSettings.svelte` loads each tab panel on demand (`authTabLoaders` in `$lib/settings/sectionLoaders`); `OIDCSettings` was renamed from `KeycloakSettings`, do not resurrect the old name. Panel-by-panel rules: `frontend/src/components/settings/notes/authentication-panels.md`.

## Privilege gating (one source of truth)

`SettingsModal.svelte` owns `SECTION_MIN_ROLE`, the `'admin' | 'super_admin'` tier each gated section needs,
mirroring the FastAPI dependency on the endpoints the panel calls. Sidebar, mobile picker and router all read it.

- ⚠️ **Never omit a nav entry the user merely lacks the privilege for.** Omission made a field admin conclude the
  LDAP page did not exist. A section above the user's tier renders `disabled` with a padlock and a
  `settings.nav.requiresSuperAdmin` tooltip; omission is only for capabilities the deployment lacks (`cap:`).
- Adding a section: add its tier to `SECTION_MIN_ROLE`, not an ad-hoc `&& isAdmin`. Locked sections stay out of the
  settings search index.
- Tabbed sections decide their tabs from a pure helper in `$lib/settings/*Tabs`, never inline; every tab strip needs a
  matching `role="tabpanel"` with `id="tabpanel-<tabId>"`, and tab ids are namespaced per section.
- Section shells own dirty state; children only dispatch `change` `{ hasChanges }`.
- Watch Sources email-config and global blocks are super_admin: gate on `isSuperAdmin`. ⚠️ That gate does NOT extend
  to the per-source notification modal (`WatchSourceEmailLinksModal` must stay ungated).

## Gotchas

- ⚠️ **E2E-guarded selectors** in the shell: `.settings-modal`, `.settings-sidebar`, `.sidebar-section`
  (`backend/tests/e2e/test_settings_modal.py`'s `NAV_GROUPS`), `.nav-item`, `.settings-content .section-title`, and in
  the speaker panel `.speaker-detection-settings` and `#diarization-source`. Renaming any breaks Playwright.
- The modal closes itself on route change; don't re-add navigation logic.
- Sliders use `$components/ui/RangeSlider.svelte`, never a raw `<input type="range">`; help text is one line plus an
  `InfoTip`, no tinted "How it works" cards.
- Audit screens page by cursor and share `audit/AuditLogFilters.svelte` and `audit/AuditLogTable.svelte`; don't fork the table.
- Privacy switches apply immediately and purge needs the typed word `PURGE`; the transcription forms are in `transcription/CLAUDE.md`.
- Authentication panels: `notes/authentication-panels.md`; settings type and density: `notes/settings-standard.md`; privacy and data rights: `notes/privacy-data.md`.
