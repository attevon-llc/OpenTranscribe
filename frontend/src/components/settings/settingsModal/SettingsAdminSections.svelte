<script lang="ts">
  import LazySection from '$components/settings/LazySection.svelte';
  import SettingsSectionShell from '$components/settings/modal/SettingsSectionShell.svelte';
  import type { ConfirmRequest } from '$components/settings/AdminTaskHealthPanel.svelte';
  import { sectionLoaders } from '$lib/settings/sectionLoaders';
  import {
    dataTabFor,
    statusTabFor,
    privacyDataTabFor,
    sidebarRowFor,
  } from '$lib/settings/sectionAliases';
  import type { AdminStats } from '$lib/settings/adminStatsState';
  import type { AdminUsers } from '$lib/settings/adminUsersState';
  import type { SectionAccess } from '$lib/settings/sectionCapabilities';
  import type { SettingsSection } from '$stores/settingsModalStore';
  import { user as userStore } from '$stores/auth/auth';
  import { t } from '$stores/locale';

  /** The administration, privacy, data and audit sections (the ones a plain user mostly cannot open). */
  export let activeSection: SettingsSection;
  export let effectiveActiveSection: string;
  export let isAdmin: boolean;
  export let isSuperAdmin: boolean;
  export let tenancyMulti: boolean;
  export let supportOrgTab: boolean;
  export let legalAvailable: boolean;
  export let hasTakedowns: boolean;
  export let adminUsers: AdminUsers;
  export let adminStats: AdminStats;
  export let statusAccess: SectionAccess['status'];
  export let dataAccess: SectionAccess['data'];
  export let onPendingCount: (count: number) => void;
  export let onSupportCount: () => void;
  export let onRequestConfirm: (event: CustomEvent<ConfirmRequest>) => void;
  export let onOpenDetails: (section: string) => void;
</script>

