<script lang="ts">
  import { onMount, onDestroy, tick } from 'svelte';
  import { lockScroll, unlockScroll } from '$lib/ui/scrollLock';
  import { user as userStore } from '$stores/auth/auth';
  import { capabilities } from '$stores/capabilities';
  import { isCloudEdition } from '$lib/edition';
  import { settingsModalStore, type SettingsSection } from '$stores/settingsModalStore';

  // Sections are lazy (LazySection + sectionLoaders), rendered by the three section routers
  // below; only the pieces the modal itself needs are imported statically.
  import SettingsModalFrame from '$components/settings/SettingsModalFrame.svelte';
  import SettingsSidebarNav from '$components/settings/modal/SettingsSidebarNav.svelte';
  import SettingsMobileNav from '$components/settings/modal/SettingsMobileNav.svelte';
  import SettingsUserSections from '$components/settings/settingsModal/SettingsUserSections.svelte';
  import SettingsAdminSections from '$components/settings/settingsModal/SettingsAdminSections.svelte';
  import SettingsOrgSections from '$components/settings/settingsModal/SettingsOrgSections.svelte';
  import { createModalBadges } from '$components/settings/settingsModal/modalBadges';
  import {
    createPipelineOverviewGuard,
    createSectionWarmup,
  } from '$components/settings/settingsModal/sectionWarmup';
  import type { PrefetchRole } from '$lib/settings/sectionLoaders';
  import type { ConfirmRequest } from '$components/settings/AdminTaskHealthPanel.svelte';
  import { SUPPORT_ACCESS_EVENT } from '$lib/supportAccess/events';
  import { createConfirmDialog } from '$lib/ui/confirmDialog';

  import type { SettingsSearchItem } from '$lib/search/settingsSearchIndex';
  import type { FuzzyIndex } from '$lib/search/fuzzyMatcher';
  import {
    SECTION_MIN_ROLE,
    sectionLocked,
    lockReason as lockReasonFor,
  } from '$lib/settings/sectionAccess';
  import { capOn, orgAdminCapOn } from '$lib/settings/sidebarSections';
  import {
    buildSettingsFuzzyIndex,
    flashSettingControl as flashControl,
  } from '$lib/settings/settingsSearch';
  import { buildSectionAccess } from '$lib/settings/sectionCapabilities';
  import { createRecordingForm } from '$lib/settings/recordingForm';
  import { createAdminStats } from '$lib/settings/adminStatsState';
  import { createAdminUsers } from '$lib/settings/adminUsersState';
  import { sidebarRowFor } from '$lib/settings/sectionAliases';
  import {
    buildModalSections,
    effectiveSectionFor,
  } from '$components/settings/settingsModal/modalView';
  import SettingsModalDialogs from '$components/settings/settingsModal/SettingsModalDialogs.svelte';
  import LockedSectionPane from '$components/settings/settingsModal/LockedSectionPane.svelte';
  import { revealActiveNavItem } from '$components/settings/settingsModal/revealActiveNav';
  import { createCloseFlow } from '$components/settings/settingsModal/closeFlow';

  // Import i18n
  import { t, locale } from '$stores/locale';

  /** The root layout shows the shell first when the chunk was still loading; skip the enter animation then. */
  export let skipEnter = false;

  let modalElement: HTMLElement | undefined;
  // The nav list (not the sidebar) scrolls; the search header above it draws a divider once it has.
  let sidebarScrolled = false;

  $: isOpen = $settingsModalStore.isOpen;
  $: activeSection = $settingsModalStore.activeSection;

  // Settings search (macOS-style). Index is rebuilt when the visible-section set
  // (capabilities/edition) or the locale changes; desktop + mobile instances share it.
  let desktopSearchActive = false;
  let mobileSearchActive = false;
  let settingsSearchIndex: FuzzyIndex<SettingsSearchItem> | null;

  $: isAdmin = $userStore?.role === 'admin' || $userStore?.role === 'super_admin';
  $: isSuperAdmin = $userStore?.role === 'super_admin';

  // An alias id is judged by the row that now holds it (retention -> Data & Storage).
  $: activeSectionLocked = sectionLocked(sidebarRowFor(activeSection), isAdmin, isSuperAdmin);
  $: activeSectionRequires = SECTION_MIN_ROLE[sidebarRowFor(activeSection)];

  const lockReason = (section: SettingsSection): string => lockReasonFor(section, $t);

  const recordingForm = createRecordingForm();
  const closeFlow = createCloseFlow(recordingForm);
  closeFlow.closeOnNavigate(() => isOpen);
  const adminUsers = createAdminUsers();

  // Sidebar badges and row availability live here, not in a panel: the badge has to show while
  // the user is looking at some other section.
  const badges = createModalBadges();
  $: supportOrgTab =
    orgAdminCapOn(capState, 'organizations') && $userStore?.org_role === 'org:admin';
  const loadSupportRequestCount = () => badges.loadSupportRequests(tenancyMulti, supportOrgTab);
  const onSupportAccessChange = () => void loadSupportRequestCount();

  const adminStats = createAdminStats(
    // Cloud only: capabilities are fail-open until their fetch resolves, so wait for them
    // before asking for a stat the tenant may not have.
    () => !isCloudEdition || (capState.loaded && capOn(capState, 'system.hardware_stats'))
  );
  let showProcessingDetails = false;
  let processingDetailsSection = 'performance';

  // Admin Task Health confirmation flow (panel dispatches, modal owns ConfirmationModal)
  const confirmDialog = createConfirmDialog();

  // Edition capability gating (server-driven entitlements): a section item
  // tagged with `cap` renders only when the backend lists that capability as
  // enabled for this deployment. Community = everything on (no change);
  // cloud hides platform/self-host surfaces so the product "just works".
  // The backend independently 404s gated endpoints — this is cosmetic only.
  $: capState = $capabilities;
  // Support-access UI exists only in multi-tenant mode and is FAIL-CLOSED (unknown = hidden),
  // unlike `capOn`, which is fail-open. Do not route this through isCapabilityEnabled.
  $: tenancyMulti = capState.tenancyMode === 'multi';

  $: access = buildSectionAccess(capState, isAdmin, isSuperAdmin);

  $: effectiveActiveSection = effectiveSectionFor(activeSection, capState);

  $: ({ sidebarSections, visibleSections } = buildModalSections({
    t: $t,
    capState,
    isAdmin,
    isSuperAdmin,
    orgRole: $userStore?.org_role,
    tenancyMulti,
    supportRequestCount: $badges.supportRequestCount,
    pendingApprovalCount: $badges.pendingApprovalCount,
    hasTakedowns: $badges.hasTakedowns,
    legalAvailable: $badges.legalAvailable,
    access,
  }));

  const indexFor = (_locale: string, sections: Parameters<typeof buildSettingsFuzzyIndex>[0]) =>
    buildSettingsFuzzyIndex(sections);
  // Rebuild the fuzzy index only while the modal is open. `$locale` is referenced
  // so the index refreshes when the UI language changes (labels are localized).
  $: settingsSearchIndex = isOpen ? indexFor($locale, visibleSections) : null;

  // Any change of section (sidebar click, alias, search hit, in-panel jump link) must show where the
  // user landed: a row far below the fold is otherwise invisible and the change reads as "nothing
  // happened". One reactive hook covers every path instead of each caller scrolling.
  // The list is unmounted while a search is open, so it also re-reveals when the search closes.
  $: void revealActiveNavItem(modalElement, effectiveActiveSection, desktopSearchActive);
  $: if (desktopSearchActive) sidebarScrolled = false;

  async function handleSettingsNavigate(
    event: CustomEvent<{ sectionId: SettingsSection; anchorText: string }>
  ) {
    const { sectionId, anchorText } = event.detail;
    switchSection(sectionId);
    // Let the panel render (some load data async — flashSettingControl retries).
    await tick();
    flashSettingControl(anchorText);
  }

  const flashSettingControl = (anchorText: string) => flashControl(modalElement, anchorText);

  $: settingsModalStore.setDirty('recording', $recordingForm.changed);

  onMount(() => {
    badges.loadRowAvailability($userStore?.uuid);

    void recordingForm.load();

    // Section data and the admin badge count are NOT loaded here: this component mounts already
    // open (the layout imports it on demand), so the "just opened" block below runs on init and
    // owns those loads. Loading them in both places requested every endpoint twice.

    document.addEventListener('keydown', closeFlow.onKeyDown);
    window.addEventListener('gpu-stats-updated', adminStats.onGpuStats);
    window.addEventListener('reindex-complete', adminStats.onReindexComplete);
    window.addEventListener(SUPPORT_ACCESS_EVENT, onSupportAccessChange);
  });

  onDestroy(() => {
    document.removeEventListener('keydown', closeFlow.onKeyDown);
    window.removeEventListener('gpu-stats-updated', adminStats.onGpuStats);
    window.removeEventListener('reindex-complete', adminStats.onReindexComplete);
    window.removeEventListener(SUPPORT_ACCESS_EVENT, onSupportAccessChange);
    warmup.cancel();
    if (previousOpenState) unlockScroll();
  });

  // Background warm-up of the other sections, for the sections this user can open only.
  const warmup = createSectionWarmup();
  $: prefetchRole = (isSuperAdmin ? 'super_admin' : isAdmin ? 'admin' : 'user') as PrefetchRole;
  $: warmKey = isOpen
    ? `${prefetchRole}|${sidebarSections
        .flatMap((group) => group.items)
        .filter((item) => !item.locked)
        .map((item) => item.id)
        .join(',')}`
    : '';
  $: warmup.sync(warmKey, prefetchRole, () => activeSection);

  const dropPipelineOverviewAfterSave = createPipelineOverviewGuard();
  $: dropPipelineOverviewAfterSave(settingsModalStore.hasAnyDirty($settingsModalStore));

  let previousOpenState = false;

  // Prevent body scroll when modal is open and load initial data
  $: {
    if (isOpen && !previousOpenState) {
      // Modal just opened — prevent background scroll
      lockScroll();

      // Load data for the active section when modal opens.
      // The file-status tabs self-load on their panel's mount.
      if (activeSection === 'system-statistics') {
        void adminStats.load();
      } else if (activeSection === 'admin-users' && isAdmin) {
        void adminUsers.load();
      }
      if (isAdmin) void badges.loadPendingApprovals();
      void loadSupportRequestCount();

      previousOpenState = true;
    } else if (!isOpen && previousOpenState) {
      // Modal just closed — restore background scroll
      unlockScroll();
      previousOpenState = false;
    }
  }

  function switchSection(sectionId: SettingsSection) {
    settingsModalStore.setActiveSection(sectionId);

    // Load data for specific sections on navigation.
    // GPU stats refresh via WebSocket broadcast (every 5 min) — no polling needed.
    if (sectionId === 'system-statistics') {
      void adminStats.load();
    } else if (sectionId === 'admin-users') {
      void adminUsers.load();
    }
    // The Recovery tab of file-status self-loads on its panel's mount.
  }

  function openProcessingDetails(section: string) {
    processingDetailsSection = section;
    showProcessingDetails = true;
  }

  function handleTaskHealthConfirm(event: CustomEvent<ConfirmRequest>) {
    const { title, message, callback } = event.detail;
    confirmDialog.request(title, message, callback);
  }
