<script lang="ts">
  /**
   * The keyboard shortcuts dialog (`?` or the header button) and the home of the
   * "Single-key shortcuts" switch (WCAG 2.1.4). The rows come from `PLAYER_HOTKEYS`
   * (`$lib/player/shortcutList`), so the list cannot drift from what the player binds.
   */
  import BaseModal from '$components/ui/BaseModal.svelte';
  import Toggle from '$components/ui/Toggle.svelte';
  import { t } from '$stores/app/locale';
  import { singleKeyShortcuts, setSingleKeyShortcuts } from '$lib/player/shortcutPrefs';
  import { shortcutRows } from '$lib/player/shortcutList';

  export let isOpen = false;
  export let onClose: () => void = () => {};

  const rows = shortcutRows();

  const NAMED_KEYS: Record<string, string> = {
    Space: 'fileDetail.shortcuts.keySpace',
    ArrowLeft: 'fileDetail.shortcuts.keyLeft',
    ArrowRight: 'fileDetail.shortcuts.keyRight',
    ArrowUp: 'fileDetail.shortcuts.keyUp',
    ArrowDown: 'fileDetail.shortcuts.keyDown',
  };

  /** The word or character a key pattern is shown as. */
  function keyLabel(pattern: string): string {
    const named = NAMED_KEYS[pattern];
    if (named) return $t(named);
    return pattern.length === 1 ? pattern.toUpperCase() : pattern;
  }
</script>

<BaseModal {isOpen} {onClose} title={$t('fileDetail.shortcuts.title')} size="md">
  <div class="single-key">
    <Toggle
      checked={$singleKeyShortcuts}
      onchange={setSingleKeyShortcuts}
      labelledby="single-key-label"
      describedby="single-key-hint"
      testid="single-key-toggle"
    />
    <div class="single-key-text">
      <div id="single-key-label" class="single-key-label">
        {$t('fileDetail.shortcuts.singleKey')}
      </div>
      <div id="single-key-hint" class="single-key-hint">
        {$t('fileDetail.shortcuts.singleKeyHint')}
      </div>
    </div>
  </div>

  <table class="shortcut-table">
    <caption class="sr-only">{$t('fileDetail.shortcuts.title')}</caption>
    <tbody>
      {#each rows as row (row.labelKey)}
        <tr>
          <th scope="row">{$t(row.labelKey)}</th>
          <td>
            {#each row.keys as key (key.pattern)}
              <kbd class:off={key.singleKey && !$singleKeyShortcuts}>{keyLabel(key.pattern)}</kbd>
            {/each}
          </td>
        </tr>
      {/each}
    </tbody>
  </table>
</BaseModal>

<style>
  .single-key {
    display: flex;
    gap: var(--space-3);
    align-items: flex-start;
    padding-block-end: var(--space-4);
    margin-block-end: var(--space-2);
    border-block-end: 1px solid var(--border-color);
  }

  .single-key-label {
    font-weight: var(--font-weight-medium);
    color: var(--text-color);
  }

  .single-key-hint {
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .shortcut-table {
    inline-size: 100%;
    border-collapse: collapse;
  }

  .shortcut-table th {
    padding: var(--space-2) var(--space-3) var(--space-2) 0;
    text-align: start;
    font-weight: var(--font-weight-regular);
    color: var(--text-color);
  }

  .shortcut-table td {
    padding: var(--space-2) 0;
    text-align: end;
    white-space: nowrap;
  }

  kbd {
    display: inline-block;
    min-inline-size: 1.75rem;
    margin-inline-start: var(--space-1);
    padding: var(--space-0-5) var(--space-1-5);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    background: var(--surface-secondary);
    color: var(--text-color);
    font-family: var(--font-family-sans);
    font-weight: var(--font-weight-medium);
    font-size: var(--font-size-sm);
    text-align: center;
    direction: ltr;
  }

  /* A key the setting has turned off reads as unavailable by a strike-through as well as by
     the secondary text colour, so it never relies on colour alone. No opacity: faded text
     drops below the 4.5:1 contrast the secondary token is measured at. */
  kbd.off {
    color: var(--text-secondary);
    text-decoration: line-through;
  }
</style>
