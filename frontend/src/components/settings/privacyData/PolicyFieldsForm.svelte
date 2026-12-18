<!--
  PolicyFieldsForm.svelte — a list of privacy settings edited together and saved in one request.

  The fields come from `$lib/settings/privacyPolicyFields` (the Policy and Retention tabs each pass
  their own list). Only the keys the person changed are sent; the server validates every value and
  answers with the whole policy, which replaces the draft. A refusal (out of range, bound by the
  platform) is shown as the server's own sentence and leaves the draft for the person to correct.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import {
    PrivacyApi,
    type PrivacyPolicyAdmin,
    type PrivacySettingsUpdate,
  } from '$lib/api/privacy';
  import type { PrivacyField } from '$lib/settings/privacyPolicyFields';
  import { privacyDataErrorKey } from '$lib/settings/privacyDataErrors';
  import { resetEffectivePrivacy } from '$stores/privacy/privacyPolicy';
  import { t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';

  export let policy: PrivacyPolicyAdmin;
  export let fields: PrivacyField[];
  /** Used in element ids so two forms on one page never share a label target. */
  export let formId: string;

  const dispatch = createEventDispatcher<{ saved: PrivacyPolicyAdmin }>();

  type Draft = Record<string, boolean | number | string>;
  let draft: Draft = fromPolicy(policy);
  let seen: PrivacyPolicyAdmin = policy;
  let saving = false;
  let errorKey = '';

  function fromPolicy(source: PrivacyPolicyAdmin): Draft {
    const values = source.settings as unknown as Draft;
    return Object.fromEntries(
      fields.map((f) => [f.key, values[f.key] as boolean | number | string])
    );
  }

  // A new policy object from the parent (another tab saved) replaces the draft.
  function adopt(next: PrivacyPolicyAdmin) {
    if (next === seen) return;
    seen = next;
    draft = fromPolicy(next);
  }
  $: adopt(policy);

  $: stored = policy.settings as unknown as Draft;
  $: changed = fields.filter((f) => draft[f.key] !== stored[f.key]);

  async function save() {
    if (saving || changed.length === 0) return;
    saving = true;
    errorKey = '';
    try {
      const update = Object.fromEntries(changed.map((f) => [f.key, draft[f.key]]));
      const next = await PrivacyApi.updatePolicy(update as PrivacySettingsUpdate);
      resetEffectivePrivacy();
      seen = next;
      draft = fromPolicy(next);
      dispatch('saved', next);
      toastStore.success($t('privacyData.saved'));
    } catch (error) {
      console.error('Failed to save the privacy settings:', error);
      errorKey = privacyDataErrorKey(error, 'privacyData.error.saveFailed');
    } finally {
      saving = false;
    }
  }

  function discard() {
    draft = fromPolicy(policy);
    errorKey = '';
  }

  const onNumber = (key: string, event: Event) => {
    const value = (event.currentTarget as HTMLInputElement).valueAsNumber;
    draft = { ...draft, [key]: Number.isNaN(value) ? 0 : value };
  };
</script>

<form class="fields" data-testid="policy-fields-{formId}" on:submit|preventDefault={save}>
  {#each fields as field (field.key)}
    <div class="field">
      {#if field.kind === 'switch'}
        <label class="check" for="{formId}-{field.key}">
          <input
            id="{formId}-{field.key}"
            type="checkbox"
            checked={draft[field.key] === true}
            on:change={(e) => (draft = { ...draft, [field.key]: e.currentTarget.checked })}
          />
          <span>{$t(field.label)}</span>
        </label>
      {:else if field.kind === 'number'}
        <label class="label" for="{formId}-{field.key}">{$t(field.label)}</label>
        <div class="number">
          <input
            id="{formId}-{field.key}"
            class="settings-number-input"
            type="number"
            min="0"
            value={draft[field.key]}
            on:input={(e) => onNumber(field.key, e)}
          />
          <span class="unit">{$t(field.unit)}</span>
        </div>
      {:else}
        <label class="label" for="{formId}-{field.key}">{$t(field.label)}</label>
        <select
          id="{formId}-{field.key}"
          value={draft[field.key]}
          on:change={(e) => (draft = { ...draft, [field.key]: e.currentTarget.value })}
        >
          {#each field.options as option (option.value)}
            <option value={option.value}>{$t(option.label)}</option>
          {/each}
        </select>
      {/if}
      <p class="help">{$t(field.help)}</p>
    </div>
  {/each}

  {#if errorKey}
    <p class="error" role="alert" data-testid="policy-fields-error">{$t(errorKey)}</p>
  {/if}

  <div class="actions">
    <button class="btn btn-primary" type="submit" disabled={saving || changed.length === 0}>
      {saving ? $t('common.saving') : $t('common.save')}
    </button>
    <button
      class="btn btn-secondary"
      type="button"
      disabled={saving || changed.length === 0}
      on:click={discard}
    >
      {$t('privacyData.discard')}
    </button>
  </div>
</form>

<style>
  .fields {
    display: flex;
    flex-direction: column;
    gap: var(--settings-stack-gap);
  }

  .field {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
  }

  .label,
  .check {
    font-size: var(--settings-label-size);
    font-weight: var(--font-weight-medium);
    color: var(--text-color);
  }

  .check {
    display: flex;
    gap: var(--space-2);
    align-items: center;
    cursor: pointer;
  }

  .number {
    display: flex;
    gap: var(--space-2);
    align-items: center;
  }

  .unit,
  .help {
    margin: 0;
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .help {
    max-width: var(--measure-prose);
    line-height: var(--line-height-snug);
  }

  select {
    max-width: 24rem;
  }

  .error {
    margin: 0;
    color: var(--error-text);
    font-size: var(--settings-text-size);
  }

  .actions {
    display: flex;
    gap: var(--space-2);
  }
</style>
