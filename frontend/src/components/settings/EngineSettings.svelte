<script lang="ts">
  import Toggle from '$components/ui/Toggle.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import { onMount, createEventDispatcher } from 'svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import axiosInstance from '$lib/axios';
  import { toastStore } from '$stores/app/toast';
  import { t, locale } from '$stores/app/locale';
  import { formatLanguageNames } from '$lib/utils/formatting';
  import { getErrorMessage } from '$lib/utils/apiError';
  import { getPipelineView } from '$lib/api/pipeline';
  import { PIPELINE_ISSUE_KEYS } from '$lib/settings/pipelineKeys';
  import { pipelineFailureKey } from '$lib/settings/pipelineIssues';
  import EngineIntro from '$components/settings/EngineIntro.svelte';
  import EngineSettingRow from '$components/settings/EngineSettingRow.svelte';
  import ExpandableSection from '$components/ui/ExpandableSection.svelte';

  type SettingSource = 'db' | 'env' | 'default';

  interface EngineSettingValue<T> {
    value: T;
    source: SettingSource;
  }

  interface EngineSettingsResponse {
    boundary_smoothing_enabled: EngineSettingValue<boolean>;
    boundary_acoustic_recheck_enabled: EngineSettingValue<boolean>;
    boundary_acoustic_cosine_margin: EngineSettingValue<number>;
    boundary_acoustic_max_word_dur: EngineSettingValue<number>;
    /** Kill switch: the model families the engine may serve. */
    engine_families: EngineSettingValue<string[]>;
    /** Languages whose word times the engine re-times by forced alignment (absent on older servers). */
    forced_alignment_languages?: EngineSettingValue<string[]>;
    /** The languages with an alignment model: the ones the setting accepts. Not a setting. */
    forced_alignment_supported_languages?: string[];
  }

  type EngineSettingKey = Exclude<
    keyof EngineSettingsResponse,
    'forced_alignment_supported_languages'
  >;

  // Literal keys (no key is built from a variable: keyMaps.test.ts). Order matches the backend's
  // ENGINE_FAMILY_NAMES.
  const FAMILIES = [
    { id: 'parakeet', labelKey: 'settings.engineSettings.familyParakeet' },
    { id: 'whisper', labelKey: 'settings.engineSettings.familyWhisper' },
    { id: 'external', labelKey: 'settings.engineSettings.familyExternal' },
  ] as const;

  /** Order-free comparison of two lists of names (families, language codes). */
  const sameSet = (a: string[], b: string[]) => [...a].sort().join(',') === [...b].sort().join(',');

  const dispatch = createEventDispatcher<{ change: { hasChanges: boolean } }>();

  let loading = false;
  let saving = false;
  let resetInProgress: EngineSettingKey | null = null;

  // Current values from server
  let settings: EngineSettingsResponse | null = null;

  // Draft values (bound to form controls)
  let draftFamilies: string[] = [];
  let draftBoundarySmoothing = false;
  let draftAcousticRecheck = false;
  let draftAcousticCosineMargin = 0.05;
  let draftAcousticMaxWordDur = 1.0;
  let draftAlignLanguages: string[] = [];

  function toggleAlignLanguage(code: string, on: boolean) {
    draftAlignLanguages = on
      ? [...new Set([...draftAlignLanguages, code])]
      : draftAlignLanguages.filter((c) => c !== code);
  }

  // Lite has no local engine, so there is no family to switch. The plan says so; asked once here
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
      draftFamilies = [...settings.engine_families.value];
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
      engine_families: string[];
      boundary_smoothing_enabled: boolean;
      boundary_acoustic_recheck_enabled: boolean;
      boundary_acoustic_cosine_margin: number;
      boundary_acoustic_max_word_dur: number;
      forced_alignment_languages: string[];
    }> = {};

    if (!sameSet(draftFamilies, settings.engine_families.value)) {
      payload.engine_families = draftFamilies;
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
    if (settings.forced_alignment_languages && !sameSet(draftAlignLanguages, savedAlign)) {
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
      toastStore.error(
        getErrorMessage(err, $t('settings.engineSettings.resetFailed', { key })),
        5000
      );
    } finally {
      resetInProgress = null;
    }
  }

  $: isDirty =
    settings !== null &&
    (!sameSet(draftFamilies, settings.engine_families.value) ||
      draftBoundarySmoothing !== settings.boundary_smoothing_enabled.value ||
      draftAcousticRecheck !== settings.boundary_acoustic_recheck_enabled.value ||
      Number(draftAcousticCosineMargin) !== settings.boundary_acoustic_cosine_margin.value ||
      Number(draftAcousticMaxWordDur) !== settings.boundary_acoustic_max_word_dur.value ||
      !sameSet(draftAlignLanguages, settings.forced_alignment_languages?.value ?? []));

  $: dispatch('change', { hasChanges: isDirty });
