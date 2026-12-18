<script lang="ts">
  /**
   * One saved connection (plan section 9.3): name, provider and model, where its text goes
   * (egress), how it is doing (health), which tasks use it and what it cost over 30 days, with
   * Set as default and Test now on the card and everything else in the actions menu. A
   * connection shared by someone else offers only Set as default and Test now.
   *
   * Presentational: it raises events and the list owns every call.
   */
  import { createEventDispatcher } from 'svelte';
  import Badge from '$components/ui/Badge.svelte';
  import Chip from '$components/ui/Chip.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import Toggle from '$components/ui/Toggle.svelte';
  import { t, locale } from '$stores/app/locale';
  import { llmProviderDisplayName, type UserLLMSettings } from '$lib/api/llmSettings';
  import { TASK_KEYS } from '$lib/i18n/llmConnectionKeys';
  import { formatEstimatedCost, formatTokens } from '$lib/settings/llmUsageView';
  import CardMenu, { type CardMenuItem } from '$components/ui/CardMenu.svelte';
  import LLMConnectionHealth from './LLMConnectionHealth.svelte';
  import LLMEgressBadge from './LLMEgressBadge.svelte';

  export let config: UserLLMSettings;
  export let isDefault = false;
  /** Something is saving; every control waits. */
  export let busy = false;
  /** This card's own test is running. */
  export let testing = false;
  /** Some card's test is running; tests go one at a time. */
  export let testBlocked = false;
  /** Another card's reasoning or context-window probe is running (one at a time). */
  export let probing = false;
  /** This card's reasoning probe is running. */
  export let probingReasoning = false;

  const dispatch = createEventDispatcher<{
    setdefault: UserLLMSettings;
    test: UserLLMSettings;
    edit: UserLLMSettings;
    replacekey: UserLLMSettings;
    share: UserLLMSettings;
    reasoning: UserLLMSettings;
    contextwindow: UserLLMSettings;
    toggleenabled: UserLLMSettings;
    delete: UserLLMSettings;
  }>();

  $: own = config.is_own !== false;
  $: enabled = config.is_enabled !== false;
  $: providerName = llmProviderDisplayName(config.provider, $t);
  $: usage = config.usage_30d;
  $: cost = usage ? formatEstimatedCost(usage.estimated_cost_usd ?? null, $locale) : null;

  // A connection someone else shares can be used and tested here, not changed.
  $: items = own
    ? ([
        { id: 'edit', label: $t('llm.connections.card.edit') },
        ...(config.has_api_key
          ? [{ id: 'replacekey', label: $t('llm.connections.card.replaceKey') }]
          : []),
        {
          id: 'reasoning',
          label: $t('settings.llmProvider.probeReasoning'),
          testId: 'llm-probe-reasoning',
          disabled: probing,
        },
        {
          id: 'contextwindow',
          label: $t('settings.llmProvider.probeContextWindow'),
          testId: 'llm-probe-context-window',
          disabled: probing,
        },
        enabled
          ? {
              id: 'toggleenabled',
              label: $t('llm.connections.card.disable'),
              testId: 'llm-disable',
              // The default answers every task without its own connection, so it cannot go off.
              disabled: isDefault,
              title: isDefault ? $t('llm.connections.card.disableIsDefault') : undefined,
            }
          : { id: 'toggleenabled', label: $t('llm.connections.card.enable'), testId: 'llm-enable' },
        { id: 'delete', label: $t('llm.connections.card.delete'), danger: true },
      ] satisfies CardMenuItem[])
    : [];

  function onMenu(id: string) {
    if (id === 'edit') dispatch('edit', config);
    else if (id === 'replacekey') dispatch('replacekey', config);
    else if (id === 'reasoning') dispatch('reasoning', config);
    else if (id === 'contextwindow') dispatch('contextwindow', config);
    else if (id === 'toggleenabled') dispatch('toggleenabled', config);
    else if (id === 'delete') dispatch('delete', config);
  }
</script>

<li
  class="config-item"
  class:active={isDefault}
  class:shared={!own}
  data-testid="llm-connection-card"
