<script lang="ts">
  /**
   * The header "?" button, the `?` key and the dialog they open. Self-contained so the file page
   * coordinator only places it; the key obeys the single-key switch like the player's own
   * shortcuts (WCAG 2.1.4), the button never does.
   */
  import { onMount } from 'svelte';
  import { t } from '$stores/app/locale';
  import { attachShortcutsHotkey } from '$lib/player/hotkeys';
  import { singleKeyShortcuts } from '$lib/player/shortcutPrefs';
  import ShortcutsDialog from './ShortcutsDialog.svelte';

  let open = false;

  onMount(() =>
    attachShortcutsHotkey(
      () => (open = true),
      () => $singleKeyShortcuts
    )
  );
</script>

<button
  type="button"
  class="shortcuts-button"
  title={$t('fileDetail.shortcuts.open')}
  aria-label={$t('fileDetail.shortcuts.open')}
  aria-haspopup="dialog"
  on:click={() => (open = true)}
>
  ?
</button>

<ShortcutsDialog isOpen={open} onClose={() => (open = false)} />

<style>
  .shortcuts-button {
    min-inline-size: 32px;
    min-block-size: 32px;
    padding: 0;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text-secondary);
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-medium);
    cursor: pointer;
  }

  .shortcuts-button:hover {
    background: var(--button-hover);
    color: var(--text-color);
  }
</style>
