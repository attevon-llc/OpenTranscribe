<!--
  LiveEndCard.svelte — what the view shows once Stop was pressed (plan 3.7): the session is
  saved, the batch pass is refining the transcript, and the file can be opened. The view does
  not navigate by itself, so the user can read back first.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { t } from '$stores/app/locale';
  import Button from '$components/ui/Button.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import { formatDuration } from '$lib/utils/formatting';

  export let phase: 'ending' | 'refining' | 'ended';
  export let durationS = 0;
  export let speakerCount = 0;
  export let firstLine = '';
  export let fileUuid: string | null = null;

  const dispatch = createEventDispatcher<{ open: string; again: void }>();
</script>

<section class="end" data-testid="live-end-card" aria-labelledby="live-end-title">
  <h2 id="live-end-title">{phase === 'ended' ? $t('live.end.done') : $t('live.end.title')}</h2>

  {#if phase !== 'ended'}
    <p class="refining" data-testid="live-end-refining">
      <Spinner size="small" />
      {$t('live.end.refining')}
    </p>
  {/if}

  <dl>
    <div>
      <dt>{$t('live.end.duration')}</dt>
      <dd>{formatDuration(durationS)}</dd>
    </div>
    <div>
      <dt>{$t('live.end.speakers')}</dt>
      <dd>{speakerCount}</dd>
    </div>
  </dl>

  {#if firstLine}
    <p class="first-line"><span class="label">{$t('live.end.firstLine')}</span> {firstLine}</p>
  {/if}

  <div class="actions">
    {#if fileUuid}
      <Button
        variant="primary"
        on:click={() => dispatch('open', fileUuid ?? '')}
        data-testid="live-open-file"
      >
        {$t('live.end.openFile')}
      </Button>
    {/if}
    <Button variant="secondary" on:click={() => dispatch('again')}>
      {$t('live.end.newSession')}
    </Button>
  </div>
</section>

<style>
  .end {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    max-inline-size: 560px;
    margin-inline: auto;
    padding: var(--space-6);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background: var(--card-bg);
  }
  h2,
  p {
    margin: 0;
  }
  .refining {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    color: var(--text-secondary);
  }
  dl {
    display: flex;
    gap: var(--space-6);
    margin: 0;
  }
  dt {
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
  }
  dd {
    margin: 0;
    font-variant-numeric: tabular-nums;
    font-weight: var(--font-weight-medium);
  }
  .label {
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
  }
  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
  }
</style>
