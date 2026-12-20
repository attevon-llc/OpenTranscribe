<!--
  ChatScopeUnavailable.svelte — none of the conversation's recordings is available any more
  (deleted or no longer shared; the server does not say which, GH #514) (issue #1213).

  The scope keeps its dead UUIDs on purpose (dropping them would widen it to "everything"), and
  the server refuses the next turn with 409. Both ways forward are the user's explicit choice:
  pick other recordings, or deliberately search everything.

  When the dead scope is the PROJECT's (the conversation pins nothing of its own), "search
  everything" would clear the conversation's own scope and land on the same project scope again,
  so that button is replaced by one that opens the project to choose its recordings.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { t } from '$stores/locale';

  /** Whose scope is the unavailable one (`scope_unavailable_reason`). */
  export let reason: 'conversation' | 'project' | null = null;

  const dispatch = createEventDispatcher<{
    choose: void;
    searchAll: void;
    editProject: void;
  }>();
</script>

<div class="scope-unavailable" role="alert" data-testid="chat-scope-unavailable">
  <span class="message">
    {$t(
      reason === 'project'
        ? 'chat.scopeUnavailable.projectMessage'
        : 'chat.scopeUnavailable.message'
    )}
  </span>
  <div class="actions">
    <button
      type="button"
      class="action primary"
      data-testid="chat-scope-unavailable-choose"
      on:click={() => dispatch('choose')}
    >
      {$t('chat.scopeUnavailable.choose')}
    </button>
    {#if reason === 'project'}
      <button
        type="button"
        class="action"
        data-testid="chat-scope-unavailable-project"
        on:click={() => dispatch('editProject')}
      >
        {$t('chat.scopeUnavailable.editProject')}
      </button>
    {:else}
      <button
        type="button"
        class="action"
        data-testid="chat-scope-unavailable-all"
        on:click={() => dispatch('searchAll')}
      >
        {$t('chat.scopeUnavailable.searchAll')}
      </button>
    {/if}
  </div>
</div>

<style>
  .scope-unavailable {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2) var(--space-3);
    box-sizing: border-box;
    width: calc(100% - 2 * var(--chat-gutter));
    max-width: 52rem;
    margin: var(--space-3) auto 0;
    padding: var(--space-2-5) var(--space-3-5);
    border: 1px solid var(--warning-border);
    border-radius: var(--radius-lg);
    background-color: var(--warning-bg);
    color: var(--text-color);
    font-size: var(--font-size-md);
  }

  .message {
    flex: 1 1 16rem;
  }

  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
  }

  .action {
    padding: var(--space-1) var(--space-2-5);
    border: 1px solid currentcolor;
    border-radius: var(--radius-md);
    background: none;
    color: inherit;
    font-size: var(--font-size-sm);
    cursor: pointer;
  }

  .action.primary {
    border-color: var(--primary-color);
    color: var(--primary-on-surface);
    font-weight: var(--font-weight-medium);
  }
</style>
