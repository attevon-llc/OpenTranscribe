<script lang="ts">
  /**
   * The add / edit connection dialog: a five-step stepper inside one modal (plan section 9.2).
   * Provider -> Connect -> Model -> Test -> Save, then a "saved" panel offering what to do next.
   *
   * Semantics: `BaseModal` supplies the dialog role, the focus trap, focus return on close and
   * topmost-only Escape; `ui/Stepper` is the progress list (`aria-current="step"`); the step
   * heading takes focus on every step change so a screen reader starts at the new step. Back and
   * Next are real buttons, Enter in a field never submits the whole dialog, and Escape or the
   * close button on unsaved changes asks first. An edit starts at Connect with the key shown as
   * "saved" (write-only); the test result belongs to the settings it was run for and goes stale
   * the moment one changes.
   */
  import { createEventDispatcher, tick } from 'svelte';
  import BaseModal from '$components/ui/BaseModal.svelte';
  import Banner from '$components/ui/Banner.svelte';
  import Stepper from '$components/ui/Stepper.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import { createConfirmDialog } from '$lib/ui/confirmDialog';
  import { toastStore } from '$stores/app/toast';
  import { t } from '$stores/app/locale';
  import { user } from '$stores/auth/auth';
  import { getErrorMessage } from '$lib/utils/apiError';
  import {
    LLMSettingsApi,
    llmProviderDisplayName,
    type ConnectionTestResponse,
    type LLMProvider,
    type LocalEndpointStatus,
    type ProviderDefaults,
    type UserLLMSettings,
  } from '$lib/api/llmSettings';
  import {
    blankForm,
    buildPayload,
    formForProvider,
    formFromConfig,
    isConnectStepValid,
    isConnectionTestValid,
    isFormValid,
    isModelStepValid,
    testCredentialFields,
    testFingerprint,
    type LLMFormData,
  } from '$lib/settings/llmConfigForm';
  import { testFailureFromError } from '$lib/settings/llmTestOutcome';
  import ProviderPickerStep from './ProviderPickerStep.svelte';
  import ConnectStep from './ConnectStep.svelte';
  import ModelStep from './ModelStep.svelte';
  import TestStep from './TestStep.svelte';
  import SaveStep from './SaveStep.svelte';
  import SavedStep from './SavedStep.svelte';

  export let show = false;
  export let editingConfig: UserLLMSettings | null = null;
  export let supportedProviders: ProviderDefaults[] = [];

  const dispatch = createEventDispatcher<{
    saved: UserLLMSettings;
    defaultchanged: void;
    choosetasks: void;
    close: void;
  }>();

  type StepId = 'provider' | 'connect' | 'model' | 'test' | 'save';
  const STEP_IDS: StepId[] = ['provider', 'connect', 'model', 'test', 'save'];
  const STEP_LABEL_KEYS: Record<StepId, string> = {
    provider: 'llm.connections.step.provider',
    connect: 'llm.connections.step.connect',
    model: 'llm.connections.step.model',
    test: 'llm.connections.step.test',
    save: 'llm.connections.step.save',
  };

  let form: LLMFormData = blankForm();
  let originalForm = JSON.stringify(form);
  let originalFingerprint = '';
  let autoName = '';
  let stepIndex = 0;
  let phase: 'editing' | 'saved' = 'editing';
  let headingEl: HTMLElement | undefined;

  let saving = false;
  let saveError = '';
  let savedConfig: UserLLMSettings | null = null;
  let savedIsDefault = false;
  let followUpBusy = false;
  let followUpError = '';

  let testRunning = false;
  let testResult: ConnectionTestResponse | null = null;
  let testNetworkError = false;
  let testedFingerprint: string | null = null;

  // Local servers found on this network (#644): a convenience, never a requirement.
  let localEndpoints: LocalEndpointStatus[] = [];
  let privateAllowed = true;
  let loadingEndpoints = false;

  const confirmDialog = createConfirmDialog();
  const {
    isOpen: confirmOpen,
    title: confirmTitle,
    message: confirmMessage,
    confirmText: confirmLabel,
    cancelText: confirmCancelLabel,
    variant: confirmVariant,
  } = confirmDialog;

  // Declared before every derived value below: Svelte runs `$:` blocks in source order, and
  // the assignments `initialise` makes inside a function are not seen by blocks above it.
  // Open / close: (re)initialise exactly when the dialog opens, never on every prop change.
  let wasOpen = false;
  function syncOpen(isShown: boolean) {
    if (isShown === wasOpen) return;
    wasOpen = isShown;
    if (isShown) initialise(editingConfig);
  }
  $: syncOpen(show);

  $: isAdmin = $user?.role === 'admin' || $user?.role === 'super_admin';
  $: editing = Boolean(editingConfig);
  $: firstStep = editing ? 1 : 0;
  $: stepId = STEP_IDS[stepIndex] ?? 'provider';
  $: providerCfg = supportedProviders.find((p) => p.provider === form.provider);
  $: providerName = form.provider ? llmProviderDisplayName(form.provider, $t) : '';
  $: isDirty = JSON.stringify(form) !== originalForm;
  $: steps = STEP_IDS.map((id, i) => ({
    id,
    label: $t(STEP_LABEL_KEYS[id]),
    done: i < stepIndex || phase === 'saved',
  }));

  $: currentFingerprint = testFingerprint(form);
  $: stale = testedFingerprint !== null && testedFingerprint !== currentFingerprint;
  $: testPassed = Boolean(testResult?.success) && !stale;
  // An edit that touches nothing a test depends on keeps the verdict it already had.
  $: unchangedEdit =
    editing &&
    editingConfig?.test_status === 'success' &&
    currentFingerprint === originalFingerprint;
  $: verified = testPassed || unchangedEdit;
  $: canTest = isConnectionTestValid(form, providerCfg, Boolean(editingConfig?.has_api_key));
  $: canNext =
    stepId === 'provider'
      ? Boolean(providerCfg)
      : stepId === 'connect'
        ? isConnectStepValid(form, providerCfg, editing)
        : stepId === 'model'
          ? isModelStepValid(form)
          : true;
  $: canSave = Boolean(providerCfg) && isFormValid(form, providerCfg, editing);

  $: heading = headingFor(stepId, phase, providerName, savedConfig?.name ?? form.name);
  function headingFor(id: StepId, current: typeof phase, provider: string, name: string): string {
    if (current === 'saved') return $t('llm.connections.saved.title', { name });
    switch (id) {
      case 'provider':
        return $t('llm.connections.provider.heading');
      case 'connect':
        return $t('llm.connections.connect.heading', { provider });
      case 'model':
        return $t('llm.connections.model.heading');
      case 'test':
        return $t('llm.connections.test.heading');
      default:
        return $t('llm.connections.save.heading');
    }
  }

  function initialise(config: UserLLMSettings | null) {
    form = config ? formFromConfig(config) : blankForm();
    originalForm = JSON.stringify(form);
    originalFingerprint = testFingerprint(form);
    autoName = '';
    stepIndex = config ? 1 : 0;
    phase = 'editing';
    saving = false;
    saveError = '';
    savedConfig = null;
    followUpError = '';
    resetTest();
    if (!config) void loadEndpoints();
    void focusHeading();
  }

  function resetTest() {
    testResult = null;
    testNetworkError = false;
    testedFingerprint = null;
  }

  async function loadEndpoints() {
    loadingEndpoints = true;
    try {
      const result = await LLMSettingsApi.getLocalEndpoints();
      localEndpoints = result.endpoints;
      privateAllowed = result.private_endpoints_allowed;
    } catch {
      // A convenience the user did not ask for: stay quiet and leave the section empty.
      localEndpoints = [];
    } finally {
      loadingEndpoints = false;
    }
  }

  async function focusHeading() {
    await tick();
    headingEl?.focus();
  }

  async function goTo(index: number) {
    stepIndex = Math.min(Math.max(index, firstStep), STEP_IDS.length - 1);
    await focusHeading();
  }

  function startForm(provider: ProviderDefaults) {
    const display = llmProviderDisplayName(provider.provider, $t);
    // A name the user typed survives a change of provider; an automatic one does not.
    const keep = form.name && form.name !== autoName ? form.name : display;
    autoName = display;
    form = formForProvider(provider, keep);
    resetTest();
  }

  function choose(id: string) {
    const provider = supportedProviders.find((p) => p.provider === id);
    if (provider && provider.provider !== form.provider) startForm(provider);
  }

  function useEndpoint(endpoint: LocalEndpointStatus) {
    const provider = supportedProviders.find((p) => p.provider === endpoint.provider);
    if (!provider) return;
    startForm(provider);
    form = {
      ...form,
      base_url: endpoint.base_url,
      model_name: endpoint.models[0] ?? form.model_name,
    };
    void goTo(1);
  }

  async function runTest() {
    if (!providerCfg || !canTest || testRunning) return;
    testRunning = true;
    const fingerprint = currentFingerprint;
    try {
      testResult = await LLMSettingsApi.testConnection({
        provider: form.provider as LLMProvider,
        model_name: form.model_name.trim(),
        api_key: form.api_key.trim() || undefined,
        base_url: form.base_url.trim() || undefined,
        config_id: editingConfig?.uuid, // an edit tests with the stored key
        ...testCredentialFields(form, providerCfg),
      });
      testNetworkError = false;
    } catch (err: unknown) {
      const failure = testFailureFromError(err);
      testNetworkError = failure.network;
      testResult = failure.network ? null : failure.result;
    } finally {
      testedFingerprint = fingerprint;
      testRunning = false;
    }
  }

  async function save() {
    if (saving || !providerCfg || !canSave) return;
    saving = true;
    saveError = '';
    const confirmed = verified;
    try {
      const payload = buildPayload(form, editing, providerCfg);
      const saved = editingConfig
        ? await LLMSettingsApi.updateSettings(editingConfig.uuid, payload)
        : await LLMSettingsApi.createSettings(payload);
      // Saving resets a connection to "untested"; a passed test is recorded against the saved
      // connection so its card does not say "Not tested" right after the user tested it.
      if (confirmed) {
        try {
          await LLMSettingsApi.testConfiguration(saved.uuid);
        } catch {
          // The card will read "Not tested": the save itself succeeded.
        }
      }
      toastStore.success(editing ? $t('llm.configUpdated') : $t('llm.configCreated'), 5000);
      savedConfig = saved;
      savedIsDefault = Boolean(saved.is_active);
      phase = 'saved';
      dispatch('saved', saved);
      void focusHeading();
    } catch (err: unknown) {
      saveError = getErrorMessage(err, $t('llm.configSaveFailed'));
    } finally {
      saving = false;
    }
  }

  async function makeDefault() {
    if (!savedConfig) return;
    followUpBusy = true;
    followUpError = '';
    try {
      await LLMSettingsApi.setActiveConfiguration(savedConfig.uuid);
      savedIsDefault = true;
      dispatch('defaultchanged');
    } catch (err: unknown) {
      followUpError = getErrorMessage(err, $t('settings.llmProvider.activateFailed'));
    } finally {
      followUpBusy = false;
    }
  }

  function chooseTasks() {
    dispatch('choosetasks');
    finishClose();
  }

  function finishClose() {
    show = false;
    dispatch('close');
  }

  function requestClose() {
    if (phase === 'editing' && isDirty && !saving) {
      confirmDialog.request(
        $t('llm.unsavedChanges'),
        $t('llm.unsavedChangesMessage'),
        finishClose,
        {
          confirmText: $t('llm.discardChanges'),
          cancelText: $t('llm.keepEditing'),
          variant: 'warning',
        }
      );
      return;
    }
    finishClose();
  }
