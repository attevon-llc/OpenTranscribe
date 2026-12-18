<script lang="ts">
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  /**
   * The "Voiceprint upgrade" tab of Data & Storage: where the v0.8.0 speaker-voice upgrade stands
   * and, for a super admin, its controls. Every figure and string (percent, rate, ETA, which
   * buttons apply) is the API's; this renders and never recomputes. Locked (an admin) means no
   * request at all: the routes answer 403 and the panel must not provoke it.
   */
  import { onDestroy, onMount } from 'svelte';
  import Badge from '$components/ui/Badge.svelte';
  import ProgressBar from '$components/ui/ProgressBar.svelte';
  import RangeSlider from '$components/ui/RangeSlider.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import {
    UPGRADE_EXPORT_URLS,
    getUpgradeStatus,
    pauseUpgrade,
    resumeUpgrade,
    setUpgradeThrottle,
    stopUpgrade,
    type VoiceprintUpgradeStatus,
  } from '$lib/api/voiceprintUpgrade';
  import {
    VOICEPRINT_UPGRADE_COUNT_KEYS,
    VOICEPRINT_UPGRADE_PAUSE_REASON_KEYS,
    VOICEPRINT_UPGRADE_PHASE_KEYS,
    VOICEPRINT_UPGRADE_STATE_KEYS,
    keyFor,
    labelFor,
  } from '$lib/i18n/keyMaps';
  import { handleApiError } from '$lib/utils/apiError';
  import { t } from '$stores/app/locale';

  /** An admin (not super admin) sees the explanation, never the data. */
  export let locked = false;

  const POLL_MS = 30_000;
  const FRAME_EVENT = 'voiceprint-upgrade-update';

  let status: VoiceprintUpgradeStatus | null = null;
  let loading = !locked;
  let busy = false;
  let throttle = 100;
  let timer: ReturnType<typeof setInterval> | undefined;

  function apply(next: VoiceprintUpgradeStatus) {
    status = next;
    if (next.throttle_pct != null) throttle = next.throttle_pct;
  }

  async function refresh() {
    try {
      apply(await getUpgradeStatus());
    } catch (err) {
      handleApiError(err);
    } finally {
      loading = false;
    }
  }

  async function run(call: () => Promise<VoiceprintUpgradeStatus>) {
    if (busy) return;
    busy = true;
    try {
      apply(await call());
    } catch (err) {
      handleApiError(err);
    } finally {
      busy = false;
    }
  }

  // The export is a streamed attachment: navigating to it downloads without leaving the page.
  function download(kind: keyof typeof UPGRADE_EXPORT_URLS) {
    window.location.assign(UPGRADE_EXPORT_URLS[kind]);
  }

  // A DOM listener ignores what it returns; refresh() reports its own errors.
  const onFrame = () => void refresh();

  function pollIfVisible() {
    if (document.visibilityState === 'visible') void refresh();
  }

  onMount(() => {
    if (locked) return;
    void refresh();
    timer = setInterval(pollIfVisible, POLL_MS);
    window.addEventListener(FRAME_EVENT, onFrame);
    document.addEventListener('visibilitychange', pollIfVisible);
  });
  onDestroy(() => {
    clearInterval(timer);
    if (typeof window === 'undefined') return;
    window.removeEventListener(FRAME_EVENT, onFrame);
    document.removeEventListener('visibilitychange', pollIfVisible);
  });

  $: actions = status?.available_actions ?? [];
  $: counts = status?.counts ?? {};
  $: pauseKey = status?.pause_reason
    ? keyFor(VOICEPRINT_UPGRADE_PAUSE_REASON_KEYS, status.pause_reason, '')
    : '';
</script>

