<!--
  LiveSetupCard.svelte — the pre-flight card of a live session (plan 3.1), modelled on the
  Teams / Zoom pre-join screens: title, language, engine, microphone with a live level meter,
  the voiceprint statement, the recording notice and one Start button. Start stays disabled
  until the microphone has been allowed, so a session never starts deaf.

  It only collects choices and emits `start`; the session itself is `sessionController`.
-->
<script lang="ts">
  import { createEventDispatcher, onDestroy, onMount } from 'svelte';
  import { t, locale } from '$stores/app/locale';
  import Banner from '$components/ui/Banner.svelte';
  import Button from '$components/ui/Button.svelte';
  import LiveEngineSelect from '$components/live/LiveEngineSelect.svelte';
  import LiveLevelMeter from '$components/live/LiveLevelMeter.svelte';
  import VoiceprintConsentRow from '$components/privacy/VoiceprintConsentRow.svelte';
  import { LiveApi, type LiveEngineChoice, type LiveEngineInfo } from '$lib/api/live';
  import { liveLanguages, noEngineForLanguage } from '$lib/live/engineChoices';
  import { startMicPreview, type MicPreview } from '$lib/live/micPreview';
  import type { StartLiveRequest } from '$lib/live/sessionController';
  import { loadEffectivePrivacy } from '$stores/privacy/privacyPolicy';

  /** True while a start is in flight (requesting or connecting). */
  export let starting = false;

  const dispatch = createEventDispatcher<{ start: StartLiveRequest }>();

  let engines: LiveEngineInfo[] = [];
  let enginesLoaded = false;
  let title = '';
  let language = 'auto';
  let engine: LiveEngineChoice = 'auto';
  let consent = false;
  let voiceprintsOn = true;
  let devices: MediaDeviceInfo[] = [];
  let deviceId = '';
  let level = 0;
  let preview: MicPreview | null = null;
  let micState: 'idle' | 'asking' | 'ready' | 'denied' | 'missing' = 'idle';

  $: languages = liveLanguages(engines);
  $: noText = enginesLoaded && noEngineForLanguage(engines, language);
  $: names = new Intl.DisplayNames([$locale], { type: 'language' });
  const languageName = (code: string) => {
    try {
      return names.of(code) ?? code;
    } catch {
      return code;
    }
  };

  async function openPreview() {
    preview?.stop();
    preview = null;
    micState = 'asking';
    try {
      preview = await startMicPreview(deviceId, devices, (value) => (level = value));
      devices = preview.devices;
      micState = 'ready';
    } catch (error) {
      const name = error instanceof DOMException ? error.name : '';
      micState = name === 'NotFoundError' ? 'missing' : 'denied';
    }
  }

  function start() {
    // The preview must let go of the device before the capture opens it.
    preview?.stop();
    preview = null;
    dispatch('start', {
      language,
      engine,
      voiceprintConsent: !voiceprintsOn ? 'unset' : consent ? 'granted' : 'declined',
      title: title.trim() || undefined,
      deviceId,
      devices,
    });
  }

  onMount(() => {
    void LiveApi.listEngines()
      .then((list) => (engines = list))
      .catch(() => (engines = []))
      .finally(() => (enginesLoaded = true));
    void loadEffectivePrivacy().then((answer) => {
      voiceprintsOn = answer?.voiceprint_matching?.enabled !== false;
    });
  });

  onDestroy(() => preview?.stop());
</script>

<form class="setup" on:submit|preventDefault={start} data-testid="live-setup-card">
  <h2>{$t('live.setup.title')}</h2>

  <div class="field">
    <label for="live-title">{$t('live.setup.titleLabel')}</label>
    <input
      id="live-title"
      type="text"
      maxlength="255"
      bind:value={title}
      placeholder={$t('live.setup.titlePlaceholder')}
    />
  </div>

  <div class="field">
    <label for="live-language">{$t('live.setup.language')}</label>
    <select id="live-language" bind:value={language}>
      <option value="auto">{$t('live.setup.languageAuto')}</option>
      {#each languages as code (code)}
        <option value={code}>{languageName(code)}</option>
      {/each}
    </select>
  </div>

  {#if noText}
    <Banner tone="info" testid="live-no-engine-for-language">
      {$t('live.setup.noEngineForLanguage')}
    </Banner>
  {/if}

  <LiveEngineSelect {engines} {language} bind:value={engine} />

  <div class="field">
    <label for="live-mic">{$t('live.setup.microphone')}</label>
    <div class="mic-row">
      <select
        id="live-mic"
        bind:value={deviceId}
        on:change={openPreview}
        disabled={micState !== 'ready'}
      >
        <option value="">{$t('live.setup.microphoneDefault')}</option>
        {#each devices as device (device.deviceId)}
          <option value={device.deviceId}>{device.label || device.deviceId}</option>
        {/each}
      </select>
      <LiveLevelMeter {level} />
    </div>
    {#if micState === 'idle' || micState === 'asking'}
      <Button variant="secondary" size="sm" busy={micState === 'asking'} on:click={openPreview}>
        {$t('live.setup.allowMicrophone')}
      </Button>
    {:else if micState === 'denied'}
      <Banner tone="warning" testid="live-mic-denied">
        {$t('live.error.microphoneDenied')}
        {$t('live.error.microphoneDeniedHint')}
      </Banner>
    {:else if micState === 'missing'}
      <Banner tone="warning" testid="live-mic-missing">{$t('live.error.noMicrophone')}</Banner>
    {/if}
  </div>

  {#if voiceprintsOn}
    <VoiceprintConsentRow bind:checked={consent} />
  {/if}

  <p class="notice" data-testid="live-recording-notice">{$t('live.setup.notice')}</p>

  <Button
    type="submit"
    variant="primary"
    disabled={micState !== 'ready'}
    busy={starting}
    data-testid="live-start"
  >
    {starting ? $t('live.state.connecting') : $t('live.setup.start')}
  </Button>
</form>

<style>
  .setup {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
    max-inline-size: 560px;
    margin-inline: auto;
    padding: var(--space-6);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background: var(--card-bg);
  }
  h2 {
    margin: 0;
    font-size: var(--font-size-xl);
  }
  .field {
    display: flex;
    flex-direction: column;
    gap: var(--space-1-5);
  }
  label {
    color: var(--text-color);
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-medium);
  }
  .mic-row {
    display: flex;
    align-items: center;
    gap: var(--space-3);
  }
  .mic-row select {
    flex: 1;
  }
  .notice {
    margin: 0;
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
  }
</style>
