<!--
  PickerCollectionsTab.svelte — pick whole collections.

  Selecting a collection is scope-by-reference: the backend expands it to files
  at query time, so a recording added to the collection later is automatically in
  scope for an existing conversation.
-->
<script lang="ts">
  import './picker-list.css';
  import { createEventDispatcher, onMount } from 'svelte';
  import { CollectionsApi } from '$lib/api/collections';
  import { t } from '$stores/locale';
  import Spinner from '$components/ui/Spinner.svelte';

  export let selected: string[] = [];

  const dispatch = createEventDispatcher<{ change: string[] }>();

  interface PickerCollection {
    uuid: string;
    name: string;
    media_count?: number;
  }

  let collections: PickerCollection[] = [];
  let loading = true;
  let filter = '';

  $: selectedSet = new Set(selected);
  $: visible = filter.trim()
    ? collections.filter((collection) =>
        collection.name.toLowerCase().includes(filter.trim().toLowerCase())
      )
    : collections;

  onMount(async () => {
    try {
      collections = await CollectionsApi.list('all');
    } catch {
      collections = [];
    } finally {
      loading = false;
    }
  });

  function toggle(uuid: string): void {
    dispatch(
      'change',
      selectedSet.has(uuid) ? selected.filter((id) => id !== uuid) : [...selected, uuid]
    );
  }
</script>

<div class="picker-tab">
  {#if loading}
    <div class="loading"><Spinner label={$t('common.loading')} size="small" /></div>
  {:else}
    <input
      class="collection-filter"
      type="search"
      bind:value={filter}
      placeholder={$t('chat.picker.searchCollections')}
      aria-label={$t('chat.picker.searchCollections')}
    />

    <ul class="picker-list" data-testid="picker-collections-list">
      {#each visible as collection (collection.uuid)}
        <li>
          <label class="picker-row">
            <input
              type="checkbox"
              checked={selectedSet.has(collection.uuid)}
              on:change={() => toggle(collection.uuid)}
              data-testid="picker-collection-checkbox"
            />
            <span class="row-label">{collection.name}</span>
            {#if collection.media_count !== undefined}
              <span class="row-count">{collection.media_count}</span>
            {/if}
          </label>
        </li>
      {/each}

      {#if visible.length === 0}
        <li class="empty">{$t('chat.picker.emptyCollections')}</li>
      {/if}
    </ul>
  {/if}
</div>

<style>
  .picker-tab {
    display: flex;
    flex-direction: column;
    min-height: 0;
  }

  .loading {
    display: flex;
    justify-content: center;
    padding: var(--space-8) 0;
  }

  .collection-filter {
    width: 100%;
    margin-bottom: var(--space-2-5);
  }

  .picker-list {
    max-height: 46vh;
  }
</style>
