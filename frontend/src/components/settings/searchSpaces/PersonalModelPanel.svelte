<!--
  PersonalModelPanel.svelte — the model the personal scope (files without an organization) is
  searched with. Changing it is a tenant move: every personal document is re-embedded into the
  target model's space, search keeps using the current one until the move flips, and the move can be
  rolled back inside its retention window (#978 phase 2). This replaces the old "switch model" flow.
-->
<script lang="ts">
  import './searchSpaces.css';
  import { createEventDispatcher } from 'svelte';
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import FormField from '$components/ui/FormField.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import { SearchSpacesApi, type SearchSpacesOverview } from '$lib/api/searchSpaces';
  import { createConfirmDialog } from '$lib/ui/confirmDialog';
  import { embeddingModelText } from '$lib/i18n/backendLabels';
  import { moveErrorMessage } from '$lib/settings/searchSpaces';
  import { t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';

  export let overview: SearchSpacesOverview;

  const dispatch = createEventDispatcher<{ changed: void }>();
  const confirmDialog = createConfirmDialog();
  const { isOpen, title, message, confirmText, variant } = confirmDialog;

  let selected = '';
  let moving = false;

  $: current = overview.spaces.find((s) => s.space.uuid === overview.personal_space_uuid)?.space;
  $: currentCatalog = current ? `huggingface/${current.model}` : '';
  // Only a model some server serves can be moved to; the server refuses the rest with a reason.
  $: choices = overview.slots.flatMap((s) => (s.catalog_name ? [s.catalog_name] : []));
  $: if (!selected || !choices.includes(selected)) selected = currentCatalog;
  $: changed = selected !== '' && selected !== currentCatalog;

  const name = (id: string) => embeddingModelText($t, id, 'name', id.split('/').pop() ?? id);

  function ask() {
    confirmDialog.request(
      $t('settings.searchSpaces.moveConfirmTitle'),
      $t('settings.searchSpaces.moveConfirmMessage', { model: name(selected) }),
      move,
      { confirmText: $t('settings.searchSpaces.moveButton') }
    );
  }

  async function move() {
    moving = true;
    try {
      await SearchSpacesApi.movePersonalScope(selected);
      toastStore.success($t('settings.searchSpaces.moveStarted'));
      dispatch('changed');
    } catch (error) {
      toastStore.error(moveErrorMessage(error, $t, $t('settings.searchSpaces.moveFailed')));
      selected = currentCatalog;
    } finally {
      moving = false;
    }
  }
</script>

<section class="ss-panel" data-testid="personal-model-panel" aria-labelledby="personal-model-title">
  <h4 id="personal-model-title" class="ss-panel-title">
    {$t('settings.searchSpaces.personalTitle')}
  </h4>
  <p class="ss-panel-help">{$t('settings.searchSpaces.personalHelp')}</p>
  <FormField id="personal-model-select" label={$t('settings.searchSpaces.personalLabel')}>
    <select
      id="personal-model-select"
      class="form-control"
      bind:value={selected}
      disabled={moving || choices.length === 0}
    >
      {#if choices.length === 0}
        <option value="">{$t('settings.searchSpaces.noServedModel')}</option>
      {/if}
      {#each choices as id (id)}
        <option value={id}>
          {id === currentCatalog
            ? $t('settings.searchSpaces.currentOption', { model: name(id) })
            : name(id)}
        </option>
      {/each}
    </select>
  </FormField>
  {#if changed}
    <div class="ss-actions">
      <button type="button" class="btn btn-secondary" on:click={() => (selected = currentCatalog)}>
        {$t('common.cancel')}
      </button>
      <button type="button" class="btn btn-primary" disabled={moving} on:click={ask}>
        {#if moving}<Spinner size="small" />{/if}
        {$t('settings.searchSpaces.moveButton')}
      </button>
    </div>
  {/if}
</section>

<ConfirmationModal
  bind:isOpen={$isOpen}
  title={$title}
  message={$message}
  confirmText={$confirmText}
  variant={$variant}
  on:confirm={confirmDialog.confirm}
  on:cancel={confirmDialog.cancel}
  on:close={confirmDialog.cancel}
/>
