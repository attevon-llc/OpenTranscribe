<script lang="ts">
  /**
   * What follows a successful save (plan section 9.2): the connection exists, and the user is
   * offered the two things people do next: make it the default, or choose which tasks use it.
   * The dialog does not close by itself, so the result is read, not missed.
   */
  import { createEventDispatcher } from 'svelte';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import { t } from '$stores/app/locale';

  export let name: string;
  export let isDefault: boolean;
  export let busy = false;
  export let error = '';

  const dispatch = createEventDispatcher<{ makedefault: void; choosetasks: void; done: void }>();
</script>

<div class="saved">
  <p class="line" data-testid="llm-saved-message">
    <MenuIcon name="status-success" size={18} />
    <span>{$t('llm.connections.saved.message', { name })}</span>
  </p>
  <p class="next">
    {isDefault ? $t('llm.connections.saved.isDefault') : $t('llm.connections.saved.notDefault')}
  </p>
  {#if error}
    <p class="error" role="alert">{error}</p>
  {/if}
  <div class="actions">
    {#if !isDefault}
      <button
        type="button"
        class="btn btn-primary"
        on:click={() => dispatch('makedefault')}
        disabled={busy}
      >
        {#if busy}<Spinner size="small" />{/if}
        {$t('llm.connections.saved.makeDefault')}
      </button>
    {/if}
    <button
      type="button"
      class="btn btn-secondary"
      on:click={() => dispatch('choosetasks')}
      disabled={busy}
    >
      {$t('llm.connections.saved.chooseTasks')}
    </button>
    <button
      type="button"
      class="btn btn-secondary"
      on:click={() => dispatch('done')}
      disabled={busy}
    >
      {$t('llm.connections.saved.done')}
    </button>
  </div>
</div>

<style>
  .saved {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .line {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    margin: 0;
    font-size: var(--settings-card-title-size);
    color: var(--success-text);
  }

  .next {
    margin: 0;
    color: var(--text-secondary);
    font-size: var(--settings-text-size);
  }

  .error {
    margin: 0;
    color: var(--error-text);
    font-size: var(--settings-help-size);
  }

  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
  }
</style>