</script>

<BaseModal
  isOpen={show}
  onClose={requestClose}
  size="lg"
  title={editing ? $t('llm.connections.editTitle') : $t('llm.connections.addTitle')}
  closeOnBackdropClick={false}
>
  <div class="stepper-host">
    {#if phase === 'editing'}
      <Stepper
        {steps}
        current={stepIndex}
        label={$t('llm.connections.stepper.label')}
        doneLabel={$t('llm.connections.stepper.done')}
      />
    {/if}

    <h3
      class="step-heading"
      tabindex="-1"
      data-autofocus
      bind:this={headingEl}
      data-testid="llm-step-heading"
    >
      {heading}
    </h3>

    <div class="step-body">
      {#if phase === 'saved' && savedConfig}
        <SavedStep
          name={savedConfig.name}
          isDefault={savedIsDefault}
          busy={followUpBusy}
          error={followUpError}
          on:makedefault={makeDefault}
          on:choosetasks={chooseTasks}
          on:done={finishClose}
        />
      {:else if stepId === 'provider'}
        <ProviderPickerStep
          providers={supportedProviders}
          selected={form.provider}
          {isAdmin}
          endpoints={localEndpoints}
          {loadingEndpoints}
          {privateAllowed}
          on:choose={(e) => choose(e.detail)}
          on:use={(e) => useEndpoint(e.detail)}
          on:rescan={loadEndpoints}
        />
      {:else if !providerCfg}
        <Banner tone="warning" spaced={false}>{$t('llm.connections.provider.unavailable')}</Banner>
      {:else if stepId === 'connect'}
        <ConnectStep
          provider={providerCfg}
          bind:form
          editing={editingConfig}
          {isAdmin}
          disabled={saving}
        />
      {:else if stepId === 'model'}
        <ModelStep provider={providerCfg} bind:form editing={editingConfig} disabled={saving} />
      {:else if stepId === 'test'}
        <TestStep
          {form}
          {canTest}
          running={testRunning}
          result={testResult}
          networkError={testNetworkError}
          {stale}
          on:run={runTest}
        />
      {:else}
        <SaveStep
          provider={providerCfg}
          bind:form
          tested={verified}
          disabled={saving}
          error={saveError}
        />
      {/if}
    </div>
  </div>

  <svelte:fragment slot="footer">
    {#if phase === 'editing'}
      <button type="button" class="btn btn-secondary" on:click={requestClose} disabled={saving}>
        {$t('common.cancel')}
      </button>
      <span class="spacer"></span>
      {#if stepIndex > firstStep}
        <button
          type="button"
          class="btn btn-secondary"
          on:click={() => goTo(stepIndex - 1)}
          disabled={saving}
        >
          <MenuIcon name="chevron-left" size={16} />
          {$t('llm.connections.back')}
        </button>
      {/if}
      {#if stepId !== 'save'}
        <button
          type="button"
          class="btn btn-primary"
          on:click={() => goTo(stepIndex + 1)}
          disabled={!canNext}
        >
          {$t('llm.connections.next')}
          <MenuIcon name="chevron-right" size={16} />
        </button>
      {:else}
        <button
          type="button"
          class="btn {verified ? 'btn-primary' : 'btn-secondary'}"
          on:click={save}
          disabled={saving || !canSave}
          data-testid="llm-save"
        >
          {#if saving}
            <Spinner size="small" />
            {$t('llm.saving')}
          {:else if verified}
            {editing ? $t('llm.updateConfiguration') : $t('llm.saveConfiguration')}
          {:else}
            {$t('llm.connections.save.withoutTest')}
          {/if}
        </button>
      {/if}
    {/if}
  </svelte:fragment>
</BaseModal>

<ConfirmationModal
  bind:isOpen={$confirmOpen}
  title={$confirmTitle}
  message={$confirmMessage}
  confirmText={$confirmLabel}
  cancelText={$confirmCancelLabel}
  variant={$confirmVariant}
  on:confirm={confirmDialog.confirm}
  on:cancel={confirmDialog.cancel}
  on:close={confirmDialog.cancel}
/>

<style>
  .stepper-host {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .step-heading {
    margin: 0;
    font-size: var(--settings-card-title-size);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .step-heading:focus {
    outline: none;
  }

  .step-heading:focus-visible {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: 4px;
    border-radius: var(--radius-sm);
  }

  .step-body {
    min-height: 16rem;
  }

  .spacer {
    flex: 1;
  }
</style>