<!-- Groups Section -->
{#if activeSection === 'groups'}
  <SettingsSectionShell>
    <LazySection load={sectionLoaders.groups} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Admin Users Section -->
{#if activeSection === 'admin-users'}
  <SettingsSectionShell
    title={$t('settings.users.title')}
    description={$t('settings.users.description')}
  >
    {#if isSuperAdmin}
      <LazySection load={sectionLoaders.accountStatus} lines={2} let:Component>
        <Component />
      </LazySection>
    {/if}
    <!-- Above the table on purpose: a queue is work waiting, and the
       accounts in it are not in the table's list until they are
       admitted. `onDecided` refreshes the user list so an approved
       account appears there in the same interaction. -->
    <LazySection load={sectionLoaders.pendingApprovals} lines={2} let:Component>
      <Component
        onDecided={adminUsers.refresh}
        on:countchange={(e: CustomEvent<number>) => onPendingCount(e.detail)}
      />
    </LazySection>
    <LazySection load={sectionLoaders.userTable} let:Component>
      <Component
        users={$adminUsers.users}
        loading={$adminUsers.loading}
        onRefresh={adminUsers.refresh}
        onSearch={(query: string) => void adminUsers.search(query)}
        onUserRecovery={adminUsers.recoverFiles}
      />
    </LazySection>
    <LazySection load={sectionLoaders.lockedAccounts} lines={2} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Quarantine / Takedown Review Queue Section (issue #576) -->
{#if activeSection === 'quarantine'}
  <SettingsSectionShell>
    <LazySection load={sectionLoaders.quarantine} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Operator legal holds, no takedown (legal-hold plan §8.4); release lives here only -->
{#if activeSection === 'platform-holds'}
  <SettingsSectionShell title={$t('holds.platform.title')}>
    <LazySection load={sectionLoaders.legalHolds} let:Component>
      <Component scope="platform" />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Takedown notice records (issue #1254) -->
{#if activeSection === 'takedown-notices'}
  <SettingsSectionShell>
    <LazySection load={sectionLoaders.takedownNotices} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

{#if activeSection === 'my-takedowns' && hasTakedowns}
  <SettingsSectionShell>
    <LazySection load={sectionLoaders.myTakedowns} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Support access requests (issue #1122): every user decides for their own workspace -->
{#if activeSection === 'support-access-requests' && tenancyMulti}
  <SettingsSectionShell title={$t('settings.supportAccessRequests.title')}>
    <LazySection load={sectionLoaders.supportApprovals} let:Component>
      <Component orgTab={supportOrgTab} on:countchange={onSupportCount} />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Support access (issue #1122): multi-tenant deployments only -->
{#if activeSection === 'support-access' && tenancyMulti}
  <SettingsSectionShell title={$t('settings.supportAccess.title')}>
    <LazySection load={sectionLoaders.supportStaff} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Legal documents -->
{#if activeSection === 'legal' && legalAvailable}
  <SettingsSectionShell title={$t('settings.legal.title')}>
    <LazySection load={sectionLoaders.legal} let:Component>
      <Component {isAdmin} {isSuperAdmin} isOrgAdmin={$userStore?.org_role === 'org:admin'} />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- System Statistics Section -->
{#if effectiveActiveSection === 'system-statistics'}
  <LazySection load={sectionLoaders.statistics} let:Component>
    <Component
      stats={$adminStats.stats}
      statsLoading={$adminStats.loading}
      statsRefreshing={$adminStats.refreshing}
      searchIndexStatus={$adminStats.searchIndexStatus}
      searchHealthStatus={$adminStats.searchHealthStatus}
      on:refresh={adminStats.load}
      on:openDetails={(e: CustomEvent<string>) => onOpenDetails(e.detail)}
    />
  </LazySection>
{/if}

<!-- File Status (condensed; the full page is /file-status) -->
<!-- Tabs: Status (everyone) and Recovery (admins; the old admin-task-health id opens it). -->
{#if sidebarRowFor(activeSection) === 'file-status'}
  <SettingsSectionShell title={$t('settings.fileStatus.title')}>
    <LazySection load={sectionLoaders.fileStatusSection} let:Component>
      <Component
        {...statusAccess}
        initialTab={statusTabFor(activeSection) ?? 'status-files'}
        on:requestConfirm={onRequestConfirm}
      />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Privacy & data rights: my data for everyone; policy, consent, retention and requests for
   administrators (tabs; 'privacy-policy' and 'privacy-requests' open their tab). -->
{#if sidebarRowFor(activeSection) === 'privacy-data'}
  <SettingsSectionShell title={$t('privacyData.title')} description={$t('privacyData.description')}>
    <LazySection load={sectionLoaders.privacyData} let:Component>
      <Component
        {isAdmin}
        {isSuperAdmin}
        initialTab={privacyDataTabFor(activeSection) ?? 'pd-mine'}
      />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Admin System Settings: removed (retry config moved to task health) -->

<!-- Data & Storage: retention, media cache, backups, integrity, search index, speaker
   embeddings (tabs). retention / backup / data-integrity / search-indexing /
   embedding-migration are kept as ids and open their tab. -->
{#if sidebarRowFor(activeSection) === 'data-management'}
  <SettingsSectionShell
    title={$t('settings.dataManagement.title')}
    description={$t('settings.dataManagement.description')}
  >
    <LazySection load={sectionLoaders.dataManagement} let:Component>
      <Component {...dataAccess} initialTab={dataTabFor(activeSection) ?? 'data-retention'} />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Authentication Settings Section (Super Admin only) -->
{#if activeSection === 'authentication'}
  <SettingsSectionShell
    title={$t('settings.authentication.title')}
    description={$t('settings.authentication.description')}
  >
    <LazySection load={sectionLoaders.authentication} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Audit Log Viewer (Super Admin only) -->
{#if activeSection === 'audit-logs'}
  <SettingsSectionShell
    title={$t('settings.auditLog.sectionTitle')}
    description={$t('settings.auditLog.sectionDescription')}
  >
    <LazySection load={sectionLoaders.auditLog} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}
