<!--
  RegistryEnvNote.svelte - names the settings of one admin page that `.env` still supplies.

  For settings that have no stored row (the system LLM and ASR provider defaults): the page shows
  the source and the resolver supplies the value, so there is no field to save. A hint: when the
  registry cannot be read the note is not shown.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import { listRegistrySettings } from '$lib/api/registrySettings';
  import { t } from '$stores/locale';

  /** The registry page slug, for example `llm`. */
  export let page: string;

  let names: string[] = [];

  onMount(() => {
    listRegistrySettings()
      .then((items) => {
        names = items.filter((i) => i.page === page && i.source === 'env').map((i) => i.env_name);
      })
      .catch(() => (names = []));
  });
</script>

{#if names.length > 0}
  <p class="help-text" data-testid="registry-env-note">
    {$t('settings.registry.envSuppliedNote', { names: names.join(', ') })}
  </p>
{/if}

<style>
  .help-text {
    margin: 0 0 var(--space-3);
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }
</style>
