<script lang="ts">
  import { t } from '$stores/app/locale';

  interface Props {
    /** What the person typed. */
    typed: string;
    /** The existing tag it is close to. */
    name: string;
    busy?: boolean;
    /** `true` to use the existing tag, `false` to keep what was typed. */
    onanswer: (useExisting: boolean) => void;
  }

  const { typed, name, busy = false, onanswer }: Props = $props();
</script>

<div class="near-match" role="status" aria-live="polite">
  <p>{$t('tags.nearMatch.question', { name, typed })}</p>
  <div class="answers">
    <button
      type="button"
      class="btn btn-secondary btn-sm"
      disabled={busy}
      onclick={() => onanswer(true)}
    >
      {$t('tags.nearMatch.accept', { name })}
    </button>
    <button
      type="button"
      class="btn btn-secondary btn-sm"
      disabled={busy}
      onclick={() => onanswer(false)}
    >
      {$t('tags.nearMatch.decline', { typed })}
    </button>
  </div>
</div>

<style>
  .near-match {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    padding-block: var(--space-2-5);
    padding-inline: var(--space-3);
    border: 1px solid var(--warning-border);
    border-radius: var(--radius-lg);
    background: var(--warning-bg);
    font-size: var(--font-size-sm);
  }

  .near-match p {
    margin: 0;
  }

  .answers {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
  }
</style>
