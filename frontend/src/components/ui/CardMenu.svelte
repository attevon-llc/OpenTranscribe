<script lang="ts" context="module">
  export interface CardMenuItem {
    id: string;
    /** Already translated. */
    label: string;
    danger?: boolean;
    disabled?: boolean;
    /** Already translated; says why the item is disabled. */
    title?: string;
    /** Marks the item for a test or a stylesheet. */
    testId?: string;
  }
</script>

<script lang="ts">
  /**
   * The "more actions" menu of a card or list row (LLM connections, saved ASR providers), as the WAI-ARIA menu button pattern: the
   * button opens a `menu` whose items are `menuitem`s; focus moves to the first item on open,
   * Arrow Up/Down, Home and End move between items, Escape closes and returns focus to the
   * button, Tab closes. The panel is placed by `anchoredPanel` (flips, clamps, portals to
   * <body>) and dismissed by `clickOutside`, like the other menus in the app.
   */
  import { createEventDispatcher, tick } from 'svelte';
  import { clickOutside } from '$lib/actions/clickOutside';
  import { anchoredPanel } from '$lib/actions/anchoredPanel';
  import MenuIcon from '$components/ui/MenuIcon.svelte';

  export let items: CardMenuItem[] = [];
  /** Accessible name of the trigger, e.g. "Actions for My OpenAI". */
  export let label: string;
  export let disabled = false;

  const dispatch = createEventDispatcher<{ select: { id: string } }>();

  let open = false;
  let button: HTMLButtonElement | undefined;
  let menu: HTMLDivElement | undefined;

  $: if (disabled) open = false;

  function enabledItems(): HTMLButtonElement[] {
    return Array.from(
      menu?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)') ?? []
    );
  }

  async function openMenu() {
    open = true;
    await tick();
    enabledItems()[0]?.focus();
  }

  function close(restoreFocus: boolean) {
    open = false;
    if (restoreFocus) button?.focus();
  }

  function choose(id: string) {
    close(true);
    dispatch('select', { id });
  }

  /**
   * Escape belongs to the menu while it is open. The Settings dialog listens on `document`, which
   * a handler on `window` is too late to stop, so the key is stopped where it is pressed: on a
   * menu item, or on the button the menu returns focus to.
   */
  function onEscape(event: KeyboardEvent): boolean {
    if (event.key !== 'Escape' || !open) return false;
    event.stopPropagation();
    close(true);
    return true;
  }

  function onMenuKeydown(event: KeyboardEvent) {
    if (onEscape(event)) return;
    const entries = enabledItems();
    const at = entries.indexOf(document.activeElement as HTMLButtonElement);
    let next: number | null = null;
    if (event.key === 'ArrowDown') next = (at + 1) % entries.length;
    else if (event.key === 'ArrowUp') next = (at - 1 + entries.length) % entries.length;
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = entries.length - 1;
    else if (event.key === 'Tab') {
      close(false);
      return;
    }
    if (next === null) return;
    event.preventDefault();
    entries[next]?.focus();
  }
</script>

<div
  class="card-menu"
  use:clickOutside={{ enabled: open, ignore: [menu ?? null] }}
  on:click_outside={() => close(false)}
  role="presentation"
>
  <button
    bind:this={button}
    type="button"
    class="btn btn-secondary menu-trigger"
    aria-haspopup="menu"
    aria-expanded={open}
    aria-label={label}
    title={label}
    {disabled}
    on:keydown={onEscape}
    on:click={() => (open ? close(false) : void openMenu())}
  >
    <MenuIcon name="chevron-down" size={16} />
  </button>
  {#if open}
    <div
      class="menu-panel"
      role="menu"
      tabindex="-1"
      aria-label={label}
      bind:this={menu}
      use:anchoredPanel={{ anchor: button ?? null, width: 'content', gap: 8 }}
      on:keydown={onMenuKeydown}
    >
      {#each items as item (item.id)}
        <button
          type="button"
          role="menuitem"
          tabindex="-1"
          class="menu-item"
          class:danger={item.danger}
          disabled={item.disabled}
          title={item.title}
          data-testid={item.testId}
          on:click={() => choose(item.id)}
        >
          {item.label}
        </button>
      {/each}
    </div>
  {/if}
</div>

<style>
  .card-menu {
    position: relative;
    display: inline-block;
  }

  .menu-trigger {
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }

  /* Placed by anchoredPanel: fixed on <body>, flips above, scrolls when short on room. */
  .menu-panel {
    overflow-y: auto;
    min-width: 12rem;
    padding: var(--space-1);
    background: var(--surface-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    box-shadow: var(--shadow-md);
  }

  .menu-item {
    display: block;
    width: 100%;
    padding: var(--space-2) var(--space-3);
    background: none;
    border: none;
    border-radius: var(--radius-sm);
    color: var(--text-color);
    font-size: var(--settings-text-size);
    text-align: start;
    cursor: pointer;
  }

  .menu-item.danger {
    color: var(--error-text);
  }

  .menu-item:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }

  .menu-item:focus-visible,
  .menu-item:hover:not(:disabled) {
    background: var(--hover-color);
  }
</style>
