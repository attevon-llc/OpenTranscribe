<script lang="ts">
  import LazySection from '$components/settings/LazySection.svelte';
  import SettingsSectionShell from '$components/settings/modal/SettingsSectionShell.svelte';
  import { sectionLoaders } from '$lib/settings/sectionLoaders';
  import { orgAdminCapOn, orgPrivacyOn, orgSearchModelOn } from '$lib/settings/sidebarSections';
  import type { CapabilitiesState } from '$stores/capabilities';
  import type { SettingsSection } from '$stores/settingsModalStore';
  import { user as userStore } from '$stores/auth/auth';
  import { t } from '$stores/locale';

  /** The managed-edition organization sections; each is gated by its own capability and org role. */
  export let activeSection: SettingsSection;
  export let capState: CapabilitiesState;
</script>

<!-- Cloud edition — Billing (org admins only) -->
{#if activeSection === 'billing' && orgAdminCapOn(capState, 'billing')}
  <SettingsSectionShell title={$t('billing.title')} description={$t('billing.description')}>
    <LazySection load={sectionLoaders.billing} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Cloud edition — Usage Dashboard (org admins only) -->
{#if activeSection === 'usage' && orgAdminCapOn(capState, 'usage_dashboard')}
  <SettingsSectionShell title={$t('usage.title')} description={$t('usage.description')}>
    <LazySection load={sectionLoaders.usage} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Cloud edition — Team Management (org admins only) -->
{#if activeSection === 'team' && orgAdminCapOn(capState, 'organizations')}
  <SettingsSectionShell title={$t('team.title')} description={$t('team.description')}>
    <LazySection load={sectionLoaders.team} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Cloud edition — organization takedown queue (org admins only, issue #1253) -->
{#if activeSection === 'org-takedown' && orgAdminCapOn(capState, 'org.takedown')}
  <SettingsSectionShell>
    <LazySection load={sectionLoaders.orgTakedown} let:Component>
      <Component scope="organization" />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Cloud edition — organization audit log (org admins only, issue #1277) -->
{#if activeSection === 'org-audit-logs' && orgAdminCapOn(capState, 'org.audit_logs')}
  <SettingsSectionShell title={$t('orgAudit.title')}>
    <LazySection load={sectionLoaders.orgAuditLog} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Cloud edition — scheduled organization/member erasures (org admins only, issue #1105) -->
{#if activeSection === 'org-erasures' && orgAdminCapOn(capState, 'organizations')}
  <SettingsSectionShell title={$t('orgErasures.title')}>
    <LazySection load={sectionLoaders.orgErasures} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Cloud edition — organization legal holds (org admins only, issue #1276) -->
{#if activeSection === 'org-holds' && orgAdminCapOn(capState, 'org.legal_hold')}
  <SettingsSectionShell title={$t('holds.title')}>
    <LazySection load={sectionLoaders.legalHolds} let:Component>
      <Component scope="organization" />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Cloud edition — organization consent overview and data subject requests (issue #1132) -->
{#if activeSection === 'org-privacy-rights' && orgPrivacyOn(capState, $userStore?.org_role)}
  <SettingsSectionShell title={$t('privacyData.title')}>
    <LazySection load={sectionLoaders.orgPrivacyRights} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Cloud edition — organization privacy policy (org admins only, issue #1280) -->
{#if activeSection === 'org-privacy' && orgPrivacyOn(capState, $userStore?.org_role)}
  <SettingsSectionShell title={$t('privacy.org.title')}>
    <LazySection load={sectionLoaders.orgPrivacy} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Cloud edition — the organization's embedding model (org admins only, #978) -->
{#if activeSection === 'org-search-model' && orgSearchModelOn(capState, $userStore?.org_role)}
  <SettingsSectionShell title={$t('orgSearchModel.title')}>
    <LazySection load={sectionLoaders.orgSearchModel} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}
