<script lang="ts">
  import './support-access.css';
  import { SUPPORT_LEVEL_KEYS } from '$lib/i18n/keyMaps';
  import { locale, t } from '$stores/app/locale';
  import BaseModal from '$components/ui/BaseModal.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import {
    SupportAccessApi,
    type GrantPerspective,
    type SupportGrant,
    type SupportGrantUse,
  } from '$lib/api/supportAccess';

  /**
   * The tenant's Access Transparency view: every request a support grant authorised.
   * "No recorded access" and "could not load" are different states and render differently.
   */
  export let isOpen = false;
  export let grant: SupportGrant | null = null;
  export let perspective: GrantPerspective = 'staff';
  export let onClose: () => void = () => {};

  const PAGE = 25;

  let uses: SupportGrantUse[] = [];
  let nextCursor: string | null = null;
  let loading = false;
  let failed = false;
  let loadedFor: string | null = null;

  function syncOpenGrant(open: boolean, grantUuid: string | undefined) {
    if (!open) {
      loadedFor = null;
      return;
    }
    if (!grantUuid || loadedFor === grantUuid) return;
    loadedFor = grantUuid;
    uses = [];
    nextCursor = null;
    void load(null);
  }

  $: syncOpenGrant(isOpen, grant?.uuid);

  async function load(cursor: string | null) {
    if (!grant) return;
    loading = true;
    failed = false;
    try {
      const page = await SupportAccessApi.listUses(perspective, grant.uuid, {
        limit: PAGE,
        cursor,
      });
      uses = cursor === null ? page.items : [...uses, ...page.items];
      nextCursor = page.next_cursor;
    } catch {
      failed = true;
    } finally {
      loading = false;
    }
  }

  function when(iso: string): string {
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? iso : d.toLocaleString($locale);
  }
</script>

<BaseModal {isOpen} {onClose} title={$t('supportAccess.uses.title')} size="lg">
  {#if failed}
    <p class="state error" role="alert">{$t('supportAccess.uses.loadFailed')}</p>
  {:else if loading && uses.length === 0}
    <div class="state"><Spinner /></div>
  {:else if uses.length === 0}
    <p class="state">{$t('supportAccess.uses.empty')}</p>
  {:else}
    <div class="support-table-wrap">
      <table class="support-table">
        <thead>
          <tr>
            <th scope="col">{$t('supportAccess.uses.col.time')}</th>
            <th scope="col">{$t('supportAccess.uses.col.method')}</th>
            <th scope="col">{$t('supportAccess.uses.col.route')}</th>
            <th scope="col">{$t('supportAccess.uses.col.resource')}</th>
            <th scope="col">{$t('supportAccess.uses.col.need')}</th>
          </tr>
        </thead>
        <tbody>
          {#each uses as use, i (i)}
            <tr>
              <td class="nowrap"><bdi>{when(use.occurred_at)}</bdi></td>
              <td><bdi>{use.method}</bdi></td>
              <td><code><bdi>{use.route}</bdi></code></td>
              <td>
                {#if use.resource_type || use.resource_uuid}
                  {use.resource_type ?? ''}
                  {#if use.resource_uuid}<code class="uuid">
                      <bdi>{use.resource_uuid}</bdi>
                    </code>{/if}
                {/if}
              </td>
              <td>{use.need ? $t(SUPPORT_LEVEL_KEYS[use.need]) : ''}</td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
    {#if nextCursor !== null}
      <button
        type="button"
        class="btn btn-secondary more"
        disabled={loading}
        on:click={() => load(nextCursor)}
      >
        {$t('supportAccess.loadMore')}
      </button>
    {/if}
  {/if}
</BaseModal>

<style>
  .state {
    margin: var(--space-4) 0;
    text-align: center;
    color: var(--text-secondary);
    font-size: var(--font-size-md);
  }
  .state.error {
    color: var(--error-text);
  }
  .nowrap {
    white-space: nowrap;
  }
  code {
    font-size: var(--font-size-xs);
    overflow-wrap: anywhere;
  }
  .uuid {
    display: block;
    color: var(--text-secondary);
  }
  .more {
    display: block;
    margin: var(--space-4) auto 0 auto;
  }
</style>
