<script lang="ts">
  import Toggle from '$components/ui/Toggle.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import { onMount, createEventDispatcher } from 'svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import axiosInstance from '$lib/axios';
  import { toastStore } from '$stores/toast';
  import { t, locale } from '$stores/locale';
  import { formatLanguageNames } from '$lib/utils/formatting';
  import { getErrorMessage } from '$lib/utils/apiError';
  import { getPipelineView } from '$lib/api/pipeline';
  import { PIPELINE_ISSUE_KEYS } from '$lib/settings/pipelineKeys';
  import { pipelineFailureKey } from '$lib/settings/pipelineIssues';
  import EngineIntro, { type SidecarStatus } from '$components/settings/EngineIntro.svelte';
  import EngineSettingRow from '$components/settings/EngineSettingRow.svelte';
  import ExpandableSection from '$components/ui/ExpandableSection.svelte';

  type SettingSource = 'db' | 'env' | 'default';

  interface EngineSettingValue<T> {
    value: T;
    source: SettingSource;
  }

  interface EngineSettingsResponse {
    diarizer_backend: EngineSettingValue<string>;
    diarizer_require_sidecar: EngineSettingValue<boolean>;
    boundary_smoothing_enabled: EngineSettingValue<boolean>;
    boundary_acoustic_recheck_enabled: EngineSettingValue<boolean>;
    boundary_acoustic_cosine_margin: EngineSettingValue<number>;
    boundary_acoustic_max_word_dur: EngineSettingValue<number>;
    /** Languages whose word times the engine re-times by forced alignment (absent on older servers). */
    forced_alignment_languages?: EngineSettingValue<string[]>;
    /** The languages with an alignment model: the ones the setting accepts. Not a setting. */
    forced_alignment_supported_languages?: string[];
    /** Read-only probe result; not a setting, so it has no source badge or reset. */
    diarizer_sidecar_status?: SidecarStatus;
  }

  type EngineSettingKey = Exclude<
    keyof EngineSettingsResponse,
    'diarizer_sidecar_status' | 'forced_alignment_supported_languages'
  >;

  const dispatch = createEventDispatcher<{ change: { hasChanges: boolean } }>();

  let loading = false;
  let saving = false;
  let resetInProgress: EngineSettingKey | null = null;

  // Current values from server
  let settings: EngineSettingsResponse | null = null;

  // Draft values (bound to form controls)
  let draftDiarizerBackend = 'native';
  let draftDiarizerRequireSidecar = false;
  let draftBoundarySmoothing = false;
  let draftAcousticRecheck = false;
  let draftAcousticCosineMargin = 0.05;
  let draftAcousticMaxWordDur = 1.0;
  let draftAlignLanguages: string[] = [];

  /** Order-free comparison of two language lists. */
  function sameLanguages(a: string[], b: string[]): boolean {
    return [...a].sort().join(',') === [...b].sort().join(',');
  }

  function toggleAlignLanguage(code: string, on: boolean) {
    draftAlignLanguages = on
      ? [...new Set([...draftAlignLanguages, code])]
      : draftAlignLanguages.filter((c) => c !== code);
  }

  // Lite has no local speaker detection engine to choose. The plan says so; asked once here
  // and never fatal, because the panel works without it.
  let isLite = false;
  // The re-check tuning (cosine margin, max word length) is detail most admins never open.
  let advancedOpen = false;

  onMount(async () => {
    await Promise.all([loadData(), loadMode()]);
  });

  async function loadMode() {
    try {
      isLite = (await getPipelineView()).deployment_mode === 'lite';
    } catch {
      isLite = false;
    }
  }

  async function loadData() {
    loading = true;
    try {
      const res = await axiosInstance.get<EngineSettingsResponse>('/admin/engine-settings');
      settings = res.data;
      draftDiarizerBackend = settings.diarizer_backend.value;
      draftDiarizerRequireSidecar = settings.diarizer_require_sidecar.value;
      draftBoundarySmoothing = settings.boundary_smoothing_enabled.value;
      draftAcousticRecheck = settings.boundary_acoustic_recheck_enabled.value;
      draftAcousticCosineMargin = settings.boundary_acoustic_cosine_margin.value;
      draftAcousticMaxWordDur = settings.boundary_acoustic_max_word_dur.value;
      draftAlignLanguages = [...(settings.forced_alignment_languages?.value ?? [])];
    } catch (err: unknown) {
      toastStore.error(getErrorMessage(err, $t('settings.engineSettings.loadFailed')), 5000);
    } finally {
      loading = false;
    }
  }

  async function save() {
    if (!settings) return;
    saving = true;

    // Only send keys where the draft differs from the current server value
    const payload: Partial<{
      diarizer_backend: string;
      diarizer_require_sidecar: boolean;
      boundary_smoothing_enabled: boolean;
      boundary_acoustic_recheck_enabled: boolean;
      boundary_acoustic_cosine_margin: number;
      boundary_acoustic_max_word_dur: number;
      forced_alignment_languages: string[];
    }> = {};

    if (draftDiarizerBackend !== settings.diarizer_backend.value) {
      payload.diarizer_backend = draftDiarizerBackend;
    }
    if (draftDiarizerRequireSidecar !== settings.diarizer_require_sidecar.value) {
      payload.diarizer_require_sidecar = draftDiarizerRequireSidecar;
    }
    if (draftBoundarySmoothing !== settings.boundary_smoothing_enabled.value) {
      payload.boundary_smoothing_enabled = draftBoundarySmoothing;
    }
    if (draftAcousticRecheck !== settings.boundary_acoustic_recheck_enabled.value) {
      payload.boundary_acoustic_recheck_enabled = draftAcousticRecheck;
    }
    if (Number(draftAcousticCosineMargin) !== settings.boundary_acoustic_cosine_margin.value) {
      payload.boundary_acoustic_cosine_margin = Number(draftAcousticCosineMargin);
    }
    if (Number(draftAcousticMaxWordDur) !== settings.boundary_acoustic_max_word_dur.value) {
      payload.boundary_acoustic_max_word_dur = Number(draftAcousticMaxWordDur);
    }

    const savedAlign = settings.forced_alignment_languages?.value ?? [];
    if (settings.forced_alignment_languages && !sameLanguages(draftAlignLanguages, savedAlign)) {
      payload.forced_alignment_languages = [...draftAlignLanguages].sort();
    }

    if (Object.keys(payload).length === 0) {
      toastStore.info($t('settings.engineSettings.saved'));
      saving = false;
      return;
    }

    try {
      await axiosInstance.post('/admin/engine-settings/update', payload);
      toastStore.success($t('settings.engineSettings.saved'));
      await loadData();
    } catch (err: unknown) {
      const refusal = pipelineFailureKey(err, 'settings.engineSettings.saveFailed');
      toastStore.error(
        refusal ? $t(refusal) : getErrorMessage(err, $t('settings.engineSettings.saveFailed')),
        5000
      );
    } finally {
      saving = false;
    }
  }

  async function resetKey(key: EngineSettingKey) {
    resetInProgress = key;
    try {
      await axiosInstance.delete(`/admin/engine-settings/${key}`);
      toastStore.success($t('settings.engineSettings.resetToDefault', { key }));
      await loadData();
    } catch (err: unknown) {
      toastStore.error(getErrorMessage(err, $t('settings.engineSettings.resetFailed', { key })), 5000);
    } finally {
      resetInProgress = null;
    }
  }

  $: isDirty = settings !== null && (
    draftDiarizerBackend !== settings.diarizer_backend.value ||
    draftDiarizerRequireSidecar !== settings.diarizer_require_sidecar.value ||
    draftBoundarySmoothing !== settings.boundary_smoothing_enabled.value ||
    draftAcousticRecheck !== settings.boundary_acoustic_recheck_enabled.value ||
    Number(draftAcousticCosineMargin) !== settings.boundary_acoustic_cosine_margin.value ||
    Number(draftAcousticMaxWordDur) !== settings.boundary_acoustic_max_word_dur.value ||
    !sameLanguages(draftAlignLanguages, settings.forced_alignment_languages?.value ?? [])
  );

  $: dispatch('change', { hasChanges: isDirty });
