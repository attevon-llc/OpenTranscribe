# frontend/src/components/privacy

## Purpose

Shared pieces of the privacy controls (issue #1280): voiceprint matching and inferred gender under one
restrict-only policy (platform, deployment, organization and user; any layer off = off). The panels that
use them live in `components/settings/` (`OrgPrivacyPolicyPanel`, `InstancePrivacyCard`, `UserPrivacyCard`).

## Key files

- `PrivacySwitchCard.svelte` - one feature: a CONTROLLED switch (it shows `checked` and asks the parent to
  change it, so a refused save leaves it truthful), the "who locked this" sentence, and its purge button.
- `PurgeConfirmDialog.svelte` - the one confirmation for an irreversible purge: ticked box AND the typed
  word `PURGE` before the destructive button enables; resets on every open; follows the purge task and
  reports counts only. The caller supplies `start`, the one API call for its scope.
- `SpeakerPrivacyNotice.svelte` - the explanation on speaker surfaces (see `speakers/CLAUDE.md`).
- `FileVoiceprintConsent.svelte` (#1356) - the owner's per-recording voice identification control in the speaker panel: confirm, PATCH `declined`, follow the opt-out purge. The upload checkbox lives in `upload/UploadStepSpeakers.svelte`; its wording records a STATEMENT by the uploader and must never claim consent was verified (pinned in `UploadStepSpeakers.voiceprintConsent.test.ts`).

- `PurgeReport.svelte` / `PurgeProgress.svelte` / `PurgeReportDialog.svelte` (#1132) - the one rendering of a purge task's report (counts per store, the post-purge check, audit refs), the follower that polls it (`$lib/privacy/purgeFollow`), and the dialog a profile delete opens with the 202's `purge_task_id`. `PurgeConfirmDialog` renders through `PurgeReport` too.
- `ProfileConsentPanel.svelte` + `ProfileWithdrawDialog.svelte` (#1132) - a speaker profile's "Voice identification consent": record a consent against the notice in force (409 `consent_notice_outdated` refetches the notice and asks again), withdraw (box + typed `WITHDRAW`, then the purge report; 503 = saved, repeat), restrict, export. Opened from the profile card in `speakers/ProfilesSection`.

## Gotchas

- Switching a feature off HIDES data; only the purge deletes it, and the API refuses a purge while the
  switch is on. Never enable a purge button from a draft value, only from the server's.
- Layer names and error codes come from `backend/app/schemas/privacy.py`; copy is chosen by
  `$lib/settings/privacyPolicy` through literal-key maps, never built from a variable.
- `stores/privacyPolicy` caches `/privacy/effective` for 15 s and is cleared by `purgeTenantDataCaches`.
  Keep it out of the root layout and `keyMaps.ts` (bundle budget).
