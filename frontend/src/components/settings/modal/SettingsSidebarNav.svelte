<script lang="ts">
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import SettingsSearch from '$components/settings/SettingsSearch.svelte';
  import { t } from '$stores/locale';
  import type { SettingsSection } from '$stores/settingsModalStore';
  import type { SettingsSearchItem } from '$lib/search/settingsSearchIndex';
  import type { FuzzyIndex } from '$lib/search/fuzzyMatcher';
  import { prefetchSectionIntent, type PrefetchRole } from '$lib/settings/sectionLoaders';
  import { rowDirty } from '$lib/settings/sectionAliases';
  import type { buildSidebarSections } from '$lib/settings/sidebarSections';

  export let sections: ReturnType<typeof buildSidebarSections>;
  /** The sidebar row that is open (an alias id is already mapped to its row). */
  export let activeRow: string;
  export let dirtyState: Parameters<typeof rowDirty>[0];
  export let searchIndex: FuzzyIndex<SettingsSearchItem> | null;
  export let prefetchRole: PrefetchRole;
  export let lockReason: (section: SettingsSection) => string;
  export let onSwitch: (section: SettingsSection) => void;
  export let onNavigate: (
    event: CustomEvent<{ sectionId: SettingsSection; anchorText: string }>
  ) => void;
  /** The search box has a query: the list is replaced by results. */
  export let searchActive = false;
  /** The nav list has scrolled; the search header above it draws a divider. */
  export let scrolled = false;
</script>

<SettingsSearch
  index={searchIndex}
  idPrefix="settings-search-desktop"
  layout="sidebar"
  raised={scrolled}
  bind:active={searchActive}
  on:navigate={onNavigate}
/>
{#if !searchActive}
  <div class="sidebar-scroll" on:scroll={(event) => (scrolled = event.currentTarget.scrollTop > 0)}>
    {#each sections as section (section.title)}
      <div class="sidebar-section">
        <h3 class="section-heading">{section.title}</h3>
        <nav class="section-nav">
          {#each section.items as item (item.id)}
            <button
              class="nav-item"
              data-section={item.id}
              class:active={activeRow === item.id}
              class:dirty={rowDirty(dirtyState, item.id)}
              class:locked={item.locked}
              disabled={item.locked}
              title={item.locked ? lockReason(item.id) : undefined}
              on:click={() => onSwitch(item.id)}
              on:mouseenter={() => !item.locked && prefetchSectionIntent(item.id, prefetchRole)}
              on:focus={() => !item.locked && prefetchSectionIntent(item.id, prefetchRole)}
            >
              <span class="nav-item-label">{item.label}</span>
              {#if !item.locked && item.badge > 0}
                <span class="nav-badge" title={$t('settings.approvals.badgeTooltip')}>
                  {item.badge}
                </span>
              {/if}
              {#if item.locked}
                <span class="lock-indicator" aria-hidden="true">
                  <svg
                    xmlns="http://www.w3.org/2000/svg"
                    width="12"
                    height="12"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="2.5"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                  >
                    <rect x="3" y="11" width="18" height="11" rx="2" ry="2"></rect>
                    <path d="M7 11V7a5 5 0 0 1 10 0v4"></path>
                  </svg>
                </span>
              {:else if rowDirty(dirtyState, item.id)}
                <span
                  class="dirty-indicator"
                  role="img"
                  aria-label={$t('settings.unsavedChanges')}
                  title={$t('settings.unsavedChanges')}
                >
                  <MenuIcon name="dot" size={10} />
                </span>
              {/if}
            </button>
          {/each}
        </nav>
      </div>
    {/each}
  </div>
{/if}

<style>
  .sidebar-scroll {
    flex: 1 1 auto;
    min-height: 0;
    overflow-y: auto;
    padding-bottom: var(--space-3);
    overscroll-behavior: contain;
    scrollbar-gutter: stable;
  }

  .sidebar-section {
    margin-bottom: var(--space-1);
    padding-top: var(--space-3);
  }

  /* The divider belongs BETWEEN groups. Keep the sibling combinator: the top group must not
     draw a rule directly under the search header (it once did, when the search shared the
     scroller with the groups and `:first-child` could never match). */
  .sidebar-section + .sidebar-section {
    border-top: 1px solid var(--border-color);
  }

  .section-heading {
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-medium);
    color: var(--text-secondary);
    margin: 0 var(--space-5) var(--space-1-5);
    padding-top: 0;
  }

  .section-nav {
    display: flex;
    flex-direction: column;
    gap: var(--space-0-5);
  }

  .nav-item {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: var(--space-2) var(--space-3);
    margin: 0 var(--space-2);
    border: none;
    border-radius: var(--radius-md);
    background-color: transparent;
    color: var(--text-color);
    text-align: start;
    cursor: pointer;
    transition:
      background-color var(--duration-fast),
      color var(--duration-fast);
    font-size: var(--font-size-sm);
    position: relative;
  }

  .nav-item:hover {
    background-color: var(--hover-color);
    color: var(--primary-on-surface);
  }

  .nav-item.active {
    background-color: var(--primary-light);
    color: var(--primary-on-surface);
    font-weight: var(--font-weight-medium);
  }

  /* Present but not openable: the entry has to stay legible enough to read as a
     real feature (that is the whole point of not omitting it) while clearly not
     being actionable. Same token in both themes, so light/dark stay in parity. */
  .nav-item.locked {
    color: var(--text-secondary);
    opacity: 0.55;
    cursor: not-allowed;
  }

  .nav-item.locked:hover {
    background-color: transparent;
    color: var(--text-secondary);
  }

  .nav-item-label {
    flex: 1;
  }

  .lock-indicator {
    display: flex;
    align-items: center;
    color: var(--text-secondary);
    flex-shrink: 0;
  }

  .dirty-indicator {
    display: inline-flex;
    align-items: center;
    color: var(--warning-text);
  }

  /* Pending-work count (currently the account-approval queue). Amber rather than
     the primary colour so it reads as "needs attention". */
  .nav-badge {
    flex-shrink: 0;
    min-width: 1.25rem;
    padding: 0 var(--space-1-5);
    border-radius: var(--radius-pill);
    /* Opaque fill: the badge sits on the nav item's hover/active grey, not the page surface, and a
       translucent tint over that grey read 4.33:1. The solid pair is 6.81:1 on any backdrop. */
    background: var(--warning-solid);
    color: var(--text-on-warning);
    border: 1px solid var(--warning-solid);
    font-size: var(--font-size-2xs);
    font-weight: var(--font-weight-semibold);
    line-height: 1.4;
    text-align: center;
  }
</style>
