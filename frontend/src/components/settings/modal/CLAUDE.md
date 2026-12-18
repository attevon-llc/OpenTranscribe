# frontend/src/components/settings/modal

`SettingsSidebarNav` (desktop list, search, badges, lock and dirty markers), `SettingsMobileNav`
(small-screen picker), `SettingsSectionShell` (heading, description and body of every section; it owns
the `.content-section` / `.section-title` rules, so a new section is a shell plus a `LazySection`) and
`RecordingSettingsPanel` (the Recording form over `$lib/settings/recordingForm`). They take what to
render and hand clicks back; routing and data stay in `SettingsModal.svelte`.
`prompts/` holds the parts of `PromptSettings` (`PromptCardList` for the three lists, the create/edit and
view dialogs, the tag and collection chips).
