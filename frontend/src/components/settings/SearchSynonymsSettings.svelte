<!--
  SearchSynonymsSettings.svelte: the instance-wide search synonym list (#1076 SQ-L).

  One rule per line, Solr format: "car, auto" makes the words equivalent, "tv => television"
  rewrites the left word to the right one. A save reloads the list into the live index, so it
  applies to the next search with no reindex. The server bounds and validates every rule; the
  page only echoes the limits and says which rule it refused.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import FormField from '$components/ui/FormField.svelte';
  import Banner from '$components/ui/Banner.svelte';
  import Toggle from '$components/ui/Toggle.svelte';
  import { t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';
  import { getErrorMessage } from '$lib/utils/apiError';
  import {
    fetchSearchSynonyms,
    parseRuleLines,
    saveSearchSynonyms,
    synonymsRefusal,
    type SearchSynonyms,
  } from '$lib/settings/searchSynonyms';

  let loaded: SearchSynonyms | null = null;
  let enabled = false;
  let text = '';
  let loadFailed = false;
  let saving = false;
  let refusal: { key: string; line?: number } | null = null;

  $: rules = parseRuleLines(text);
  $: limits = loaded?.limits;
  $: dirty =
    loaded !== null && (enabled !== loaded.enabled || rules.join('\n') !== loaded.rules.join('\n'));
  $: overLimit = limits !== undefined && rules.length > limits.max_rules;

  function adopt(state: SearchSynonyms) {
    loaded = state;
    enabled = state.enabled;
    text = state.rules.join('\n');
  }

  onMount(async () => {
    try {
      adopt(await fetchSearchSynonyms());
    } catch {
      loadFailed = true;
    }
  });

  async function save() {
    saving = true;
    refusal = null;
    try {
      adopt(await saveSearchSynonyms(enabled, rules));
      toastStore.success($t('settings.search.synonymsSaved'));
    } catch (error) {
      refusal = synonymsRefusal(error) ?? null;
      if (!refusal)
        toastStore.error(getErrorMessage(error, $t('settings.search.synonymsSaveFailed')));
    } finally {
      saving = false;
    }
  }
</script>

<section class="synonyms" aria-labelledby="search-synonyms-title">
  <h4 id="search-synonyms-title" class="synonyms-title">{$t('settings.search.synonymsTitle')}</h4>
  <p class="synonyms-help">{$t('settings.search.synonymsHelp')}</p>

  {#if loadFailed}
    <Banner tone="warning">{$t('settings.search.synonymsLoadFailed')}</Banner>
  {:else if loaded}
    {#if !loaded.supported}
      <Banner tone="neutral">{$t('settings.search.synonymsError.unsupported')}</Banner>
    {:else}
      <div class="synonyms-switch">
        <label for="search-synonyms-enabled">{$t('settings.search.synonymsEnabled')}</label>
        <Toggle
          id="search-synonyms-enabled"
          checked={enabled}
          onchange={(next) => (enabled = next)}
          busy={saving}
        />
      </div>

      <FormField
        id="search-synonyms-rules"
        label={$t('settings.search.synonymsRules')}
        hint={$t('settings.search.synonymsRuleCount', {
          count: rules.length,
          max: loaded.limits.max_rules,
        })}
        error={overLimit
          ? $t('settings.search.synonymsError.tooManyRules', { max: loaded.limits.max_rules })
          : ''}
        let:describedby
        let:invalid
      >
        <textarea
          id="search-synonyms-rules"
          class="synonyms-rules"
          aria-describedby={describedby}
          aria-invalid={invalid}
          bind:value={text}
          rows="8"
          spellcheck="false"
          dir="ltr"
          placeholder={$t('settings.search.synonymsPlaceholder')}></textarea>
      </FormField>

      {#if refusal}
        <Banner tone="error">
          {$t(refusal.key, {
            line: refusal.line ?? 0,
            max: loaded.limits.max_rules,
            chars: loaded.limits.max_rule_chars,
            terms: loaded.limits.max_terms_per_rule,
          })}
        </Banner>
      {/if}

      <div class="synonyms-actions">
        <button
          type="button"
          class="btn btn-primary"
          on:click={save}
          disabled={saving || !dirty || overLimit}
        >
          {saving ? $t('settings.search.synonymsSaving') : $t('settings.search.synonymsSave')}
        </button>
      </div>
    {/if}
  {/if}
</section>

<style>
  .synonyms {
    margin-top: var(--space-5);
    padding-top: var(--space-5);
    border-top: 1px solid var(--border-color);
  }

  .synonyms-title {
    margin: 0 0 var(--space-2);
    font-size: var(--font-size-body);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .synonyms-help {
    margin: 0 0 var(--space-3);
    color: var(--text-secondary);
    font-size: var(--font-size-md);
  }

  .synonyms-switch {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
    margin-bottom: var(--space-3);
  }

  .synonyms :global(.form-field textarea) {
    width: 100%;
    resize: vertical;
    font-family: var(--font-mono);
  }

  .synonyms-actions {
    display: flex;
    justify-content: flex-end;
    margin-top: var(--space-3);
  }
</style>
