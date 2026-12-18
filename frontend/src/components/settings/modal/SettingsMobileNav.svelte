<script lang="ts">
  import SettingsSearch from '$components/settings/SettingsSearch.svelte';
  import { t } from '$stores/locale';
  import type { SettingsSection } from '$stores/settingsModalStore';
  import type { SettingsSearchItem } from '$lib/search/settingsSearchIndex';
  import type { FuzzyIndex } from '$lib/search/fuzzyMatcher';
  import type { buildSidebarSections } from '$lib/settings/sidebarSections';

  export let sections: ReturnType<typeof buildSidebarSections>;
  /** The sidebar row that is open (an alias id is already mapped to its row). */
  export let activeRow: string;
  export let searchIndex: FuzzyIndex<SettingsSearchItem> | null;
  export let lockReason: (section: SettingsSection) => string;
  export let onSwitch: (section: SettingsSection) => void;
  export let onNavigate: (
    event: CustomEvent<{ sectionId: SettingsSection; anchorText: string }>
  ) => void;
  /** The search box has a query: the picker is replaced by results. */
  export let searchActive = false;
</script>

<!-- Mobile section navigation (hidden on desktop where sidebar is visible) -->
<div class="mobile-section-nav">
  <SettingsSearch
    index={searchIndex}
    idPrefix="settings-search-mobile"
    bind:active={searchActive}
    on:navigate={onNavigate}
  />
  {#if !searchActive}
    <label class="mobile-nav-label" for="settings-mobile-section-select">
      {$t('common.settings')}
    </label>
    <select
      id="settings-mobile-section-select"
      class="mobile-nav-select"
      value={activeRow}
      on:change={(e) => onSwitch(e.currentTarget.value as SettingsSection)}
    >
      {#each sections as section (section.title)}
        <optgroup label={section.title}>
          {#each section.items as item (item.id)}
            <option value={item.id} disabled={item.locked}>
              {item.locked
                ? `${item.label} — ${lockReason(item.id)}`
                : item.badge > 0
                  ? `${item.label} (${item.badge})`
                  : item.label}
            </option>
          {/each}
        </optgroup>
      {/each}
    </select>
  {/if}
</div>

<style>
  .mobile-section-nav {
    display: none;
    margin-bottom: var(--space-4);
    padding: var(--space-2);
    background: var(--background-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
  }

  .mobile-nav-label {
    display: block;
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-semibold);
    margin-bottom: var(--space-1);
    color: var(--text-secondary);
  }

  .mobile-nav-select {
    width: 100%;
    font-size: var(--font-size-base);
    min-height: 44px;
  }

  @media (max-width: 768px) {
    .mobile-section-nav {
      display: block;
    }
  }
</style>
