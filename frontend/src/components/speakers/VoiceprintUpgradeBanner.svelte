<script lang="ts">
  /**
   * App-level notice while the speaker-voice upgrade runs (v0.8.0). Reads once on mount and on the
   * realtime frame; the percent and the open-review count are the API's. Dismissible for the
   * session. Fixed under the navbar and the erasure notice, publishing its height so the layout
   * offsets its content (same contract as `ErasureRequestBanner`).
   */
  import { onDestroy, onMount } from 'svelte';
  import { resolve } from '$app/paths';
  import { getUpgradeBanner, type VoiceprintUpgradeBanner } from '$lib/api/voiceprintUpgrade';
  import { t } from '$stores/app/locale';

  const DISMISSED_KEY = 'voiceprintUpgradeBannerDismissed';
  const FRAME_EVENT = 'voiceprint-upgrade-update';

  let banner: VoiceprintUpgradeBanner | null = null;
  let dismissed = readDismissed();
  let height = 0;

  function readDismissed(): boolean {
    try {
      return sessionStorage.getItem(DISMISSED_KEY) === '1';
    } catch {
      return false;
    }
  }

  function dismiss() {
    dismissed = true;
    try {
      sessionStorage.setItem(DISMISSED_KEY, '1');
    } catch {
      // The notice stays hidden for this page view even without storage.
    }
  }

  async function refresh() {
    try {
      banner = await getUpgradeBanner();
    } catch {
      // A notice is not worth an error; the Speakers page reports its own load failures.
      banner = null;
    }
  }

  function measure(node: HTMLElement) {
    const update = () => (height = node.offsetHeight);
    update();
    if (typeof ResizeObserver === 'undefined') return {};
    const observer = new ResizeObserver(update);
    observer.observe(node);
    return { destroy: () => observer.disconnect() };
  }

  $: visible = Boolean(banner?.show) && !dismissed;
  $: if (typeof document !== 'undefined') {
    document.documentElement.style.setProperty(
      '--voiceprint-banner-height',
      `${visible ? height : 0}px`
    );
  }

  // A DOM listener ignores what it returns; refresh() reports its own errors.
  const onFrame = () => void refresh();

  onMount(() => {
    void refresh();
    window.addEventListener(FRAME_EVENT, onFrame);
  });
  onDestroy(() => {
    if (typeof window === 'undefined') return;
    window.removeEventListener(FRAME_EVENT, onFrame);
    document.documentElement.style.removeProperty('--voiceprint-banner-height');
  });
</script>

{#if visible && banner}
  <div class="upgrade-banner" role="status" data-testid="voiceprint-upgrade-banner" use:measure>
    <span>
      {$t('voiceprintUpgrade.banner.message', { percent: banner.percent })}
      {#if banner.my_open_reviews > 0}
        {$t('voiceprintUpgrade.banner.reviews', { count: banner.my_open_reviews })}
      {/if}
    </span>
    {#if banner.my_open_reviews > 0}
      <a class="review-link" href={resolve('/speakers?tab=inbox')}>
        {$t('voiceprintUpgrade.banner.openReviews')}
      </a>
    {/if}
    <button
      type="button"
      class="dismiss"
      on:click={dismiss}
      aria-label={$t('voiceprintUpgrade.banner.dismiss')}
    >
      {$t('voiceprintUpgrade.banner.dismiss')}
    </button>
  </div>
{/if}

<style>
  .upgrade-banner {
    position: fixed;
    inset-inline: 0;
    top: calc(
      var(--navbar-height) + env(safe-area-inset-top, 0px) + var(--support-banner-height) +
        var(--demo-banner-height) + var(--erasure-banner-height)
    );
    z-index: calc(var(--z-navbar) - 60);
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: center;
    gap: var(--space-3);
    padding: var(--space-1-5) var(--space-4);
    font-size: var(--font-size-sm);
    background: var(--info-bg);
    color: var(--info-text);
    border-bottom: 1px solid var(--info-color);
  }

  .review-link,
  .dismiss {
    background: none;
    border: none;
    padding: 0;
    cursor: pointer;
    color: inherit;
    text-decoration: underline;
    font: inherit;
  }
</style>
