# frontend/src/components/settings/transcription

## Transcription forms

`TranscriptionLanguageSettings`, `TranscriptionAccuracySettings` and `SpeakerDetectionSettings` are three
self-contained forms; each saves only its own fields and resets only its own group
(`resetTranscriptionSettings(group)`), and reports dirty state by dispatching `change` `{ hasChanges }`
(never `setDirty`); the two section shells mount them and own the dirty flag. Shared cards, tooltips, buttons and styles live
in `transcription/` (styles are global CSS scoped under `.tx-form`). Deployment locks: `transcription.advanced`
hides and omits the VAD/accuracy fields; `transcription.diarization_source` makes the source read-only and omits it from the save.

The card (`SettingsCard`) and the type scale every settings panel follows: `../notes/settings-standard.md`.
