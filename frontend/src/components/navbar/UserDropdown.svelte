<script context="module" lang="ts">
  export interface NavbarUser {
    full_name?: string | null;
    email?: string | null;
    auth_type?: string | null;
    role?: string | null;
  }
</script>

<script lang="ts">
  import { createEventDispatcher, onMount, onDestroy } from 'svelte';
  import { t } from '$stores/locale';
  import { anchoredPanel } from '$lib/actions/anchoredPanel';
  import { getFlowerUrl } from '$lib/utils/url';
  import { capabilities, isCapabilityEnabled } from '$stores/capabilities';
  import { isCloudEdition } from '$lib/edition';
  import { prefetchSettingsModal } from '$lib/settings/settingsModalLoader';
  import UserMenuExtras from '$lib/cloud/components/UserMenuExtras.svelte';

  /** The currently signed-in user (null when unauthenticated). */
  export let user: NavbarUser | null = null;

  // Flower exposes task arguments (file/user IDs) and worker topology, so the
  // entry is admin-only. Cosmetic only — nginx auth_request is the real gate.
  $: isAdmin = user?.role === 'admin' || user?.role === 'super_admin';
  $: displayName = (user ? user.full_name : '') || $t('nav.user');
  // First letter of the full name, upper-cased; "U" when the name is unknown.
  $: initial = user?.full_name ? user.full_name.charAt(0).toUpperCase() : 'U';
  // A deployment may not run Flower at all; its auth probe then denies everyone.
  $: flowerEnabled = isCapabilityEnabled($capabilities, 'admin.flower');

  const dispatch = createEventDispatcher<{
    open: void;
    openSettings: void;
    logout: void;
    itemSelected: void;
  }>();

  // User dropdown state
  let showDropdown = false;

  let dropdownRef: HTMLDivElement | null = null;
  let buttonRef: HTMLButtonElement;
  /** Portaled to <body> by anchoredPanel, so outside `dropdownRef`. */
  let menuRef: HTMLDivElement | undefined;

  /**
   * Toggle the user dropdown menu
   * @param event - The mouse click event
   */
  function toggleDropdown(event: MouseEvent) {
    event.stopPropagation(); // Prevent event from bubbling up
    showDropdown = !showDropdown;
    // Notify parent so it can close the notifications panel when opening
    if (showDropdown) {
      dispatch('open');
    }
  }

  /** Close the dropdown (used by the trigger setter from the parent). */
  export function close() {
    showDropdown = false;
  }

  /** An extras entry was chosen: close the menu like any built-in item. */
  function handleExtrasSelect() {
    showDropdown = false;
    dispatch('itemSelected');
  }

  function handleSettings() {
    showDropdown = false;
    dispatch('itemSelected');
    dispatch('openSettings');
  }

  function handleDocs() {
    showDropdown = false;
    dispatch('itemSelected');
  }

  function handleFlower() {
    const url = getFlowerUrl();

    // Open Flower in a new tab with the correct URL. 'noopener' — unlike
    // <a target="_blank">, window.open() gets no implicit noopener, so the new
    // tab would otherwise keep a live window.opener handle back into the SPA.
    window.open(url, '_blank', 'noopener');
    showDropdown = false;
    dispatch('itemSelected');
  }

  function handleLogout() {
    dispatch('logout');
  }

  /**
   * Handle clicks outside the dropdown to close it
   * @param event - The mouse event
   */
  function handleClickOutside(event: MouseEvent) {
    if (
      dropdownRef &&
      event.target &&
      !dropdownRef.contains(event.target as Node) &&
      !menuRef?.contains(event.target as Node)
    ) {
      showDropdown = false;
    }
  }

  onMount(() => {
    document.addEventListener('click', handleClickOutside);
  });

  onDestroy(() => {
    document.removeEventListener('click', handleClickOutside);
  });
</script>