>
  <div class="config-info">
    <h5 class="config-name">
      <span dir="auto">{config.name}</span>
      {#if isDefault}
        <Badge variant="info" size="sm">{$t('llm.connections.card.default')}</Badge>
      {/if}
      {#if !enabled}
        <Badge variant="warning" size="sm">{$t('llm.connections.card.disabled')}</Badge>
      {/if}
      {#if own && config.is_shared}
        <span class="share-badge">{$t('settings.llmProvider.shared')}</span>
      {/if}
      {#if !own && (config.owner_role === 'admin' || config.owner_role === 'super_admin')}
        <span class="admin-badge">{$t('settings.sharing.adminBadge')}</span>
      {/if}
    </h5>
    <div class="config-provider">{providerName} • <span dir="ltr">{config.model_name}</span></div>
    {#if config.base_url}
      <div class="config-url" dir="ltr">{config.base_url}</div>
    {/if}
    {#if !own && config.owner_name}
      <div class="shared-by">
        {$t('settings.llmProvider.sharedBy', { name: config.owner_name })}
      </div>
    {/if}

    <div class="facts">
      <LLMEgressBadge egress={config.egress} showNote />
      <LLMConnectionHealth {config} />
    </div>

    <div class="tasks" data-testid="llm-card-tasks">
      {#if !enabled}
        <!-- Its assignments stay stored and apply again once it is enabled. -->
        <span class="tasks-none">{$t('llm.connections.card.disabledNote')}</span>
      {:else}
        <span class="tasks-label">{$t('llm.connections.card.usedFor')}</span>
        {#if config.tasks.length > 0}
          <ul class="task-chips">
            {#each config.tasks as task (task)}
              <li><Chip>{$t(TASK_KEYS[task].label)}</Chip></li>
            {/each}
          </ul>
        {:else}
          <span class="tasks-none">
            {isDefault ? $t('llm.connections.card.allTasks') : $t('llm.connections.card.noTasks')}
          </span>
        {/if}
      {/if}
    </div>

    {#if usage && usage.tokens > 0}
      <div class="usage">
        {$t('llm.connections.card.usage', { tokens: formatTokens(usage.tokens, $locale) })}
        ·
        {cost ? $t('llm.connections.card.cost', { cost }) : $t('settings.llmUsage.unpriced')}
      </div>
    {/if}

    {#if probingReasoning}
      <div class="probe-status" role="status" data-testid="llm-probe-reasoning-status">
        {$t('settings.llmProvider.probeReasoningPending')}
      </div>
    {/if}

    {#if own}
      <div class="provider-share-row">
        <div class="toggle-label">
          <Toggle
            id="share-config-{config.uuid}"
            checked={!!config.is_shared}
            onchange={() => dispatch('share', config)}
            disabled={busy}
          />
          <label class="toggle-text" for="share-config-{config.uuid}">
            {$t('settings.llmProvider.shareGlobally')}
          </label>
        </div>
      </div>
    {/if}
  </div>

  <div class="config-actions">
    {#if isDefault}
      <span class="default-note">{$t('llm.connections.card.isDefault')}</span>
    {:else}
      <button
        type="button"
        class="btn btn-success activate-button"
        on:click={() => dispatch('setdefault', config)}
        disabled={busy || !enabled}
        title={enabled
          ? $t('settings.llmProvider.activateTooltip')
          : $t('llm.connections.card.setDefaultDisabled')}
      >
        {$t('llm.connections.card.setDefault')}
      </button>
    {/if}
    <button
      type="button"
      class="btn btn-secondary test-connection-button"
      on:click={() => dispatch('test', config)}
      disabled={testing || testBlocked || busy}
      aria-label={`${$t('settings.llmProvider.testConnection')} ${config.name}`}
    >
      {#if testing}<Spinner size="small" />{/if}
      {$t('llm.connections.card.testNow')}
    </button>
    {#if items.length > 0}
      <CardMenu
        {items}
        label={$t('llm.connections.card.actionsFor', { name: config.name })}
        disabled={busy}
        on:select={(e) => onMenu(e.detail.id)}
      />
    {/if}
  </div>
</li>

<style>
  .config-item {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: var(--space-4);
    padding: var(--space-4);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--card-background);
    list-style: none;
  }

  .config-item.active {
    border-color: var(--primary-color);
  }

  .config-item.shared {
    border-inline-start: 3px solid var(--primary-color);
    background: rgba(var(--primary-color-rgb), 0.04);
  }

  .config-info {
    flex: 1;
    min-width: 0;
  }

  .config-name {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
    margin: 0 0 var(--space-1);
    font-size: var(--settings-help-size);
    font-weight: var(--font-weight-medium);
    color: var(--text-color);
    overflow-wrap: anywhere;
  }

  .config-provider {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .config-url {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
    font-family: var(--font-mono);
    overflow-wrap: anywhere;
  }

  .shared-by {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .facts {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: var(--space-2);
    margin-top: var(--space-3);
  }

  .tasks {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
    margin-top: var(--space-3);
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .task-chips {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1);
    margin: 0;
    padding: 0;
    list-style: none;
  }

  .usage,
  .probe-status {
    margin-top: var(--space-2);
    font-size: var(--settings-badge-size);
    color: var(--text-secondary);
  }

  .probe-status {
    font-style: italic;
  }

  .provider-share-row {
    margin-top: var(--space-3);
  }

  .toggle-label {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .toggle-text {
    user-select: none;
  }

  .config-actions {
    display: flex;
    flex-shrink: 0;
    align-items: center;
    gap: var(--space-2);
  }

  .default-note {
    font-size: var(--settings-help-size);
    font-weight: var(--font-weight-medium);
    color: var(--primary-on-surface);
  }

  .share-badge,
  .admin-badge {
    display: inline-flex;
    align-items: center;
    padding: 1px var(--space-1-5);
    border-radius: var(--radius-xl);
    font-size: var(--settings-badge-size);
    font-weight: var(--font-weight-semibold);
    text-transform: uppercase;
    letter-spacing: 0.5px;
  }

  .share-badge {
    background: rgba(var(--accent-rgb), 0.12);
    color: var(--primary-on-surface);
  }

  .admin-badge {
    background: rgba(var(--warning-color-rgb), 0.12);
    color: var(--warning-text);
  }

  @media (max-width: 768px) {
    .config-item {
      flex-direction: column;
      align-items: stretch;
    }

    .config-actions {
      flex-wrap: wrap;
    }

    .config-actions :global(.btn) {
      min-height: 44px;
    }
  }
</style>
