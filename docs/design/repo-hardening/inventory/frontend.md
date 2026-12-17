# Frontend inventory (FE-1)

- Work item: FE-1 ([plan 08](../08-frontend-structure-and-accessibility.md#fe-1-inventory-r2)). Read-only;
  verified by XL-3.
- Measured on 2026-12-17 at `317e394d8` (`hardening/phase-1`). The tree under `frontend/src` is the
  same 2,097 tracked files plan 08 measured at `874949b7d`.
- Ledger: [`move-map.frontend.tsv`](move-map.frontend.tsv), 2097 rows (one per tracked path):
  277 `move`, 1820 `keep`, 0 `DELETE`; 58 moved files carry `self_paths=yes:*`.
- Every row and finding names the work item that acts on it. "Held" means one of the nine files
  plan 08 holds for the owner's UX audit (#125).

Sources read for this inventory, at the pinned versions in `frontend/package.json`:
SvelteKit "Project structure" (<https://svelte.dev/docs/kit/project-structure>) and "$lib"
(<https://svelte.dev/docs/kit/$lib>); Svelte 5 docs on snippets and composition
(<https://svelte.dev/docs/svelte>); knip "Production Mode" (<https://knip.dev/features/production-mode>)
and the configuration page (<https://knip.dev/reference/configuration>); jscpd's report format
(<https://github.com/kucherenko/jscpd>); Vitest "Mocking" (<https://vitest.dev/guide/mocking>) and the
CLI page (`vitest related` follows static imports only, <https://vitest.dev/guide/cli>); axe-core
rule pages `aria-input-field-name`, `nested-interactive`, `color-contrast`
(<https://dequeuniversity.com/rules/axe/4.10/>); WCAG 2.2 (<https://www.w3.org/TR/WCAG22/>); the
`svelte-range-slider-pips` 4.1.1 source in `frontend/node_modules` (its `ariaLabels` prop).

How each list was measured (re-run any of them from the repo root):

| List | Command |
|---|---|
| 2 | `git ls-files frontend/src`; importers per flat file from a scan of every `import`, `vi.mock` and `import()` specifier |
| 4 | `backend/venv/bin/python scripts/guards/check_duplicates.py --empty --report <file>` (jscpd, min 100 tokens); frontend clone groups taken from the report |
| 5 | `backend/tests/e2e/a11y-allowlist.txt`; static reading of the components each surface renders |
| 6 | `scripts/guards/check_style_literals.py` functions `svelte_declarations` / `parse_declarations` / `count_decl`, run per declaration (the guard itself prints per file only) |
| 7 | `cd frontend && npx --no-install knip --production --config knip.production.json --include files,exports,types --reporter json`, then each finding's importers among the test files |

## 1. The nine large components

Size from `wc -l`; the script and style blocks are the lines between their tags. Every proposed
part goes in the folder L2 gives it; modules marked "exists" are reused, not rewritten. Owner of
every split: FE-3 (settings), FE-4 (navigation and search), FE-5 (auth and transcript), after the
UX audit. A move (FE-2) and a doc-comment fix (FE-8) may touch them before.

| File | Lines (script / style) | Concerns (symbols) | Proposed split | Owner |
|---|---|---|---|---|
| `components/SettingsModal.svelte` | 1,595 (599 / 287) | (a) shell, navigation, deep links, close guard: `switchSection`, `revealActiveNavItem`, `handleSettingsNavigate`, `flashSettingControl`, `handleKeyDown`, `attemptClose`, `closeModal`, `forceClose`, `resetAllForms`, `rowDirty`; (b) settings search: `indexFor`, `SettingsSearch`; (c) access gating: `lockReason`; (d) badge counts: `loadPendingApprovalCount`, `loadSupportRequestCount`, `onSupportAccessChange`; (e) recording form: `loadRecordingSettings`, `handleRecordingSettingsChange`, `saveRecordingSettings`, `resetRecordingSettings`; (f) admin data: `loadAdminUsers`, `refreshAdminUsers`, `recoverUserFiles`, `loadStats`, `refreshStats`, `handleReindexCompleteStats`, `handleGpuStatsEvent`, `gpuData`, `openProcessingDetails`, `handleTaskHealthConfirm`; (g) warm-up cache: `syncWarmup`, `dropPipelineOverviewAfterSave`; (h) the inline markup of about 20 sections | Container keeps (a) and renders sections from the registry in `$lib/settings/sectionData` and `sectionLoaders` (exist) inside `SettingsModalFrame` and `LazySection` (exist). Parts in `components/settings/`: `SettingsNav.svelte` (desktop sidebar and mobile nav), `RecordingSettingsSection.svelte` (with `$lib/settings/recordingSettings`, exists), `AdminUsersSection.svelte` (with `$lib/settings/adminLoaders`, exists), `SystemStatsSection.svelte` (stats, GPU events, task health). Store `stores/settings/settingsBadges.ts` for (d), polling through `$lib/utils/poller` (exists) | FE-3 |
| `components/UserManagementTable.svelte` | 1,392 (362 / 468) | create user: `createUser`, `executeCreateUser`, `toggleAddUserForm`; invitations: `sendInvitation`, `toggleInviteForm` (state in `$lib/users/invitationsController`, exists); row actions: `handleUserRoleChange`, `openPasswordResetModal`, `closePasswordResetModal`, `openExpirationEditor`, `closeExpirationEditor`, `saveExpiration`, `openLinkIdentityModal`, `closeLinkIdentityModal`, `handleIdentityLinked`; search: `handleSearchInput`, `filteredUsers`; the table, the pending-invitations list and 468 lines of CSS | Container keeps the user list and the three dialogs. Parts in `components/users/`: `CreateUserForm.svelte`, `InviteUserForm.svelte`, `UserRow.svelte` (actions from `$lib/users/rowPermissions`, exists), `PendingInvitationsList.svelte`, `ExpirationEditor.svelte` (with `$lib/users/accountExpiry`, exists). Table CSS to `$styles/tables.css` (exists). Search moves server-side (list 3, row 3) | FE-3 |
| `routes/login/+page.svelte` | 1,359 (579 / 292) | consent and marking: `handleBannerAcknowledge`, `handleBannerDecline`; credentials: `validateForm`, `handleSubmit`, `togglePasswordVisibility`, the `Retry-After` hold; result branching: `handleLoginSuccess`, `handleLoginFailure`, the pending, refused and expired lifecycle panels, `handleResendVerification`, `dismissEmailNotVerified`; forced change: `handleForcedPasswordChange`, `abandonForcedChange`; MFA: `handleMFASubmit`, `cancelMFA`, `handleEnrollmentComplete`, `exitEnrollment`; external sign-in: `handleOIDCLogin`, `handlePKILogin`, `handleDemoSignedIn`; `redirectHome` | Container is a step machine (`credentials`, `mfa`, `enrol`, `forced-change`, `lifecycle`, `unverified`), its transitions in new `$lib/auth/loginFlow.ts` beside `accountLifecycle`, `externalSignIn`, `loginBanner`, `loginIdentifier` (exist). Route-private parts beside the page: `LoginCredentialsForm.svelte`, `LoginMfaStep.svelte`, `ForcedPasswordChange.svelte`, `AccountLifecycleNotice.svelte`, `ExternalSignInButtons.svelte`. Shared auth-form CSS to `$styles/auth.css` (exists; list 4, clone #87) | FE-5 |
| `components/transcript/SpeakerEditorPanel.svelte` | 1,322 (143 / 766) | Mostly markup and CSS: confidence legend; per-speaker rename rows: `saveSpeakerNames`, `trackSaveCompletion`, `handleRenamePropagation`, `translatePlaceholder`; merge UI (`SpeakerMerge`); timestamp links: `handleSpeakerTimestampClick`; suggestion chips; cross-video matches: `hasCrossVideoMatches`; privacy notice and consent; identity history | Parts in `components/transcript/`: `SpeakerEditRow.svelte` (badge, name input, timestamps), `SpeakerSuggestionChips.svelte`, `CrossVideoMatches.svelte`, `ConfidenceLegend.svelte`; the 766-line style block splits with them. No new store | FE-5 |
| `components/Navbar.svelte` | 1,295 (334 / 660) | links gated by capability and support grant; mobile drawer focus handling: `drawerFocusables`, `moveDrawerFocus`, `syncDrawerFocus`, `handleDrawerKeydown`, `closeMobileMenu`, `handleClickOutside`; recording controls: `toggleRecordingControls`, `handleStopRecording`, `handleTogglePause`, `handleOpenRecordingModal`, `handleUploadRecording`, `handleDeleteRecording`, `getRecordingStatusTitle`; notifications toggle; user menu: `handleLogout`, `handleUserDropdownOpen`, `handleOpenSettings`, `handleUserMenuItemSelected`; about modal: `openAbout` | Parts in `components/navbar/` (beside `NavbarBrand`, `UserDropdown`, which exist): `NavLinks.svelte`, `MobileNavDrawer.svelte` using the `focusTrap` action in `$lib/actions/focusTrap.ts` (exists; the hand-rolled drawer focus code is a second copy, list 4), `RecordingControls.svelte` with its handlers in `$lib/live/recordingControls.ts`, `NotificationsButton.svelte` | FE-4 |
| `routes/search/+page.svelte` | 1,208 (549 / 372) | URL and saved state: `buildSearchParamsString`, `saveState`; search: `performSearch`, `handleSearch`, `handleClearSearch`, `formatSearchTime`; paging, sort, mode, sources: `handlePageChange`, `handleSortChange`, `handleSearchModeChange`, `handleToggleSource`; filters: `handleFilterEvent`, `handleFacetSelect`, `handleFilterByTag`, `handleFilterByCollection`, `handleFilterReset`; suggestions: `handleSuggestionSelect`; preview player: `loadPreviewPlayer`, `handlePreview`, `setPreviewPlaying`, `handleTogglePlayback`, `handlePreviewTimeUpdate`, `closePreview`, `findSpeakerAtTime`, `sourceLabel`; modals: `handleViewTranscript`, `handleOpenSummaryMatch` | Query, URL and `performSearch` into `$stores/search/search.ts` (exists, moves in FE-2) or new `$lib/mediaSearch/searchController.ts` beside `restoreState`, `previewMedia`, `viewport`, `facets` (exist). Parts in `components/search/`: `SearchHeader.svelte` (autocomplete, mode toggle, sort), `SearchResultsInfoBar.svelte`, `SearchPreviewDock.svelte` | FE-4 |
| `components/settings/PromptSettings.svelte` | 1,192 (405 / 345) | list and labels: `loadData`, `contentTypeLabel`, `status`; activation: `setActivePrompt`; editor modal: `openCreateForm`, `openEditForm`, `closeForm`, `executeCloseForm`, `savePrompt`, `removeTitle`; clone and delete: `handleClone`, `confirmDeletePrompt`, `deletePrompt`; sharing: `handleShareToggle`; view modal: `viewPrompt`, `closeViewModal`; one prompt-card block written twice (list 4, clone #50) | Parts in new `components/settings/prompts/`: `PromptSection.svelte` (one list; used for system, custom and shared), `PromptCard.svelte`, `PromptEditorModal.svelte`, `PromptViewModal.svelte`; logic stays in `$lib/settings/promptForm.ts`, `promptList.ts`, `shareState.ts` (exist) | FE-3 |
| `routes/files/[id]/+page.svelte` | 1,170 (602 / 237) | load: `fetchFileDetails`, `fetchTranscriptData`, `processTranscriptData`, `handleLoadUpTo`; live updates: `handleNotifications`; redaction: `applyRedactionState`, `triggerRedaction`; AI suggestions: `loadAISuggestions`; speakers: `handleSpeakerDeleted`, `handleSpeakerUpdate`, `handleAnalyticsRefreshNeeded`; player: `handleSeekTo`, `seekToTime`, `refreshCaptionTrack`, `handleVideoRetry`; export: `handleDownloadFromBar`, `handleExportTranscript`; organise: `handleTagsUpdated`, `handleCollectionsUpdated`; reprocess: `handleReprocessFromModal` | Page state into new `$lib/fileDetail/filePageController.ts` (a store over the load, notification and redaction modules that exist in `$lib/fileDetail/`). Parts in `components/fileDetail/`: `FileDetailMediaColumn.svelte`, `FileDetailTranscriptColumn.svelte`, `FileDetailModals.svelte`. The script block is over the 600-line limit of `guard-file-size` | FE-5 |
| `components/FilterSidebar.svelte` | 1,157 (583 / 201) | filter state and emit: `triggerFiltersImmediate`, `triggerFiltersDebounced`, `applyFilters`, `resetFilters`, `scope`; facet data: `fetchTags`, `fetchOwners`, `fetchSpeakers`, `scheduleSpeakerSearch`, `fetchMediaMetadata`, `refreshCollections`, `handleCacheInvalidation`; eight select and deselect handlers; duration: `handleDurationSliderChange`, `isDurationChipActive`, `selectDurationChip`; dates: `handleDateRangeChange`, `clearDateRange`; type, status, ownership: `toggleFileType`, `toggleStatus`, `setOwnershipFilter`; language and collection: `applyLanguageChange`, `applyCollectionChange` | Container keeps state and emit. Facet parts in new `components/gallery/filters/`: `TagFacet.svelte`, `SpeakerFacet.svelte`, `OwnerFacet.svelte`, `DurationFacet.svelte` (it gains the slider's missing `ariaLabels`, list 5), `DateFacet.svelte`, `TypeStatusFacet.svelte`. Fetching into `$lib/gallery/filterData.ts` (exists) | FE-4 |

Two relative imports block a pure move and are fixed in FE-2's move commit (they are in the
ledger's `self_paths`): `UserManagementTable.svelte` imports `./ConfirmationModal.svelte`,
`./LinkIdentityModal.svelte`, `./ui/EmptyState.svelte`, `./ui/AuthMailNotice.svelte`;
`FilterSidebar.svelte` imports `./CollectionsFilter.svelte`, `./SearchableMultiSelect.svelte`.
L2 rule 3 wants aliases there in any case.

## 2. A domain folder for every flat file

Every tracked path under `frontend/src` has one row in the ledger. The rule used: a file goes
to the folder of the domain that imports it (production importers, counted per folder); a test
goes with its source; a primitive used across domains goes to `ui`. Domain words follow the
backend's (`privacy`, `search`, `chat`, `live`, `transcript`, `speakers`) where the concept is
the same.

| Destination folder | Files moving in | New folder? |
|---|---|---|
| `build-checks/` | 7 | **new** |
| `components/app/` | 1 | **new** |
| `components/auth/` | 8 | **new** |
| `components/collections/` | 6 | no |
| `components/comments/` | 2 | no |
| `components/fileDetail/` | 13 | no |
| `components/fileStatus/` | 2 | no |
| `components/gallery/` | 5 | no |
| `components/legalHold/` | 13 | **new** |
| `components/navbar/` | 11 | no |
| `components/notifications/` | 2 | no |
| `components/player/` | 10 | no |
| `components/privacy/` | 2 | no |
| `components/reprocess/` | 9 | **new** |
| `components/search/` | 2 | no |
| `components/settings/` | 11 | no |
| `components/speakers/` | 2 | no |
| `components/summary/` | 11 | **new** |
| `components/tags/` | 8 | no |
| `components/transcript/` | 10 | no |
| `components/ui/` | 10 | no |
| `components/upload/` | 7 | no |
| `components/users/` | 6 | no |
| `conventions/` | 14 | **new** |
| `lib/actions/` | 2 | no |
| `lib/api/` | 8 | no |
| `lib/app/` | 5 | **new** |
| `lib/auth/` | 4 | no |
| `lib/fileDetail/` | 1 | no |
| `lib/gallery/` | 3 | no |
| `lib/takedown/` | 3 | **new** |
| `lib/ui/` | 3 | no |
| `stores/app/` | 14 | **new** |
| `stores/auth/` | 11 | **new** |
| `stores/chat/` | 5 | **new** |
| `stores/demo/` | 1 | **new** |
| `stores/export/` | 2 | **new** |
| `stores/gallery/` | 5 | **new** |
| `stores/groups/` | 1 | **new** |
| `stores/live/` | 7 | **new** |
| `stores/notifications/` | 6 | **new** |
| `stores/privacy/` | 3 | **new** |
| `stores/search/` | 2 | **new** |
| `stores/settings/` | 3 | **new** |
| `stores/sharing/` | 1 | **new** |
| `stores/speakers/` | 2 | **new** |
| `stores/supportAccess/` | 2 | **new** |
| `stores/transcript/` | 2 | **new** |
| `stores/upload/` | 3 | **new** |
| `stores/websocket/` | 4 | **new** |
| `test-mocks/` | 2 | no |

Decisions in the ledger that are not a plain "folder of its importer":

| Decision | Why |
|---|---|
| The ten `*.convention.test.ts` files, `rtlLogicalProps.test.ts`, `lib/passwordToggleTabOrder.test.ts` and `lib/rtl/technicalInputs.ts` with its test go to new `src/conventions/` | They scan the whole of `src/` (`resolve(__dirname, '..')` or `import.meta.glob('/src/**')`), not one domain; `technicalInputs.ts` is the rule its scan test applies and nothing in production imports it. Their `__dirname` lines are fixed in the move commit, and FE-2 adds `!src/conventions/**!` to the `project` list of `knip.production.json` |
| The seven build-check tests at the top of `src/` (`bundleBudget*`, `csp`, `ffmpegCore`, `precompress`, `viteConfig`) go to new `src/build-checks/` | L2 rule 2. They test `frontend/scripts/*.mjs`, `vite.config.ts` and `kit.config.js` through `../` imports, which gain one `../` |
| `test-network-guard.ts` and its test go to `src/test-mocks/` | Test infrastructure, so the test stays beside its source (L2 rule 4) and the top of `src/` keeps only SvelteKit files and `test-setup.ts`. `knip.production.json` and the coverage exclude already cover `src/test-mocks/**`; the explicit `!src/test-network-guard.ts!` line in `knip.production.json` is then deleted (FE-2) |
| `components/legal-hold/` becomes `components/legalHold/` | The one kebab-case folder; `lib/legalHold/` already uses the camelCase word |
| `lib/components/ClassificationBanner.svelte` goes to `components/auth/`; `lib/settings/EmptySection.svelte` to `components/settings/` | Markup does not live in `lib/` (L2) |
| `lib/cloud/**` stays | The managed-edition seam; the overlay build replaces the whole directory (`lib/cloud/README.md`), and `seamContract.test.ts` pins its surface |
| `lib/edition.ts` goes to `lib/app/` | App-wide build switch. **Contract gap:** `lib/cloud/README.md` tells overlay code to import `$lib/edition`, and no row of the README contract table covers paths the managed overlay imports. The coordinator adds that row (or keeps `$lib/edition` through a re-export with a dated removal) before FE-2 applies this row |
| New `components/app`, `stores/app`, `lib/app` | Root-layout shell state and boot code with no backend domain: `AppContent`; `capabilities`, `llmStatus`, `locale`, `network`, `pageStore`, `theme`, `toast`; `edition`, `monitoring`, `serviceWorkerCleanup`, `startup` |
| New `components/auth` | `IdleTimeoutDialog`, `SessionCheckScreen`, `LoginBanner`, `ClassificationBanner`. `components/mfa/` (one file) stays; merging it into `auth` is FE-2's call |
| New `components/reprocess` | `SelectiveReprocessModal` and its three selects (`AudioTrackSelect`, `ForcedLanguageSelect`, `PerFileModelSelect`), shared by the gallery, the file page and the upload panel |
| New `components/summary` | The summary modal family (`SummaryModal`, `SummaryDisplay`, `SummaryActions`, `SummarySearch`, `TopicsList`); `lib/summary/` already exists |
| `FilterSidebar` goes to `components/gallery/` | Its other user, `routes/search`, is a page, not a shared domain; the gallery is its home |
| `lib/axios.ts` and `lib/apiCache.ts` go to `lib/api/` | The HTTP client and its cache belong with the typed clients (L2). `$lib/axios` is named in 177 test files (168 of them `vi.mock` it), so this is the largest reference rewrite of FE-2 |

Checked against the layout guard: `rule_frontend` from `scripts/guards/check_layout.py`, run on
the tree as it would be with every row applied, reports 2 entries (259 today): the two new folders
`build-checks` and `conventions`, which its fixed list of `src/` folders does not name yet (F7).

Reference forms the move tool must rewrite, measured here (plan 04, ROOT-2 owns the tool):

- 32 files hold a path **relative to `src/`** without the `frontend/src/` prefix, as a string
  in a scan test, an allowlist or a comment: for example `styles/consistency.test.ts` names
  `components/SettingsModal.svelte`, `lib/cloud/seamContract.test.ts` names
  `components/Navbar.svelte`, `components/confirmDialog.convention.test.ts` names
  `lib/confirmDialog.ts`. ROOT-2's test list for the frontend (alias import, `vi.mock`, dynamic
  `import()`, `readFileSync`, `import.meta.glob`) has no case for this form. **Finding for
  ROOT-2:** add a case for an `src/`-relative path string, or the scan tests keep stale paths and
  pass vacuously.
- All 11 `import.meta.glob` patterns are absolute (`/src/**`) or stay with their file; none
  narrows after the moves.

## 3. Business logic that repeats a backend rule

Plan 08 says each row "becomes an API field (plan 06 work item)", but **plan 06 has no work item
that takes these rows** (searched every plan for it). Finding for the coordinator: name the owner
before phase 3. Until then the owner column names the frontend side.

| # | Frontend (path, symbol) | Rule | Backend owner of the same rule | Status | API field that should carry it | Owner |
|---|---|---|---|---|---|---|
| 1 | `lib/utils/uploadLimits.ts` `getMaxUploadBytes`, `exceedsUploadLimit` (read from `$stores/capabilities`) | Reject a file over the upload limit before sending it | `app/core/tenant_limits.py` `effective_upload_ceiling` (global `MAX_UPLOAD_BYTES` tightened by the tenant tier) | **DIFFER (bug).** `GET /system/capabilities` returns `settings.MAX_UPLOAD_BYTES` (`api/endpoints/system.py`, key `max_upload_bytes`), not the tenant's effective ceiling, so a file over a lower tenant ceiling passes the client check and is refused only after the upload | `max_upload_bytes` = `effective_upload_ceiling(<caller's organization>).max_bytes` | Backend fix lane (coordinator; plan 06 area), with a test that a tenant ceiling below the global one is what capabilities returns |
| 2 | `lib/passwordPolicyTiers.ts` `effectiveRules`, `normalizeTier`, `BASIC_MIN`, `STANDARD_MIN`, `STANDARD_MIN_WITH_MFA`, `PRESET_DEFAULT_MAX`, `PRESET_MIN_ACCEPTED_MAX` | Effective password rules of each tier, and the `nist`/`stig` aliases | `app/auth/password_policy.py` `BASIC_MIN_LENGTH`, `NIST_MIN_LENGTH`, `NIST_MIN_LENGTH_WITH_MFA`, `NIST_DEFAULT_MAX_LENGTH`, `NIST_MIN_ACCEPTED_MAX_LENGTH`, `PasswordPolicy.profile` | AGREE today (8, 15, 8, 128, 64; unknown tier resolves to `hardened` on both sides); nothing pins the two copies together | `tier_presets` (effective rules per tier) on the admin auth-config read, `schemas/auth_config.py` | Plan 06 owner (gap), then FE-3 |
| 3 | `components/UserManagementTable.svelte` `filteredUsers` via `lib/users/userSearch.ts` `filterUsers` | Search users by name or email | None for the admin list: `GET /admin/users` (`api/endpoints/admin.py` `get_admin_users`) pages by name with no query | Frontend-only, and capped: `lib/settings/adminLoaders.ts` `fetchAdminUsers` stops after `ADMIN_USERS_MAX_PAGES`, so the search silently misses users beyond the cap | `q` on `GET /admin/users` (cursor-paged, indexed) | Plan 06 owner (gap), then FE-3 |
| 4 | `lib/users/rowPermissions.ts` `permittedRowActions`, `canAssignElevatedRoles`, `localPasswordAllowed` | Which admin actions a viewer may take on a row | `get_current_active_superuser`; `admin_accounts.py` `_targets_a_super_admin_without_authority`; `users_admin_edit.py`; `auth.utils.local_password_allowed` | AGREE by its own statement ("when a backend gate changes, change the matching line here"); no test ties the two | `allowed_actions: list[str]` per item of `UserPage` | Plan 06 owner (gap), then FE-3 |
| 5 | `components/CollectionsFilter.svelte` (`collectionsLoad`) and `components/CollectionsEditor.svelte` (`.sort` by `media_count`) | Order collections by use | `api/endpoints/media_collections_listing.py` orders by id (cursor) | Two frontend copies of one ordering; the server has none | `sort=usage` on `GET /collections` (indexed) | Plan 06 owner (gap), then FE-9 |
| 6 | `components/TagsEditor.svelte` (suggested tags `.sort` by `usage_count`), `components/tags/TagBulkSummary.svelte` | Order tags by use | None found | Frontend-only, two places | `sort=usage` on the tag list endpoint | Plan 06 owner (gap), then FE-9 |
| 7 | `components/settings/OrphanedDataPanel.svelte` `searchRemovable`, `searchHeld` (`.reduce` over `orphaned_docs`) | Totals of removable and held orphan documents | `tasks/opensearch_integrity_task.py`, `api/endpoints/admin_maintenance.py` (per-index rows) | Frontend aggregates per-index rows | `removable_docs`, `held_docs` on the sweep preview response | Plan 06 owner (gap), then FE-3 |
| 8 | `lib/takedownBasis.ts` `NOTICE_TYPES`, `BASIS_MAX_LENGTH` (2000), `REFERENCE_MAX_LENGTH` (255) | Takedown notice validation | `schemas/takedown_notice.py` (`max_length=2000`, `255`), `core/enums.py` | AGREE; hand-copied from the contract | None new: the OpenAPI snapshot carries `maxLength`; a contract test (as `tagName.contract.test.ts` does for tags) pins the copies | FE-9 |
| 9 | `lib/utils/tagName.ts` `MAX_TAG_NAME_LENGTH`, `normalizeTagName` | Tag name rules | backend tag schema | AGREE, pinned by `tagName.contract.test.ts` and `tagName.pythonRules.test.ts` | None (already tested) | none |
| 10 | `components/SpeakerStats.svelte` `normalizedAnalytics`, talk-time `.sort` | Default-filled analytics, speakers ordered by talk time | The analytics service that fills `talk_time.by_speaker` | Frontend fills defaults and orders | An ordered `by_speaker` list with every key present | Plan 06 owner (gap), then FE-9 |

`lib/auth/loginIdentifier.ts` `isValidLoginIdentifier` has no backend twin (the server only
authenticates); it is input help, not a repeated rule.

## 4. Duplicated helpers, and the duplicates baseline

### 4a. Helpers with more than one home (`lib/`, `stores/`, components)

| Helper | Copies | Behaviour difference | One home | Owner |
|---|---|---|---|---|
| Error message from an API error | `lib/utils/apiError.ts` `getErrorMessage`; `lib/services/upload/format.ts` `getErrorMessage` | The upload copy returns `response.data.detail` raw and skips `translatedRefusal`, so an upload refusal shows untranslated server text; it adds an `upload.cancelled` branch | `$lib/utils/apiError.getErrorMessage`; the upload module keeps only its cancel branch | FE-9 |
| `Retry-After` parsing | `lib/utils/retryAfter.ts` `parseRetryAfter` (also used by the axios interceptor, `lib/axios.ts`, and `lib/api/chatStream.ts`); `lib/api/live.ts` `describeLiveFailure` (`Number(headers['retry-after'])`) | The live copy drops the HTTP-date form `parseRetryAfter` handles, and ignores `error.retryAfterSeconds` the interceptor already set | `$lib/utils/retryAfter` | FE-9 |
| Live API error classification | `lib/api/live.ts` `describeLiveFailure`; `lib/live/sessionController.ts` (`axios.isAxiosError` branch); `lib/live/failureCopy.ts` `retryAfterSeconds` | Three readers of the same error shape; compare before merging | `$lib/utils/apiError` (`getErrorStatus`) plus one live adapter in `lib/live/` | FE-9 |
| Fixed-cadence polling | `lib/utils/poller.ts` (the home, says it replaces hand-rolled intervals); hand-rolled `setInterval` polls in `components/settings/VoiceprintUpgradeSettings.svelte`, `components/settings/OrphanedDataPanel.svelte`, `components/settings/localModels/LocalModelLibrary.svelte` (`setInterval(() => void load(true), POLL_MS)`, the exact pattern the poller header names), `stores/llmStatus.ts` | The copies overlap ticks and do not all pause while hidden | `$lib/utils/poller` | FE-9 |
| Status label | `lib/fileStatus/statusLabel.ts` `translateFileStatus`; `components/settings/AdminTaskHealthPanel.svelte` `formatStatus`; `components/settings/SystemStatisticsPanel.svelte` `formatStatus` | The copies add `success` and miss `waiting`, `cancelling`, `cancelled`, `orphaned` | `$lib/fileStatus/statusLabel` (add `success` there) | FE-9 |
| Focus trap | `lib/actions/focusTrap.ts`; Navbar drawer `drawerFocusables`, `moveDrawerFocus`, `syncDrawerFocus`, `handleDrawerKeydown` | Compare first | `use:focusTrap` | FE-4 (held file) |
| Text link-button styling | `.text-btn` in `styles/utilities.css`; `.btn-link` in `styles/form-elements.css`; local `.link-button` in 4 components (`components/settings/IssueRow.svelte`, `SpeakerDetectionProviderCard.svelte` and two more) | Two shared homes for one pattern | One rule in `$styles/utilities.css` | FE-6 |
| Clamp | `components/comments/CommentTimeField.svelte` `clamp`; `lib/notifications/processingJob.ts` `clamp` | Different bounds; too small to share | none: not a duplicate | none |
| Debounce | `lib/utils/debounce.ts` `createDebouncedHandler` is already the one home (`debouncedSearch` in four components calls it) | n/a | n/a | none |

Raw `fetch(` outside `lib/axios`: `lib/api/chatStream.ts` (streaming, by design),
`lib/player/hlsRelease.ts` (`keepalive` beacon), `lib/thumbnailCache.ts` (presigned URLs; must not
carry app interceptors). Bare `axios` imports in `lib/services/upload/*` put to presigned storage
URLs. Each is a deliberate bypass; FE-9's scan test lists them as its allowlist with these reasons.

### 4b. The frontend part of `duplicates.txt`

93 clone pairs over 112 files (80 test files, 32 source files); 3 files are held. One row per clone fragment; the clone id is the
order in the jscpd report. Held files keep their entries until FE-3 to FE-5.

| File | Baseline | Block (clone id, lines here) | Other file (lines) | One home | Owner |
|---|---|---|---|---|---|
| `components/AudioTrackSelect.test.ts` | 1 | #39 locale mock reading `en.json` (2-13) | `components/fileDetail/AudioTracksNotice.test.ts` (2-13) | `$testMocks/localeMocks.ts` (exists): an `enLocale()` factory | FE-9 |
| `components/CollectionsPanel.svelte` | 1 | #19 search input with leading icon CSS (735-767) | `components/groups/GroupsOverview.svelte` (286-318) | `$components/ui/SearchBar.svelte` (exists): use it for both search boxes | FE-9 |
| `components/FileUploader.sources.test.ts` | 1 | #42 FileUploader test preamble (14-25) | `components/FileUploader.test.ts` (14-26) | `$testMocks/fileUploaderMocks.ts` (exists) | FE-9 |
| `components/FileUploader.test.ts` | 1 | #42 FileUploader test preamble (14-26) | `components/FileUploader.sources.test.ts` (14-25) | `$testMocks/fileUploaderMocks.ts` (exists) | FE-9 |
| `components/FilterSidebar.test.ts` | 2 | #37 FilterSidebar test: metadata response built twice (503-517) | `components/FilterSidebar.test.ts` (537-551) | `it.each` or a local `metadataResponse()` builder in `FilterSidebar.test.ts` | FE-9 |
|  |  | #37 FilterSidebar test: metadata response built twice (537-551) | `components/FilterSidebar.test.ts` (503-517) | `it.each` or a local `metadataResponse()` builder in `FilterSidebar.test.ts` | FE-9 |
| `components/Navbar.aboutModal.test.ts` | 4 | #2 identical `vi.mock` preamble for the Navbar stores (5-28) | `components/Navbar.mobileNotifications.test.ts` (9-32) | one `Navbar.test.ts` with a `describe` per concern; factories stay in `$testMocks/navbarMocks.ts` (exists) | FE-9 |
|  |  | #4 identical `vi.mock` preamble for the Navbar stores (4-24) | `components/Navbar.aboutModalFailure.test.ts` (4-24) | one `Navbar.test.ts` with a `describe` per concern; factories stay in `$testMocks/navbarMocks.ts` (exists) | FE-9 |
|  |  | #5 identical `vi.mock` preamble for the Navbar stores (10-28) | `components/Navbar.supportAccess.test.ts` (15-33) | one `Navbar.test.ts` with a `describe` per concern; factories stay in `$testMocks/navbarMocks.ts` (exists) | FE-9 |
|  |  | #34 identical `vi.mock` preamble for the Navbar stores (17-28) | `components/Navbar.notificationsMount.test.ts` (39-50) | one `Navbar.test.ts` with a `describe` per concern; factories stay in `$testMocks/navbarMocks.ts` (exists) | FE-9 |
| `components/Navbar.aboutModalFailure.test.ts` | 1 | #4 identical `vi.mock` preamble for the Navbar stores (4-24) | `components/Navbar.aboutModal.test.ts` (4-24) | one `Navbar.test.ts` with a `describe` per concern; factories stay in `$testMocks/navbarMocks.ts` (exists) | FE-9 |
| `components/Navbar.mobileNotifications.test.ts` | 3 | #2 identical `vi.mock` preamble for the Navbar stores (9-32) | `components/Navbar.aboutModal.test.ts` (5-28) | one `Navbar.test.ts` with a `describe` per concern; factories stay in `$testMocks/navbarMocks.ts` (exists) | FE-9 |
|  |  | #58 identical `vi.mock` preamble for the Navbar stores (25-33) | `components/Navbar.notificationsMount.test.ts` (43-51) | one `Navbar.test.ts` with a `describe` per concern; factories stay in `$testMocks/navbarMocks.ts` (exists) | FE-9 |
|  |  | #59 identical `vi.mock` preamble for the Navbar stores (25-33) | `components/Navbar.supportAccess.test.ts` (26-34) | one `Navbar.test.ts` with a `describe` per concern; factories stay in `$testMocks/navbarMocks.ts` (exists) | FE-9 |
| `components/Navbar.notificationsMount.test.ts` | 3 | #24 identical `vi.mock` preamble for the Navbar stores (44-57) | `components/Navbar.supportAccess.test.ts` (27-40) | one `Navbar.test.ts` with a `describe` per concern; factories stay in `$testMocks/navbarMocks.ts` (exists) | FE-9 |
|  |  | #34 identical `vi.mock` preamble for the Navbar stores (39-50) | `components/Navbar.aboutModal.test.ts` (17-28) | one `Navbar.test.ts` with a `describe` per concern; factories stay in `$testMocks/navbarMocks.ts` (exists) | FE-9 |
|  |  | #58 identical `vi.mock` preamble for the Navbar stores (43-51) | `components/Navbar.mobileNotifications.test.ts` (25-33) | one `Navbar.test.ts` with a `describe` per concern; factories stay in `$testMocks/navbarMocks.ts` (exists) | FE-9 |
| `components/Navbar.supportAccess.test.ts` | 3 | #5 identical `vi.mock` preamble for the Navbar stores (15-33) | `components/Navbar.aboutModal.test.ts` (10-28) | one `Navbar.test.ts` with a `describe` per concern; factories stay in `$testMocks/navbarMocks.ts` (exists) | FE-9 |
|  |  | #24 identical `vi.mock` preamble for the Navbar stores (27-40) | `components/Navbar.notificationsMount.test.ts` (44-57) | one `Navbar.test.ts` with a `describe` per concern; factories stay in `$testMocks/navbarMocks.ts` (exists) | FE-9 |
|  |  | #59 identical `vi.mock` preamble for the Navbar stores (26-34) | `components/Navbar.mobileNotifications.test.ts` (25-33) | one `Navbar.test.ts` with a `describe` per concern; factories stay in `$testMocks/navbarMocks.ts` (exists) | FE-9 |
| `components/SelectiveReprocessModal.flow.test.ts` | 1 | #22 SelectiveReprocessModal test preamble (LLM status, ASR settings mocks) (49-72) | `components/SelectiveReprocessModal.test.ts` (28-51) | fold `SelectiveReprocessModal.flow.test.ts` into `SelectiveReprocessModal.test.ts` | FE-9 |
| `components/SelectiveReprocessModal.test.ts` | 1 | #22 SelectiveReprocessModal test preamble (LLM status, ASR settings mocks) (28-51) | `components/SelectiveReprocessModal.flow.test.ts` (49-72) | fold `SelectiveReprocessModal.flow.test.ts` into `SelectiveReprocessModal.test.ts` | FE-9 |
| `components/SettingsModal.lazySections.test.ts` | 3 | #9 SettingsModal test preamble (axios, locale, capabilities mocks) (8-29) | `components/SettingsModal.test.ts` (14-37) | `$testMocks/settingsModalMocks.ts` (exists); fold the shared preamble into one `SettingsModal.test.ts` with a `describe` per concern | FE-9 |
|  |  | #12 SettingsModal test preamble (axios, locale, capabilities mocks) (8-29) | `components/SettingsModal.supportAccess.test.ts` (10-31) | `$testMocks/settingsModalMocks.ts` (exists); fold the shared preamble into one `SettingsModal.test.ts` with a `describe` per concern | FE-9 |
|  |  | #43 SettingsModal test preamble (axios, locale, capabilities mocks) (8-19) | `components/SettingsModal.orgContext.test.ts` (7-20) | `$testMocks/settingsModalMocks.ts` (exists); fold the shared preamble into one `SettingsModal.test.ts` with a `describe` per concern | FE-9 |
| `components/SettingsModal.orgContext.test.ts` | 1 | #43 SettingsModal test preamble (axios, locale, capabilities mocks) (7-20) | `components/SettingsModal.lazySections.test.ts` (8-19) | `$testMocks/settingsModalMocks.ts` (exists); fold the shared preamble into one `SettingsModal.test.ts` with a `describe` per concern | FE-9 |
| `components/SettingsModal.supportAccess.test.ts` | 2 | #12 SettingsModal test preamble (axios, locale, capabilities mocks) (10-31) | `components/SettingsModal.lazySections.test.ts` (8-29) | `$testMocks/settingsModalMocks.ts` (exists); fold the shared preamble into one `SettingsModal.test.ts` with a `describe` per concern | FE-9 |
|  |  | #88 SettingsModal test preamble (axios, locale, capabilities mocks) (19-32) | `components/SettingsModal.test.ts` (25-39) | `$testMocks/settingsModalMocks.ts` (exists); fold the shared preamble into one `SettingsModal.test.ts` with a `describe` per concern | FE-9 |
| `components/SettingsModal.test.ts` | 2 | #9 SettingsModal test preamble (axios, locale, capabilities mocks) (14-37) | `components/SettingsModal.lazySections.test.ts` (8-29) | `$testMocks/settingsModalMocks.ts` (exists); fold the shared preamble into one `SettingsModal.test.ts` with a `describe` per concern | FE-9 |
|  |  | #88 SettingsModal test preamble (axios, locale, capabilities mocks) (25-39) | `components/SettingsModal.supportAccess.test.ts` (19-32) | `$testMocks/settingsModalMocks.ts` (exists); fold the shared preamble into one `SettingsModal.test.ts` with a `describe` per concern | FE-9 |
| `components/UserManagementTable.authType.test.ts` | 2 | #14 user-admin test preamble (`mockAxios`, `setCurrentUser`) (8-33) | `components/UserManagementTable.serverParity.test.ts` (18-43) | new `$testMocks/userAdminMocks.ts` (mock axios + `setCurrentUser`) | FE-9 |
|  |  | #17 user-admin test preamble (`mockAxios`, `setCurrentUser`) (9-31) | `components/UserManagementTable.test.ts` (15-37) | new `$testMocks/userAdminMocks.ts` (mock axios + `setCurrentUser`) | FE-9 |
| `components/UserManagementTable.serverParity.test.ts` | 2 | #14 user-admin test preamble (`mockAxios`, `setCurrentUser`) (18-43) | `components/UserManagementTable.authType.test.ts` (8-33) | new `$testMocks/userAdminMocks.ts` (mock axios + `setCurrentUser`) | FE-9 |
|  |  | #79 user-admin test preamble (`mockAxios`, `setCurrentUser`) (41-58) | `components/UserManagementTable.test.ts` (38-55) | new `$testMocks/userAdminMocks.ts` (mock axios + `setCurrentUser`) | FE-9 |
| `components/UserManagementTable.test.ts` | 3 | #17 user-admin test preamble (`mockAxios`, `setCurrentUser`) (15-37) | `components/UserManagementTable.authType.test.ts` (9-31) | new `$testMocks/userAdminMocks.ts` (mock axios + `setCurrentUser`) | FE-9 |
|  |  | #79 user-admin test preamble (`mockAxios`, `setCurrentUser`) (38-55) | `components/UserManagementTable.serverParity.test.ts` (41-58) | new `$testMocks/userAdminMocks.ts` (mock axios + `setCurrentUser`) | FE-9 |
|  |  | #83 user-admin test preamble (`mockAxios`, `setCurrentUser`) (14-25) | `components/users/PasswordResetModal.test.ts` (7-18) | new `$testMocks/userAdminMocks.ts` (mock axios + `setCurrentUser`) | FE-9 |
| `components/chat/ChatMessageMeta.test.ts` | 1 | #89 `assistantMessage()` chat message builder (14-32) | `components/chat/ChatThread.disambiguate.test.ts` (26-44) | new `$testMocks/chatFixtures.ts` | FE-9 |
| `components/chat/ChatThread.disambiguate.test.ts` | 1 | #89 `assistantMessage()` chat message builder (26-44) | `components/chat/ChatMessageMeta.test.ts` (14-32) | new `$testMocks/chatFixtures.ts` | FE-9 |
| `components/chat/picker/PickerCollectionsTab.svelte` | 2 | #0 picker list/row CSS (`.picker-list`, `.picker-row`, checkbox and empty states) (113-173) | `components/chat/picker/PickerSpeakersTab.svelte` (174-234) | new shared stylesheet `components/chat/picker/pickerRows.css` imported by the three picker tabs (the pattern of `settings/transcription/formControls.css`) | FE-9 |
|  |  | #1 picker list/row CSS (`.picker-list`, `.picker-row`, checkbox and empty states) (113-155) | `components/chat/picker/PickerFilesTab.svelte` (164-206) | new shared stylesheet `components/chat/picker/pickerRows.css` imported by the three picker tabs (the pattern of `settings/transcription/formControls.css`) | FE-9 |
| `components/chat/picker/PickerFilesTab.svelte` | 1 | #1 picker list/row CSS (`.picker-list`, `.picker-row`, checkbox and empty states) (164-206) | `components/chat/picker/PickerCollectionsTab.svelte` (113-155) | new shared stylesheet `components/chat/picker/pickerRows.css` imported by the three picker tabs (the pattern of `settings/transcription/formControls.css`) | FE-9 |
| `components/chat/picker/PickerSpeakersTab.svelte` | 1 | #0 picker list/row CSS (`.picker-list`, `.picker-row`, checkbox and empty states) (174-234) | `components/chat/picker/PickerCollectionsTab.svelte` (113-173) | new shared stylesheet `components/chat/picker/pickerRows.css` imported by the three picker tabs (the pattern of `settings/transcription/formControls.css`) | FE-9 |
| `components/comments/CommentComposer.svelte` | 1 | #28 `.kind-controls` comment-kind picker CSS (173-200) | `components/comments/CommentItem.svelte` (256-283) | new part `components/comments/CommentKindControls.svelte` used by composer and item | FE-9 |
| `components/comments/CommentItem.svelte` | 1 | #28 `.kind-controls` comment-kind picker CSS (256-283) | `components/comments/CommentComposer.svelte` (173-200) | new part `components/comments/CommentKindControls.svelte` used by composer and item | FE-9 |
| `components/fileDetail/AudioTracksNotice.test.ts` | 1 | #39 locale mock reading `en.json` (2-13) | `components/AudioTrackSelect.test.ts` (2-13) | `$testMocks/localeMocks.ts` (exists): an `enLocale()` factory | FE-9 |
| `components/gallery/VirtualGrid.svelte` | 1 | #31 grid and list views: same imports and props block (4-28) | `components/gallery/VirtualList.svelte` (7-31) | new container `components/gallery/VirtualFileView.svelte` holding the shared props and selection wiring; grid and list become its parts | FE-9 |
| `components/gallery/VirtualGrid.test.ts` | 1 | #45 VirtualGrid/VirtualList test preamble (gallery store mock) (12-29) | `components/gallery/VirtualList.test.ts` (10-27) | new `$testMocks/galleryStoreMocks.ts` | FE-9 |
| `components/gallery/VirtualList.svelte` | 1 | #31 grid and list views: same imports and props block (7-31) | `components/gallery/VirtualGrid.svelte` (4-28) | new container `components/gallery/VirtualFileView.svelte` holding the shared props and selection wiring; grid and list become its parts | FE-9 |
| `components/gallery/VirtualList.test.ts` | 1 | #45 VirtualGrid/VirtualList test preamble (gallery store mock) (10-27) | `components/gallery/VirtualGrid.test.ts` (12-29) | new `$testMocks/galleryStoreMocks.ts` | FE-9 |
| `components/groups/GroupMemberSearch.svelte` | 1 | #13 user-search results dropdown CSS (213-245) | `components/sharing/ShareTargetSearch.svelte` (196-228) | new shared rule in `$styles/settings-shared.css`, or one user-search part used by groups and sharing (compare markup first) | FE-9 |
| `components/groups/GroupMemberSearch.test.ts` | 3 | #52 inline `$stores/locale` mock (`t.subscribe` returning the key) (9-23) | `components/speakers/ClusterMemberList.test.ts` (11-25) | `$testMocks/localeMocks.ts` (exists): `keyLocale()` | FE-9 |
|  |  | #56 inline `$stores/locale` mock (`t.subscribe` returning the key) (9-21) | `components/sharing/CurrentSharesList.test.ts` (17-29) | `$testMocks/localeMocks.ts` (exists): `keyLocale()` | FE-9 |
|  |  | #90 inline `$stores/locale` mock (`t.subscribe` returning the key) (10-21) | `components/sharing/ShareCollectionModal.test.ts` (18-29) | `$testMocks/localeMocks.ts` (exists): `keyLocale()` | FE-9 |
| `components/groups/GroupsOverview.svelte` | 1 | #19 search input with leading icon CSS (286-318) | `components/CollectionsPanel.svelte` (735-767) | `$components/ui/SearchBar.svelte` (exists): use it for both search boxes | FE-9 |
| `components/legal-hold/PlaceHoldDialog.test.ts` | 1 | #29 legal-hold dialog test preamble (`AdminHoldsApi`, collections API mocks) (16-25) | `components/settings/LegalHoldsPanel.test.ts` (26-35) | new `$testMocks/legalHoldMocks.ts` | FE-9 |
| `components/privacy/FileVoiceprintConsent.test.ts` | 1 | #74 privacy API mock (voiceprint consent, purge status) (11-21) | `components/settings/InstancePrivacyCard.test.ts` (15-25) | new `$testMocks/privacyMocks.ts` | FE-9 |
| `components/settings/AuthMailDesignation.test.ts` | 1 | #67 settings-panel test preamble (axios, toast, locale mocks) (9-22) | `components/settings/QuarantinePanel.test.ts` (1-14) | `$testMocks/serviceMocks.ts` (exists); the repeated `vi.mock` list collapses with Vitest `__mocks__` modules (vitest.dev/guide/mocking) or per-file merges | FE-9 |
| `components/settings/BackupSettings.svelte` | 4 | #16 `.preview-table` CSS of the dry-run preview (692-719) | `components/settings/RetentionSettings.svelte` (649-676) | `$styles/tables.css` (exists) | FE-9 |
|  |  | #41 `.button-row` CSS of settings forms (722-756) | `components/settings/MediaMirrorSettings.svelte` (499-533) | `$styles/settings-form-panels.css` (exists) | FE-9 |
|  |  | #44 `.button-row` CSS of settings forms (725-756) | `components/settings/DirectorySyncSettings.svelte` (331-362) | `$styles/settings-form-panels.css` (exists) | FE-9 |
|  |  | #84 `.preview-table` CSS of the dry-run preview (719-744) | `components/settings/RetentionSettings.svelte` (676-701) | `$styles/tables.css` (exists) | FE-9 |
| `components/settings/ContentRedactionSettings.svelte` | 1 | #49 redaction settings section CSS (361-382) | `components/settings/RedactionPolicySettings.svelte` (179-197) | `$styles/settings-shared.css` (exists) | FE-9 |
| `components/settings/DirectorySyncSettings.svelte` | 2 | #44 `.button-row` CSS of settings forms (331-362) | `components/settings/BackupSettings.svelte` (725-756) | `$styles/settings-form-panels.css` (exists) | FE-9 |
|  |  | #80 `.fields-grid` CSS (302-316) | `components/settings/MediaMirrorSettings.svelte` (473-487) | `$styles/settings-form-panels.css` (exists) | FE-9 |
| `components/settings/EngineSettings.dirty.test.ts` | 4 | #30 settings-panel test preamble (axios, toast, locale mocks) (2-18) | `components/settings/SearchSettings.reembed.test.ts` (2-20) | `$testMocks/serviceMocks.ts` (exists); the repeated `vi.mock` list collapses with Vitest `__mocks__` modules (vitest.dev/guide/mocking) or per-file merges | FE-9 |
|  |  | #32 settings-panel test preamble (axios, toast, locale mocks) (2-17) | `components/settings/SearchSettings.statusUnavailable.test.ts` (2-17) | `$testMocks/serviceMocks.ts` (exists); the repeated `vi.mock` list collapses with Vitest `__mocks__` modules (vitest.dev/guide/mocking) or per-file merges | FE-9 |
|  |  | #35 settings-panel test preamble (axios, toast, locale mocks) (2-17) | `components/settings/SpeakerAttributeBulkPanel.test.ts` (2-17) | `$testMocks/serviceMocks.ts` (exists); the repeated `vi.mock` list collapses with Vitest `__mocks__` modules (vitest.dev/guide/mocking) or per-file merges | FE-9 |
|  |  | #63 settings-panel test preamble (axios, toast, locale mocks) (4-17) | `components/settings/SpeakerAttributeSettings.test.ts` (38-51) | `$testMocks/serviceMocks.ts` (exists); the repeated `vi.mock` list collapses with Vitest `__mocks__` modules (vitest.dev/guide/mocking) or per-file merges | FE-9 |
| `components/settings/InstancePrivacyCard.test.ts` | 1 | #74 privacy API mock (voiceprint consent, purge status) (15-25) | `components/privacy/FileVoiceprintConsent.test.ts` (11-21) | new `$testMocks/privacyMocks.ts` | FE-9 |
| `components/settings/IssueRow.svelte` | 1 | #64 text link-button CSS (`.link-button`: no fill, underline, focus ring) (120-142) | `components/settings/SpeakerDetectionProviderCard.svelte` (306-328) | `.text-btn` in `$styles/utilities.css` (exists). `.btn-link` in `$styles/form-elements.css` is a second home for the same pattern: FE-6 merges the two | FE-9 |
| `components/settings/LLMBudgetAdminCard.test.ts` | 1 | #77 LLM usage locale mock (2-15) | `components/settings/LLMUsagePanel.test.ts` (2-16) | `$testMocks/localeMocks.ts` (exists): `keyWithOptionsLocale()` already used; fold the rest of the preamble | FE-9 |
| `components/settings/LLMSettings.actions.test.ts` | 2 | #21 LLMSettings test preamble (toast, settings API mocks) (35-53) | `components/settings/LLMSettings.summaryToggles.test.ts` (27-46) | new `$testMocks/llmSettingsMocks.ts`; or fold the three LLMSettings test files into one | FE-9 |
|  |  | #46 LLMSettings test preamble (toast, settings API mocks) (21-35) | `components/settings/LLMSettings.statusRefresh.test.ts` (36-50) | new `$testMocks/llmSettingsMocks.ts`; or fold the three LLMSettings test files into one | FE-9 |
| `components/settings/LLMSettings.statusRefresh.test.ts` | 1 | #46 LLMSettings test preamble (toast, settings API mocks) (36-50) | `components/settings/LLMSettings.actions.test.ts` (21-35) | new `$testMocks/llmSettingsMocks.ts`; or fold the three LLMSettings test files into one | FE-9 |
| `components/settings/LLMSettings.summaryToggles.test.ts` | 1 | #21 LLMSettings test preamble (toast, settings API mocks) (27-46) | `components/settings/LLMSettings.actions.test.ts` (35-53) | new `$testMocks/llmSettingsMocks.ts`; or fold the three LLMSettings test files into one | FE-9 |
| `components/settings/LLMUsagePanel.test.ts` | 1 | #77 LLM usage locale mock (2-16) | `components/settings/LLMBudgetAdminCard.test.ts` (2-15) | `$testMocks/localeMocks.ts` (exists): `keyWithOptionsLocale()` already used; fold the rest of the preamble | FE-9 |
| `components/settings/LegalHoldsPanel.test.ts` | 1 | #29 legal-hold dialog test preamble (`AdminHoldsApi`, collections API mocks) (26-35) | `components/legal-hold/PlaceHoldDialog.test.ts` (16-25) | new `$testMocks/legalHoldMocks.ts` | FE-9 |
| `components/settings/LocalAuthSettings.svelte` | 1 | #78 locked form-field CSS (`.section :global(.form-field input:disabled)`) (421-439) | `components/settings/OIDCSettings.svelte` (646-664) | `$styles/settings-form-panels.css` (exists) | FE-9 |
| `components/settings/MediaMirrorSettings.svelte` | 2 | #41 `.button-row` CSS of settings forms (499-533) | `components/settings/BackupSettings.svelte` (722-756) | `$styles/settings-form-panels.css` (exists) | FE-9 |
|  |  | #80 `.fields-grid` CSS (473-487) | `components/settings/DirectorySyncSettings.svelte` (302-316) | `$styles/settings-form-panels.css` (exists) | FE-9 |
| `components/settings/MediaPrivateHostsCard.test.ts` | 2 | #71 settings-panel test preamble (axios, toast, locale mocks) (2-11) | `components/settings/TranscriptionDefaultsCard.test.ts` (2-11) | `$testMocks/serviceMocks.ts` (exists); the repeated `vi.mock` list collapses with Vitest `__mocks__` modules (vitest.dev/guide/mocking) or per-file merges | FE-9 |
|  |  | #72 settings-panel test preamble (axios, toast, locale mocks) (2-11) | `components/settings/YouTubePolicySettings.test.ts` (5-14) | `$testMocks/serviceMocks.ts` (exists); the repeated `vi.mock` list collapses with Vitest `__mocks__` modules (vitest.dev/guide/mocking) or per-file merges | FE-9 |
| `components/settings/OIDCSettings.svelte` | 3 | #20 superseded form-field CSS repeated twice in one file (612-619) | `components/settings/OIDCSettings.svelte` (626-634) | one selector list in `OIDCSettings.svelte` | FE-9 |
|  |  | #20 superseded form-field CSS repeated twice in one file (626-634) | `components/settings/OIDCSettings.svelte` (612-619) | one selector list in `OIDCSettings.svelte` | FE-9 |
|  |  | #78 locked form-field CSS (`.section :global(.form-field input:disabled)`) (646-664) | `components/settings/LocalAuthSettings.svelte` (421-439) | `$styles/settings-form-panels.css` (exists) | FE-9 |
| `components/settings/PKISettings.svelte` | 2 | #10 `.radio-label` / radio group CSS (281-313) | `components/settings/SessionSettings.svelte` (338-370) | `$styles/settings-form-panels.css` (exists) | FE-9 |
|  |  | #26 warning box CSS (`--color-warning-border` panel) (348-364) | `components/settings/ProxySettings.svelte` (275-291) | `.warning-note` in `$styles/utilities.css` (exists) | FE-9 |
| `components/settings/PromptSettings.svelte` | 2 | #50 prompt card markup repeated for custom and shared prompts (held file) (535-548) | `components/settings/PromptSettings.svelte` (637-651) | new part `components/settings/PromptCard.svelte` (FE-3, after the UX audit) | FE-3 |
|  |  | #50 prompt card markup repeated for custom and shared prompts (held file) (637-651) | `components/settings/PromptSettings.svelte` (535-548) | new part `components/settings/PromptCard.svelte` (FE-3, after the UX audit) | FE-3 |
| `components/settings/ProxySettings.svelte` | 1 | #26 warning box CSS (`--color-warning-border` panel) (275-291) | `components/settings/PKISettings.svelte` (348-364) | `.warning-note` in `$styles/utilities.css` (exists) | FE-9 |
| `components/settings/QuarantinePanel.cells.test.ts` | 1 | #36 settings-panel test preamble (axios, toast, locale mocks) (5-29) | `components/settings/QuarantinePanel.dates.test.ts` (3-27) | `$testMocks/serviceMocks.ts` (exists); the repeated `vi.mock` list collapses with Vitest `__mocks__` modules (vitest.dev/guide/mocking) or per-file merges | FE-9 |
| `components/settings/QuarantinePanel.dates.test.ts` | 1 | #36 settings-panel test preamble (axios, toast, locale mocks) (3-27) | `components/settings/QuarantinePanel.cells.test.ts` (5-29) | `$testMocks/serviceMocks.ts` (exists); the repeated `vi.mock` list collapses with Vitest `__mocks__` modules (vitest.dev/guide/mocking) or per-file merges | FE-9 |
| `components/settings/QuarantinePanel.test.ts` | 1 | #67 settings-panel test preamble (axios, toast, locale mocks) (1-14) | `components/settings/AuthMailDesignation.test.ts` (9-22) | `$testMocks/serviceMocks.ts` (exists); the repeated `vi.mock` list collapses with Vitest `__mocks__` modules (vitest.dev/guide/mocking) or per-file merges | FE-9 |
| `components/settings/RedactionPolicySettings.svelte` | 1 | #49 redaction settings section CSS (179-197) | `components/settings/ContentRedactionSettings.svelte` (361-382) | `$styles/settings-shared.css` (exists) | FE-9 |
| `components/settings/RetentionSettings.svelte` | 2 | #16 `.preview-table` CSS of the dry-run preview (649-676) | `components/settings/BackupSettings.svelte` (692-719) | `$styles/tables.css` (exists) | FE-9 |
|  |  | #84 `.preview-table` CSS of the dry-run preview (676-701) | `components/settings/BackupSettings.svelte` (719-744) | `$styles/tables.css` (exists) | FE-9 |
| `components/settings/SearchSettings.bootstrap.test.ts` | 2 | #91 SearchSettings test: `/search/models` axios router repeated (19-37) | `components/settings/SearchSettings.bootstrap.test.ts` (104-122) | local `routeAxios()` helper in each file, or `$testMocks/searchSettingsMocks.ts` | FE-9 |
|  |  | #91 SearchSettings test: `/search/models` axios router repeated (104-122) | `components/settings/SearchSettings.bootstrap.test.ts` (19-37) | local `routeAxios()` helper in each file, or `$testMocks/searchSettingsMocks.ts` | FE-9 |
| `components/settings/SearchSettings.reembed.test.ts` | 3 | #30 settings-panel test preamble (axios, toast, locale mocks) (2-20) | `components/settings/EngineSettings.dirty.test.ts` (2-18) | `$testMocks/serviceMocks.ts` (exists); the repeated `vi.mock` list collapses with Vitest `__mocks__` modules (vitest.dev/guide/mocking) or per-file merges | FE-9 |
|  |  | #40 SearchSettings test: `/search/models` axios router repeated (48-72) | `components/settings/SearchSettings.reembed.test.ts` (186-210) | local `routeAxios()` helper in each file, or `$testMocks/searchSettingsMocks.ts` | FE-9 |
|  |  | #40 SearchSettings test: `/search/models` axios router repeated (186-210) | `components/settings/SearchSettings.reembed.test.ts` (48-72) | local `routeAxios()` helper in each file, or `$testMocks/searchSettingsMocks.ts` | FE-9 |
| `components/settings/SearchSettings.statusUnavailable.test.ts` | 1 | #32 settings-panel test preamble (axios, toast, locale mocks) (2-17) | `components/settings/EngineSettings.dirty.test.ts` (2-17) | `$testMocks/serviceMocks.ts` (exists); the repeated `vi.mock` list collapses with Vitest `__mocks__` modules (vitest.dev/guide/mocking) or per-file merges | FE-9 |
| `components/settings/SessionSettings.svelte` | 1 | #10 `.radio-label` / radio group CSS (338-370) | `components/settings/PKISettings.svelte` (281-313) | `$styles/settings-form-panels.css` (exists) | FE-9 |
| `components/settings/SpeakerAttributeBulkPanel.test.ts` | 1 | #35 settings-panel test preamble (axios, toast, locale mocks) (2-17) | `components/settings/EngineSettings.dirty.test.ts` (2-17) | `$testMocks/serviceMocks.ts` (exists); the repeated `vi.mock` list collapses with Vitest `__mocks__` modules (vitest.dev/guide/mocking) or per-file merges | FE-9 |
| `components/settings/SpeakerAttributeSettings.test.ts` | 1 | #63 settings-panel test preamble (axios, toast, locale mocks) (38-51) | `components/settings/EngineSettings.dirty.test.ts` (4-17) | `$testMocks/serviceMocks.ts` (exists); the repeated `vi.mock` list collapses with Vitest `__mocks__` modules (vitest.dev/guide/mocking) or per-file merges | FE-9 |
| `components/settings/SpeakerDetectionProviderCard.svelte` | 1 | #64 text link-button CSS (`.link-button`: no fill, underline, focus ring) (306-328) | `components/settings/IssueRow.svelte` (120-142) | `.text-btn` in `$styles/utilities.css` (exists). `.btn-link` in `$styles/form-elements.css` is a second home for the same pattern: FE-6 merges the two | FE-9 |
| `components/settings/SpeakerDetectionSettings.locks.test.ts` | 4 | #6 speaker-detection settings test set-up (`SETTINGS`, system defaults, pipeline API mocks) (1-24) | `components/settings/SpeakerDetectionSettings.test.ts` (1-24) | new `$testMocks/transcriptionSettingsFixtures.ts` (SETTINGS, defaults, `beforeEach` loader); `*.locks.test.ts` folded into the main test file | FE-9 |
|  |  | #15 speaker-detection settings test set-up (`SETTINGS`, system defaults, pipeline API mocks) (56-88) | `components/settings/SpeakerDetectionSettings.test.ts` (59-88) | new `$testMocks/transcriptionSettingsFixtures.ts` (SETTINGS, defaults, `beforeEach` loader); `*.locks.test.ts` folded into the main test file | FE-9 |
|  |  | #53 speaker-detection settings test set-up (`SETTINGS`, system defaults, pipeline API mocks) (27-57) | `components/settings/TranscriptionAccuracySettings.locks.test.ts` (24-54) | new `$testMocks/transcriptionSettingsFixtures.ts` (SETTINGS, defaults, `beforeEach` loader); `*.locks.test.ts` folded into the main test file | FE-9 |
|  |  | #73 speaker-detection settings test set-up (`SETTINGS`, system defaults, pipeline API mocks) (65-83) | `components/settings/TranscriptionAccuracySettings.locks.test.ts` (54-72) | new `$testMocks/transcriptionSettingsFixtures.ts` (SETTINGS, defaults, `beforeEach` loader); `*.locks.test.ts` folded into the main test file | FE-9 |
| `components/settings/SpeakerDetectionSettings.pipeline.test.ts` | 1 | #7 speaker-detection settings test set-up (`SETTINGS`, system defaults, pipeline API mocks) (4-30) | `components/settings/SpeakerDetectionSettings.pyannoteKey.test.ts` (4-30) | new `$testMocks/transcriptionSettingsFixtures.ts` (SETTINGS, defaults, `beforeEach` loader); `*.locks.test.ts` folded into the main test file | FE-9 |
| `components/settings/SpeakerDetectionSettings.pyannoteKey.test.ts` | 1 | #7 speaker-detection settings test set-up (`SETTINGS`, system defaults, pipeline API mocks) (4-30) | `components/settings/SpeakerDetectionSettings.pipeline.test.ts` (4-30) | new `$testMocks/transcriptionSettingsFixtures.ts` (SETTINGS, defaults, `beforeEach` loader); `*.locks.test.ts` folded into the main test file | FE-9 |
| `components/settings/SpeakerDetectionSettings.test.ts` | 2 | #6 speaker-detection settings test set-up (`SETTINGS`, system defaults, pipeline API mocks) (1-24) | `components/settings/SpeakerDetectionSettings.locks.test.ts` (1-24) | new `$testMocks/transcriptionSettingsFixtures.ts` (SETTINGS, defaults, `beforeEach` loader); `*.locks.test.ts` folded into the main test file | FE-9 |
|  |  | #15 speaker-detection settings test set-up (`SETTINGS`, system defaults, pipeline API mocks) (59-88) | `components/settings/SpeakerDetectionSettings.locks.test.ts` (56-88) | new `$testMocks/transcriptionSettingsFixtures.ts` (SETTINGS, defaults, `beforeEach` loader); `*.locks.test.ts` folded into the main test file | FE-9 |
| `components/settings/TranscriptionAccuracySettings.locks.test.ts` | 6 | #11 transcription accuracy/language settings test set-up (`SETTINGS`, `getTranscriptionSettings` mocks) (1-25) | `components/settings/TranscriptionAccuracySettings.test.ts` (1-25) | new `$testMocks/transcriptionSettingsFixtures.ts` (same module as the speaker-detection set-up) | FE-9 |
|  |  | #23 transcription accuracy/language settings test set-up (`SETTINGS`, `getTranscriptionSettings` mocks) (4-24) | `components/settings/TranscriptionLanguageSettings.test.ts` (5-26) | new `$testMocks/transcriptionSettingsFixtures.ts` (same module as the speaker-detection set-up) | FE-9 |
|  |  | #27 transcription accuracy/language settings test set-up (`SETTINGS`, `getTranscriptionSettings` mocks) (53-75) | `components/settings/TranscriptionAccuracySettings.test.ts` (42-61) | new `$testMocks/transcriptionSettingsFixtures.ts` (same module as the speaker-detection set-up) | FE-9 |
|  |  | #47 transcription accuracy/language settings test set-up (`SETTINGS`, `getTranscriptionSettings` mocks) (55-77) | `components/settings/TranscriptionAccuracySettings.test.ts` (44-63) | new `$testMocks/transcriptionSettingsFixtures.ts` (same module as the speaker-detection set-up) | FE-9 |
|  |  | #53 speaker-detection settings test set-up (`SETTINGS`, system defaults, pipeline API mocks) (24-54) | `components/settings/SpeakerDetectionSettings.locks.test.ts` (27-57) | new `$testMocks/transcriptionSettingsFixtures.ts` (SETTINGS, defaults, `beforeEach` loader); `*.locks.test.ts` folded into the main test file | FE-9 |
|  |  | #73 speaker-detection settings test set-up (`SETTINGS`, system defaults, pipeline API mocks) (54-72) | `components/settings/SpeakerDetectionSettings.locks.test.ts` (65-83) | new `$testMocks/transcriptionSettingsFixtures.ts` (SETTINGS, defaults, `beforeEach` loader); `*.locks.test.ts` folded into the main test file | FE-9 |
| `components/settings/TranscriptionAccuracySettings.test.ts` | 4 | #11 transcription accuracy/language settings test set-up (`SETTINGS`, `getTranscriptionSettings` mocks) (1-25) | `components/settings/TranscriptionAccuracySettings.locks.test.ts` (1-25) | new `$testMocks/transcriptionSettingsFixtures.ts` (same module as the speaker-detection set-up) | FE-9 |
|  |  | #18 transcription accuracy/language settings test set-up (`SETTINGS`, `getTranscriptionSettings` mocks) (24-58) | `components/settings/TranscriptionLanguageSettings.test.ts` (26-60) | new `$testMocks/transcriptionSettingsFixtures.ts` (same module as the speaker-detection set-up) | FE-9 |
|  |  | #27 transcription accuracy/language settings test set-up (`SETTINGS`, `getTranscriptionSettings` mocks) (42-61) | `components/settings/TranscriptionAccuracySettings.locks.test.ts` (53-75) | new `$testMocks/transcriptionSettingsFixtures.ts` (same module as the speaker-detection set-up) | FE-9 |
|  |  | #47 transcription accuracy/language settings test set-up (`SETTINGS`, `getTranscriptionSettings` mocks) (44-63) | `components/settings/TranscriptionAccuracySettings.locks.test.ts` (55-77) | new `$testMocks/transcriptionSettingsFixtures.ts` (same module as the speaker-detection set-up) | FE-9 |
| `components/settings/TranscriptionDefaultsCard.test.ts` | 1 | #71 settings-panel test preamble (axios, toast, locale mocks) (2-11) | `components/settings/MediaPrivateHostsCard.test.ts` (2-11) | `$testMocks/serviceMocks.ts` (exists); the repeated `vi.mock` list collapses with Vitest `__mocks__` modules (vitest.dev/guide/mocking) or per-file merges | FE-9 |
| `components/settings/TranscriptionLanguageSettings.test.ts` | 2 | #18 transcription accuracy/language settings test set-up (`SETTINGS`, `getTranscriptionSettings` mocks) (26-60) | `components/settings/TranscriptionAccuracySettings.test.ts` (24-58) | new `$testMocks/transcriptionSettingsFixtures.ts` (same module as the speaker-detection set-up) | FE-9 |
|  |  | #23 transcription accuracy/language settings test set-up (`SETTINGS`, `getTranscriptionSettings` mocks) (5-26) | `components/settings/TranscriptionAccuracySettings.locks.test.ts` (4-24) | new `$testMocks/transcriptionSettingsFixtures.ts` (same module as the speaker-detection set-up) | FE-9 |
| `components/settings/YouTubePolicySettings.test.ts` | 1 | #72 settings-panel test preamble (axios, toast, locale mocks) (5-14) | `components/settings/MediaPrivateHostsCard.test.ts` (2-11) | `$testMocks/serviceMocks.ts` (exists); the repeated `vi.mock` list collapses with Vitest `__mocks__` modules (vitest.dev/guide/mocking) or per-file merges | FE-9 |
| `components/settings/asr/AsrTabs.enabled.test.ts` | 1 | #33 AsrTabs test preamble (1-15) | `components/settings/asr/AsrTabs.outcome.test.ts` (1-15) | `$testMocks/asrTabsFixtures.ts` (exists); fold `AsrTabs.*.test.ts` that share it | FE-9 |
| `components/settings/asr/AsrTabs.outcome.test.ts` | 1 | #33 AsrTabs test preamble (1-15) | `components/settings/asr/AsrTabs.enabled.test.ts` (1-15) | `$testMocks/asrTabsFixtures.ts` (exists); fold `AsrTabs.*.test.ts` that share it | FE-9 |
| `components/settings/watchSources/WatchSourceEmailLinksModal.test.ts` | 1 | #38 watch-source modal test preamble (`watchSourcesApi` mocks) (14-32) | `components/settings/watchSources/WatchSourceFilesModal.test.ts` (13-32) | new `$testMocks/watchSourceMocks.ts` | FE-9 |
| `components/settings/watchSources/WatchSourceFilesModal.test.ts` | 1 | #38 watch-source modal test preamble (`watchSourcesApi` mocks) (13-32) | `components/settings/watchSources/WatchSourceEmailLinksModal.test.ts` (14-32) | new `$testMocks/watchSourceMocks.ts` | FE-9 |
| `components/sharing/CurrentSharesList.test.ts` | 3 | #56 inline `$stores/locale` mock (`t.subscribe` returning the key) (17-29) | `components/groups/GroupMemberSearch.test.ts` (9-21) | `$testMocks/localeMocks.ts` (exists): `keyLocale()` | FE-9 |
|  |  | #69 inline `$stores/locale` mock (`t.subscribe` returning the key) (18-31) | `components/sharing/ShareCollectionModal.test.ts` (18-31) | `$testMocks/localeMocks.ts` (exists): `keyLocale()` | FE-9 |
|  |  | #70 `makeShare()` builder (39-63) | `components/sharing/ShareCollectionModal.test.ts` (41-65) | new `$testMocks/shareFixtures.ts` | FE-9 |
| `components/sharing/ShareCollectionModal.test.ts` | 3 | #69 inline `$stores/locale` mock (`t.subscribe` returning the key) (18-31) | `components/sharing/CurrentSharesList.test.ts` (18-31) | `$testMocks/localeMocks.ts` (exists): `keyLocale()` | FE-9 |
|  |  | #70 `makeShare()` builder (41-65) | `components/sharing/CurrentSharesList.test.ts` (39-63) | new `$testMocks/shareFixtures.ts` | FE-9 |
|  |  | #90 inline `$stores/locale` mock (`t.subscribe` returning the key) (18-29) | `components/groups/GroupMemberSearch.test.ts` (10-21) | `$testMocks/localeMocks.ts` (exists): `keyLocale()` | FE-9 |
| `components/sharing/ShareTargetSearch.svelte` | 1 | #13 user-search results dropdown CSS (196-228) | `components/groups/GroupMemberSearch.svelte` (213-245) | new shared rule in `$styles/settings-shared.css`, or one user-search part used by groups and sharing (compare markup first) | FE-9 |
| `components/speakers/ClusterMemberList.test.ts` | 1 | #52 inline `$stores/locale` mock (`t.subscribe` returning the key) (11-25) | `components/groups/GroupMemberSearch.test.ts` (9-23) | `$testMocks/localeMocks.ts` (exists): `keyLocale()` | FE-9 |
| `components/speakers/ClustersTab.svelte` | 1 | #8 pagination CSS (`.pagination`, page buttons) (407-440) | `components/speakers/InboxTab.svelte` (83-116) | `$components/ui/CursorPager.svelte` (exists): render the pager through it; compare behaviour first | FE-9 |
| `components/speakers/InboxTab.svelte` | 1 | #8 pagination CSS (`.pagination`, page buttons) (83-116) | `components/speakers/ClustersTab.svelte` (407-440) | `$components/ui/CursorPager.svelte` (exists): render the pager through it; compare behaviour first | FE-9 |
| `components/supportAccess/ApproveGrantModal.test.ts` | 1 | #65 inline `$stores/locale` mock (`t.subscribe` returning the key) (2-11) | `components/supportAccess/BreakGlassModal.test.ts` (6-15) | `$testMocks/localeMocks.ts` (exists): `keyLocale()` | FE-9 |
| `components/supportAccess/BreakGlassModal.test.ts` | 2 | #65 inline `$stores/locale` mock (`t.subscribe` returning the key) (6-15) | `components/supportAccess/ApproveGrantModal.test.ts` (2-11) | `$testMocks/localeMocks.ts` (exists): `keyLocale()` | FE-9 |
|  |  | #81 inline `$stores/locale` mock (`t.subscribe` returning the key) (5-14) | `lib/supportAccess/wsHandlers.test.ts` (8-17) | `$testMocks/localeMocks.ts` (exists): `keyLocale()` | FE-9 |
| `components/ui/ConnectionStatusBanner.test.ts` | 1 | #82 websocket test preamble (edition, axios, socket mocks) (13-25) | `stores/websocket.test.ts` (25-39) | `$testMocks/fakeWebSocket.ts` (exists) gains the module-mock factory | FE-9 |
| `components/users/PasswordResetModal.test.ts` | 1 | #83 user-admin test preamble (`mockAxios`, `setCurrentUser`) (7-18) | `components/UserManagementTable.test.ts` (14-25) | new `$testMocks/userAdminMocks.ts` (mock axios + `setCurrentUser`) | FE-9 |
| `lib/services/uploadService.test.ts` | 2 | #75 uploadService test: stall-watchdog case written twice (250-263) | `lib/services/uploadService.test.ts` (267-281) | `it.each` in `uploadService.test.ts` | FE-9 |
|  |  | #75 uploadService test: stall-watchdog case written twice (267-281) | `lib/services/uploadService.test.ts` (250-263) | `it.each` in `uploadService.test.ts` | FE-9 |
| `lib/supportAccess/wsHandlers.test.ts` | 1 | #81 inline `$stores/locale` mock (`t.subscribe` returning the key) (8-17) | `components/supportAccess/BreakGlassModal.test.ts` (5-14) | `$testMocks/localeMocks.ts` (exists): `keyLocale()` | FE-9 |
| `routes/accept-invite/+page.svelte` | 2 | #87 password show/hide toggle CSS (one side in held `routes/login`) (273-292) | `routes/login/+page.svelte` (1132-1151) | `$styles/auth.css` (exists); the login side waits for FE-5 | FE-9 |
|  |  | #92 password show/hide toggle CSS (one side in held `routes/login`) (273-290) | `routes/reset-password/+page.svelte` (148-165) | `$styles/auth.css` (exists); the login side waits for FE-5 | FE-9 |
| `routes/files/[id]/page.test.ts` | 5 | #54 file-page test: axios router repeated (303-319) | `routes/files/[id]/page.test.ts` (322-338) | local `routeAxios()` builder in `routes/files/[id]/page.test.ts` | FE-9 |
|  |  | #54 file-page test: axios router repeated (322-338) | `routes/files/[id]/page.test.ts` (303-319) | local `routeAxios()` builder in `routes/files/[id]/page.test.ts` | FE-9 |
|  |  | #61 file-page test: axios router repeated (305-319) | `routes/files/[id]/page.test.ts` (367-381) | local `routeAxios()` builder in `routes/files/[id]/page.test.ts` | FE-9 |
|  |  | #61 file-page test: axios router repeated (367-381) | `routes/files/[id]/page.test.ts` (305-319) | local `routeAxios()` builder in `routes/files/[id]/page.test.ts` | FE-9 |
|  |  | #85 mockAxios hoisted object (26-38) | `routes/search/page.test.ts` (15-26) | `$testMocks/serviceMocks.ts` (exists): a `hoistedAxios()` shape | FE-9 |
| `routes/login/+page.svelte` | 1 | #87 password show/hide toggle CSS (one side in held `routes/login`) (1132-1151) | `routes/accept-invite/+page.svelte` (273-292) | `$styles/auth.css` (exists); the login side waits for FE-5 | FE-5 |
| `routes/reset-password/+page.svelte` | 1 | #92 password show/hide toggle CSS (one side in held `routes/login`) (148-165) | `routes/accept-invite/+page.svelte` (273-290) | `$styles/auth.css` (exists); the login side waits for FE-5 | FE-9 |
| `routes/search/+page.svelte` | 1 | #51 `.back-to-gallery` link CSS (one side in a held file) (878-898) | `routes/speakers/+page.svelte` (420-440) | `$styles/utilities.css` (exists); the search side waits for FE-4 | FE-4 |
| `routes/search/collectionFilter.test.ts` | 2 | #60 search-page test preamble (axios, locale, goto, stubbed child components) (47-53) | `routes/search/page.test.ts` (52-58) | one `routes/search/page.test.ts` with a `describe` per concern; stub list in new `$testMocks/searchPageMocks.ts` | FE-9 |
|  |  | #68 search-page test preamble (axios, locale, goto, stubbed child components) (12-24) | `routes/search/page.test.ts` (16-28) | one `routes/search/page.test.ts` with a `describe` per concern; stub list in new `$testMocks/searchPageMocks.ts` | FE-9 |
| `routes/search/page.test.ts` | 5 | #3 search-page test preamble (axios, locale, goto, stubbed child components) (24-54) | `routes/search/sidebar-chips.test.ts` (17-47) | one `routes/search/page.test.ts` with a `describe` per concern; stub list in new `$testMocks/searchPageMocks.ts` | FE-9 |
|  |  | #57 search-page test preamble (axios, locale, goto, stubbed child components) (54-63) | `routes/search/sidebar-chips.test.ts` (46-55) | one `routes/search/page.test.ts` with a `describe` per concern; stub list in new `$testMocks/searchPageMocks.ts` | FE-9 |
|  |  | #60 search-page test preamble (axios, locale, goto, stubbed child components) (52-58) | `routes/search/collectionFilter.test.ts` (47-53) | one `routes/search/page.test.ts` with a `describe` per concern; stub list in new `$testMocks/searchPageMocks.ts` | FE-9 |
|  |  | #68 search-page test preamble (axios, locale, goto, stubbed child components) (16-28) | `routes/search/collectionFilter.test.ts` (12-24) | one `routes/search/page.test.ts` with a `describe` per concern; stub list in new `$testMocks/searchPageMocks.ts` | FE-9 |
|  |  | #85 mockAxios hoisted object (15-26) | `routes/files/[id]/page.test.ts` (26-38) | `$testMocks/serviceMocks.ts` (exists): a `hoistedAxios()` shape | FE-9 |
| `routes/search/sidebar-chips.test.ts` | 2 | #3 search-page test preamble (axios, locale, goto, stubbed child components) (17-47) | `routes/search/page.test.ts` (24-54) | one `routes/search/page.test.ts` with a `describe` per concern; stub list in new `$testMocks/searchPageMocks.ts` | FE-9 |
|  |  | #57 search-page test preamble (axios, locale, goto, stubbed child components) (46-55) | `routes/search/page.test.ts` (54-63) | one `routes/search/page.test.ts` with a `describe` per concern; stub list in new `$testMocks/searchPageMocks.ts` | FE-9 |
| `routes/speakers/+page.svelte` | 1 | #51 `.back-to-gallery` link CSS (one side in a held file) (420-440) | `routes/search/+page.svelte` (878-898) | `$styles/utilities.css` (exists); the search side waits for FE-4 | FE-9 |
| `stores/auth.accountLifecycle.test.ts` | 3 | #55 auth store test preamble (axios, locale, clearUserState mocks) (7-23) | `stores/auth.bannerAcknowledgment.test.ts` (11-27) | `$testMocks/authMocks.ts` (exists); fold the `auth.*.test.ts` files that share the preamble | FE-9 |
|  |  | #66 auth store test preamble (axios, locale, clearUserState mocks) (7-20) | `stores/auth.mfaEnrollment.test.ts` (1-14) | `$testMocks/authMocks.ts` (exists); fold the `auth.*.test.ts` files that share the preamble | FE-9 |
|  |  | #76 auth store test preamble (axios, locale, clearUserState mocks) (7-17) | `stores/auth.loginAsDemo.test.ts` (6-16) | `$testMocks/authMocks.ts` (exists); fold the `auth.*.test.ts` files that share the preamble | FE-9 |
| `stores/auth.authMethods.test.ts` | 1 | #86 auth store test preamble (axios, locale, clearUserState mocks) (1-10) | `stores/auth.sessionCookieRejected.test.ts` (15-24) | `$testMocks/authMocks.ts` (exists); fold the `auth.*.test.ts` files that share the preamble | FE-9 |
| `stores/auth.bannerAcknowledgment.test.ts` | 1 | #55 auth store test preamble (axios, locale, clearUserState mocks) (11-27) | `stores/auth.accountLifecycle.test.ts` (7-23) | `$testMocks/authMocks.ts` (exists); fold the `auth.*.test.ts` files that share the preamble | FE-9 |
| `stores/auth.loginAsDemo.test.ts` | 3 | #48 auth store test preamble (axios, locale, clearUserState mocks) (6-22) | `stores/auth.sessionProbe.test.ts` (7-21) | `$testMocks/authMocks.ts` (exists); fold the `auth.*.test.ts` files that share the preamble | FE-9 |
|  |  | #62 auth store test preamble (axios, locale, clearUserState mocks) (7-22) | `stores/auth.sessionCookieRejected.test.ts` (15-30) | `$testMocks/authMocks.ts` (exists); fold the `auth.*.test.ts` files that share the preamble | FE-9 |
|  |  | #76 auth store test preamble (axios, locale, clearUserState mocks) (6-16) | `stores/auth.accountLifecycle.test.ts` (7-17) | `$testMocks/authMocks.ts` (exists); fold the `auth.*.test.ts` files that share the preamble | FE-9 |
| `stores/auth.mfaEnrollment.test.ts` | 1 | #66 auth store test preamble (axios, locale, clearUserState mocks) (1-14) | `stores/auth.accountLifecycle.test.ts` (7-20) | `$testMocks/authMocks.ts` (exists); fold the `auth.*.test.ts` files that share the preamble | FE-9 |
| `stores/auth.sessionCookieRejected.test.ts` | 2 | #62 auth store test preamble (axios, locale, clearUserState mocks) (15-30) | `stores/auth.loginAsDemo.test.ts` (7-22) | `$testMocks/authMocks.ts` (exists); fold the `auth.*.test.ts` files that share the preamble | FE-9 |
|  |  | #86 auth store test preamble (axios, locale, clearUserState mocks) (15-24) | `stores/auth.authMethods.test.ts` (1-10) | `$testMocks/authMocks.ts` (exists); fold the `auth.*.test.ts` files that share the preamble | FE-9 |
| `stores/auth.sessionProbe.test.ts` | 1 | #48 auth store test preamble (axios, locale, clearUserState mocks) (7-21) | `stores/auth.loginAsDemo.test.ts` (6-22) | `$testMocks/authMocks.ts` (exists); fold the `auth.*.test.ts` files that share the preamble | FE-9 |
| `stores/websocket.notificationActions.test.ts` | 1 | #25 websocket test preamble (edition, axios, socket mocks) (8-24) | `stores/websocket.retention.test.ts` (10-26) | `$testMocks/fakeWebSocket.ts` (exists) gains the module-mock factory | FE-9 |
| `stores/websocket.retention.test.ts` | 1 | #25 websocket test preamble (edition, axios, socket mocks) (10-26) | `stores/websocket.notificationActions.test.ts` (8-24) | `$testMocks/fakeWebSocket.ts` (exists) gains the module-mock factory | FE-9 |
| `stores/websocket.test.ts` | 1 | #82 websocket test preamble (edition, axios, socket mocks) (25-39) | `components/ui/ConnectionStatusBanner.test.ts` (13-25) | `$testMocks/fakeWebSocket.ts` (exists) gains the module-mock factory | FE-9 |

## 5. The axe allowlist

Static reading; no stack was started. The wave run of `test_a11y.py` prints each violation's
`target`, and FE-7 confirms these nodes from it before fixing.

| Allowlist entries | Component file | Node that fails | Held | Fix changes layout | Owner |
|---|---|---|---|---|---|
| `gallery::{light,dark}::aria-input-field-name::2` | `components/FilterSidebar.svelte` (the duration `RangeSlider` from `svelte-range-slider-pips`) | The slider's two handles: `<span role="slider" class="rangeHandle" aria-label={ariaLabels[index]}>` (library `RangeSlider.svelte`). `FilterSidebar` passes no `ariaLabels`, so both handles have no name: 2 nodes | Yes | No: add `ariaLabels={[$t(...min), $t(...max)]}`, two new keys in 12 locales | FE-4 (held); FE-7 if the hold is lifted for a label-only change |
| `search::{light,dark}::aria-input-field-name::2` | Same: `routes/search/+page.svelte` renders `FilterSidebar` | Same two handles | Yes | No | FE-4 |
| `settings-modal::{light,dark}::aria-input-field-name::2` | Same: the modal capture includes the gallery page under it (the allowlist's own note) | Same two handles | Yes | No | FE-4 |
| `upload::{light,dark}::aria-input-field-name::2` | Same: the upload modal opens over the gallery | Same two handles | Yes | No | FE-4 |
| `search::light::color-contrast::1` | Not derivable statically: a contrast failure depends on rendered colours. The allowlist reason points at `styles/theme.css` | The axe `target` of the wave run names it | Unknown until the target is known | A token value changes a colour (screen to look at) | FE-7 |
| `file-detail::{light,dark}::nested-interactive::1` | `components/transcript/TranscriptSegmentList.svelte`, the `.segment-content` `<button>` | It wraps `SegmentSpeakerDropdown`, whose root is `<button class="speaker-trigger">` (`components/SegmentSpeakerDropdown.svelte`): a button inside a button, one per rendered segment with a speaker; the fixture recording shows 1 | No | The row stays where it is if `.segment-content` becomes a non-interactive container and the seek action moves to the time element; keyboard order changes (screen to look at) | FE-7 |

The repo's own `nestedInteractive.convention.test.ts` does not catch this pattern because the
inner button comes from a child component. Other static candidates checked and cleared:
`components/gallery/VirtualList.svelte` wraps `HiddenBadge` in a link but passes
`showUnhide={false}`; `components/speakers/ProfilesTab.svelte` puts a `display:none` file input
inside a `role="button"` (not focusable).

Found on the way: `components/speakers/ProfilesTab.svelte` sets
`alt={profile.name || 'Speaker avatar'}`, English text outside the 12 locales. Owner FE-7.

## 6. Style literals: the token equal in both themes

128 findings in 118 declarations (the guard counts some declarations more than once). "Equal"
means the same value in `:root` and in `[data-theme='dark']`; a px literal is never equal to a
rem token (they differ when the user changes the root font size). Per FE-6 step 2 a literal with
no equal token is not snapped to the nearest one and gets no new token: it goes to the UX audit.

| Outcome | Findings |
|---|---|
| An equal token exists | 12: `SelectiveReprocessModal.svelte` 4 (`--space-3`, `--space-4`), `chat/ChatSources.svelte` 2 (`--space-3`), `search/SearchResultCard.svelte` 1 (`--space-2-5`), `settings/PipelineOverview.svelte` 2 (`--space-5`, `--space-3`), `routes/+layout.svelte` 2 (drop the redundant `--erasure-banner-height` fallback), `settings/transcription/formControls.css` 1 (`--text-on-solid`) |
| Physical property: a logical property, not a token | 5 (a sixth sits in held `PromptSettings.svelte`) |
| Guard false positive | 2 (`styles/range-slider.css`, see below) |
| In a held file | 14 in 5 files (8 baseline entries: `Navbar`, `PromptSettings`, `SpeakerEditorPanel`, `routes/login`, `routes/files/[id]`) |
| No equal token: UX audit | 95, among them every font size (36: no literal equals a `--font-size-*` value), every shadow (25), both `font-weight` literals (the scale stops at 600 on purpose), and the reduced-motion `transition-duration: 0.001ms` in `styles/animations.css` (a deliberate override; it needs a reasoned exemption, not a token) |

Near-duplicates the UX audit can turn into one token each: the dark skeleton gradient
`rgba(255, 255, 255, 0.06) 25%, 0.1 50%, 0.06 75%` is written identically in
`settings/SettingsModalShell.svelte` and `ui/SkeletonLoader.svelte`; the sticky-edge shadow
`0 6px 8px -6px color-mix(in srgb, var(--text-color) 35%|40%, transparent)` in
`settings/SettingsSearch.svelte` and `ui/Tabs.svelte`; the `0.05rem` badge padding in six
components.

**Guard finding (outside FE-1's files): `scripts/guards/check_style_literals.py`.** `count_decl`
exempts custom properties in `:root` and `[data-theme='dark']` blocks of `frontend/src/styles/`
files by comparing `decl.selector` with `_TOKEN_BLOCK_SELECTORS`, but the selector it receives has
been through `_blank_strings_and_urls`, which turns `[data-theme='dark']` into `[data-theme='']`.
The `:root` exemption works; the dark one never matches. Evidence: the two `colour` findings in
`styles/range-slider.css` are `--slider-thumb-shadow` and `--slider-thumb-shadow-hover` inside
`[data-theme='dark']`, while their `:root` twins are not counted. Fix: compare the selector
before blanking (or add the blanked form and test both themes), with a failing test first; then
`--tighten` drops the `colour::frontend/src/styles/range-slider.css` entry. Owner: a fix lane the
coordinator names (the guard file has no owner in plan 15).

**Guard blind spot:** length categories skip any declaration that wraps a `var()` in `calc()`.
Replacing one of several literals inside a `calc()` with a token hides the others from the guard
(rows marked "same `calc()` caveat" below). FE-6 replaces all literals of such a declaration in one
change, or the guard counts literals inside a `calc()` that also holds a `var()`.

| # | Category | File | Selector | Declaration | Findings | Token equal in both themes | Owner |
|---|---|---|---|---|---|---|---|
| 1 | font-size | `components/CollectionsPanel.svelte` | `.panel-header h3` | `font-size: 18px` | 1 | none | UX audit (#125), then FE-6 |
| 2 | font-size | `components/CollectionsPanel.svelte` | `.btn-create` | `font-size: 0.95rem` | 1 | none | UX audit (#125), then FE-6 |
| 3 | font-size | `components/CollectionsPanel.svelte` | `.icon` | `font-size: 18px` | 1 | none | UX audit (#125), then FE-6 |
| 4 | spacing | `components/CollectionsPanel.svelte` | `.search-input` | `padding: var(--space-2) var(--space-8) var(--space-2) 2.25rem` | 1 | none | UX audit (#125), then FE-6 |
| 5 | colour | `components/FileDetailSkeleton.svelte` | `.shimmer::after` | `background: linear-gradient( 90deg, transparent 0%, rgba(255, 255, 255, 0.35) 50%, transparent 100% )` | 1 | none | UX audit (#125), then FE-6 |
| 6 | colour | `components/FileDetailSkeleton.svelte` | `:global([data-theme='']) .shimmer::after` | `background: linear-gradient( 90deg, transparent 0%, rgba(255, 255, 255, 0.06) 50%, transparent 100% )` | 1 | none | UX audit (#125), then FE-6 |
| 7 | font-size | `components/FileHeader.svelte` | `.file-title h1` | `font-size: 28px` | 1 | none | UX audit (#125), then FE-6 |
| 8 | spacing | `components/FileHeader.svelte` | `.summary-text.truncated` | `padding-inline-end: 5rem` | 1 | none | UX audit (#125), then FE-6 |
| 9 | font-size | `components/FileHeader.svelte` | `.title-input` | `font-size: 28px` | 1 | none | UX audit (#125), then FE-6 |
| 10 | font-size | `components/FileHeader.svelte` | `.expand-link` | `font-size: 0.9em` | 1 | none | UX audit (#125), then FE-6 |
| 11 | font-weight | `components/LoginBanner.svelte` | `.classification-header, .classification-footer` | `font-weight: bold` | 1 | none | UX audit (#125), then FE-6 |
| 12 | font-weight | `components/LoginBanner.svelte` | `.btn-acknowledge` | `font-weight: bold` | 1 | none | UX audit (#125), then FE-6 |
| 13 | font-size | `components/Navbar.svelte` | `.nav-link` | `font-size: 0.9rem` | 1 | none | FE-4 |
| 14 | font-size | `components/Navbar.svelte` | `.notification-badge` | `font-size: 0.7rem` | 1 | none | FE-4 |
| 15 | shadow | `components/Navbar.svelte` | `.recording-indicator.recording-standby:hover` | `box-shadow: 0 4px 8px rgba(var(--success-color-rgb), 0.3)` | 1 | none | FE-4 |
| 16 | shadow | `components/Navbar.svelte` | `0%, 100%` | `box-shadow: 0 0 0 0 rgba(var(--error-color-rgb), 0.7)` | 1 | none | FE-4 |
| 17 | shadow | `components/Navbar.svelte` | `50%` | `box-shadow: 0 0 0 8px rgba(var(--error-color-rgb), 0)` | 1 | none | FE-4 |
| 18 | font-size | `components/Navbar.svelte` | `.recording-status` | `font-size: 0.9rem` | 1 | none | FE-4 |
| 19 | spacing | `components/ProvenanceField.svelte` | `.source-badge` | `padding: 0.05rem var(--space-1-5)` | 1 | none | UX audit (#125), then FE-6 |
| 20 | shadow | `components/SegmentSpeakerDropdown.svelte` | `.segment-speaker.search-match` | `box-shadow: 0 0 0 2px var(--highlight-search-ring)` | 1 | none | UX audit (#125), then FE-6 |
| 21 | shadow | `components/SegmentSpeakerDropdown.svelte` | `.segment-speaker.current-match` | `box-shadow: 0 0 0 2px var(--highlight-current-ring)` | 1 | none | UX audit (#125), then FE-6 |
| 22 | spacing | `components/SelectiveReprocessModal.svelte` | (a `style=` attribute) | `margin-bottom: 0.75rem` | 1 | `--space-3` (inline `style=` attribute) | FE-6 |
| 23 | spacing | `components/SelectiveReprocessModal.svelte` | (a `style=` attribute) | `margin-bottom: 1rem` | 1 | `--space-4` (inline `style=` attribute) | FE-6 |
| 24 | spacing | `components/SelectiveReprocessModal.svelte` | (a `style=` attribute) | `margin-bottom: 1rem` | 1 | `--space-4` (inline `style=` attribute) | FE-6 |
| 25 | spacing | `components/SelectiveReprocessModal.svelte` | (a `style=` attribute) | `margin-bottom: 0.75rem` | 1 | `--space-3` (inline `style=` attribute) | FE-6 |
| 26 | spacing | `components/SummaryDisplay.svelte` | `.action-item-priority` | `padding: 0.05rem var(--space-1-5)` | 1 | none | UX audit (#125), then FE-6 |
| 27 | font-size | `components/SummaryModal.svelte` | `.error-icon` | `font-size: 2rem` | 1 | none | UX audit (#125), then FE-6 |
| 28 | font-size | `components/chat/ChatComposer.svelte` | `textarea` | `font-size: 0.95rem` | 1 | none | UX audit (#125), then FE-6 |
| 29 | font-size | `components/chat/ChatControlsPanel.svelte` | `.panel-header h2` | `font-size: 0.95rem` | 1 | none | UX audit (#125), then FE-6 |
| 30 | font-size | `components/chat/ChatControlsPanel.svelte` | `.close-btn` | `font-size: 1.3rem` | 1 | none | UX audit (#125), then FE-6 |
| 31 | font-size | `components/chat/ChatMarkdown.svelte` | `.chat-markdown :global(code)` | `font-size: 0.875em` | 1 | none | UX audit (#125), then FE-6 |
| 32 | font-size | `components/chat/ChatMarkdown.svelte` | `.chat-markdown :global(math)` | `font-size: 1.05em` | 1 | none | UX audit (#125), then FE-6 |
| 33 | spacing | `components/chat/ChatSources.svelte` | `.source-kind` | `padding: 0.05rem var(--space-1-5)` | 1 | none | UX audit (#125), then FE-6 |
| 34 | spacing | `components/chat/ChatSources.svelte` | `.snippet-toggle` | `margin-inline: calc(0.75rem + 0.6rem + 1.6rem) 0.75rem` | 4 | 0.75rem twice: `--space-3`; 0.6rem and 1.6rem: none. Replace all four together: the guard skips any `calc()` holding a `var()`, so a partial swap hides the rest | FE-6, rest UX audit |
| 35 | spacing | `components/chat/ChatTraceNode.svelte` | `.trace-badge` | `padding: 0.02rem var(--space-1)` | 1 | none | UX audit (#125), then FE-6 |
| 36 | spacing | `components/chat/ChatTracePanel.svelte` | `.trace-beta` | `padding: 0.05rem var(--space-1-5)` | 1 | none | UX audit (#125), then FE-6 |
| 37 | spacing | `components/chat/ChatTracePanel.svelte` | `.trace-live` | `padding: 0.05rem var(--space-1-5)` | 1 | none | UX audit (#125), then FE-6 |
| 38 | font-size | `components/fileDetail/DocumentExportOptionsModal.svelte` | `.export-field` | `font-size: 0.95rem` | 1 | none | UX audit (#125), then FE-6 |
| 39 | font-size | `components/fileDetail/ExportOptionsModal.svelte` | `.modal-message` | `font-size: 0.95rem` | 1 | none | UX audit (#125), then FE-6 |
| 40 | font-size | `components/fileDetail/ExportOptionsModal.svelte` | `.export-option-label` | `font-size: 0.95rem` | 1 | none | UX audit (#125), then FE-6 |
| 41 | font-size | `components/fileDetail/SpeakerProfileConfirmModal.svelte` | `.modal-message` | `font-size: 0.95rem` | 1 | none | UX audit (#125), then FE-6 |
| 42 | shadow | `components/gallery/GalleryHeader.svelte` | `.gallery-toolbar` | `box-shadow: 0 -20px 0 0 var(--background-color)` | 1 | none | UX audit (#125), then FE-6 |
| 43 | spacing | `components/gallery/GalleryViewToggle.svelte` | `.view-toggle` | `padding: 0.1875rem` | 1 | none | UX audit (#125), then FE-6 |
| 44 | spacing | `components/gallery/GalleryViewToggle.svelte` | `.view-toggle` | `padding: 0.15rem` | 1 | none | UX audit (#125), then FE-6 |
| 45 | shadow | `components/gallery/VirtualGrid.svelte` | `0%` | `box-shadow: 0 0 15px rgba(var(--info-color-rgb), 0.4)` | 1 | none | UX audit (#125), then FE-6 |
| 46 | shadow | `components/gallery/VirtualGrid.svelte` | `.file-card.selected` | `box-shadow: 0 4px 12px rgba(var(--info-color-rgb), 0.15)` | 1 | none | UX audit (#125), then FE-6 |
| 47 | spacing | `components/groups/GroupsOverview.svelte` | `.search-input` | `padding: var(--space-2) var(--space-8) var(--space-2) 2.25rem` | 1 | none | UX audit (#125), then FE-6 |
| 48 | font-size | `components/legal/LegalProse.svelte` | `.legal-prose :global(code)` | `font-size: 0.9em` | 1 | none | UX audit (#125), then FE-6 |
| 49 | font-size | `components/navbar/UserDropdown.svelte` | `.dropdown-menu :global(.dropdown-item)` | `font-size: 0.9rem` | 1 | none | UX audit (#125), then FE-6 |
| 50 | font-size | `components/navbar/UserDropdown.svelte` | `.dropdown-item` | `font-size: 0.95rem` | 1 | none | UX audit (#125), then FE-6 |
| 51 | spacing | `components/search/SearchResultCard.svelte` | `.result-actions` | `padding-inline-start: calc(28px + 0.625rem)` | 2 | 0.625rem: `--space-2-5`; 28px: none (same `calc()` caveat) | FE-6, rest UX audit |
| 52 | shadow | `components/search/SearchResultInfoCard.svelte` | `.info-card.panel.pinned` | `box-shadow: 0 0 0 1px var(--primary-color)` | 1 | none | UX audit (#125), then FE-6 |
| 53 | spacing | `components/search/SearchResultInfoCard.svelte` | `.chip` | `padding: 0.0625rem var(--space-2)` | 1 | none | UX audit (#125), then FE-6 |
| 54 | shadow | `components/search/SearchResultsBody.svelte` | `from` | `box-shadow: 0 0 0 6px rgba(var(--primary-color-rgb), 0.35)` | 1 | none | UX audit (#125), then FE-6 |
| 55 | shadow | `components/search/SearchResultsBody.svelte` | `to` | `box-shadow: 0 0 0 0 rgba(var(--primary-color-rgb), 0)` | 1 | none | UX audit (#125), then FE-6 |
| 56 | font-size | `components/settings/EmailConfigModal.svelte` | `.modal-title` | `font-size: 1.1rem` | 1 | none | UX audit (#125), then FE-6 |
| 57 | shadow | `components/settings/PasswordPolicySettings.svelte` | `.tier-card.selected` | `box-shadow: 0 0 0 2px var(--color-primary-alpha)` | 1 | none | UX audit (#125), then FE-6 |
| 58 | spacing | `components/settings/PipelineOverview.svelte` | `.connector` | `margin-inline-start: calc(1px + 1.25rem + 0.75rem - 12px)` | 3 | 1.25rem: `--space-5`; 0.75rem: `--space-3`; 12px: none (a px length is not equal to a rem token under a changed root size; same `calc()` caveat) | FE-6, rest UX audit |
| 59 | fallback | `components/settings/PromptSettings.svelte` | `.info-tooltip[data-tooltip]:hover::after` | `left: var(--tooltip-left, 50%)` | 1 | none | FE-3 |
| 60 | physical | `components/settings/PromptSettings.svelte` | `.info-tooltip[data-tooltip]:hover::after` | `left: var(--tooltip-left, 50%)` | 1 | n/a, not a token: logical property `inset-inline-start` (the JS that sets `--tooltip-left` must then measure from the inline start) | FE-3 |
| 61 | fallback | `components/settings/PromptSettings.svelte` | `.info-tooltip[data-tooltip]:hover::after` | `top: var(--tooltip-top, 50%)` | 1 | none | FE-3 |
| 62 | physical | `components/settings/RetentionSettings.svelte` | `.confirm-check-label input[type='']:checked::after` | `left: 3px` | 1 | n/a, not a token: logical property `inset-inline-start: 3px` | FE-6 |
| 63 | font-size | `components/settings/SettingsModalFrame.svelte` | `.settings-header-title` | `font-size: 1.1rem` | 1 | none | UX audit (#125), then FE-6 |
| 64 | colour | `components/settings/SettingsModalShell.svelte` | `:global([data-theme='']) .search-skeleton, :global([data-theme='']) .h` | `background: linear-gradient( 90deg, rgba(255, 255, 255, 0.06) 25%, rgba(255, 255, 255, 0.1) 50%, rgba(255, 255, 255, 0.06) 75% )` | 3 | none | UX audit (#125), then FE-6 |
| 65 | shadow | `components/settings/SettingsSearch.svelte` | `.raised .search-field` | `box-shadow: 0 6px 8px -6px color-mix(in srgb, var(--text-color) 35%, transparent)` | 1 | none | UX audit (#125), then FE-6 |
| 66 | font-size | `components/settings/WatchSourceModal.svelte` | `.modal-title` | `font-size: 1.1rem` | 1 | none | UX audit (#125), then FE-6 |
| 67 | colour | `components/settings/transcription/formControls.css` | `.tx-form .toggle-switch::after` | `background-color: white` | 1 | `--text-on-solid` (`#ffffff` in `:root`, no dark override: equal in both themes) | FE-6 |
| 68 | colour | `components/supportAccess/StatusChip.svelte` | `.warning` | `color: #92400e` | 1 | none | UX audit (#125), then FE-6 |
| 69 | font-size | `components/transcript/SpeakerEditorPanel.svelte` | `.save-speakers-button` | `font-size: 0.95rem` | 1 | none | FE-5 |
| 70 | physical | `components/ui/BaseModal.svelte` | `.modal-backdrop` | `left: 0` | 1 | n/a, not a token: logical property `inset-inline-start: 0` (or `inset: 0` with the other sides) | FE-6 |
| 71 | fallback | `components/ui/BaseModal.svelte` | `.modal-backdrop` | `z-index: max(var(--z-modal), var(--modal-instance-z-index, var(--z-modal))) !important` | 1 | none | UX audit (#125), then FE-6 |
| 72 | font-size | `components/ui/BaseModal.svelte` | `.modal-header h2` | `font-size: 1.1rem` | 1 | none | UX audit (#125), then FE-6 |
| 73 | fallback | `components/ui/CardGridSkeleton.svelte` | `.card-grid-skeleton` | `grid-template-columns: repeat(auto-fill, minmax(var(--min-card-width, 220px), 1fr))` | 1 | none | UX audit (#125), then FE-6 |
| 74 | colour | `components/ui/CardGridSkeleton.svelte` | `.skel-thumb-icon` | `color: rgba(100, 116, 139, 0.35)` | 1 | none | UX audit (#125), then FE-6 |
| 75 | colour | `components/ui/CardGridSkeleton.svelte` | `:global([data-theme='']) .skel-thumb-icon` | `color: rgba(148, 163, 184, 0.35)` | 1 | none | UX audit (#125), then FE-6 |
| 76 | spacing | `components/ui/DateRangePicker.svelte` | `.date-trigger-btn` | `padding-inline-end: 2.25rem` | 1 | none | UX audit (#125), then FE-6 |
| 77 | font-size | `components/ui/EmptyState.svelte` | `.empty-icon` | `font-size: 2.5rem` | 1 | none | UX audit (#125), then FE-6 |
| 78 | colour | `components/ui/SkeletonLoader.svelte` | `:global([data-theme='']) .skeleton-line` | `background: linear-gradient( 90deg, rgba(255, 255, 255, 0.06) 25%, rgba(255, 255, 255, 0.1) 50%, rgba(255, 255, 255, 0.06) 75% )` | 3 | none | UX audit (#125), then FE-6 |
| 79 | physical | `components/ui/Spinner.svelte` | `.spinner:not(.custom-color)` | `border-right-color: var(--primary-color)` | 1 | n/a, not a token: logical property `border-inline-end-color` | FE-6 |
| 80 | shadow | `components/ui/Stepper.svelte` | `.stepper-step[data-state=''] .stepper-dot` | `box-shadow: 0 0 0 4px rgba(var(--primary-color-rgb), 0.2)` | 1 | none | UX audit (#125), then FE-6 |
| 81 | shadow | `components/ui/Tabs.svelte` | `.tabs` | `box-shadow: inset 0 -1px 0 var(--border-color)` | 1 | none | UX audit (#125), then FE-6 |
| 82 | fallback | `components/ui/Tabs.svelte` | `.tabs.sticky` | `top: calc(-1 * var(--tabs-sticky-inset, 0px))` | 1 | none | UX audit (#125), then FE-6 |
| 83 | shadow | `components/ui/Tabs.svelte` | `.tabs.sticky.stuck` | `box-shadow: inset 0 -1px 0 var(--border-color), 0 6px 8px -6px color-mix(in srgb, var(--text-color) 40%, transparent)` | 1 | none | UX audit (#125), then FE-6 |
| 84 | shadow | `components/ui/Tabs.svelte` | `.tab-attention` | `box-shadow: 0 0 0 2px var(--surface-color)` | 1 | none | UX audit (#125), then FE-6 |
| 85 | colour | `components/ui/skeleton-shimmer.css` | `.shimmer` | `background: rgba(100, 116, 139, 0.14)` | 1 | none | UX audit (#125), then FE-6 |
| 86 | colour | `components/ui/skeleton-shimmer.css` | `.shimmer::after` | `background: linear-gradient( 90deg, transparent 0%, rgba(255, 255, 255, 0.85) 50%, transparent 100% )` | 1 | none | UX audit (#125), then FE-6 |
| 87 | colour | `components/ui/skeleton-shimmer.css` | `[data-theme=''] .shimmer` | `background: rgba(148, 163, 184, 0.12)` | 1 | none | UX audit (#125), then FE-6 |
| 88 | colour | `components/ui/skeleton-shimmer.css` | `[data-theme=''] .shimmer::after` | `background: linear-gradient( 90deg, transparent 0%, rgba(255, 255, 255, 0.14) 50%, transparent 100% )` | 1 | none | UX audit (#125), then FE-6 |
| 89 | colour | `components/ui/skeleton-shimmer.css` | `.shimmer` | `background: rgba(100, 116, 139, 0.16)` | 1 | none | UX audit (#125), then FE-6 |
| 90 | colour | `components/ui/skeleton-shimmer.css` | `[data-theme=''] .shimmer` | `background: rgba(148, 163, 184, 0.14)` | 1 | none | UX audit (#125), then FE-6 |
| 91 | font-size | `components/upload/MediaFilePanel.svelte` | `.or-text` | `font-size: 0.85em` | 1 | none | UX audit (#125), then FE-6 |
| 92 | font-size | `components/upload/MediaFilePanel.svelte` | `.multi-file-hint` | `font-size: 0.8em` | 1 | none | UX audit (#125), then FE-6 |
| 93 | colour | `components/upload/MediaUrlPanel.svelte` | `.url-label svg` | `color: #ff0000` | 1 | none | UX audit (#125), then FE-6 |
| 94 | font-weight | `lib/components/ClassificationBanner.svelte` | `.classification-banner` | `font-weight: 700` | 1 | none | UX audit (#125), then FE-6 |
| 95 | physical | `lib/components/ClassificationBanner.svelte` | `.classification-banner` | `left: 0` | 1 | n/a, not a token: logical property `inset-inline-start: 0` (or `inset: 0` with the other sides) | FE-6 |
| 96 | physical | `lib/components/ClassificationBanner.svelte` | `.classification-banner` | `right: 0` | 1 | n/a, not a token: logical property `inset-inline-end: 0` | FE-6 |
| 97 | font-size | `routes/+error.svelte` | `.error-heading` | `font-size: 1.6rem` | 1 | none | UX audit (#125), then FE-6 |
| 98 | spacing | `routes/+layout.svelte` | `.app.has-banner` | `padding-top: 28px` | 1 | none | UX audit (#125), then FE-6 |
| 99 | fallback | `routes/+layout.svelte` | `.app.has-support-banner` | `--content-top: calc(var(--navbar-height) + env(safe-area-inset-top, 0px) + var(--support-banner-height) + var(--demo-banner-height) + var(--erasure-banner-height, 0px) + var(--voiceprint-banner-height))` | 1 | `--erasure-banner-height` is defined as `0px` in `:root` (theme.css, inherited by dark): drop the fallback, `var(--erasure-banner-height)` | FE-6 |
| 100 | fallback | `routes/+layout.svelte` | `.app:not(.has-support-banner)` | `--content-top: calc(var(--navbar-height) + env(safe-area-inset-top, 0px) + var(--demo-banner-height) + var(--erasure-banner-height, 0px) + var(--voiceprint-banner-height))` | 1 | `--erasure-banner-height` is defined as `0px` in `:root` (theme.css, inherited by dark): drop the fallback, `var(--erasure-banner-height)` | FE-6 |
| 101 | font-size | `routes/files/[id]/+page.svelte` | `.video-column h4` | `font-size: 18px` | 1 | none | FE-5 |
| 102 | font-size | `routes/login/+page.svelte` | `.external-auth-button` | `font-size: 0.95rem` | 1 | none | FE-5 |
| 103 | spacing | `routes/login/+page.svelte` | `.banner-offset` | `padding-top: 30px` | 1 | none | FE-5 |
| 104 | font-size | `routes/login/+page.svelte` | `.login-success-text` | `font-size: 0.95rem` | 1 | none | FE-5 |
| 105 | duration | `styles/animations.css` | `*, *::before, *::after` | `transition-duration: 0.001ms !important` | 1 | none | UX audit (#125), then FE-6 |
| 106 | shadow | `styles/form-elements.css` | `:where( input:not( [type=''], [type=''], [type=''], [type=''], [type='` | `box-shadow: 0 0 0 3px rgba(var(--error-color-rgb), 0.25)` | 1 | none | UX audit (#125), then FE-6 |
| 107 | shadow | `styles/form-elements.css` | `:where(input):-webkit-autofill` | `box-shadow: 0 0 0 1000px var(--field-bg) inset` | 1 | none | UX audit (#125), then FE-6 |
| 108 | spacing | `styles/form-elements.css` | `:where(select)` | `padding-inline-end: 2.25rem` | 1 | none | UX audit (#125), then FE-6 |
| 109 | font-size | `styles/form-elements.css` | `button` | `font-size: 0.95rem` | 1 | none | UX audit (#125), then FE-6 |
| 110 | shadow | `styles/form-elements.css` | `.btn-warning` | `box-shadow: 0 2px 4px rgba(var(--warning-color-rgb), 0.2)` | 1 | none | UX audit (#125), then FE-6 |
| 111 | shadow | `styles/form-elements.css` | `.btn-warning:hover:not(:disabled)` | `box-shadow: 0 4px 8px rgba(var(--warning-color-rgb), 0.3)` | 1 | none | UX audit (#125), then FE-6 |
| 112 | font-size | `styles/form-elements.css` | `.btn-lg` | `font-size: 0.95rem` | 1 | none | UX audit (#125), then FE-6 |
| 113 | colour | `styles/range-slider.css` | `[data-theme='']` | `--slider-thumb-shadow: 0 1px 3px rgba(0, 0, 0, 0.6)` | 1 | guard false positive: a custom property inside the `[data-theme='dark']` token block of a `styles/` file, which the guard means to exempt (see the guard finding below) | FX (guard fix) |
| 114 | colour | `styles/range-slider.css` | `[data-theme='']` | `--slider-thumb-shadow-hover: 0 1px 4px rgba(0, 0, 0, 0.7), 0 0 0 4px rgba(var(--primary-color-rgb), 0.3)` | 1 | guard false positive: a custom property inside the `[data-theme='dark']` token block of a `styles/` file, which the guard means to exempt (see the guard finding below) | FX (guard fix) |
| 115 | shadow | `styles/search.css` | `.current-match` | `box-shadow: 0 0 0 2px var(--highlight-current-ring)` | 1 | none | UX audit (#125), then FE-6 |
| 116 | shadow | `styles/search.css` | `0%, 100%` | `box-shadow: 0 0 0 0 rgba(var(--primary-color-rgb), 0.4)` | 1 | none | UX audit (#125), then FE-6 |
| 117 | shadow | `styles/search.css` | `50%` | `box-shadow: 0 0 0 8px rgba(var(--primary-color-rgb), 0)` | 1 | none | UX audit (#125), then FE-6 |
| 118 | shadow | `styles/search.css` | `.search-current-match, .settings-search-flash` | `box-shadow: 0 0 0 3px rgba(var(--primary-color-rgb), 0.35)` | 1 | none | UX audit (#125), then FE-6 |

## 7. What knip does not see

### 7a. Exports, types and files only tests use (production mode)

knip's production mode (`knip.production.json`, XL-G) reports 39 files and 182 exports or
types today; the baseline `knip_production.txt` holds the same 221 entries. Each was checked
against the test files that import it:

| Class | Count | What FE-8 does |
|---|---|---|
| Used by its own test only (`<name>.test.ts` or `<name>.<topic>.test.ts` beside it) | 137 | Delete the export and the tests that only exercise it (parity-ledger rows), or make it file-local if the file itself uses it |
| Used by its own test and other tests | 14 | As above, after the other tests are re-pointed |
| Used only by other tests | 11 | Usually a test fixture living in production code: move it to `src/test-mocks/` |
| Used by no test (knip still reports it: used only inside its own file, or through a re-export) | 20 | Make it file-local; **not** a deletion (plan 08 FE-8 step 6) |

**Finding for FE-8: the 39 production-mode "files" are test hosts and fixtures, not dead code.**
FE-8 step 6 says "delete the export and its tests"; applied to these files it would delete
working tests. They stay beside the tests that mount them (L2 rule 4), and `knip.production.json`
excludes them by name (`*Host.svelte`, `*TestStub.svelte`, `*Fixture.svelte`, `*Probe.svelte`,
`*.testHelpers.ts`, `*Fixtures.ts`, `fake*.ts`), so production mode reports only what a test
host does not explain. The rule needs its own planted check: a production component named
`*Host.svelte` would otherwise hide behind it (none exists today). `knip.production.json` belongs to XL-G (merged); the change goes to the
lane that owns the knip production baseline, FE-8.

| File | Used by | Action | Owner |
|---|---|---|---|
| `components/ConfirmationModalTestHost.svelte` | components/ConfirmationModal.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/FilterSidebarHiddenOwnersHost.svelte` | components/FilterSidebar.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/FilterSidebarTestHost.svelte` | components/FilterSidebar.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/SummaryModalTestHost.svelte` | components/SummaryModal.settingsLink.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/chat/ChatContextBarTestHost.svelte` | components/chat/ChatContextBar.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/chat/ChatMessageMetaDisambiguateTestHost.svelte` | components/chat/ChatMessageMeta.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/chat/ChatScopeUnavailableTestHost.svelte` | components/chat/ChatScopeUnavailable.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/chat/ChatThreadDisambiguateTestHost.svelte` | components/chat/ChatThread.disambiguate.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/chat/ChatTracePanelTestHost.svelte` | components/chat/ChatTracePanel.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/chat/picker/PickerSpeakersTabTestHost.svelte` | components/chat/picker/PickerSpeakersTab.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/fileDetail/FileSummaryTestHost.svelte` | components/fileDetail/FileSummary.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/fileDetail/SpeakerTimelineTestStub.svelte` | components/fileDetail/FilePlayer.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/fileDetail/SummaryModalTestStub.svelte` | components/fileDetail/FileSummary.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/fileDetail/TranscriptExportDialogsTestHost.svelte` | components/fileDetail/TranscriptExportDialogs.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/fileDetail/VideoPlayerTestStub.svelte` | components/fileDetail/FilePlayer.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/groups/GroupMemberListTestHost.svelte` | components/groups/GroupMemberList.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/legal-hold/FrozenContextTestHost.svelte` | components/legal-hold/commentsAndTranscriptHold.test.ts;components/legal-hold/fileHeaderHold.test.ts;components/legal-hold/frozenControls.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/navbar/UserMenuExtrasFixture.svelte` | components/navbar/UserDropdown.extras.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/search/searchTestFixtures.ts` | components/search/SearchOccurrence.speaker.test.ts;components/search/SearchResultCard.test.ts;components/search/SearchResultInfoCard.language.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/settings/LazySectionProbe.svelte` | components/SettingsModal.lazySections.test.ts;components/settings/LazySection.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/settings/LazySectionTestHost.svelte` | components/settings/LazySection.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/settings/PipelineOverviewTestHost.svelte` | components/settings/PipelineOverview.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/settings/SpeakerDetectionProviderCardTestHost.svelte` | components/settings/SpeakerDetectionProviderCard.pipeline.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/settings/asr/AsrTabsTestHost.svelte` | components/settings/asr/AsrTabs.badges.test.ts;components/settings/asr/AsrTabs.enabled.test.ts;components/settings/asr/AsrTabs.inUse.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/settings/transcription/InfoTipTestHost.svelte` | components/settings/transcription/InfoTip.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/speakers/ClusterMemberListTestHost.svelte` | components/speakers/ClusterMemberList.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/supportAccess/GrantUsesModal.testHelpers.ts` | components/supportAccess/GrantUsesModal.guard.test.ts;components/supportAccess/GrantUsesModal.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/ui/EmptyStateActionTestHost.svelte` | components/ui/EmptyState.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/ui/FormFieldAfterTestHost.svelte` | components/ui/FormField.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/ui/FormFieldExtraTestHost.svelte` | components/ui/FormField.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/ui/FormFieldTestHost.svelte` | components/ui/FormField.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `components/ui/RangeSliderTestHost.svelte` | components/ui/RangeSlider.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `lib/i18n/untranslatedCheck.ts` | lib/i18n/untranslated.test.ts | helper of the locale scan `untranslated.test.ts`: stays in `lib/i18n/`, listed by name in `knip.production.json` with that reason | FE-8 |
| `lib/player/fakePlayer.ts` | components/VideoPlayer.captions.test.ts;components/VideoPlayer.seam.test.ts;components/player/MiniPlayer.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `lib/player/fakeVideojs.ts` | lib/player/hotkeys.test.ts;lib/player/prefs.test.ts;lib/player/videojsHandle.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `lib/rtl/technicalInputs.ts` | lib/rtl/technicalInputs.test.ts | the rule of a tree-wide convention scan: moves with `technicalInputs.test.ts` to `src/conventions/` (ledger rows), excluded there by the conventions folder rule | FE-8 |
| `lib/settings/pipelineViewFixtures.ts` | components/SettingsModal.test.ts;components/settings/ASRConfigModal.create.test.ts;components/settings/EngineSettings.forcedAlignment.test.ts | keep beside its test; excluded from production mode by a naming rule in `knip.production.json` | FE-8 |
| `styles/sourceTree.ts` | components/gallery/GalleryToolbarWrap.test.ts;components/ui/BaseModal.scroll.test.ts;styles/consistency.test.ts | test-only reader of the style sources: move to `src/test-mocks/` or name it `*.testUtil.ts` and exclude by rule | FE-8 |
| `styles/themeTokens.ts` | styles/boot-vars.test.ts;styles/contrast-pairs.test.ts;styles/contrast-usage.test.ts | test-only reader of the style sources: move to `src/test-mocks/` or name it `*.testUtil.ts` and exclude by rule | FE-8 |

Own-test-only (137):

- `components/comments/commentRequests.ts`: `withLegacyFallbacks`
- `lib/api/authConfig.ts`: `AUTH_CONFIG_AUDIT_MAX_LIMIT`
- `lib/api/bulkActions.ts`: `BULK_ACTION_MAX_FILES`
- `lib/api/chatApi.ts`: `listMessages`
- `lib/api/chatStream.ts`: `createSseParser`
- `lib/api/fileSearch.ts`: `FILE_SEARCH_LIMIT`
- `lib/api/llmSettings.ts`: `REASONING_PROBE_TIMEOUT_MS`
- `lib/api/mediaUrl.ts`: `getMediaStreamUrlsBatch`
- `lib/api/speakerAttributeSettings.ts`: `getSpeakerAttributeSystemDefaults`
- `lib/api/speakerClusters.ts`: `confirmSpeakerGender`
- `lib/api/speakerHistory.ts`: `IDENTITY_HISTORY_LIMIT`
- `lib/api/suggestions.ts`: `extractAISuggestions`
- `lib/audio/micStream.ts`: `buildAudioConstraints`
- `lib/auth/idleGuard.ts`: `ACTIVITY_EVENTS`, `BroadcastLike (type)`, `IdleGuardState (type)`
- `lib/auth/oidcLogin.ts`: `OIDC_START_TIMEOUT_MS`
- `lib/auth/sessionRefresh.ts`: `ChannelLike (type)`, `LockLike (type)`, `RefreshDeps (type)`, `createSessionRefresher`
- `lib/auth/sessionTimeouts.ts`: `FIRST_SEEN_KEY`, `UPLOAD_GRACE_MS`, `resolveSessionStartMs`
- `lib/chat/streamReducer.ts`: `warningPatch`
- `lib/chat/traceLabels.ts`: `OUTCOME_MARKERS`
- `lib/chat/traceTree.ts`: `traceNodeKey`
- `lib/fileDetail/audioTracks.ts`: `transcribedTrack`
- `lib/fileDetail/reprocess.ts`: `isDestructiveReprocess`
- `lib/fileDetail/segmentDom.ts`: `findSegmentAt`, `segmentDomId`
- `lib/fileDetail/segmentEdit.ts`: `CLOSED_SEGMENT_EDIT`, `saveSegmentText`, `segmentSaveErrorKey`
- `lib/fileDetail/wordSync.ts`: `segmentAtTime`
- `lib/gallery/filterChips.ts`: `DURATION_CHIPS`
- `lib/i18n/backendLabels.ts`: `languageLabel`
- `lib/legal/renderLegalMarkdown.ts`: `unwrapParagraphs`
- `lib/legalHold/refusal.ts`: `isHoldRefusal`
- `lib/live/applyIdentities.ts`: `draftSpeakerLabel`
- `lib/live/captionLines.ts`: `CJK_LINE_CHARS`, `LATIN_LINE_CHARS`, `maxLineChars`
- `lib/live/captionPrefs.ts`: `DEFAULT_CAPTION_SIZE`
- `lib/live/micPreview.ts`: `rmsLevel`
- `lib/live/pcmFramer.ts`: `floatToInt16`
- `lib/live/railLayout.ts`: `WIDE_RAIL_QUERY`
- `lib/live/recoverBackup.ts`: `RECOVER_AUTO_AFTER_MS`, `errorKeyFor`
- `lib/live/turnBlocks.ts`: `SETTLE_AFTER_S`
- `lib/live/wsClient.ts`: `MAX_BUFFERED_BYTES`, `resolveSocketUrl`
- `lib/mediaSearch/searchParams.ts`: `parseSourcesParam`
- `lib/notifications/postProcessing.ts`: `mergePostProcessing`, `postProcessingOutstanding`
- `lib/notifications/processingJob.ts`: `PLAN_GRACE_MS`, `STALE_AFTER_MS`
- `lib/notifications/reconcile.ts`: `fetchPostProcessing`, `reconcileDelayMs`
- `lib/notifications/retention.ts`: `MAX_NOTIFICATIONS`, `READ_RETENTION_MS`, `RETENTION_BY_TYPE`, `UNREAD_RETENTION_MS`
- `lib/notifications/runTiming.ts`: `STEP_LOG_LIMIT`
- `lib/notifications/titles.ts`: `TITLE_KEYS`
- `lib/player/hlsRelease.ts`: `releaseUrlOf`
- `lib/player/hotkeys.ts`: `SEEK_STEP_SECONDS`
- `lib/player/i18n.ts`: `createPlayerLocaleLoader`
- `lib/player/prefs.ts`: `DEFAULT_PLAYER_PREFS`, `LEGACY_PLYR_KEY`, `loadPlayerPrefs`, `savePlayerPrefs`
- `lib/search/fuzzyMatcher.ts`: `normalizeText`
- `lib/search/recentSearches.ts`: `MAX_RECENT_SEARCHES`
- `lib/services/audioExtractionService.ts`: `AudioExtractionService`
- `lib/services/fileFingerprint.ts`: `FingerprintError`, `SAMPLE_SIZE`
- `lib/settings/asrCapabilities.ts`: `capabilityLabel`
- `lib/settings/llmCatalog.ts`: `providerGroupOf`
- `lib/settings/llmConfigForm.ts`: `SCHEMA_DEFAULT_MAX_TOKENS`, `awsFields`
- `lib/settings/llmConnectionView.ts`: `needsAttention`
- `lib/settings/llmProbes.ts`: `contextWindowToast`, `reasoningProbeToast`
- `lib/settings/localModelView.ts`: `LOCAL_MODEL_ERROR_CODES`
- `lib/settings/perFileModel.ts`: `FAST_MODEL`
- `lib/settings/pipelineIssues.ts`: `pipelineErrorCode`
- `lib/settings/returnToSettings.ts`: `takeHistorySettingsReturn`
- `lib/settings/sectionAliases.ts`: `SECTION_ALIASES`
- `lib/settings/sectionLoaders.ts`: `connectionAllowsPrefetch`
- `lib/settings/taskTypeLabels.ts`: `TASK_TYPE_LABEL_KEYS`
- `lib/settings/watchSourceForm.ts`: `DEFAULT_MULTIPART_REGEX`
- `lib/speakers/speakerMenu.ts`: `MAX_PROFILE_MATCHES`
- `lib/speakers/speakerMenuDom.ts`: `createCheckmarkSvg`
- `lib/supportAccess/format.ts`: `targetNameOf`
- `lib/supportAccess/headers.ts`: `isSupportAccessExempt`
- `lib/transcript/matchClassification.ts`: `buildTimeRanges`, `overlapsAny`
- `lib/transcript/queryMatcher.ts`: `QueryMatchItem (type)`, `itemRanges`
- `lib/transcriptCore/speakerPalette.ts`: `SPEAKER_TONES`, `ordinalsByFirstAppearance`, `speakerTone`
- `lib/transcriptCore/wordHighlight.ts`: `ACTIVE_WORD_HIGHLIGHT`, `highlightsSupported`
- `lib/transcriptCore/wordPick.ts`: `caretAtPoint`, `offsetInRoot`
- `lib/trash/galleryTrash.ts`: `createUndo`, `summarizeTrashResults`
- `lib/users/rowPermissions.ts`: `localPasswordAllowed`
- `lib/utils/apiError.ts`: `withAsync`
- `lib/utils/backoff.ts`: `BASE_RECONNECT_DELAY_MS`, `MAX_RECONNECT_DELAY_MS`
- `lib/utils/buildIdentity.ts`: `parseBuildVersion`
- `lib/utils/chatMarkdown.ts`: `escapeHtml`
- `lib/utils/classificationColors.ts`: `unclassifiedColors`
- `lib/utils/formatting.ts`: `formatSrtTimestamp`, `formatTimeWithMillis`, `formatVttTimestamp`
- `lib/utils/latestOnly.ts`: `describeError`
- `lib/utils/mediaReady.ts`: `METADATA_WAIT_TIMEOUT_MS`
- `lib/utils/metadataMapper.ts`: `mapFFmpegMetadata`
- `lib/utils/sanitizeHtml.ts`: `sanitizeToPlainText`
- `lib/utils/scrollbarCalculations.ts`: `findCurrentSegment`
- `lib/utils/tagName.ts`: `MAX_TAG_NAME_LENGTH`, `clampTagNameLength`
- `lib/utils/uploadLimits.ts`: `DEFAULT_MAX_UPLOAD_BYTES`, `LARGE_UPLOAD_WARNING_BYTES`
- `lib/websocket/connectionPolicy.ts`: `TERMINAL_CLOSE_CODES`
- `stores/auth.ts`: `handleAccountLifecycleError`
- `stores/liveSession.ts`: `liveReducer`
- `stores/search.ts`: `isSearchLoading`, `searchResults`
- `stores/uploads.ts`: `activeUploads`, `completedUploads`, `failedUploads`, `queuedUploads`

Own and other tests (14):

- `lib/axios.ts`: `getCsrfToken`
- `lib/chat/traceTree.ts`: `emptyTraceState`
- `lib/export/requestDocumentExport.ts`: `requestDocumentExport`
- `lib/fileDetail/mediaStream.ts`: `createMediaStream`
- `lib/fileDetail/segmentWords.ts`: `createWordTimings`
- `lib/live/captionPrefs.ts`: `CAPTION_SIZE_KEY`
- `lib/live/transcriptModel.ts`: `transcriptLines`
- `lib/notifications/retention.ts`: `isAutoClearable`
- `lib/player/i18n.ts`: `PLAYER_LOCALE_PACKS`
- `lib/player/prefs.ts`: `PLAYER_PREFS_KEY`
- `lib/settings/pipelineIssues.ts`: `PIPELINE_ISSUE_CODES`
- `lib/utils/classificationColors.ts`: `classificationColors`
- `stores/liveSession.ts`: `idleLiveSession`
- `stores/search.ts`: `searchQuery`

Other tests only (11):

- `lib/api/supportAccess.ts`: `GrantStatusFilter (type)`
- `lib/settings/adminLoaders.ts`: `DiarizationModelStats (type)`
- `lib/types/fileStatus.ts`: `TaskDetail (type)`
- `lib/types/tag.ts`: `BulkTagOutcome (type)`
- `lib/utils/chatErrors.ts`: `CHAT_ERROR_CODES`
- `lib/utils/networkRetry.ts`: `NETWORK_RETRY_DELAY_MS`, `NETWORK_RETRY_JITTER_MS`
- `stores/liveSession.ts`: `LiveNotice (type)`
- `stores/llmStatus.ts`: `LLMStatusState (type)`
- `stores/notificationRetention.ts`: `RETENTION_STORAGE_KEY`
- `stores/websocket.ts`: `NOTIFICATION_TYPES`

No test user (20):

- `lib/api/speakerAttributeSettings.ts`: `SpeakerAttributeSystemDefaults (type)`
- `lib/fileDetail/segmentDom.ts`: `TimedSegment (type)`
- `lib/fileDetail/wordSync.ts`: `TimedTextSegment (type)`
- `lib/i18n/keyMaps.ts`: `LEGAL_REFUSAL_KEYS`
- `lib/live/transcriptModel.ts`: `TranscriptLine (type)`
- `lib/notifications/retention.ts`: `RetentionClass (type)`
- `lib/notifications/types.ts`: `NOTIFICATION_TYPES`
- `lib/player/prefs.ts`: `PlayerPrefs (type)`
- `lib/settings/llmProbes.ts`: `ProbeToast (type)`
- `lib/settings/sectionAliases.ts`: `AliasTarget (type)`
- `lib/transcript/matchClassification.ts`: `TimeRange (type)`
- `lib/transcriptCore/wordPick.ts`: `CaretPoint (type)`
- `lib/trash/galleryTrash.ts`: `TrashOutcome (type)`
- `lib/utils/buildIdentity.ts`: `ParsedVersion (type)`
- `lib/utils/chatMarkdown.ts`: `CitationLinkKind (type)`
- `stores/gallery.ts`: `GalleryActions (type)`, `GalleryState (type)`
- `stores/liveSession.ts`: `LiveEnded (type)`
- `stores/recording.ts`: `recordingStartTime`
- `stores/supportSession.ts`: `EndReason (type)`

### 7b. Blind spots beyond production mode

| Blind spot | Evidence | What closes it | Owner |
|---|---|---|---|
| `src/test-mocks/**` is a knip **entry** in the default config, and excluded from production mode, so an unused export there is never reported | A run without that entry reports 4 hidden exports: `test-mocks/liveSessionView.ts` `session` (used only inside its file: make it file-local), and `test-mocks/app-navigation.ts` `invalidate`, `invalidateAll`, `beforeNavigateCallbacks`, which are the `$app/navigation` alias surface (`vitest.config.ts` maps the module there) and are correct | Drop `src/test-mocks/**` from `entry` in `knip.json` and list the alias modules (`app-*.ts`) as entries instead | FE-8 |
| Test-only routes are production entries | `routes/a11y-fixtures/ui-kit/+page.svelte` and `routes/a11y-fixtures/status-badges/+page.svelte` exist for the axe and styling e2e runs; knip counts every route as used, and the pages ship to every signed-in user | A decision: keep them shipped with a written reason, or build them only for the e2e image. Record it in `knip.production.json` either way | Phase review (FE-8 brings it) |
| Svelte component props | knip does not report a prop no caller passes | None in knip; `guard-svelte-unused` covers unused variables only. Not closed; stated | none |
| String-built paths | `import.meta.glob` patterns and `readFileSync` paths are invisible to knip's graph | None needed today: all 11 globs are absolute `/src/**` patterns over whole trees | none |

## Findings outside FE-1's files (for the coordinator)

| # | Path, symbol | Evidence | Fix | Owner to name |
|---|---|---|---|---|
| F1 | `backend/app/api/endpoints/system.py`, capabilities `max_upload_bytes` | List 3 row 1 | Return `effective_upload_ceiling(org).max_bytes`; test with a tenant ceiling below the global one | Backend fix lane |
| F2 | `scripts/guards/check_style_literals.py` `count_decl` / `_TOKEN_BLOCK_SELECTORS` | List 6, guard finding | Compare the unblanked selector; planted test for a dark token block | Guard fix lane |
| F3 | ROOT-2 `apply-move-map.py` test cases | List 2: 32 files hold `src/`-relative path strings | Add the case; `--check` reports a leftover `src/`-relative path | ROOT-2 |
| F4 | README contract table | List 2: the managed overlay imports `$lib/edition` (and maybe more core paths) | A contract row, or a dated re-export | Coordinator |
| F5 | Plan 06 | List 3: no work item takes the API fields plan 08 sends there | Name the item | Coordinator |
| F6 | Plan 08 FE-8 step 6 | List 7a: 39 test-host files would be deleted | Exclude test hosts by name in `knip.production.json` | FE-8 |
| F7 | `scripts/guards/check_layout.py` `FRONTEND_SRC_DIRS`, `FRONTEND_SRC_FILES` | List 2: with every ledger row applied, `rule_frontend` reports exactly two entries, the new folders `frontend/src/build-checks` and `frontend/src/conventions` (259 before) | Add both names to `FRONTEND_SRC_DIRS` and drop `test-network-guard.ts` from `FRONTEND_SRC_FILES`, in the commit that creates the folders | FE-2 (the guard is LAY-1's file: coordinator confirms) |
