<script lang="ts">
  import { createEventDispatcher, onDestroy } from 'svelte';
  import axiosInstance from '$lib/axios';
  import { t } from '$stores/app/locale';
  import { getErrorCode } from '$lib/utils/apiError';

  /** Searches finding fewer files than this offer a correction (backend SEARCH_DIDYOUMEAN_MAX_RESULTS). */
  export const MAX_RESULTS = 3;
  export let query = '';
  export let resultCount = 0;
  export let loading = false;

  const dispatch = createEventDispatcher<{ apply: string }>();
  let suggestion = '';
  let controller: AbortController | null = null;
  let requestedFor = '';

  $: void maybeFetch(query, resultCount, loading);

  async function maybeFetch(q: string, count: number, busy: boolean) {
    const text = q.trim();
    if (busy || text.length < 3 || count >= MAX_RESULTS) {
      suggestion = '';
      requestedFor = '';
      return;
    }
    if (requestedFor === text) return;
    requestedFor = text;
    controller?.abort();
    controller = new AbortController();
    try {
      const res = await axiosInstance.get('/search/did-you-mean', {
        params: { q: text },
        signal: controller.signal,
      });
      suggestion = res.data?.suggestion?.text ?? '';
    } catch (e: unknown) {
      if (getErrorCode(e) === 'ERR_CANCELED') return;
      suggestion = '';
    }
  }

  onDestroy(() => controller?.abort());
</script>

{#if suggestion}
  <p class="did-you-mean" data-testid="did-you-mean">
    {$t('search.didYouMean')}
    <button type="button" class="dym-link" on:click={() => dispatch('apply', suggestion)}>
      {suggestion}
    </button>
  </p>
{/if}

<style>
  .did-you-mean {
    margin: var(--space-2) 0 0;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .dym-link {
    padding: 0;
    border: none;
    background: none;
    color: var(--primary-on-surface);
    font: inherit;
    font-weight: var(--font-weight-medium);
    text-decoration: underline;
    cursor: pointer;
  }
</style>