</script>

<div class="engine-settings provider-panel">
  {#if loading}
    <SettingsSkeleton variant="form" count={4} label={$t('settings.asrProvider.loading')} />
  {:else if settings}
    <div class="settings-form">
      <EngineIntro />

      <h4 class="group-title">{$t('settings.engineSettings.familiesHeading')}</h4>

      {#if isLite}
        <!-- Lite is cloud-only: the server refuses to turn a family on (local_asr_unavailable). -->
        <p class="lite-note" data-testid="engine-lite-note">
          {$t(PIPELINE_ISSUE_KEYS.local_asr_unavailable)}
        </p>
      {:else}
        <EngineSettingRow
          label={$t('settings.engineSettings.families')}
          source={settings.engine_families.source}
          resetting={resetInProgress === 'engine_families'}
          disabled={saving}
          hint={$t('settings.engineSettings.familiesHelp')}
          on:click={() => resetKey('engine_families')}
        >
          <div class="family-list">
            {#each FAMILIES as family (family.id)}
              <div class="toggle-label">
                <Toggle
                  id={`engine-family-${family.id}`}
                  checked={draftFamilies.includes(family.id)}
                  onchange={(on) =>
                    (draftFamilies = on
                      ? [...draftFamilies, family.id]
                      : draftFamilies.filter((f) => f !== family.id))}
                  disabled={saving || resetInProgress !== null}
                />
                <label class="toggle-text help-text" for={`engine-family-${family.id}`}>
                  {$t(family.labelKey)}
                </label>
              </div>
            {/each}
          </div>
        </EngineSettingRow>
      {/if}

      <h4 class="group-title boundary-heading">{$t('settings.engineSettings.boundaryHeading')}</h4>

      <EngineSettingRow
        label={$t('settings.engineSettings.boundarySmoothing')}
        source={settings.boundary_smoothing_enabled.source}
        resetting={resetInProgress === 'boundary_smoothing_enabled'}
        disabled={saving}
        on:click={() => resetKey('boundary_smoothing_enabled')}
      >
        <div class="toggle-label">
          <Toggle
            id="boundary-smoothing-input"
            checked={draftBoundarySmoothing}
            onchange={(v) => (draftBoundarySmoothing = v)}
            disabled={saving || resetInProgress !== null}
          />
          <label class="toggle-text help-text" for="boundary-smoothing-input">
            {$t('settings.engineSettings.boundarySmoothingHelp')}
          </label>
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
          <Toggle
            id="boundary-acoustic-recheck-input"
            checked={draftAcousticRecheck}
            onchange={(v) => (draftAcousticRecheck = v)}
            disabled={saving || resetInProgress !== null}
          />
          <label class="toggle-text help-text" for="boundary-acoustic-recheck-input">
            {$t('settings.engineSettings.boundaryAcousticRecheckHelp')}
          </label>
        </div>
        <p class="field-hint scope-note" data-testid="recheck-scope">
          {$t('settings.engineSettings.boundaryAcousticScope')}
        </p>
        <svelte:fragment slot="after">
          <ExpandableSection
            title={$t('settings.engineSettings.advancedToggle')}
            bind:expanded={advancedOpen}
          >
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
        <h4 class="group-title boundary-heading">
          {$t('settings.engineSettings.wordTimingHeading')}
        </h4>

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

  .group-title {
    font-size: var(--settings-card-title-size);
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

  .family-list {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  .form-input {
    width: 100%;
    padding: var(--space-2) var(--space-3);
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
    font-size: var(--settings-help-size);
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
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
    line-height: 1.4;
  }
</style>
