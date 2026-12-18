# src/lib/api — typed API clients

## Purpose

Thin, typed wrappers around backend REST endpoints. One module per domain. Import via
`$lib/api/...`. These are the ONLY place components should reach the backend — components
call these functions, not `axios` directly.

## Key modules

- `liveSpeakers.ts` — the `IdentityWriter` of the live hand-off (`GET /speakers?file_uuid=`, `PUT /speakers/{uuid}`).
- `mediaUrl.ts` — presigned media stream URLs + caching/refresh (`getMediaStreamUrl`, `createUrlRefresher`, `openPlaybackSession`: HLS playback sessions, `PlaybackBusyError` on a busy `playback-session` or `stream-url` 503; an HLS URL is refreshed by re-opening the session).
- `speakerClusters.ts` — clusters/profiles (server-paginated: `listClusters(page, perPage, …)`).
- `reprocess.ts` — `reprocessFile` / `reprocessFiles` (re-run pipeline stages; the body is built by
  `buildReprocessBody` in `$lib/fileDetail/reprocessStages`; both routes 409 with a reason when the
  re-run cannot run).
- `adminSettings.ts` — note `AdminSettingsApi.setSystemAiSummary(enabled)`: on
  `PUT /admin/system/ai-summary` `enabled` is a **query** param, not a body field (a JSON body gets
  a 422). `userSettings.ts` carries the per-user ai-summary preference
  (`GET`/`PUT /user-settings/ai-summary`).
- `transcriptionSettings.ts`, `asrSettings.ts`, `llmSettings.ts`, `prompts.ts`, `userSettings.ts`,
  `redactionSettings.ts`, `downloadSettings.ts`, `audioExtractionSettings.ts`,
  `organizationContext.ts`, `speakerAttributeSettings.ts`, `mediaSourcesApi.ts`, `suggestions.ts`,
  `groups.ts`, `sharing.ts`, `admin.ts`, `adminSettings.ts`, `authConfig.ts`, `invitations.ts`,
  `transcripts.ts`, `groupMappings.ts`, `userApprovals.ts`. `authConfig.ts` covers
  `/admin/auth-config/*` including the auth-mail designation and the config audit log;
  `invitations.ts` covers `/auth/invitations/*` (create/list/revoke are admin, lookup/accept are
  public); `groupMappings.ts` covers `/admin/group-mappings/*` (super_admin — note `GrantableRole`
  is `user|admin` only, never `super_admin`); `userApprovals.ts` covers `/admin/user-approvals/*`
  (admin) and exports `isAlreadyDecided`, the 409 "somebody else decided this first" test that
  callers must surface rather than swallow. `pyannoteCredential.ts` covers
  `/user-settings/diarization/pyannote` (#1204): the key is write-only, so a form must never
  pre-fill it; view rules live in `$lib/settings/pyannoteCredential.ts`. `pipeline.ts` covers
  `GET /user-settings/pipeline` (#1227), the server-resolved plan behind Settings > Processing pipeline;
  `getPipelineView` rejects a reply without `steps`/`issues` so no consumer has to.
  `asrProviderPolicy.ts` covers `/admin/asr-providers` (#1246, super administrator only): which cloud ASR providers
  plain users may use; stored keys are never readable (`ASRSettingsApi.getApiKey` was removed).
  `localModels.ts` covers `/admin/local-models` (+ `/install`, `/install/cancel`; #1246, super administrator only): the
  model catalog with what the engine has installed and serves, and the install the engine runs. Literal URLs on purpose: the route-has-a-caller scanner
  reads them.
  `privacy.ts` covers `/privacy/*` and `/admin/privacy-policy` (#1280: effective policy, the caller's own
  voiceprint switch, instance switches, the three purges and the purge status); the organization routes
  (`/org-admin/policy`) are `OrgAdminApi.getPolicy/updatePolicy/purgePolicyData`. Every purge sends the
  literal `confirm: 'PURGE'` (`PURGE_CONFIRM_WORD`); the UI makes the person type it.
  `privacy.ts` also covers the #1132 policy/preset/notice/consent routes and `privacyRights.ts` the exports and data subject requests (`/privacy/me/*`, `/admin/privacy/*`, `/org-admin/privacy/*`, literal paths per scope); wire types are aliases of the generated contract.
  `searchSpaces.ts` covers the embedding-space screens (#978): `SearchSpacesApi` (`/search/spaces`,
  `/search/allowed-models`, `/search/space-runs`, `/search/personal-model`) and `OrgSearchModelApi`
  (`/org-admin/search-model`, `/language-mix`); `refusalReason` reads the typed 409.
  `trash.ts` covers the trash (#1101): `GET /files/trash`, restore, purge, empty, and the bulk `delete`/`restore`
  actions the gallery uses; `getTrashRetentionDays` reads the window for the delete confirmation.
  `fileSearch.ts` (`searchAdminFiles(scope, q)`) is the hold/takedown pickers' search:
  `GET /org-admin/holds/files/search` (every file of the caller's organization, gated by
  `require_org_admin` and `org.legal_hold`) or `GET /admin/holds/files/search` (every tenant's;
  instance admins, audited as a cross-tenant metadata read). Trash and takedowns included, because a hold reaches
  them. Literal paths per scope, for the route-has-a-caller scanner.
  `captions.ts` covers `GET /files/{uuid}/captions`, the player's server-built WebVTT track
  (`VideoPlayer.svelte`); never build cues from `transcript_segments` in the browser.

## Conventions / patterns

- Use the shared `axiosInstance` from `$lib/axios` (handles CSRF + 401 refresh + cancellation,
  one replay of a GET/HEAD/OPTIONS after a 503 with Retry-After (`$lib/utils/busyRetry`) or after
  a failure with no response at all (`$lib/utils/networkRetry`: Chromium cancels queued requests
  with `ERR_NETWORK_CHANGED` when the host's interfaces change). Writes are never replayed.
  Never create a separate axios instance or hardcode the API base URL (`$lib/axios` sets
  `baseURL: '/api'`; the dev proxy and nginx route it).
- Error handling: surface backend errors via `$lib/utils/apiError` (`handleApiError`/`withAsync`)
  in callers; ignore cancelled requests (`isRequestCancelled`).
- **Push filtering/sorting/pagination to the server** as query params — don't fetch-all-then-filter
  in the client. Several modules already do this (clusters, search, gallery).
- **Wire types come from the contract.** `generated/openapi.d.ts` is written by
  `npm run generate:api-types` from `backend/openapi.json` (openapi-typescript, pinned exactly) and
  never edited by hand; a type for a payload the backend already declares is an alias of
  `components['schemas'][...]` (see `$lib/types/tag`, `$lib/services/configService`). Regenerate it
  in the same commit as the snapshot: the `api-types-current` push-stage hook runs
  `npm run check:api-types` and fails on drift. Write a type by hand only for request shapes the
  schema cannot express (a defaulted field the caller may omit). Prefer a new alias over a new
  hand-written mirror when you touch a module.

## Gotchas

- Auth/token handling is centralized in `$lib/axios` + `$stores/auth/auth` — don't duplicate it here.
- `supportAccess.ts` mirrors `backend/app/schemas/support_access.py` (#1122): one `SupportAccessApi`
  with `staff | org | workspace` perspectives. Its routes 404 outside multi-tenant mode, and
  `/support-access/`, `/org-admin/` and `/users/me/support-access` never carry the grant header.
