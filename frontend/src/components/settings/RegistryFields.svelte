<!--
  RegistryFields.svelte - form fields for settings that moved from `.env` to the admin tier.

  Each name in `names` is a registry setting stored in system settings. A field shows the effective
  value and where it comes from (saved here, `.env`, or the coded default); Save stores the value
  (it wins over `.env` from then on) and "Use .env or default" removes the stored value.
  The registry is a hint: when it cannot be read the component renders nothing.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import {
    removeRegistrySetting,
    listRegistrySettings,
    updateRegistrySetting,
    type RegistrySetting,
  } from '$lib/api/registrySettings';
  import { getErrorMessage } from '$lib/utils/apiError';
  import { toastStore } from '$stores/toast';
  import { t } from '$stores/locale';

  /** Environment variable names of the registry settings this panel edits. */
  export let names: string[];

  type Draft = boolean | number | string;

  const SOURCE_LABELS = {
    database: 'settings.registry.source.database',
    env: 'settings.registry.source.env',
    default: 'settings.registry.source.default',
  } as const;

  let items: RegistrySetting[] = [];
  let drafts: Record<string, Draft> = {};
  let busy = '';

  $: shown = names
    .map((n) => items.find((i) => i.env_name === n))
    .filter((i): i is RegistrySetting => i !== undefined && i.editable);

  function load(list: RegistrySetting[]) {
    items = list;
    drafts = Object.fromEntries(list.map((i) => [i.env_name, i.value ?? '']));
  }

  function replace(item: RegistrySetting) {
    items = items.map((i) => (i.env_name === item.env_name ? item : i));
    drafts = { ...drafts, [item.env_name]: item.value ?? '' };
  }

  onMount(() => {
    listRegistrySettings()
      .then(load)
      .catch(() => load([]));
  });

  async function run(name: string, action: () => Promise<RegistrySetting>) {
    busy = name;
    try {
      replace(await action());
      toastStore.success($t('settings.registry.saved'));
    } catch (err: unknown) {
      toastStore.error(getErrorMessage(err, $t('settings.registry.saveFailed')));
    } finally {
      busy = '';
    }
  }

  const save = (item: RegistrySetting) =>
    run(item.env_name, () => updateRegistrySetting(item.env_name, drafts[item.env_name] ?? ''));
  const clear = (item: RegistrySetting) =>
    run(item.env_name, () => removeRegistrySetting(item.env_name));
</script>

{#if shown.length > 0}
  <div class="registry-fields" data-testid="registry-fields">
    {#each shown as item (item.env_name)}
      {@const id = `registry-${item.env_name}`}
      <div class="registry-field">
        <label class="settings-number-field" for={id}>
          <span class="settings-number-label" dir="ltr">{item.env_name}</span>
          {#if typeof item.value === 'boolean'}
            <input {id} type="checkbox" bind:checked={drafts[item.env_name]} />
          {:else if typeof item.value === 'number'}
            <input
              {id}
              type="number"
              bind:value={drafts[item.env_name]}
              class="settings-number-input"
            />
          {:else}
            <input {id} type="text" bind:value={drafts[item.env_name]} class="text-input" />
          {/if}
        </label>
        <span class="help-text">{$t(SOURCE_LABELS[item.source])}</span>
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          on:click={() => save(item)}
          disabled={busy !== ''}
        >
          {$t('common.save')}
        </button>
        {#if item.source === 'database'}
          <button
            type="button"
            class="btn btn-secondary btn-sm"
            on:click={() => clear(item)}
            disabled={busy !== ''}
          >
            {$t('settings.registry.useDefault')}
          </button>
        {/if}
      </div>
    {/each}
  </div>
{/if}

<style>
  .registry-fields {
    display: grid;
    gap: var(--space-3);
    margin: 0 0 var(--space-3);
  }

  .registry-field {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--space-2);
  }

  .text-input {
    inline-size: min(100%, 24rem);
    padding: var(--space-1-5) var(--space-2);
    font-size: var(--settings-text-size);
  }

  .help-text {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }
</style>