</script>

{#if isOpen}
  <SettingsModalFrame bind:element={modalElement} {skipEnter} on:close={closeFlow.attempt}>
    <svelte:fragment slot="sidebar">
      <SettingsSidebarNav
        sections={sidebarSections}
        activeRow={effectiveActiveSection}
        dirtyState={$settingsModalStore.dirtyState}
        searchIndex={settingsSearchIndex}
        {prefetchRole}
        {lockReason}
        onSwitch={switchSection}
        onNavigate={handleSettingsNavigate}
        bind:searchActive={desktopSearchActive}
        bind:scrolled={sidebarScrolled}
      />
    </svelte:fragment>

    <!-- Content Area -->
    <SettingsMobileNav
      sections={sidebarSections}
      activeRow={effectiveActiveSection}
      searchIndex={settingsSearchIndex}
      {lockReason}
      onSwitch={switchSection}
      onNavigate={handleSettingsNavigate}
      bind:searchActive={mobileSearchActive}
    />

    {#if activeSectionLocked}
      <LockedSectionPane requires={activeSectionRequires} />
    {:else}
      <!-- Every section's heading renders at once; its panel loads on first use (LazySection),
         so a section's chunk is only fetched when somebody opens it. -->
      <SettingsUserSections
        {activeSection}
        {effectiveActiveSection}
        {isAdmin}
        {isSuperAdmin}
        {capState}
        {recordingForm}
        transcriptionAccess={access.transcription}
        speakerIdAccess={access.speakerId}
        privacyAccess={access.privacy}
        onSwitch={switchSection}
      />
      <SettingsAdminSections
        {activeSection}
        {effectiveActiveSection}
        {isAdmin}
        {isSuperAdmin}
        {tenancyMulti}
        {supportOrgTab}
        legalAvailable={$badges.legalAvailable}
        hasTakedowns={$badges.hasTakedowns}
        {adminUsers}
        {adminStats}
        statusAccess={access.status}
        dataAccess={access.data}
        onPendingCount={badges.setPendingApprovals}
        onSupportCount={loadSupportRequestCount}
        onRequestConfirm={handleTaskHealthConfirm}
        onOpenDetails={openProcessingDetails}
      />
      <SettingsOrgSections {activeSection} {capState} />
    {/if}
  </SettingsModalFrame>
{/if}

<SettingsModalDialogs
  {closeFlow}
  {confirmDialog}
  {adminStats}
  bind:showProcessingDetails
  bind:processingDetailsSection
/>
