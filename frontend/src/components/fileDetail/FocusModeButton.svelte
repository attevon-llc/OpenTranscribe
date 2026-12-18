<script lang="ts">
  /**
   * The header button for focus mode, plus its keys: `t` (YouTube's theatre key, a character
   * key, so it obeys the single-key switch, WCAG 2.1.4) and `Esc` (never gated: leaving a mode
   * is always available). Leaving the page always leaves focus mode.
   */
  import { onDestroy, onMount } from 'svelte';
  import { t } from '$stores/app/locale';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import { attachDocumentKey } from '$lib/player/hotkeys';
  import { singleKeyShortcuts } from '$lib/player/shortcutPrefs';
  import { focusMode, setFocusMode } from '$lib/fileDetail/focusMode';

  /** An open dialog owns Escape (BaseModal closes the topmost one); focus mode waits its turn. */
  const dialogOpen = () => document.querySelector('[role="dialog"]') !== null;

  onMount(() => {
    const removeToggle = attachDocumentKey(
      't',
      () => setFocusMode(!$focusMode),
      () => $singleKeyShortcuts
    );
    const removeEscape = attachDocumentKey(
      'escape',
      () => setFocusMode(false),
      () => $focusMode && !dialogOpen()
    );
    return () => {
      removeToggle();
      removeEscape();
    };
  });
  onDestroy(() => setFocusMode(false));
</script>

<button
  type="button"
  class="focus-button"
  title={$t('fileDetail.focus.toggle')}
  aria-label={$t('fileDetail.focus.toggle')}
  aria-pressed={$focusMode}
  on:click={() => setFocusMode(!$focusMode)}
>
  <MenuIcon name={$focusMode ? 'minimize' : 'maximize'} size={14} />
</button>

<style>
  .focus-button {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-inline-size: 32px;
    min-block-size: 32px;
    padding: 0;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text-secondary);
    cursor: pointer;
  }

  .focus-button:hover {
    background: var(--button-hover);
    color: var(--text-color);
  }

  .focus-button[aria-pressed='true'] {
    border-color: var(--primary-color);
    color: var(--primary-on-surface);
  }
</style>