<div class="voiceprint-upgrade" data-testid="voiceprint-upgrade">
  <SettingsCard
    title={$t('voiceprintUpgrade.title')}
    description={$t('voiceprintUpgrade.description')}
  >
    <div class="voiceprint-upgrade-body">
      {#if locked}
        <div class="locked" data-testid="voiceprint-upgrade-locked">
          <p>{$t('voiceprintUpgrade.superAdminRequired')}</p>
        </div>
      {:else if loading}
        <SettingsSkeleton variant="dashboard" />
      {:else if status}
        <div class="state-row">
          <Badge
            variant={status.state === 'failed'
              ? 'error'
              : status.state === 'complete'
                ? 'success'
                : status.state === 'paused'
                  ? 'warning'
                  : 'info'}
            size="md"
          >
            {labelFor($t, VOICEPRINT_UPGRADE_STATE_KEYS, status.state)}
          </Badge>
          <span class="percent" data-testid="voiceprint-upgrade-percent" dir="ltr">
            {status.percent}%
          </span>
          {#if status.eta_display}
            <span class="muted">{$t('voiceprintUpgrade.eta', { eta: status.eta_display })}</span>
          {/if}
          {#if status.rate_display}
            <span class="muted">{$t('voiceprintUpgrade.rate', { rate: status.rate_display })}</span>
          {/if}
        </div>

        {#if pauseKey}
          <p class="notice" role="status">{$t(pauseKey)}</p>
        {/if}

        <ProgressBar percent={status.percent} ariaLabel={$t('voiceprintUpgrade.overall')} />

        {#if status.phases?.length}
          <div class="phases">
            {#each status.phases as phase (phase.phase)}
              <ProgressBar
                percent={phase.percent}
                label={`${labelFor($t, VOICEPRINT_UPGRADE_PHASE_KEYS, String(phase.phase))} (${
                  phase.done
                }/${phase.total})`}
              />
            {/each}
          </div>
        {/if}

        <dl class="counts">
          {#each Object.keys(VOICEPRINT_UPGRADE_COUNT_KEYS) as key (key)}
            {#if key in counts}
              <div>
                <dt>{labelFor($t, VOICEPRINT_UPGRADE_COUNT_KEYS, key)}</dt>
                <dd dir="ltr">{counts[key]}</dd>
              </div>
            {/if}
          {/each}
          {#if 'total' in counts}
            <div>
              <dt>{$t('voiceprintUpgrade.counts.total')}</dt>
              <dd dir="ltr">{counts.total}</dd>
            </div>
          {/if}
        </dl>

        {#if status.can_operate}
          <div class="controls">
            {#if actions.includes('pause')}
              <button class="btn btn-secondary" disabled={busy} on:click={() => run(pauseUpgrade)}>
                {$t('voiceprintUpgrade.pause')}
              </button>
            {/if}
            {#if actions.includes('resume')}
              <button class="btn btn-primary" disabled={busy} on:click={() => run(resumeUpgrade)}>
                {$t('voiceprintUpgrade.resume')}
              </button>
            {/if}
            {#if actions.includes('stop')}
              <button class="btn btn-secondary" disabled={busy} on:click={() => run(stopUpgrade)}>
                {$t('voiceprintUpgrade.stop')}
              </button>
            {/if}
          </div>

          <RangeSlider
            id="voiceprint-upgrade-throttle"
            label={$t('voiceprintUpgrade.throttle')}
            hint={$t('voiceprintUpgrade.throttleHint')}
            bind:value={throttle}
            min={5}
            max={100}
            step={5}
            disabled={busy}
            format={(v) => `${v}%`}
            on:change={() => run(() => setUpgradeThrottle(throttle))}
          />

          <div class="exports">
            <button class="btn btn-secondary" on:click={() => download('skipped')}>
              {$t('voiceprintUpgrade.exportSkipped')}
            </button>
            <button class="btn btn-secondary" on:click={() => download('review')}>
              {$t('voiceprintUpgrade.exportReview')}
            </button>
          </div>
        {/if}

        {#if status.engine_fingerprint}
          <details class="fingerprint">
            <summary>{$t('voiceprintUpgrade.engine')}</summary>
            <pre dir="ltr">{JSON.stringify(status.engine_fingerprint, null, 2)}</pre>
          </details>
        {/if}
      {/if}
    </div>
  </SettingsCard>
</div>

<style>
  .voiceprint-upgrade-body {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  .locked,
  .notice {
    padding: var(--space-3) var(--space-4);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--surface-color);
    color: var(--text-secondary);
  }

  .notice {
    background: var(--warning-bg);
    color: var(--warning-text);
    border-color: var(--warning-color);
  }

  .locked p {
    margin: 0;
  }

  .state-row,
  .controls,
  .exports {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-3);
  }

  .percent {
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .muted {
    color: var(--text-secondary);
    font-size: var(--settings-help-size);
  }

  .phases {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  .counts {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-4);
    margin: 0;
  }

  .counts dt {
    color: var(--text-secondary);
    font-size: var(--settings-badge-size);
  }

  .counts dd {
    margin: 0;
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .fingerprint summary {
    cursor: pointer;
    color: var(--text-secondary);
    font-size: var(--settings-help-size);
  }

  .fingerprint pre {
    overflow-x: auto;
    padding: var(--space-2) var(--space-3);
    background: var(--hover-color);
    border-radius: var(--radius-md);
    font-size: var(--settings-badge-size);
    color: var(--text-color);
  }
</style>