</script>

<div class="engine-settings provider-panel">
  {#if loading}
    <SettingsSkeleton variant="form" count={4} label={$t('settings.asrProvider.loading')} />
  {:else if settings}
    <div class="settings-form">
      <EngineIntro sidecarStatus={settings.diarizer_sidecar_status} />

      <h3 class="section-title">{$t('settings.engineSettings.diarizerHeading')}</h3>

      {#if isLite}
        <!-- Lite is cloud-only: the server refuses these two settings (local_diarization_unavailable). -->
        <p class="lite-note" data-testid="engine-lite-note">
          {$t(PIPELINE_ISSUE_KEYS.local_diarization_unavailable)}
        </p>
      {:else}

        <EngineSettingRow
          label={$t('settings.engineSettings.diarizerBackend')}
          labelFor="diarizer-backend"
          source={settings.diarizer_backend.source}
          resetting={resetInProgress === 'diarizer_backend'}
          disabled={saving}
          hint={$t('settings.engineSettings.diarizerBackendHint')}
          on:click={() => resetKey('diarizer_backend')}
        >
          <select
            id="diarizer-backend"
            bind:value={draftDiarizerBackend}
            class="form-select"
            disabled={saving || resetInProgress !== null}
          >
            <option value="native">{$t('settings.engineSettings.backendNative')}</option>
            <option value="pyannote">{$t('settings.engineSettings.backendPyannote')}</option>
          </select>
        </EngineSettingRow>

        <EngineSettingRow
          label={$t('settings.engineSettings.diarizerRequireSidecar')}
          source={settings.diarizer_require_sidecar.source}
          resetting={resetInProgress === 'diarizer_require_sidecar'}
          disabled={saving}
          on:click={() => resetKey('diarizer_require_sidecar')}
        >
          <div class="toggle-label">
            <Toggle id="diarizer-require-sidecar-input" checked={draftDiarizerRequireSidecar} onchange={(v) => (draftDiarizerRequireSidecar = v)} disabled={saving || resetInProgress !== null} />
            <label class="toggle-text help-text" for="diarizer-require-sidecar-input">{$t('settings.engineSettings.diarizerRequireSidecarHelp')}</label>
          </div>
        </EngineSettingRow>
      {/if}

      <h3 class="section-title boundary-heading">{$t('settings.engineSettings.boundaryHeading')}</h3>

      <EngineSettingRow
        label={$t('settings.engineSettings.boundarySmoothing')}
        source={settings.boundary_smoothing_enabled.source}
        resetting={resetInProgress === 'boundary_smoothing_enabled'}
        disabled={saving}
        on:click={() => resetKey('boundary_smoothing_enabled')}
      >
        <div class="toggle-label">
          <Toggle id="boundary-smoothing-input" checked={draftBoundarySmoothing} onchange={(v) => (draftBoundarySmoothing = v)} disabled={saving || resetInProgress !== null} />
          <label class="toggle-text help-text" for="boundary-smoothing-input">{$t('settings.engineSettings.boundarySmoothingHelp')}</label>
        </div>
      </EngineSettingRow>

      <EngineSettingRow
        label={$t('settings.engineSettings.boundaryAcousticRecheck')}
        source={settings.boundary_acoustic_recheck_enabled.source}
        resetting={resetInProgress === 'boundary_acoustic_recheck_enabled'}
        disabled={saving}
        on:click={() => resetKey('boundary_acoustic_recheck_enabled')}
      >
        <div class="toggle-label">
          <Toggle id="boundary-acoustic-recheck-input" checked={draftAcousticRecheck} onchange={(v) => (draftAcousticRecheck = v)} disabled={saving || resetInProgress !== null} />
          <label class="toggle-text help-text" for="boundary-acoustic-recheck-input">{$t('settings.engineSettings.boundaryAcousticRecheckHelp')}</label>
        </div>
        <p class="field-hint scope-note" data-testid="recheck-scope">
          {$t('settings.engineSettings.boundaryAcousticScope')}
        </p>
        <svelte:fragment slot="after">
          <ExpandableSection title={$t('settings.engineSettings.advancedToggle')} bind:expanded={advancedOpen}>
            <div class="advanced-fields">
              <EngineSettingRow
                label={$t('settings.engineSettings.boundaryAcousticCosineMargin')}
                labelFor="boundary-acoustic-cosine-margin"
                source={settings.boundary_acoustic_cosine_margin.source}
                resetting={resetInProgress === 'boundary_acoustic_cosine_margin'}
                disabled={saving}
                hint={$t('settings.engineSettings.boundaryAcousticCosineMarginHelp')}
                on:click={() => resetKey('boundary_acoustic_cosine_margin')}
              >
                <input
                  id="boundary-acoustic-cosine-margin"
                  type="number"
                  step="0.01"
                  min="0"
                  max="1"
                  class="form-input"
                  bind:value={draftAcousticCosineMargin}
                  disabled={saving || resetInProgress !== null || !draftAcousticRecheck}
                />
              </EngineSettingRow>

              <EngineSettingRow
                label={$t('settings.engineSettings.boundaryAcousticMaxWordDur')}
                labelFor="boundary-acoustic-max-word-dur"
                source={settings.boundary_acoustic_max_word_dur.source}
                resetting={resetInProgress === 'boundary_acoustic_max_word_dur'}
                disabled={saving}
                hint={$t('settings.engineSettings.boundaryAcousticMaxWordDurHelp')}
                on:click={() => resetKey('boundary_acoustic_max_word_dur')}
              >
                <input
                  id="boundary-acoustic-max-word-dur"
                  type="number"
                  step="0.1"
                  min="0.1"
                  max="5"
                  class="form-input"
                  bind:value={draftAcousticMaxWordDur}
                  disabled={saving || resetInProgress !== null || !draftAcousticRecheck}
                />
              </EngineSettingRow>
            </div>
          </ExpandableSection>
        </svelte:fragment>
      </EngineSettingRow>

      {#if settings.forced_alignment_languages && !isLite}
        <h3 class="section-title boundary-heading">{$t('settings.engineSettings.wordTimingHeading')}</h3>

        <EngineSettingRow
          label={$t('settings.engineSettings.forcedAlignment')}
          source={settings.forced_alignment_languages.source}
          resetting={resetInProgress === 'forced_alignment_languages'}
          disabled={saving}
          on:click={() => resetKey('forced_alignment_languages')}
        >
          {#each settings.forced_alignment_supported_languages ?? [] as code (code)}
            <div class="toggle-label">
              <Toggle
                id={`forced-alignment-${code}`}
                checked={draftAlignLanguages.includes(code)}
                onchange={(v) => toggleAlignLanguage(code, v)}
                disabled={saving || resetInProgress !== null}
              />
              <label class="toggle-text help-text" for={`forced-alignment-${code}`}>
                {formatLanguageNames([code], $locale)}
              </label>
            </div>
          {/each}
          <p class="field-hint scope-note" data-testid="forced-alignment-help">
            {$t('settings.engineSettings.forcedAlignmentHelp')}
          </p>
        </EngineSettingRow>
      {/if}

      <!-- Save button -->
      <div class="form-actions">
        <button
          class="btn btn-primary"
          on:click={save}
          disabled={saving || resetInProgress !== null || !isDirty}
        >
          {#if saving}
            <Spinner size="small" />
            {$t('settings.engineSettings.save')}...
          {:else}
            {$t('settings.engineSettings.save')}
          {/if}
        </button>
      </div>
    </div>
  {/if}
</div>

<style>
  /* Left-aligned: these panels sit under a tab strip, and centring a narrower column
     beneath left-aligned tabs reads as misaligned. */
  .engine-settings {
    max-width: 800px;
  }

  .section-title {
    font-size: var(--font-size-base);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
    margin: 0;
  }

  .boundary-heading {
    margin-top: var(--space-2);
  }

  .settings-form {
    display: flex;
    flex-direction: column;
    gap: var(--space-5);
  }

  .form-select {
    width: 100%;
    padding: var(--space-2) var(--space-3);
    font-size: var(--font-size-sm);
    height: 36px;
    cursor: pointer;
  }

  .form-select:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .form-input {
    width: 100%;
    padding: var(--space-2) var(--space-3);
    font-size: var(--font-size-sm);
    box-sizing: border-box;
  }

  .form-input:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .toggle-label {
    display: flex;
    align-items: flex-start;
    gap: var(--space-2);
    cursor: pointer;
    padding-top: var(--space-0-5);
  }

  .toggle-text {
    user-select: none;
  }

  .help-text {
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
    line-height: 1.4;
    font-weight: var(--font-weight-regular);
  }

  .form-actions {
    display: flex;
    justify-content: flex-end;
    padding-top: var(--space-2);
    border-top: 1px solid var(--border-color);
  }

  .advanced-fields {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    padding-top: var(--space-1);
  }

  /* The tuning rows sit inside the re-check card; a second border box nested in it is noise. */
  .advanced-fields :global(.form-field) {
    padding: var(--space-2) 0;
    border: none;
    background: transparent;
  }

  .scope-note {
    margin: 0;
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
    line-height: 1.4;
  }
</style>
