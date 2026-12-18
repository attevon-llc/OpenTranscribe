<script lang="ts">
  /**
   * Step 1 of the connection stepper: choose a provider (plan section 9.2).
   *
   * Every card is drawn from the provider catalog (`GET /llm-settings/providers`): its name,
   * where it runs (from `base_url_hint`) and what credential it takes (from `credential_kind`).
   * Nothing here names a provider. The cards are a native radio group, so Arrow keys move the
   * choice and a screen reader announces "1 of N"; a provider that needs an administrator
   * (`requires_admin`) is a disabled radio with its reason attached by `aria-describedby`.
   * Local servers found on this network are offered first, as in the old form (#644).
   */
  import { createEventDispatcher } from 'svelte';
  import Badge from '$components/ui/Badge.svelte';
  import { t } from '$stores/app/locale';
  import {
    llmProviderDisplayName,
    type LocalEndpointStatus,
    type ProviderDefaults,
  } from '$lib/api/llmSettings';
  import {
    catalogEgress,
    credentialHintKey,
    groupProviders,
    requiresAdmin,
    type ProviderGroupId,
  } from '$lib/settings/llmCatalog';
  import { discoveryExpanded, showsDiscovery } from '$lib/settings/llmConfigForm';
  import LLMLocalDiscovery from '$components/settings/LLMLocalDiscovery.svelte';

  export let providers: ProviderDefaults[] = [];
  /** The chosen provider id (bindable). */
  export let selected = '';
  export let isAdmin = false;
  export let endpoints: LocalEndpointStatus[] = [];
  export let loadingEndpoints = false;
  export let privateAllowed = true;

  const dispatch = createEventDispatcher<{
    choose: string;
    use: LocalEndpointStatus;
    rescan: void;
  }>();

  const GROUP_TITLE_KEYS: Record<ProviderGroupId, string> = {
    cloud: 'llm.connections.provider.group.cloud',
    selfHosted: 'llm.connections.provider.group.selfHosted',
  };

  let query = '';
  let discoveryTouched = false;
  let discoveryOpen = false;

  $: names = Object.fromEntries(
    providers.map((p) => [p.provider, llmProviderDisplayName(p.provider, $t)])
  );
  $: groups = groupProviders(providers, query, names);
  $: showDiscovery = showsDiscovery(loadingEndpoints, endpoints);
  $: discoveryOpen = discoveryExpanded(discoveryTouched, discoveryOpen, endpoints);

  function onChange(event: Event) {
    const value = (event.currentTarget as HTMLInputElement).value;
    selected = value;
    dispatch('choose', value);
  }
</script>

<div class="picker">
  <p class="intro">{$t('llm.connections.provider.intro')}</p>

  {#if showDiscovery}
    <LLMLocalDiscovery
      {endpoints}
      loading={loadingEndpoints}
      {privateAllowed}
      bind:expanded={discoveryOpen}
      on:toggle={() => (discoveryTouched = true)}
      on:rescan={() => dispatch('rescan')}
      on:use={(e) => dispatch('use', e.detail)}
    />
  {/if}

  <div class="search">
    <label for="llm-provider-search">{$t('llm.connections.provider.search')}</label>
    <input
      id="llm-provider-search"
      type="search"
      class="form-control"
      autocomplete="off"
      placeholder={$t('llm.connections.provider.searchPlaceholder')}
      bind:value={query}
    />
  </div>

  {#each groups as group (group.id)}
    <fieldset class="group">
      <legend>{$t(GROUP_TITLE_KEYS[group.id])}</legend>
      <div class="cards">
        {#each group.providers as provider (provider.provider)}
          {@const locked = requiresAdmin(provider) && !isAdmin}
          <label class="card" class:selected={selected === provider.provider} class:locked>
            <input
              type="radio"
              name="llm-provider"
              value={provider.provider}
              checked={selected === provider.provider}
              disabled={locked}
              aria-describedby={locked ? `llm-provider-${provider.provider}-admin` : undefined}
              on:change={onChange}
            />
            <span class="card-body">
              <span class="name">{names[provider.provider]}</span>
              <span class="hints">
                <Badge variant={catalogEgress(provider) === 'local' ? 'success' : 'info'}>
                  {catalogEgress(provider) === 'local'
                    ? $t('llm.connections.egress.local')
                    : $t('llm.connections.egress.remote')}
                </Badge>
                <span class="credential">{$t(credentialHintKey(provider.credential_kind))}</span>
              </span>
              {#if locked}
                <span class="admin-only" id="llm-provider-{provider.provider}-admin">
                  {$t('llm.connections.provider.adminOnly')}
                </span>
              {/if}
            </span>
          </label>
        {/each}
      </div>
    </fieldset>
  {:else}
    <p class="no-match" role="status">{$t('llm.connections.provider.noMatch', { query })}</p>
  {/each}
</div>

<style>
  .picker {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .intro,
  .no-match {
    margin: 0;
    color: var(--text-secondary);
    font-size: var(--settings-text-size);
  }

  .search {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    font-size: var(--settings-help-size);
    font-weight: var(--font-weight-medium);
  }

  .group {
    margin: 0;
    padding: 0;
    border: none;
  }

  legend {
    margin-bottom: var(--space-2);
    font-size: var(--settings-help-size);
    font-weight: var(--font-weight-semibold);
    color: var(--text-secondary);
  }

  .cards {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(14rem, 1fr));
    gap: var(--space-2);
  }

  .card {
    display: flex;
    align-items: flex-start;
    gap: var(--space-3);
    padding: var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--card-background);
    cursor: pointer;
  }

  .card input {
    margin-top: var(--space-1);
  }

  .card.locked {
    cursor: not-allowed;
    opacity: 0.7;
  }

  .card.selected {
    border-color: var(--primary-color);
    background: rgba(var(--primary-color-rgb), 0.06);
  }

  .card:focus-within {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: 2px;
  }

  .card:hover:not(.locked) {
    border-color: var(--primary-color);
  }

  .card-body {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    min-width: 0;
  }

  .name {
    font-size: var(--settings-text-size);
    font-weight: var(--font-weight-medium);
    color: var(--text-color);
  }

  .hints {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
  }

  .credential,
  .admin-only {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }
</style>