<!-- User profile dropdown -->
<div class="user-dropdown" bind:this={dropdownRef}>
  <button
    bind:this={buttonRef}
    class="user-button"
    on:click={toggleDropdown}
    on:pointerenter={() => prefetchSettingsModal()}
    on:focus={() => prefetchSettingsModal()}
    aria-label={`${displayName}, ${$t('nav.userMenuTooltip')}`}
    aria-haspopup="menu"
    aria-expanded={showDropdown}
    title={$t('nav.userMenuTooltip')}
  >
    <!-- The initial is drawn by CSS (attr(data-initial)), so the button's visible text is the
         name alone and the aria-label can start with it (WCAG 2.5.3 Label in Name). -->
    <div class="user-avatar" data-initial={initial} aria-hidden="true"></div>
    <span class="username">{displayName}</span>
    {#if user?.auth_type === 'pki'}
      <div class="pki-badge" title={$t('nav.pkiAuthenticated')}>
        <svg class="shield-icon" viewBox="0 0 24 24" width="16" height="16">
          <path
            fill="#059669"
            d="M12 1L3 5v6c0 5.55 3.84 10.74 9 12 5.16-1.26 9-6.45 9-12V5l-9-4z"
          />
          <path fill="white" d="M10 17l-4-4 1.41-1.41L10 14.17l6.59-6.59L18 9l-8 8z" />
        </svg>
      </div>
    {/if}
    <svg
      xmlns="http://www.w3.org/2000/svg"
      width="16"
      height="16"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      stroke-width="2"
      stroke-linecap="round"
      stroke-linejoin="round"
      class="dropdown-icon"
    >
      <polyline points="6 9 12 15 18 9"></polyline>
    </svg>
  </button>

  {#if showDropdown}
    <div
      class="dropdown-menu"
      bind:this={menuRef}
      use:anchoredPanel={{ anchor: buttonRef, width: 'content', edge: 'end', gap: 8 }}
    >
      <div class="dropdown-header">
        <span>{$t('nav.signedInAs')}</span>
        <strong>{user ? user.email : $t('nav.user')}</strong>
      </div>
      <div class="dropdown-divider"></div>
      <button class="dropdown-item" on:click={handleSettings} title={$t('common.settings')}>
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <circle cx="12" cy="12" r="3"></circle>
          <path
            d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z"
          ></path>
        </svg>
        <span>{$t('common.settings')}</span>
      </button>

      <a
        href="/docs/"
        target="_blank"
        rel="noopener noreferrer external"
        class="dropdown-item"
        on:click={handleDocs}
        title={$t('nav.documentation')}
      >
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"></path>
          <path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"></path>
        </svg>
        <span>{$t('nav.documentation')}</span>
      </a>

      {#if isAdmin && flowerEnabled}
        <button
          class="dropdown-item"
          on:click={handleFlower}
          aria-label={$t('nav.flowerDashboard')}
          title={$t('nav.flowerDashboard')}
        >
          <svg
            xmlns="http://www.w3.org/2000/svg"
            width="16"
            height="16"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <polyline points="22 12 18 12 15 21 9 3 6 12 2 12"></polyline>
          </svg>
          <span>{$t('nav.flowerDashboard')}</span>
        </button>
      {/if}
      {#if isCloudEdition}
        <UserMenuExtras on:select={handleExtrasSelect} />
      {/if}
      <div class="dropdown-divider"></div>
      <button class="dropdown-item logout" on:click={handleLogout} title={$t('nav.logout')}>
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="14"
          height="14"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"></path>
          <polyline points="16 17 21 12 16 7"></polyline>
          <line x1="21" y1="12" x2="9" y2="12"></line>
        </svg>
        {$t('nav.logout')}
      </button>
    </div>
  {/if}
</div>

<style>
  /* User Dropdown Styles */
  .user-dropdown {
    position: relative;
  }

  .user-button {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    background: transparent;
    border: none;
    cursor: pointer;
    padding: var(--space-1) var(--space-2);
    border-radius: var(--radius-sm);
    color: var(--text-color);
    font-family: inherit;
    font-size: var(--font-size-base);
  }

  .user-button:hover {
    background-color: var(--button-hover);
  }

  .user-avatar {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 32px;
    height: 32px;
    border-radius: var(--radius-round);
    background-color: var(--primary-color);
    color: var(--text-on-solid);
    font-weight: var(--font-weight-semibold);
  }

  .user-avatar::before {
    content: attr(data-initial);
  }

  .username {
    font-weight: var(--font-weight-medium);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    max-width: 150px;
  }

  .dropdown-icon {
    margin-inline-start: var(--space-1);
    opacity: 0.7;
  }

  .pki-badge {
    display: flex;
    align-items: center;
    justify-content: center;
    margin-inline-start: var(--space-1);
  }

  .pki-badge .shield-icon {
    width: 16px;
    height: 16px;
    flex-shrink: 0;
  }

  /* Placed by anchoredPanel: fixed on <body>, flips above, scrolls when short on room. */
  .dropdown-menu {
    width: 240px;
    background-color: var(--surface-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    box-shadow: var(--shadow-xl);
    overflow-y: auto;
    padding: var(--space-2) 0;
    min-width: 200px;
    display: flex;
    flex-direction: column;
  }

  .dropdown-header {
    padding: var(--space-3) var(--space-4);
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
    line-height: 1.4;
    white-space: normal;
  }

  .dropdown-header strong {
    display: block;
    color: var(--text-color);
    font-weight: var(--font-weight-semibold);
    margin-top: var(--space-1);
    word-break: break-all;
  }

  .dropdown-divider {
    height: 1px;
    background-color: var(--border-color);
    margin: var(--space-0-5) 0;
    border: none;
  }

  /* Layout and typography come from `.dropdown-menu :global(.dropdown-item)` below, shared
     with entries contributed by child components; only the forced parts live here. */
  .dropdown-item {
    display: flex !important;
    color: var(--text-color) !important;
    text-decoration: none !important;
    transition: all var(--duration-base) ease;
    position: relative;
  }

  /* Override any global link styles specifically for dropdown items */
  .dropdown-menu :global(a.dropdown-item) {
    color: var(--text-color) !important;
    text-decoration: none !important;
    display: flex !important;
    align-items: center !important;
    gap: var(--space-3) !important;
    padding: var(--space-2) var(--space-4) !important;
    margin: var(--space-0-5) var(--space-2) !important;
    width: calc(100% - 1rem) !important;
    font-weight: var(--font-weight-medium) !important;
    border-radius: var(--radius-md) !important;
    background-color: transparent !important;
    transition: all var(--duration-base) ease !important;
  }

  .dropdown-menu :global(a.dropdown-item:hover) {
    color: var(--primary-on-surface) !important;
    text-decoration: none !important;
    background-color: var(--hover-color) !important;
    padding-inline-start: calc(var(--space-4) + var(--space-nudge)) !important;
  }

  /* Entries contributed by child components (e.g. UserMenuExtras) live in their
     own scope; give any `.dropdown-item` inside the menu the same look. */
  .dropdown-menu :global(.dropdown-item) {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    padding: var(--space-2) var(--space-4);
    color: var(--text-color);
    text-decoration: none;
    font-size: var(--font-size-nav);
    font-weight: var(--font-weight-medium);
    border: none;
    width: calc(100% - 1rem);
    text-align: start;
    background-color: transparent;
    cursor: pointer;
    font-family: inherit;
    box-sizing: border-box;
    margin: var(--space-0-5) var(--space-2);
    border-radius: var(--radius-md);
    white-space: nowrap;
  }

  .dropdown-menu :global(.dropdown-item:hover) {
    background-color: var(--hover-color);
    color: var(--primary-on-surface);
  }

  /* The global `button` rule (form-elements.css) adds a drop shadow and a
     scale(1.02) on hover. Menu rows are flat list items: without this the
     <button> rows rendered as raised cards next to the flat <a> row, and the
     hover scale reintroduced the overflow the padding nudge below avoids. */
  .dropdown-menu :global(.dropdown-item),
  .dropdown-menu :global(.dropdown-item:hover) {
    box-shadow: none;
    transform: none;
  }

  .dropdown-menu :global(.dropdown-item:focus-visible) {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: -2px;
  }

  .dropdown-item svg {
    width: 16px;
    height: 16px;
    flex-shrink: 0;
    opacity: 0.7;
    transition: all var(--duration-base) ease;
  }

  /* Ensure SVGs in Link components behave the same as button SVGs */
  .dropdown-menu :global(a.dropdown-item svg) {
    width: 16px !important;
    height: 16px !important;
    flex-shrink: 0 !important;
    opacity: 0.7 !important;
    transition: all var(--duration-base) ease !important;
  }

  .dropdown-menu :global(a.dropdown-item:hover svg) {
    opacity: 1 !important;
    color: var(--primary-on-surface) !important;
  }

  /* The hover nudge is a padding shift, never a transform: items are exactly
     the menu's content width (100% - 1rem plus 0.5rem margins), so a
     translateX pushed them past the scrollport and, with overflow-y:auto
     computing overflow-x to auto, produced a horizontal scrollbar on hover. */
  .dropdown-item:hover {
    background-color: var(--hover-color);
    color: var(--primary-on-surface);
    padding-inline-start: calc(var(--space-4) + var(--space-nudge));
  }

  .dropdown-item:hover svg {
    opacity: 1;
    color: var(--primary-on-surface);
  }

  .dropdown-item:focus {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: -2px;
  }

  .dropdown-item.logout {
    color: var(--error-text);
    margin-top: var(--space-0-5);
  }

  .dropdown-item.logout svg {
    opacity: 0.8;
  }

  .dropdown-item.logout:hover {
    background-color: var(--error-bg);
    color: var(--error-text);
    padding-inline-start: calc(var(--space-4) + var(--space-nudge));
  }

  .dropdown-item.logout:hover svg {
    opacity: 1;
    color: var(--error-text);
  }

  /* Active state for dropdown items */
  .dropdown-item:active {
    padding-inline-start: calc(var(--space-4) + 1px);
    background-color: var(--primary-color-light);
  }

  /* Improved spacing between groups */
  .dropdown-item + .dropdown-divider {
    margin-top: var(--space-1);
  }

  .dropdown-divider + .dropdown-item {
    margin-top: var(--space-0-5);
  }

  /* Hide username + chevron.
     ⚠️ Coordinated with the identical threshold in ./Navbar.svelte, which
     drops the navbar gap to 1.5rem. Both must move together: raising only the
     Navbar one left the username visible from 1281-1500px, where the bar still
     needed 1355px and still overflowed. Measured while fixing issue #452.
     ⚠️ RAISED to 1560px for issue #754 ("Chat" → "AI chat"): the label widened
     by up to ~45px in the widest translation, so Navbar.svelte's coordinated
     threshold moved 1500 → 1560px. See that file's comment for the
     measurement and its offline-estimate caveat. */
  @media (max-width: 1560px) {
    .username {
      display: none;
    }

    .dropdown-icon {
      display: none;
    }
  }

  @media (max-width: 768px) {
    /* Mobile dropdown adjustments */
    /* Position belongs to anchoredPanel (inline left/top, clamped to the viewport, RTL-aware).
       A physical `right` here over-constrains the fixed box and, in RTL, wins over `left`,
       pushing the menu past the viewport edge. */
    .dropdown-menu {
      width: 220px;
    }

    .dropdown-item {
      padding: var(--space-2-5) var(--space-4);
      margin: var(--space-0-5) var(--space-1);
      font-size: var(--font-size-ui);
    }

    .dropdown-item:hover {
      padding-inline-start: var(--space-4); /* No hover nudge on touch */
    }

    /* Hide username text on mobile, show avatar only */
    .username {
      display: none;
    }

    .dropdown-icon {
      display: none;
    }

    .user-button {
      gap: var(--space-1);
      padding: var(--space-1);
    }
  }

  /* Reduced motion preferences */
  @media (prefers-reduced-motion: reduce) {
    .dropdown-item,
    .dropdown-item svg {
      transition: none;
    }

    .dropdown-item:hover {
      transform: none;
    }
  }

  /* High contrast mode support */
  @media (prefers-contrast: more) {
    .dropdown-item {
      border: 1px solid transparent;
    }

    .dropdown-item:hover {
      border-color: var(--primary-color);
      background-color: var(--hover-color);
    }

    .dropdown-item.logout:hover {
      border-color: var(--error-color);
    }
  }
</style>
