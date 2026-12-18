<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { t } from '$stores/app/locale';
  import SpeakerInboxItem from '$components/speakers/SpeakerInboxItem.svelte';
  import VoiceReviewSection from '$components/speakers/VoiceReviewSection.svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import ListRowSkeleton from '$components/ui/ListRowSkeleton.svelte';
  import type { SpeakerInboxItem as InboxItem, SpeakerProfile } from '$lib/types/speakerCluster';

  export let loadingInbox = false;
  export let inboxItems: InboxItem[] = [];
  export let profiles: SpeakerProfile[] = [];
  export let inboxActionInProgress: Set<string> = new Set();
  export let inboxPage = 1;
  /** Keyset paging: is there a page before / after this one (no page count exists). */
  export let inboxHasPrevious = false;
  export let inboxHasNext = false;

  const dispatch = createEventDispatcher();
  let voiceReviewCount = 0;
</script>

<div class="tab-content">
  <VoiceReviewSection bind:count={voiceReviewCount} on:preview on:prefetch />
  <div class="inbox-hint">
    {$t('speakers.keyboard.hint')}
  </div>
  {#if loadingInbox}
    <ListRowSkeleton count={5} size="compact" />
  {:else if inboxItems.length === 0 && voiceReviewCount === 0}
    <EmptyState
      title={$t('speakers.inbox.emptyTitle')}
      description={profiles.length > 0
        ? $t('speakers.inbox.emptyAllVerified')
        : $t('speakers.inbox.emptyNoProfiles')}
      padding="60px 20px"
    >
      <svelte:fragment slot="icon">
        <svg
          width="48"
          height="48"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="1.5"
          style="color: var(--success-text); opacity: 0.7;"
        >
          <path d="M22 11.08V12a10 10 0 1 1-5.93-9.14" /><polyline points="22 4 12 14.01 9 11.01" />
        </svg>
      </svelte:fragment>
    </EmptyState>
  {:else if inboxItems.length > 0}
    <div class="inbox-list">
      {#each inboxItems as item (item.speaker_uuid)}
        <SpeakerInboxItem
          {item}
          {profiles}
          actionInProgress={inboxActionInProgress.has(item.speaker_uuid)}
          on:action
          on:preview
          on:prefetch
        />
      {/each}
    </div>

    {#if inboxHasPrevious || inboxHasNext}
      <div class="pagination">
        <button disabled={!inboxHasPrevious} on:click={() => dispatch('prevPage')}>
          {$t('speakers.pagination.prev')}
        </button>
        <span>{$t('pagination.page', { page: inboxPage })}</span>
        <button disabled={!inboxHasNext} on:click={() => dispatch('nextPage')}>
          {$t('speakers.pagination.next')}
        </button>
      </div>
    {/if}
  {/if}
</div>

<style>
  .inbox-hint {
    padding: var(--space-2) var(--space-4);
    background: var(--hover-color);
    border-radius: var(--radius-md);
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
    margin-bottom: var(--space-3);
  }

  .inbox-list {
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    overflow: hidden;
    max-width: 100%;
  }

  .pagination {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: var(--space-4);
    margin-top: var(--space-4);
    font-size: var(--font-size-md);
    color: var(--text-secondary);
  }

  .pagination button {
    padding: var(--space-1-5) var(--space-3-5);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--card-background);
    color: var(--text-color);
    cursor: pointer;
    box-shadow: none;
    font-size: var(--font-size-md);
  }

  .pagination button:disabled {
    opacity: 0.4;
    cursor: not-allowed;
  }

  .pagination button:hover:not(:disabled) {
    background: var(--hover-color);
    transform: none;
    box-shadow: none;
  }

  @media (max-width: 768px) {
    .inbox-hint {
      padding: var(--space-1-5) var(--space-3);
      font-size: var(--font-size-xs);
    }

    .pagination {
      gap: var(--space-2);
      font-size: var(--font-size-sm);
    }

    .pagination button {
      padding: var(--space-1-5) var(--space-2-5);
      font-size: var(--font-size-sm);
    }
  }
</style>
