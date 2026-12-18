<!--
  AuditUserPicker.svelte — pick one member of the organization to filter the audit log by.

  Searches `GET /users/search`, which the server limits to the caller's own organization and
  which returns a masked address, never a real one. Only the uuid is sent on; the server still
  refuses a uuid outside the organization.
-->
<script lang="ts">
  import { onDestroy } from 'svelte';
  import { anchoredPanel } from '$lib/actions/anchoredPanel';
  import { GroupsApi } from '$lib/api/groups';
  import type { UserSearchResult } from '$lib/types/groups';
  import { createDebouncedHandler } from '$lib/utils/debounce';
  import { t } from '$stores/app/locale';

  export let userUuid = '';
  export let userLabel = '';

  let query = '';
  let results: UserSearchResult[] = [];
  let searching = false;
  let inputElement: HTMLInputElement | undefined;
  const debounced = createDebouncedHandler(() => search(), 300);

  onDestroy(() => debounced.cleanup());

  function onInput() {
    debounced.cleanup();
    if (query.trim().length < 2) {
      results = [];
      return;
    }
    debounced.trigger();
  }

  async function search() {
    searching = true;
    try {
      results = await GroupsApi.searchUsers(query.trim());
    } catch (error) {
      console.error('Member search failed:', error);
      results = [];
    } finally {
      searching = false;
    }
  }

  function pick(user: UserSearchResult) {
    userUuid = user.uuid;
    userLabel = user.full_name || user.masked_email;
    query = '';
    results = [];
  }

  function clear() {
    userUuid = '';
    userLabel = '';
  }
</script>

<div class="picker">
  <span class="label-text" id="audit-user-label">{$t('orgAudit.userFilter')}</span>
  {#if userUuid}
    <span class="chip">
      <span class="chip-name">{userLabel}</span>
      <button type="button" class="chip-clear" aria-label={$t('common.clear')} on:click={clear}>
        &times;
      </button>
    </span>
  {:else}
    <input
      type="search"
      aria-labelledby="audit-user-label"
      placeholder={$t('orgAudit.userPlaceholder')}
      bind:this={inputElement}
      bind:value={query}
      on:input={onInput}
    />
    {#if results.length > 0 || searching}
      <ul
        class="results"
        use:anchoredPanel={{ anchor: inputElement ?? null, width: 'anchor', minWidth: 224 }}
      >
        {#if searching}
          <li class="hint">{$t('settings.auditLog.loadingShort')}</li>
        {/if}
        {#each results as user (user.uuid)}
          <li>
            <button type="button" on:click={() => pick(user)}>
              <span>{user.full_name || user.masked_email}</span>
              {#if user.full_name}<span class="sub" dir="ltr">{user.masked_email}</span>{/if}
            </button>
          </li>
        {/each}
      </ul>
    {/if}
  {/if}
</div>

<style>
  .picker {
    display: flex;
    flex-direction: column;
    gap: var(--space-0-5);
    font-size: var(--settings-badge-size);
  }

  .label-text {
    color: var(--text-secondary);
    font-size: var(--settings-badge-size);
  }

  input {
    padding: var(--space-1) var(--space-1-5);
    font-size: var(--settings-badge-size);
    height: 1.75rem;
    min-width: 11rem;
  }

  .chip {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1-5);
    height: 1.75rem;
    padding: 0 var(--space-2);
    border-radius: var(--radius-md);
    background: var(--surface-color);
    border: 1px solid var(--border-color);
    color: var(--text-color);
  }

  .chip-clear {
    background: none;
    border: none;
    cursor: pointer;
    color: var(--text-secondary);
    font-size: var(--font-size-base);
    line-height: 1;
    padding: 0;
  }

  .chip-clear:hover {
    color: var(--text-color);
  }

  /* Placed by anchoredPanel: fixed on <body>, flips above / caps max-height to the room. */
  .results {
    overflow-y: auto;
    margin: 0;
    padding: var(--space-1);
    list-style: none;
    background: var(--surface-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    box-shadow: var(--shadow-lg);
  }

  .results button {
    display: flex;
    flex-direction: column;
    width: 100%;
    text-align: start;
    padding: var(--space-1) var(--space-2);
    background: none;
    border: none;
    border-radius: var(--radius-sm);
    cursor: pointer;
    color: var(--text-color);
    font-size: var(--settings-badge-size);
  }

  .results button:hover {
    background: var(--button-hover);
  }

  .sub,
  .hint {
    color: var(--text-secondary);
    font-size: var(--settings-badge-size);
  }

  .hint {
    padding: var(--space-1) var(--space-2);
  }
</style>
