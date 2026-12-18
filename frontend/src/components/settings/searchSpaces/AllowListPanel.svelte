<!--
  AllowListPanel.svelte — the catalog models organization administrators may pick from
  (#978 phase 2). Until a platform administrator saves a list, organizations can only keep the
  personal scope's model. The server refuses a name outside the catalog.
-->
<script lang="ts">
  import './searchSpaces.css';
  import { createEventDispatcher } from 'svelte';
  import Banner from '$components/ui/Banner.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import { SearchSpacesApi } from '$lib/api/searchSpaces';
  import { embeddingModelText } from '$lib/i18n/backendLabels';
  import { moveErrorMessage } from '$lib/settings/searchSpaces';
  import { t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';

  export let catalogModels: string[];
  export let allowedModels: string[] | null;

  const dispatch = createEventDispatcher<{ changed: void }>();

  let chosen = new Set<string>(allowedModels ?? []);
  let saving = false;

  $: stored = new Set(allowedModels ?? []);
  $: dirty = chosen.size !== stored.size || [...chosen].some((m) => !stored.has(m));

  function toggle(model: string, on: boolean) {
    const next = new Set(chosen);
    if (on) next.add(model);
    else next.delete(model);
    chosen = next;
  }

  async function save() {
    saving = true;
    try {
      await SearchSpacesApi.setAllowedModels([...chosen]);
      toastStore.success($t('settings.searchSpaces.allowSaved'));
      dispatch('changed');
    } catch (error) {
      toastStore.error(moveErrorMessage(error, $t, $t('settings.searchSpaces.allowFailed')));
    } finally {
      saving = false;
    }
  }

  const name = (id: string) => embeddingModelText($t, id, 'name', id.split('/').pop() ?? id);
</script>

<section class="ss-panel" data-testid="allow-list-panel" aria-labelledby="allow-list-title">
  <h4 id="allow-list-title" class="ss-panel-title">{$t('settings.searchSpaces.allowTitle')}</h4>
  <p class="ss-panel-help">{$t('settings.searchSpaces.allowHelp')}</p>
  {#if allowedModels === null}
    <Banner tone="neutral">{$t('settings.searchSpaces.allowUnset')}</Banner>
  {/if}
  <fieldset class="allow-fieldset">
    <legend class="sr-only">{$t('settings.searchSpaces.allowTitle')}</legend>
    {#each catalogModels as model (model)}
      <label class="allow-option">
        <input
          type="checkbox"
          checked={chosen.has(model)}
          disabled={saving}
          on:change={(e) => toggle(model, e.currentTarget.checked)}
        />
        <span>{name(model)}</span>
      </label>
    {/each}
  </fieldset>
  <div class="ss-actions">
    <button
      type="button"
      class="btn btn-primary btn-sm"
      disabled={!dirty || saving}
      on:click={save}
    >
      {#if saving}<Spinner size="small" />{/if}
      {$t('common.save')}
    </button>
  </div>
</section>

<style>
  .allow-fieldset {
    border: 0;
    margin: 0 0 var(--space-3);
    padding: 0;
    display: grid;
    gap: var(--space-1-5);
  }

  .allow-option {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--settings-help-size);
    color: var(--text-color);
  }
</style>
