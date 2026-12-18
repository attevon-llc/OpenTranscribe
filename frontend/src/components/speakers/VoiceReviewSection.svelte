<script lang="ts">
  /**
   * "Voice review": the questions the voiceprint upgrade could not settle alone (a rematch that
   * disagrees with a person's choice, a weak or unclear voice, missing media). Everything shown,
   * including which answers are offered and the confidence text, comes from the API; a 409 shows
   * the server's fixed message. Renders nothing while there is nothing open.
   */
  import { createEventDispatcher, onMount } from 'svelte';
  import { translateSpeakerLabel } from '$lib/i18n';
  import {
    SPEAKER_REVIEW_ACTION_KEYS,
    SPEAKER_REVIEW_NOTE_KEYS,
    SPEAKER_REVIEW_REASON_KEYS,
    labelFor,
  } from '$lib/i18n/keyMaps';
  import {
    listSpeakerReviews,
    resolveSpeakerReview,
    type ReviewAction,
    type SpeakerReviewItem,
  } from '$lib/api/voiceprintUpgrade';
  import { getErrorMessage } from '$lib/utils/apiError';
  import { audioPlaybackStore } from '$stores/speakers/audioPlaybackStore';
  import { t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';

  /** Open reviews loaded so far; the inbox reads it to decide whether it is really empty. */
  export let count = 0;

  const dispatch = createEventDispatcher();
  let items: SpeakerReviewItem[] = [];
  let nextCursor: string | null = null;
  let loadingMore = false;
  let busy = new Set<string>();

  $: count = items.length;

  async function load(cursor?: string | null) {
    loadingMore = true;
    try {
      const page = await listSpeakerReviews(cursor);
      items = cursor ? [...items, ...page.items] : page.items;
      nextCursor = page.next_cursor;
    } catch {
      // The classic inbox below still works; a failed read just shows no section.
    } finally {
      loadingMore = false;
    }
  }

  async function answer(item: SpeakerReviewItem, action: ReviewAction) {
    if (busy.has(item.uuid)) return;
    busy = new Set(busy).add(item.uuid);
    try {
      const result = await resolveSpeakerReview(item.uuid, action);
      // `reembed_queued` leaves the review open until a new voiceprint lands.
      if (result.outcome === 'resolved') items = items.filter((i) => i.uuid !== item.uuid);
      else toastStore.info($t('speakers.review.reembedQueued'));
    } catch (err) {
      toastStore.error(getErrorMessage(err));
    } finally {
      busy = new Set([...busy].filter((uuid) => uuid !== item.uuid));
    }
  }

  const playing = (item: SpeakerReviewItem, store: typeof $audioPlaybackStore) =>
    store.activeSpeakerUuid === item.speaker_uuid && store.isPlaying;

  onMount(() => void load());
</script>

{#if items.length > 0}
  <section class="voice-review" data-testid="voice-review" aria-labelledby="voice-review-heading">
    <h3 id="voice-review-heading" class="heading">{$t('speakers.review.title')}</h3>
    <p class="intro">{$t('speakers.review.intro')}</p>
    <ul class="list">
      {#each items as item (item.uuid)}
        <li class="row" data-testid="voice-review-item">
          {#if item.preview_url}
            <button
              type="button"
              class="preview"
              class:playing={playing(item, $audioPlaybackStore)}
              title={$t('speakers.inbox.previewTitle')}
              aria-label={$t('speakers.inbox.previewTitle')}
              on:click={() => dispatch('preview', { speaker_uuid: item.speaker_uuid })}
              on:mouseenter={() => dispatch('prefetch', { speaker_uuid: item.speaker_uuid })}
            >
              <svg
                width="18"
                height="18"
                viewBox="0 0 24 24"
                fill="currentColor"
                aria-hidden="true"
              >
                <path
                  d="M8 5.14v13.72a1 1 0 0 0 1.5.86l11.04-6.86a1 1 0 0 0 0-1.72L9.5 4.28a1 1 0 0 0-1.5.86z"
                />
              </svg>
            </button>
          {/if}
          <div class="info">
            <div class="name">{translateSpeakerLabel(item.speaker_label)}</div>
            <div class="reason">{labelFor($t, SPEAKER_REVIEW_REASON_KEYS, item.reason)}</div>
            <div class="meta">
              {#if item.file_title}<span>{item.file_title}</span>{/if}
              {#if item.current_profile_name}
                <span>{$t('speakers.review.current', { name: item.current_profile_name })}</span>
              {/if}
              {#if item.candidate_profile_name}
                <span>
                  {$t('speakers.review.candidate', { name: item.candidate_profile_name })}
                  {#if item.confidence_display}<bdi dir="ltr" class="confidence">
                      {item.confidence_display}
                    </bdi>{/if}
                </span>
              {/if}
            </div>
            {#if item.note}
              <div class="note">{labelFor($t, SPEAKER_REVIEW_NOTE_KEYS, item.note)}</div>
            {/if}
          </div>
          <div class="actions">
            {#each item.actions as action (action)}
              <button
                type="button"
                class="btn btn-secondary action"
                data-action={action}
                disabled={busy.has(item.uuid)}
                on:click={() => answer(item, action)}
              >
                {labelFor($t, SPEAKER_REVIEW_ACTION_KEYS, action)}
              </button>
            {/each}
          </div>
        </li>
      {/each}
    </ul>
    {#if nextCursor}
      <button
        type="button"
        class="btn btn-secondary more"
        disabled={loadingMore}
        on:click={() => load(nextCursor)}
      >
        {$t('speakers.review.loadMore')}
      </button>
    {/if}
  </section>
{/if}

<style>
  .voice-review {
    margin-bottom: var(--space-4);
  }

  .heading {
    margin: 0 0 var(--space-1);
    font-size: var(--font-size-base);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .intro {
    margin: 0 0 var(--space-3);
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .list {
    list-style: none;
    margin: 0;
    padding: 0;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    overflow: hidden;
  }

  .row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-3);
    padding: var(--space-3) var(--space-4);
    background: var(--card-background);
  }

  .row + .row {
    border-top: 1px solid var(--border-color);
  }

  .preview {
    flex: none;
    width: 36px;
    height: 36px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-round);
    background: var(--hover-color);
    color: var(--text-color);
    cursor: pointer;
  }

  .preview.playing {
    color: var(--primary-on-surface);
  }

  .info {
    flex: 1 1 240px;
    min-width: 0;
  }

  .name {
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .reason {
    font-size: var(--font-size-sm);
    color: var(--text-color);
  }

  .meta {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-3);
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
  }

  .confidence {
    font-weight: var(--font-weight-semibold);
  }

  .note {
    margin-top: var(--space-1);
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
  }

  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
  }

  .more {
    margin-top: var(--space-3);
  }
</style>
