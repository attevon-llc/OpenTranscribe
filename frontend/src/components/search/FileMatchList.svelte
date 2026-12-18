<script lang="ts">
  /**
   * Every match of a search in this file, in time order ("Show all matches in this file",
   * #1076 SQ-P). Opened from a result card's link (`?q=`); pages with the server's opaque
   * cursor ("Show more"), never an offset. Each row seeks the player to its time. When the
   * server's point in time expired (410) the list restarts from the top. The parent keys it on
   * (file, query), so a new query is a new list.
   */
  import { createEventDispatcher, onDestroy, onMount } from 'svelte';
  import SanitizedHtml from '$components/ui/SanitizedHtml.svelte';
  import { t } from '$stores/app/locale';
  import { formatClock } from '$lib/utils/formatting';
  import { translateSpeakerLabel } from '$lib/i18n';
  import { isRequestCancelled } from '$lib/axios';
  import { isExpiredCursor, listFileMatches, type FileMatch } from '$lib/api/searchOccurrences';

  export let fileUuid: string;
  export let query: string;

  const dispatch = createEventDispatcher<{ seekTo: { time: number } }>();

  let matches: FileMatch[] = [];
  let total: number | null = null;
  let nextCursor: string | null = null;
  let loading = false;
  let failed = false;
  let open = true;
  let controller: AbortController | null = null;

  async function load(cursor: string | null): Promise<void> {
    controller?.abort();
    controller = new AbortController();
    loading = true;
    failed = false;
    try {
      const page = await listFileMatches(query, fileUuid, cursor, controller.signal);
      matches = cursor ? [...matches, ...page.occurrences] : page.occurrences;
      total = page.total;
      nextCursor = page.next_cursor ?? null;
    } catch (error) {
      if (isRequestCancelled(error)) return;
      if (cursor && isExpiredCursor(error)) {
        await load(null);
        return;
      }
      failed = true;
    } finally {
      loading = false;
    }
  }

  onMount(() => {
    if (fileUuid && query.trim()) void load(null);
  });

  onDestroy(() => controller?.abort());
</script>

{#if query.trim()}
  <section class="file-matches" aria-labelledby="file-matches-title">
    <button
      type="button"
      class="file-matches-toggle"
      aria-expanded={open}
      aria-controls="file-matches-list"
      on:click={() => (open = !open)}
    >
      <span id="file-matches-title">
        {total === null
          ? $t('fileMatches.titleLoading')
          : $t('fileMatches.title', { count: total })}
      </span>
    </button>
    {#if open}
      <div id="file-matches-list">
        {#if failed}
          <p class="file-matches-note" role="alert">{$t('fileMatches.error')}</p>
        {:else if total === 0}
          <p class="file-matches-note">{$t('fileMatches.empty')}</p>
        {/if}
        {#if matches.length}
          <ol class="file-matches-items">
            {#each matches as match (match.chunk_index)}
              <li>
                <button
                  type="button"
                  class="file-match"
                  title={$t('fileMatches.seek', { time: formatClock(match.start_time) })}
                  on:click={() => dispatch('seekTo', { time: match.start_time })}
                >
                  <span class="file-match-time">{formatClock(match.start_time)}</span>
                  {#if match.speaker}
                    <span class="file-match-speaker" dir="auto">
                      {translateSpeakerLabel(match.speaker)}
                    </span>
                  {/if}
                  <span class="file-match-snippet" dir="auto">
                    <SanitizedHtml html={match.snippet} />
                  </span>
                </button>
              </li>
            {/each}
          </ol>
        {/if}
        {#if nextCursor}
          <button
            type="button"
            class="file-matches-more"
            disabled={loading}
            on:click={() => load(nextCursor)}
          >
            {loading
              ? $t('fileMatches.loading')
              : $t('fileMatches.loadMore', { shown: matches.length, count: total ?? 0 })}
          </button>
        {/if}
      </div>
    {/if}
  </section>
{/if}

<style>
  .file-matches {
    margin-block-end: var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--surface-color);
  }

  .file-matches-toggle {
    width: 100%;
    padding: var(--space-2) var(--space-3);
    border: 0;
    background: transparent;
    color: var(--text-color);
    font-weight: var(--font-weight-medium);
    text-align: start;
    cursor: pointer;
  }

  .file-matches-items {
    max-height: 16rem;
    margin: 0;
    padding: 0;
    overflow-y: auto;
    list-style: none;
  }

  .file-match {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
    width: 100%;
    padding: var(--space-1-5) var(--space-3);
    border: 0;
    border-block-start: 1px solid var(--border-color);
    background: transparent;
    color: var(--text-color);
    text-align: start;
    cursor: pointer;
  }

  .file-match:hover {
    background: var(--hover-color);
  }

  .file-match-time {
    font-family: var(--font-mono);
    font-size: var(--font-size-xs);
    color: var(--primary-on-surface);
  }

  .file-match-speaker {
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-medium);
    color: var(--text-secondary);
  }

  .file-match-snippet {
    flex-basis: 100%;
    font-size: var(--font-size-sm);
    line-height: var(--line-height-body);
    overflow-wrap: anywhere;
  }

  .file-matches-note {
    margin: 0;
    padding: var(--space-2) var(--space-3);
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .file-matches-more {
    width: 100%;
    padding: var(--space-2) var(--space-3);
    border: 0;
    border-block-start: 1px solid var(--border-color);
    background: transparent;
    color: var(--primary-on-surface);
    cursor: pointer;
  }

  .file-matches-more:disabled {
    cursor: default;
    opacity: 0.6;
  }

  .file-matches-toggle:focus-visible,
  .file-match:focus-visible,
  .file-matches-more:focus-visible {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: 2px;
  }
</style>
