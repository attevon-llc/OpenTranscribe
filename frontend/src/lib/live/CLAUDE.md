# src/lib/live — live transcription client

The browser side of `/v1/live` (plan `docs/design/v080_opt_wave4_plan.md` §3.4 and §14). Presentation lives in
`$components/live`; nothing here touches the DOM except `capture.ts`, `micPreview.ts` and `backupDownload.ts`.

- `generated/protocol.d.ts` — GENERATED from `engine/proto/ot_engine/live/v1/live.schema.json` by
  `npm run generate:live-types` (`check:live-types` and the pre-push hook `live-types-current` catch drift). Never edit it.
- `capture.ts` / `pcmFramer.ts` / `pcmFramer.worklet.ts` / `resampler.ts` / `workletUrl.ts` — microphone to 16 kHz PCM16
  40 ms frames in an AudioWorklet (URL via Vite `?worker&url`, same origin for `script-src 'self'`), a 16 kHz
  `AudioContext` with a windowed-sinc fallback, and a `MediaRecorder` backup on the same stream. The microphone is
  opened through `$lib/audio/micStream`, shared with the file recorder.
- `frames.ts` / `wsClient.ts` — the wire: token in the subprotocol list (never the URL), the 20-byte audio header,
  2 s send-buffer limit (`recording_only`), exhaustive server-frame parser (unknown events are reported, not thrown).
- `transcriptModel.ts` / `speakerModel.ts` / `turnBlocks.ts` — pure. Committed words are immutable; a settled block is
  never re-split; a speaker match is only ever a SUGGESTION until the user confirms it (`identity_display` decides
  whether an engine identity may show as an "unconfirmed" name).
- `sessionController.ts` — microphone first (the token lives 60 s), then the session API, then the socket; owns
  teardown. State is in `$stores/liveSession` (pure reducer). `liveAvailability` (store) hides the entry points.
- `refinement.ts` — `isRefinementComplete(notifications, fileUuid)`: the batch pass after Stop is done when the file's
  `transcription_status` notification says completed (the realtime socket the app already holds; nothing is polled).
- `applyIdentities.ts` — `applyPendingIdentities(writer, fileUuid, pending, names)`: a confirmed `(speaker, profile)` pair
  renames the file's `SPEAKER_NN` row (the draft's label, `backend/app/services/live/draft.py`); no row yet means
  "still pending", a refused write means "failed". `refinement.fileStatusSignal` says when to try again.
- `engineChoices.ts`, `failureCopy.ts`, `speakerDisplay.ts` — what the selector, the notices and the badges show.

`$lib/api/live.ts` aliases the generated OpenAPI types (`LiveSessionCreated` and the rest), like every other client.

- `recoverBackup.ts` — `recoverBackup(sessionUuid, backup)` posts the browser's backup to `/recover` and returns `recovered` (file link), `fallback` (404: session gone, the backup goes through `uploadsStore.addRecording`) or `error` with an i18n key per status (409/400/403/other). `armAutoRecover` posts on its own at `RECOVER_AUTO_AFTER_MS` (60 s) so the backup lands inside the server's `live.abandon_after_s` (120 s) window when nothing else is stored.
