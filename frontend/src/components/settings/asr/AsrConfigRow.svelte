<!--
  AsrConfigRow.svelte - one saved cloud provider configuration in the Cloud providers list.

  A compact list row (dense admin list): name and status badges, then provider model and its
  capability pills. One visible primary action (Set active, when it is not the active one), the
  on/off switch for an own config, and every other action in the row's overflow menu
  (ui/CardMenu: Test connection, Edit, Share / Stop sharing, Delete). Material 3 lists put one
  primary action on the row and the rest in an overflow menu; WCAG 2.2 SC 2.5.8 sizes the targets.
  Presentational: the list owns every call and passes the outcome back in.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import Toggle from '$components/ui/Toggle.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import CardMenu, { type CardMenuItem } from '$components/ui/CardMenu.svelte';
  import CapabilityBadges from '$components/settings/CapabilityBadges.svelte';
  import { ASRSettingsApi, type UserASRSettingsResponse } from '$lib/api/asrSettings';
  import { ASR_TEST_STATUS_KEYS } from '$lib/i18n/keyMaps';
  import type { ModelCapability } from '$lib/settings/asrCapabilities';
  import { t } from '$stores/app/locale';

  export let config: UserASRSettingsResponse;
  /** Shared by someone else: no switch, no edit, share or delete. */
  export let shared = false;
  export let active = false;
  export let notEnabled = false;
  export let experimental = false;
  export let capabilities: {
    returnsSpeakers: boolean | null;
    timing: ModelCapability['timing'] | null;
    adapterBilling: boolean;
  };
  export let saving = false;
  export let testing = false;

  type RowAction = 'activate' | 'test' | 'edit' | 'share' | 'delete' | 'toggleEnabled';
  const dispatch = createEventDispatcher<Record<RowAction, void>>();

  $: tested = config.test_status === 'success' || config.test_status === 'failed';
  $: items = [
    {
      id: 'test',
      label: $t('settings.asrProvider.testConnection'),
      disabled: testing,
      testId: 'asr-row-test',
    },
    ...(shared
      ? []
      : [
          {
            id: 'edit',
            label: $t('settings.asrProvider.editConfig'),
            disabled: saving,
            testId: 'asr-row-edit',
          },
          {
            id: 'share',
            label: $t(
              config.is_shared
                ? 'settings.asrProvider.stopSharing'
                : 'settings.asrProvider.shareGlobally'
            ),
            disabled: saving,
            testId: 'asr-row-share',
          },
          {
            id: 'delete',
            label: $t('settings.asrProvider.deleteConfirmTitle'),
            danger: true,
            disabled: saving,
            testId: 'asr-row-delete',
          },
        ]),
  ] satisfies CardMenuItem[];
</script>

<li class="config-card" class:active class:shared>
  <div class="config-info">
    <div class="config-head">
      <span class="config-name">{config.name}</span>
      <span class="badge provider-badge">
        {ASRSettingsApi.getProviderDisplayName(config.provider)}
      </span>
      {#if active}
        <span class="badge active-badge">{$t('settings.asrProvider.currentlyActive')}</span>
      {/if}
      {#if config.is_shared && !shared}
        <span class="badge share-badge">{$t('settings.asrProvider.shared')}</span>
      {/if}
      {#if experimental}
        <span class="badge warn-badge">{$t('settings.asrProvider.statusExperimental')}</span>
      {/if}
      {#if notEnabled}
        <span class="badge warn-badge" data-testid="asr-not-enabled-badge">
          {$t('settings.asrPolicy.notEnabled')}
        </span>
      {/if}
      {#if shared && (config.owner_role === 'admin' || config.owner_role === 'super_admin')}
        <span class="badge warn-badge">{$t('settings.sharing.adminBadge')}</span>
      {/if}
      {#if tested}
        <span
          class="badge test-badge"
          class:test-success={config.test_status === 'success'}
          class:test-failed={config.test_status === 'failed'}
        >
          <MenuIcon name={config.test_status === 'success' ? 'check' : 'x'} size={10} />
          {$t(
            config.test_status === 'success'
              ? ASR_TEST_STATUS_KEYS.connected
              : ASR_TEST_STATUS_KEYS.failed
          )}
        </span>
      {/if}
    </div>
    <div class="config-meta">
      <span class="config-model">{config.model_name}</span>
      <CapabilityBadges {...capabilities} />
      {#if shared && config.owner_name}
        <span class="shared-by">
          {$t('settings.asrProvider.sharedBy', { name: config.owner_name })}
        </span>
      {/if}
    </div>
  </div>

  <div class="config-actions">
    {#if !shared}
      <span class="enabled-switch">
        <Toggle
          checked={config.is_active !== false}
          onchange={() => dispatch('toggleEnabled')}
          disabled={saving}
          id="asr-enabled-label-{config.uuid}"
          testid="asr-enabled-toggle"
        />
        <label class="toggle-text" for="asr-enabled-label-{config.uuid}">
          {$t('settings.asrProvider.enabledToggle')}
        </label>
      </span>
    {/if}
    {#if !active}
      <button
        type="button"
        class="btn btn-secondary btn-sm btn-activate"
        on:click={() => dispatch('activate')}
        disabled={saving || notEnabled}
      >
        {$t('settings.asrProvider.setActive')}
      </button>
    {/if}
    {#if testing}
      <Spinner size="small" />
    {/if}
    <CardMenu
      {items}
      label={$t('settings.asrProvider.rowActions', { name: config.name })}
      on:select={(e) => dispatch(e.detail.id as RowAction)}
    />
  </div>
</li>

<style>
  .config-card {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
    padding: var(--settings-row-padding-block) var(--settings-row-padding-inline);
    border-top: 1px solid var(--border-color);
  }

  .config-card:first-child {
    border-top: none;
  }

  .config-card.active {
    background: var(--primary-bg);
  }

  .config-info {
    display: grid;
    gap: var(--space-1);
    min-width: 0;
  }

  .config-head,
  .config-meta {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-1-5);
  }

  .config-name {
    font-size: var(--settings-item-title-size);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
    overflow-wrap: anywhere;
  }

  .config-model,
  .shared-by {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .badge {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    padding: var(--space-0-5) var(--space-2);
    border-radius: var(--radius-sm);
    font-size: var(--settings-badge-size);
    font-weight: var(--font-weight-medium);
    white-space: nowrap;
  }

  .provider-badge,
  .share-badge {
    background: rgba(var(--primary-color-rgb), 0.12);
    color: var(--primary-on-surface);
  }

  .warn-badge {
    background: rgba(var(--warning-color-rgb), 0.12);
    color: var(--warning-text);
  }

  .active-badge {
    background: var(--success-bg);
    color: var(--success-text);
    border: 1px solid var(--success-border);
  }

  .test-success {
    background: rgba(var(--success-color-rgb), 0.1);
    color: var(--success-text);
  }

  .test-failed {
    background: rgba(var(--error-color-rgb), 0.1);
    color: var(--error-text);
  }

  .config-actions {
    display: flex;
    flex-shrink: 0;
    align-items: center;
    gap: var(--space-2);
  }

  .enabled-switch {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1-5);
  }

  .toggle-text {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
    cursor: pointer;
    user-select: none;
  }

  @media (max-width: 768px) {
    .config-card {
      flex-direction: column;
      align-items: stretch;
    }
  }
</style>
