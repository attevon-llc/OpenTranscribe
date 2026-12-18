<script lang="ts">
  /**
   * One line of health on a connection card (plan section 9.7): what real traffic says, else
   * what the explicit test said, else "Not tested". Each state is a word in a badge, never a
   * colour alone. The error is a class (`last_error_code`), never provider text.
   */
  import Badge from '$components/ui/Badge.svelte';
  import { t } from '$stores/app/locale';
  import type { UserLLMSettings } from '$lib/api/llmSettings';
  import { HEALTH_ERROR_KEYS } from '$lib/i18n/llmConnectionKeys';
  import { healthView } from '$lib/settings/llmConnectionView';
  import { formatDateTime } from '$lib/utils/formatting';

  export let config: UserLLMSettings;

  $: view = healthView(config);
  $: errorKey = view.kind === 'error' && view.code ? HEALTH_ERROR_KEYS[view.code] : null;
  $: at = view.kind === 'notTested' ? '' : formatDateTime(view.at);
</script>

<span class="health" data-health={view.kind}>
  {#if view.kind === 'error'}
    <Badge variant="error" size="md">{$t('llm.connections.health.error')}</Badge>
    <span class="meta">
      {errorKey ? $t(errorKey) : $t('llm.connections.healthError.provider_error')}{at
        ? ` · ${at}`
        : ''}
    </span>
  {:else if view.kind === 'healthy'}
    <Badge variant="success" size="md">{$t('llm.connections.health.healthy')}</Badge>
    {#if at}<span class="meta">{$t('llm.connections.health.lastUsed', { time: at })}</span>{/if}
  {:else if view.kind === 'testedOk'}
    <Badge variant="success" size="md">{$t('llm.connections.health.testedOk')}</Badge>
    <span class="meta">{$t('llm.connections.health.neverUsed')}{at ? ` · ${at}` : ''}</span>
  {:else if view.kind === 'testFailed'}
    <Badge variant="error" size="md">{$t('llm.connections.health.testFailed')}</Badge>
    {#if at}<span class="meta">{at}</span>{/if}
  {:else}
    <Badge variant="warning" size="md">{$t('llm.connections.health.notTested')}</Badge>
    <span class="meta">{$t('llm.connections.health.notTestedHint')}</span>
  {/if}
</span>

<style>
  .health {
    display: inline-flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
  }

  .meta {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }
</style>
