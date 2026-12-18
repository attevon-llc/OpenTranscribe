<script lang="ts">
  /**
   * "Models for each task" (plan section 9.4): one row per task with a select of the
   * connections the user may use, "Default (<name>)" first. A task with no choice follows the
   * default connection; the server says which connection each row resolves to now, and the
   * row shows it with where its text goes. Rules shown beside the control, not hidden in it:
   * detecting personal data may only use a connection on this network (the server refuses a
   * cloud one with a 422), and speaker suggestions are never applied automatically.
   */
  import { createEventDispatcher, onMount } from 'svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import Banner from '$components/ui/Banner.svelte';
  import { t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';
  import { getErrorMessage } from '$lib/utils/apiError';
  import { llmProviderDisplayName, type UserLLMSettings } from '$lib/api/llmSettings';
  import { LLMTaskAssignmentsApi, type LLMTaskAssignment } from '$lib/api/llmTaskAssignments';
  import { TASK_KEYS } from '$lib/i18n/llmConnectionKeys';
  import { healthView } from '$lib/settings/llmConnectionView';
  import LLMConnectionHealth from './LLMConnectionHealth.svelte';
  import LLMEgressBadge from './LLMEgressBadge.svelte';

  /** Every connection the user may use: their own and those shared with them. */
  export let connections: UserLLMSettings[] = [];
  export let defaultId: string | null = null;

  const dispatch = createEventDispatcher<{ changed: void }>();

  let assignments: LLMTaskAssignment[] = [];
  let loading = true;
  let loadFailed = false;
  let savingTask: string | null = null;
  let heading: HTMLElement | undefined;

  $: defaultConnection = connections.find((c) => c.uuid === defaultId) ?? null;
  $: byUuid = new Map(connections.map((c) => [c.uuid, c]));

  /** The connections a task may use: detecting personal data only ever sees one on this network. */
  const usable = (task: LLMTaskAssignment['task']) => (c: UserLLMSettings) =>
    task !== 'redaction_detection' || c.egress === 'local';

  /**
   * What a task's select offers: the connections that are on, and the task's own assignment
   * even when that connection has been switched off (so the select still shows the stored
   * choice; the row says the default is used meanwhile).
   */
  const offered = (a: LLMTaskAssignment) => (c: UserLLMSettings) =>
    usable(a.task)(c) && (c.is_enabled !== false || c.uuid === a.llm_config_uuid);

  export async function load() {
    loadFailed = false;
    try {
      assignments = (await LLMTaskAssignmentsApi.list()).assignments;
    } catch {
      loadFailed = true;
    } finally {
      loading = false;
    }
  }

  /** Bring the panel into view and into the reading order (the "Choose tasks" follow-up). */
  export function reveal() {
    heading?.scrollIntoView?.({ block: 'start' });
    heading?.focus();
  }

  onMount(() => {
    void load();
  });

  async function change(task: LLMTaskAssignment['task'], value: string) {
    savingTask = task;
    try {
      const updated = await LLMTaskAssignmentsApi.assign(task, value || null);
      assignments = assignments.map((a) => (a.task === task ? updated : a));
      dispatch('changed');
    } catch (err: unknown) {
      toastStore.error(getErrorMessage(err, $t('llm.connections.tasks.saveFailed')), 6000);
      await load(); // put the select back on what the server holds
    } finally {
      savingTask = null;
    }
  }

  function effective(a: LLMTaskAssignment): UserLLMSettings | null {
    return a.effective_config_uuid ? byUuid.get(a.effective_config_uuid) ?? null : null;
  }
</script>

<section class="tasks" aria-labelledby="llm-tasks-heading">
  <h4 id="llm-tasks-heading" tabindex="-1" bind:this={heading}>
    {$t('llm.connections.tasks.title')}
  </h4>
  <p class="intro">{$t('llm.connections.tasks.intro')}</p>

  {#if loading}
    <SettingsSkeleton variant="rows" count={3} label={$t('common.loading')} />
  {:else if loadFailed}
    <Banner tone="error" spaced={false}>
      {$t('llm.connections.tasks.loadFailed')}
      <button type="button" class="btn btn-secondary btn-sm" on:click={load}>
        {$t('llm.connections.retry')}
      </button>
    </Banner>
  {:else}
    <ul class="rows">
      {#each assignments as a (a.task)}
        {@const keys = TASK_KEYS[a.task]}
        {@const used = effective(a)}
        <li class="row" data-testid="llm-task-row-{a.task}">
          <div class="meta">
            <label for="llm-task-{a.task}" class="label">{$t(keys.label)}</label>
            <p class="desc" id="llm-task-{a.task}-desc">{$t(keys.description)}</p>
            {#if a.task === 'redaction_detection'}
              <p class="rule">{$t('llm.connections.tasks.localOnly')}</p>
            {/if}
          </div>
          <div class="control">
            <select
              id="llm-task-{a.task}"
              class="form-control"
              aria-describedby="llm-task-{a.task}-desc llm-task-{a.task}-status"
              disabled={savingTask !== null}
              value={a.llm_config_uuid ?? ''}
              on:change={(e) => change(a.task, e.currentTarget.value)}
            >
              <option value="">
                {defaultConnection
                  ? $t('llm.connections.tasks.default', { name: defaultConnection.name })
                  : $t('llm.connections.tasks.defaultNone')}
              </option>
              {#each connections.filter(offered(a)) as c (c.uuid)}
                <option value={c.uuid}>
                  {c.name} ({llmProviderDisplayName(c.provider, $t)} · {c.model_name}){c.is_enabled ===
                  false
                    ? ` · ${$t('llm.connections.card.disabled')}`
                    : ''}
                </option>
              {/each}
            </select>
            <div class="status" id="llm-task-{a.task}-status">
              {#if a.llm_config_uuid && byUuid.get(a.llm_config_uuid)?.is_enabled === false}
                <span class="warn" data-testid="llm-task-{a.task}-assigned-off">
                  {$t('llm.connections.tasks.assignedOff')}
                </span>
              {/if}
              {#if a.effective_status === 'unusable'}
                <span class="warn">{$t('llm.connections.tasks.unusable')}</span>
              {:else if a.effective_status === 'none'}
                <span class="warn">{$t('llm.connections.tasks.none')}</span>
              {:else}
                <span>
                  {$t('llm.connections.tasks.using', {
                    name: used?.name ?? $t('llm.connections.tasks.serverProvider'),
                  })}
                </span>
                <LLMEgressBadge egress={a.effective_egress} />
                {#if used && healthView(used).kind === 'error'}
                  <LLMConnectionHealth config={used} />
                {/if}
                {#if a.task === 'redaction_detection' && a.effective_egress === 'remote'}
                  <span class="warn">{$t('llm.connections.tasks.redactionRemote')}</span>
                {/if}
              {/if}
            </div>
            {#if a.task === 'speaker_suggestions'}
              <p class="rule">{$t('llm.connections.tasks.speakerNote')}</p>
            {/if}
          </div>
        </li>
      {/each}
    </ul>
  {/if}
</section>

<style>
  .tasks {
    margin-top: var(--space-8);
  }

  h4 {
    margin: 0 0 var(--space-1);
    font-size: var(--settings-card-title-size);
  }

  h4:focus {
    outline: none;
  }

  h4:focus-visible {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: 4px;
  }

  .intro {
    margin: 0 0 var(--space-4);
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .rows {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    margin: 0;
    padding: 0;
    list-style: none;
  }

  .row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1.2fr);
    gap: var(--space-4);
    padding: var(--space-4);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--card-background);
  }

  .label {
    font-size: var(--settings-help-size);
    font-weight: var(--font-weight-medium);
    color: var(--text-color);
  }

  .desc,
  .rule {
    margin: var(--space-1) 0 0;
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .status {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
    margin-top: var(--space-2);
    font-size: var(--settings-badge-size);
    color: var(--text-secondary);
  }

  .warn {
    color: var(--warning-text);
  }

  @media (max-width: 768px) {
    .row {
      grid-template-columns: minmax(0, 1fr);
    }
  }
</style>
