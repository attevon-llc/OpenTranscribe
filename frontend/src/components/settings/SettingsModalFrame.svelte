<!--
  SettingsModalFrame.svelte — the dialog chrome of Settings: backdrop, title bar, close button,
  sidebar column and scrolling content pane. It holds no settings logic.

  Two hosts render it: `SettingsModalShell` (skeleton contents, painted the instant the modal is
  asked for, before the heavy chunk has arrived) and `SettingsModal` (the real thing). Sharing
  one frame is what makes the hand-off between them invisible: same geometry, same classes.

  E2E-guarded class names: `.settings-modal`, `.settings-sidebar`, `.settings-content`.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { t } from '$stores/locale';

  /** The `.settings-modal` dialog element (for hosts that query inside it). */
  export let element: HTMLElement | undefined = undefined;
  /** Skip the enter animation, so a real modal replacing the shell does not replay it. */
  export let skipEnter = false;
  /** The contents are placeholders: the dialog is announced as busy. */
  export let busy = false;
  const dispatch = createEventDispatcher<{ close: void }>();

  function handleBackdropClick(event: MouseEvent) {
    if (event.target === event.currentTarget) dispatch('close');
  }
</script>

<div
  class="settings-modal-backdrop"
  class:skip-enter={skipEnter}
  on:click={handleBackdropClick}
  on:wheel|preventDefault|self
  on:touchmove|preventDefault|self
  role="presentation"
>
  <div
    class="settings-modal"
    bind:this={element}
    role="dialog"
    aria-modal="true"
    aria-labelledby="settings-modal-title"
    aria-busy={busy}
    data-loading={busy ? 'true' : undefined}
  >
    <div class="settings-header-bar">
      <h2 id="settings-modal-title" class="settings-header-title">{$t('common.settings')}</h2>
      <button
        class="btn btn-icon-only modal-close-button"
        on:click={() => dispatch('close')}
        aria-label={$t('settings.modal.closeSettings')}
        title={$t('settings.modal.closeSettingsTitle')}
      >
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="20"
          height="20"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <line x1="18" y1="6" x2="6" y2="18"></line>
          <line x1="6" y1="6" x2="18" y2="18"></line>
        </svg>
      </button>
    </div>

    <div class="settings-modal-container">
      <aside class="settings-sidebar">
        <slot name="sidebar" />
      </aside>

      <main class="settings-content">
        <slot />
      </main>
    </div>
  </div>
</div>

<style>
  .settings-modal-backdrop {
    position: fixed;
    inset: 0;
    background-color: var(--modal-backdrop);
    display: flex;
    align-items: center;
    justify-content: center;
    z-index: var(--z-modal);
    animation: fade-in 0.2s ease-out;
    overflow: hidden;
    overscroll-behavior: none;
  }

  .settings-modal {
    position: relative;
    width: 90vw;
    max-width: 1200px;
    height: 85vh;
    max-height: 900px;
    background-color: var(--surface-color);
    border-radius: var(--radius-2xl);
    box-shadow: var(--shadow-xl);
    overflow: hidden;
    animation: slide-up 0.3s ease-out;
    display: flex;
    flex-direction: column;
  }

  .settings-modal-backdrop.skip-enter,
  .settings-modal-backdrop.skip-enter .settings-modal {
    animation: none;
  }

  .settings-header-bar {
    display: flex;
    align-items: center;
    justify-content: flex-end;
    padding: var(--space-2) var(--space-3);
    border-bottom: 1px solid var(--border-color);
    flex-shrink: 0;
    min-height: 44px;
  }

  .settings-header-title {
    font-weight: var(--font-weight-semibold);
    font-size: var(--font-size-title-sm);
    color: var(--text-color);
    margin: 0;
    margin-inline-end: auto;
  }

  .settings-modal-container {
    display: flex;
    flex: 1;
    min-height: 0;
    overflow: hidden;
  }

  /* A column, not a scroller: the search is a fixed header and only the nav list scrolls, so a
     scrollbar can never sit on top of the input.
     264px, not 240: at 240 the label column was 184px and three or four section names per
     locale wrapped (pt "Os meus avisos de remoção", de "LLM-Anbieter-Konfiguration"), as did
     the search placeholder. A name that still does not fit wraps; it is never truncated. */
  .settings-sidebar {
    display: flex;
    flex-direction: column;
    width: 264px;
    background-color: var(--background-color);
    border-inline-end: 1px solid var(--border-color);
    overflow: hidden;
    flex-shrink: 0;
  }

  /* The tab strips of tabbed sections pin to this pane's scrollport (see ui/Tabs.svelte); the
     header bar above is outside it, so a pinned strip always sits just below the title. */
  .settings-content {
    --tabs-sticky-inset: 1.5rem;
    flex: 1;
    overflow-y: auto;
    padding: var(--space-6);
    overscroll-behavior: contain;
    /* Settings text that sets no size of its own reads at the settings text size, not the 16px
       page default (the measured cause of most "large text" in the panels). */
    font-size: var(--settings-text-size);
    line-height: var(--line-height-snug);
  }

  /* Raise above navbar (z-index 1200) on tablet so close button is reachable */
  @media (max-width: 768px) {
    .settings-modal {
      width: 100vw;
      height: 100vh;
      height: 100dvh;
      max-width: none;
      max-height: none;
      border-radius: 0;
      padding-top: env(safe-area-inset-top, 0);
      padding-bottom: env(safe-area-inset-bottom, 0);
    }

    .settings-modal-container {
      flex-direction: column;
      overflow: visible;
    }

    /* Hide full sidebar on mobile — use select dropdown */
    .settings-sidebar {
      display: none;
    }

    .settings-header-bar {
      padding: var(--space-3) var(--space-4);
    }

    .settings-content {
      --tabs-sticky-inset: 1rem;
      padding: var(--space-4);
      flex: 1 1 0;
      min-height: 0;
      overflow: hidden auto;
      -webkit-overflow-scrolling: touch;
    }

    /* Global mobile overrides for all settings panels */
    .settings-content :global(.form-field) {
      min-width: 0;
    }

    .settings-content :global(input),
    .settings-content :global(select),
    .settings-content :global(textarea) {
      min-height: 44px;
      font-size: var(--font-size-base);
      max-width: 100%;
      box-sizing: border-box;
    }

    .settings-content :global(button) {
      min-height: 44px;
    }
  }
</style>
