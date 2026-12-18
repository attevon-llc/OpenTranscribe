<!--
  PurgeReport.svelte — what a purge task reported: where it stands, how much each store lost, whether
  the check that follows found anything still there, and the audit events that record it.

  Counts only, never a name. A purge that left something is a failure and a check that could not
  run is "not verified", never "clean" (`purgeVerification`). Shared by the typed-PURGE dialog, the
  withdrawal of a profile's consent and the deletion of a profile, so all three tell the same story.
-->
<script lang="ts">
  import {
    PURGE_REASON_FILES_PROTECTED,
    PURGE_REASON_INTERRUPTED,
    isTerminalPurgeState,
    type PurgeStatus,
  } from '$lib/api/privacy';
  import {
    purgeCountTotal,
    purgeProtectedTotal,
    purgeStoreTotal,
    purgeVerification,
  } from '$lib/settings/privacyPolicy';
  import { t } from '$stores/app/locale';

  export let status: PurgeStatus;
  /** True while the caller is still polling; false once it stopped without a terminal state. */
  export let following = false;

  $: finished = isTerminalPurgeState(status.status);
  $: verification = purgeVerification(status);
  $: protectedTotal = purgeProtectedTotal(status.counts);
</script>

<div class="progress" aria-live="polite">
  {#if status.status === 'completed'}
    <p>{$t('privacy.purge.completed', { total: purgeCountTotal(status.counts) })}</p>
  {:else if status.status === 'failed' && status.reason === PURGE_REASON_FILES_PROTECTED}
    <p role="status" data-testid="purge-all-protected">{$t('privacy.purge.allProtected')}</p>
  {:else if status.status === 'failed' && status.reason === PURGE_REASON_INTERRUPTED}
    <p class="error" role="alert" data-testid="purge-interrupted">
      {$t('privacy.purge.interrupted')}
    </p>
  {:else if status.status === 'failed'}
    <p class="error" role="alert">{$t('privacy.purge.failed')}</p>
  {:else if status.status === 'skipped'}
    <p>{$t('privacy.purge.skipped')}</p>
  {:else}
    <p>{$t('privacy.purge.running')}</p>
  {/if}
  {#if finished && status.counts}
    <ul class="results" data-testid="purge-results" aria-label={$t('privacy.purge.resultsLabel')}>
      <li>
        {$t('privacy.purge.storePostgres', { count: purgeStoreTotal(status.counts, 'postgres') })}
      </li>
      <li>
        {$t('privacy.purge.storeOpensearch', {
          count: purgeStoreTotal(status.counts, 'opensearch'),
        })}
      </li>
      {#if protectedTotal > 0}
        <li data-testid="purge-protected">
          {$t('privacy.purge.protectedSkipped', { count: protectedTotal })}
        </li>
      {/if}
    </ul>
  {/if}
  {#if finished && verification}
    {#if verification.state === 'verified'}
      <p class="verified" data-testid="purge-verification">
        {$t('privacy.purge.residualOk')}
      </p>
    {:else if verification.state === 'verified_except_protected'}
      <p class="verified" data-testid="purge-verification">
        {$t('privacy.purge.residualOkExceptProtected')}
      </p>
    {:else if verification.state === 'remaining'}
      <p class="error" role="alert" data-testid="purge-verification">
        {$t('privacy.purge.residualFound', { count: verification.remaining })}
      </p>
    {:else if verification.state === 'unverified'}
      <p class="error" role="alert" data-testid="purge-verification">
        {$t('privacy.purge.residualUnverified', { count: verification.unverified })}
      </p>
    {/if}
  {/if}
  {#if finished && (status.audit ?? []).length > 0}
    <div class="kept" data-testid="purge-audit">
      <p>{$t('privacy.purge.auditRef', { task: status.task_id })}</p>
      <ul class="events">
        {#each status.audit as ref (ref.event_type)}
          <li><code dir="ltr">{ref.event_type}</code></li>
        {/each}
      </ul>
    </div>
  {/if}
  {#if !finished && !following}
    <p class="kept">{$t('privacy.purge.stillRunning')}</p>
  {/if}
</div>

<style>
  p {
    margin: 0;
    line-height: 1.5;
  }

  .progress {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  .kept {
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
  }

  .error {
    color: var(--error-text);
  }

  .verified {
    color: var(--color-success-text);
  }

  .results {
    margin: 0;
    padding-inline-start: var(--space-5);
    line-height: 1.5;
  }

  .events {
    margin: var(--space-1) 0 0;
    padding: 0;
    list-style: none;
  }

  code {
    font-size: var(--font-size-sm);
    background: var(--surface-secondary);
    border-radius: var(--radius-sm);
    padding: 0 var(--space-1);
    white-space: nowrap;
  }
</style>
