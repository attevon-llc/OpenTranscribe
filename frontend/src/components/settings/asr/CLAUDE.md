# frontend/src/components/settings/asr

The Transcription section's model and provider tabs (the old "Provider & Model" tab, split in
December 2026 because one page held seven unrelated jobs).

| Tab                         | Panel                                    | Who                                | What                                                                                                                                 |
| --------------------------- | ---------------------------------------- | ---------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| `tx-model` Model            | `AsrModelPanel`                          | everyone                           | "Transcribe with" select (`AsrInUseCard`), engine family (`../AsrEngineSettings`), this server's model (`LocalModelCard`, read-only) |
| `tx-library` Model library  | `../localModels/LocalModelLibrary`       | super_admin (locked for admin)     | install, remove, switch local models                                                                                                 |
| `tx-cloud` Cloud providers  | `AsrCloudProviders` + `AsrConfigRow`     | everyone with `asr.user_providers` | saved configs, shared ones, add/edit/delete                                                                                          |
| `tx-policy` Provider policy | `AsrPolicyPanel` + `CloudProviderPolicy` | super_admin (locked for admin)     | which providers users may choose, shared credentials                                                                                 |

- **One ASR state.** `TranscriptionSection` creates ONE `$lib/settings/asrSettingsState` store and passes
  it to every panel; each panel calls `ensureLoaded()` on mount (one request round), writes what a change
  did with `update`, and `reload()`s after a save. Never load ASR settings inside a panel on its own: the
  Model tab's select must follow an activation made on Cloud providers.
- **Selection methods** (settings standard, `../notes/settings-standard.md`): the one-of-many "Transcribe
  with" choice is a native `<select>` (options carry flags through `optionWithFlags`, the chosen one
  repeats them as `CapabilityBadges`); the 3-way engine family stays a radio group with a hint each; a
  saved config row shows one primary action (Set active) and the on/off switch, everything else is in
  its `ui/CardMenu` overflow menu (Test, Edit, Share/Stop sharing, Delete).
- Toasts for a change go through `$lib/settings/asrChangeToasts` (codes, never server sentences).
- Deep links: `asr-provider` opens Model; `asr-cloud-providers`, `local-models` and `asr-provider-policy`
  open the other three (`$lib/settings/sectionAliases`), and settings search lists them where they open.
- Tests: `AsrTabs.*.test.ts` render `AsrTabsTestHost` (the panels on one page over one store, mounted by
  the same `transcriptionTabs` rule) so a test can follow a change across tabs.
