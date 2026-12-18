<!--
  PrivacyDataSection.svelte — the "Privacy & data rights" Settings entry.

  One row, five tabs chosen by `privacyDataTabs` from the person's role: My data (everyone) and, for
  administrators, Policy, Consent, Retention and Requests (super_admin edits; an administrator
  sees them locked). Panels load when first opened and stay mounted (hidden) so unsaved edits
  survive a tab switch. Every panel renders what the server says; none decides policy.
-->
<script lang="ts">
  import { t } from '$stores/app/locale';
  import Tabs, { type TabItem } from '$components/ui/Tabs.svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import LazySection from './LazySection.svelte';
  import { sectionLoaders } from '$lib/settings/sectionLoaders';
  import {
    privacyDataTabs,
    resolvePrivacyDataTab,
    type PrivacyDataTabId,
  } from '$lib/settings/privacyDataTabs';

  /** Deep-link support: `privacy-policy` / `privacy-requests` open their tab. */
  export let initialTab: PrivacyDataTabId = 'pd-mine';
  export let isAdmin = false;
  export let isSuperAdmin = false;

  $: specs = privacyDataTabs({ isAdmin, isSuperAdmin });

  // string, not the id union: <Tabs bind:activeId> is string-typed.
  let activeId: string = initialTab;
  let seenInitial = initialTab;
  function followInitialTab(requested: PrivacyDataTabId) {
    if (requested === seenInitial) return;
    seenInitial = requested;
    activeId = requested;
  }
  $: followInitialTab(initialTab);
  // A tab the role cannot open (or that vanished on demotion) is never left active.
  $: {
    const next = resolvePrivacyDataTab(activeId as PrivacyDataTabId, specs);
    if (next !== activeId && !specs.some((s) => s.id === activeId && s.locked)) activeId = next;
  }

  const visited: Record<string, boolean> = {};
  $: if (activeId) visited[activeId] = true;

  const LABEL: Record<PrivacyDataTabId, string> = {
    'pd-mine': 'privacyData.tabs.mine',
    'pd-policy': 'privacyData.tabs.policy',
    'pd-consent': 'privacyData.tabs.consent',
    'pd-retention': 'privacyData.tabs.retention',
    'pd-requests': 'privacyData.tabs.requests',
  };

  $: tabItems = specs.map<TabItem>((spec) => {
    const label = $t(LABEL[spec.id]);
    return spec.locked
      ? {
          id: spec.id,
          label,
          disabled: true,
          marker: { icon: 'lock', label: $t('settings.nav.requiresSuperAdmin') },
          title: $t('settings.nav.requiresSuperAdmin'),
        }
      : { id: spec.id, label };
  });

  const open = (id: PrivacyDataTabId) => specs.some((s) => s.id === id && !s.locked);
</script>

<div class="privacy-data" data-testid="privacy-data-section">
  {#if tabItems.length > 1}
    <Tabs sticky wrap tabs={tabItems} bind:activeId ariaLabel={$t('privacyData.tabs.ariaLabel')} />
  {/if}

  {#if specs.some((s) => s.id === activeId && s.locked)}
    <EmptyState
      icon="lock"
      title={$t('settings.permission.superAdminTitle')}
      description={$t('settings.permission.superAdminMessage')}
    />
  {/if}

  {#each ['pd-mine', 'pd-policy', 'pd-consent', 'pd-retention', 'pd-requests'] as const as id (id)}
    {#if open(id)}
      <div id="tabpanel-{id}" role="tabpanel" aria-labelledby="tab-{id}" hidden={activeId !== id}>
        {#if visited[id]}
          {#if id === 'pd-mine'}
            <LazySection load={sectionLoaders.privacyMine} let:Component><Component /></LazySection>
          {:else if id === 'pd-policy'}
            <LazySection load={sectionLoaders.privacyPolicyTab} let:Component>
              <Component />
            </LazySection>
          {:else if id === 'pd-consent'}
            <LazySection load={sectionLoaders.privacyConsentTab} let:Component>
              <Component scope="admin" />
            </LazySection>
          {:else if id === 'pd-retention'}
            <LazySection load={sectionLoaders.privacyRetentionTab} let:Component>
              <Component />
            </LazySection>
          {:else}
            <LazySection load={sectionLoaders.privacyRequestsTab} let:Component>
              <Component scope="admin" />
            </LazySection>
          {/if}
        {/if}
      </div>
    {/if}
  {/each}
</div>

<style>
  .privacy-data {
    display: flex;
    flex-direction: column;
    gap: var(--settings-card-gap);
  }
</style>
