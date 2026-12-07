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
  that speaker's card under the strip, one at a time.
- `LiveNotice` (busy countdown, refusals), `LiveEndCard` (no automatic navigation after Stop), `LiveRecoverDialog`
  (upload or download the browser's backup after a lost socket).

Open: the caption stage (§4), the announcer (read new lines aloud, five-minute warning, suggestion announcements) once
`$lib/transcriptCore/announcer` is on the branch, and applying confirmed identities through `PUT /api/speakers/{uuid}`
once the draft exists (`liveSession.pendingIdentities` holds them).
