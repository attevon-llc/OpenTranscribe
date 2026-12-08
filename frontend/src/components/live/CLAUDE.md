# src/components/live — the live transcription view

Route `/live` (`routes/live/+page.svelte`, route-scoped: nothing here is in the root layout's closure).

- `LiveSessionView` — orchestrator: setup, running session, end card; blocks are rebuilt once per animation frame;
  `beforeNavigate` asks before leaving a recording session.
- `LiveSetupCard` (+ `LiveEngineSelect`, `LiveLevelMeter`, `privacy/VoiceprintConsentRow`) — pre-flight; Start stays
  disabled until the microphone is allowed.
- `LiveStatusBar`, `LiveTranscript` (`role=log`, `aria-live=off`; follow controller from `$lib/transcriptCore`),
  `LiveTurnBlock` (committed text is ONE text node that only grows; the tail differs only in colour),
  `LiveSpeakerRail` / `LiveSpeakerCard` (Confirm / Dismiss; a suggestion never appears in a label). From 1024 px the rail
  lists cards; narrower, it lists `LiveSpeakerChip`s (`$lib/live/railLayout` watches the width) and a pressed chip opens
  that speaker's card under the strip, one at a time. A card also offers "Name this speaker" (a search over the profiles the view
  loaded, `$lib/live/profileSearch`): a pick is the user's own decision, so it is confirmed like Confirm is, never inferred.
- `LiveCaptionStage` — the large-text caption overlay (plan §4), loaded with a dynamic `import()` from the status bar's
  Captions view button: dark tokens on a black stage, two rolling lines (`$lib/live/captionLines`), the speaker label in
  its tone, size in three steps remembered in `localStorage` (`$lib/live/captionPrefs`), Escape or Exit returns focus.
- `LiveNotice` (busy countdown, refusals), `LiveEndCard` (no automatic navigation after Stop), `LiveRecoverDialog`
  (upload or download the browser's backup after a lost socket), `LiveRecordingAssembling` (the info note while `file.live_recording.assembling`: the transcript is saved and the audio is still being made; rendered by `LiveRecordingRecovery`, which holds its replace offer back until it ends), `LiveRecordingRecovery` (NOT on the `/live` route: the file page
  mounts it under the header when `file.live_recording.recoverable` and `incomplete`; replaces the engine's recording with this tab's
  backup of that session, or a saved copy chosen from disk, after a confirmation).

After the session hands off (`refining`), the view writes the identities the user confirmed onto the saved draft
(`$lib/live/applyIdentities` through `$lib/api/liveSpeakers`: `PUT /api/speakers/{uuid}`, `display_name` only). A
choice with no draft row yet stays in `liveSession.pendingIdentities` and is tried again when the file's status
changes, at most six times; one toast says it worked, one that something could not be saved.
