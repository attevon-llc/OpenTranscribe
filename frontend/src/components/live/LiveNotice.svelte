<!--
  LiveNotice.svelte — the inline banner for a session that cannot go on, or went on with a
  limit (plan 3.6): all slots busy (with a countdown to try again, and "record now, transcribe
  after"), a refused microphone, a refused account, an engine error.
-->
<script lang="ts">
  import { createEventDispatcher, onDestroy } from 'svelte';
  import { t } from '$stores/app/locale';
  import Banner from '$components/ui/Banner.svelte';
  import Button from '$components/ui/Button.svelte';
  import { failureCopy, retryAfterSeconds } from '$lib/live/failureCopy';
  import type { LiveFailure } from '$stores/live/liveSession';

  export let failure: LiveFailure;

  const dispatch = createEventDispatcher<{ retry: void; recordonly: void }>();

  $: copy = failureCopy(failure);
  $: isBusy = failure.kind === 'busy' || failure.kind === 'no_slot';
  $: waitS = retryAfterSeconds(failure);

  let remaining = 0;
  let timer: ReturnType<typeof setInterval> | null = null;
  $: startCountdown(waitS);

  function startCountdown(seconds: number | null) {
    if (timer !== null) clearInterval(timer);
    timer = null;
    remaining = seconds ?? 0;
    if (remaining > 0) {
      timer = setInterval(() => {
        remaining -= 1;
        if (remaining <= 0 && timer !== null) {
          clearInterval(timer);
          timer = null;
        }
      }, 1000);
    }
  }

  onDestroy(() => {
    if (timer !== null) clearInterval(timer);
  });
</script>

<Banner tone={isBusy ? 'warning' : 'error'} testid="live-notice">
  <p class="title">{$t(copy.titleKey)}</p>
  {#if copy.hintKey}<p class="hint">{$t(copy.hintKey)}</p>{/if}
  {#if failure.kind === 'engine_error'}<p class="hint">{failure.message}</p>{/if}
  {#if isBusy}
    <div class="actions">
      <Button
        size="sm"
        variant="primary"
        disabled={remaining > 0}
        on:click={() => dispatch('retry')}
      >
        {remaining > 0 ? $t('live.busy.retry', { seconds: remaining }) : $t('live.busy.retryNow')}
      </Button>
      <Button size="sm" variant="secondary" on:click={() => dispatch('recordonly')}>
        {$t('live.busy.recordOnly')}
      </Button>
    </div>
  {:else}
    <div class="actions">
      <Button size="sm" variant="secondary" on:click={() => dispatch('retry')}>
        {$t('live.error.tryAgain')}
      </Button>
    </div>
  {/if}
</Banner>

<style>
  p {
    margin: 0;
  }
  .title {
    font-weight: var(--font-weight-medium);
  }
  .hint {
    margin-block-start: var(--space-1);
  }
  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
    margin-block-start: var(--space-2);
  }
</style>
