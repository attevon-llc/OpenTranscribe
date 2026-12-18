<script lang="ts">
  /**
   * Share one tag with specific users and groups.
   *
   * The middle tier between "mine alone" and "Share with everyone", which
   * publishes to the whole deployment. Sharing a tag gives the recipient the
   * *word* — they see it, filter by it and apply it, so they use yours instead
   * of coining a duplicate. Renaming, merging and deleting stay with the owner,
   * which is why there is no permission picker here (unlike collection
   * sharing, where viewer/editor is a real distinction).
   *
   * Reuses `ShareTargetSearch` so finding a user or group works exactly as it
   * does when sharing a collection.
   */
  import { onMount } from 'svelte';
  import { t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';
  import { getErrorMessage } from '$lib/utils/apiError';
  import { listTagShares, shareTag, revokeTagShare } from '$lib/api/tags';
  import type { TagShareTarget } from '$lib/types/tag';
  import type { ShareTargetSearchResult } from '$lib/types/groups';
  import BaseModal from '$components/ui/BaseModal.svelte';
  import ShareTargetSearch from '$components/sharing/ShareTargetSearch.svelte';
  import Spinner from '$components/ui/Spinner.svelte';

  interface Props {
    tagUuid: string;
    tagName: string;
    onclose?: () => void;
    /** Fired after a grant or revoke went through, so the owner can refresh its list. */
    onchanged?: () => void;
  }

  const { tagUuid, tagName, onclose, onchanged }: Props = $props();

  let shares = $state<TagShareTarget[]>([]);
  let loading = $state(true);
  let busy = $state(false);

  // Feeds the search's own de-duplication, so an existing recipient is not offered again.
  const existingTargets = $derived(
    shares.map((share) => ({ type: share.target_type, uuid: share.uuid }))
  );

  async function load() {
    loading = true;
    try {
      shares = await listTagShares(tagUuid);
    } catch (error: unknown) {
      toastStore.error(getErrorMessage(error, $t('tags.manager.share.loadFailed')));
      shares = [];
    } finally {
      loading = false;
    }
  }

  onMount(load);

  /** One grant or revoke: toast the outcome, then reload the recipients and tell the owner. */
  async function change(request: () => Promise<unknown>, done: string, failed: string) {
    busy = true;
    try {
      await request();
      toastStore.success(done);
      await load();
      onchanged?.();
    } catch (error: unknown) {
      toastStore.error(getErrorMessage(error, failed));
    } finally {
      busy = false;
    }
  }

  const addTarget = (target: ShareTargetSearchResult) =>
    change(
      () =>
        shareTag(tagUuid, {
          target_user_uuid: target.type === 'user' ? target.uuid : undefined,
          target_group_uuid: target.type === 'group' ? target.uuid : undefined,
        }),
      $t('tags.manager.share.added', { name: target.name }),
      $t('tags.manager.share.addFailed')
    );

  const revoke = (share: TagShareTarget) =>
    change(
      () => revokeTagShare(tagUuid, share.uuid),
      $t('tags.manager.share.revoked', { name: share.display_name }),
      $t('tags.manager.share.revokeFailed')
    );
</script>

<BaseModal
  isOpen
  size="sm"
  title={$t('tags.manager.share.title', { name: tagName })}
  onClose={() => onclose?.()}
>
  <div class="tag-share">
    <p class="share-note">{$t('tags.manager.share.description')}</p>

    <ShareTargetSearch
      existingShareTargets={existingTargets}
      on:select={(event) => addTarget(event.detail)}
    />

    {#if loading}
      <div class="share-loading"><Spinner size="small" /></div>
    {:else if shares.length === 0}
      <p class="share-empty">{$t('tags.manager.share.none')}</p>
    {:else}
      <ul class="share-list">
        {#each shares as share (share.uuid)}
          <li class="share-row">
            <span class="share-target">
              <span class="share-kind">
                {share.target_type === 'group'
                  ? $t('tags.manager.share.group')
                  : $t('tags.manager.share.user')}
              </span>
              <span class="share-name">{share.display_name}</span>
            </span>
            <button
              type="button"
              class="btn btn-ghost"
              onclick={() => revoke(share)}
              disabled={busy}
              title={$t('tags.manager.share.revokeTooltip')}
            >
              {$t('tags.manager.share.revoke')}
            </button>
          </li>
        {/each}
      </ul>
    {/if}
  </div>
</BaseModal>

<style>
  .tag-share {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  .share-note,
  .share-empty {
    margin: 0;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .share-list {
    margin: 0;
    padding: 0;
    list-style: none;
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
  }

  .share-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-2);
    padding: var(--space-1-5) var(--space-2);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
  }

  .share-target {
    display: flex;
    align-items: baseline;
    gap: var(--space-2);
    min-width: 0;
  }

  .share-kind {
    flex-shrink: 0;
    font-size: var(--font-size-2xs);
    font-weight: var(--font-weight-semibold);
    letter-spacing: 0.04em;
    text-transform: uppercase;
    color: var(--text-secondary);
  }

  .share-name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .share-loading {
    padding: var(--space-1) 0;
  }
</style>
