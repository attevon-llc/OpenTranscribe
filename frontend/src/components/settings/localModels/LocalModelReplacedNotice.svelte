<!--
  LocalModelReplacedNotice.svelte — says that a saved or configured local model is not run by
  this version's transcription engine and which model runs instead. After the upgrade replaced
  the saved default it shows once, until a super administrator dismisses it (or picks a model);
  a server configuration that still names such a model is shown for as long as it does.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { ASRSettingsApi, type LocalModelReplacement } from '$lib/api/asrSettings';
  import { t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';
  import { getErrorMessage } from '$lib/utils/apiError';

  export let replacement: LocalModelReplacement;
  /** The model that runs instead, as the panel names it. */
  export let activeModel: string;
  /** Only a super administrator may dismiss it. */
  export let canDismiss = false;

  const NOTICE_KEYS: Record<LocalModelReplacement['source'], string> = {
    upgrade: 'settings.localModels.replaced.upgrade',
    configuration: 'settings.localModels.replaced.configuration',
  };

  const dispatch = createEventDispatcher<{ dismissed: void }>();
  let busy = false;

  async function dismiss() {
    busy = true;
    try {
      await ASRSettingsApi.dismissLocalModelReplacement();
      dispatch('dismissed');
    } catch (err: unknown) {
      toastStore.error(getErrorMessage(err, $t('settings.localModels.replaced.dismissFailed')));
    } finally {
      busy = false;
    }
  }
</script>

<div class="replaced-notice" role="status" data-testid="local-model-replaced-notice">
  <p>
    {$t(NOTICE_KEYS[replacement.source], {
      model: replacement.replaced_model,
      active: activeModel,
    })}
  </p>
  {#if replacement.source === 'upgrade' && canDismiss}
    <button type="button" class="btn btn-secondary" disabled={busy} on:click={dismiss}>
      {$t('settings.localModels.replaced.dismiss')}
    </button>
  {/if}
</div>

<style>
  .replaced-notice {
    display: flex;
    align-items: flex-start;
    gap: var(--space-3);
    margin-block-start: var(--space-3);
    padding: var(--space-3) var(--space-4);
    border: 1px solid var(--warning-border);
    border-radius: var(--radius-md);
    background: var(--warning-bg);
    color: var(--text-color);
    font-size: var(--font-size-sm);
    line-height: var(--line-height-snug);
  }

  .replaced-notice p {
    flex: 1;
    margin: 0;
  }
</style>
