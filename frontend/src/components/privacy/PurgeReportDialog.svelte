<!--
  PurgeReportDialog.svelte — the deletion report of a profile delete: the purge the server queued,
  followed to the end, with what each store lost and the check that nothing is left.
-->
<script lang="ts">
  import BaseModal from '$components/ui/BaseModal.svelte';
  import PurgeProgress from '$components/privacy/PurgeProgress.svelte';
  import type { PurgeStatus } from '$lib/api/privacy';
  import { t } from '$stores/app/locale';

  export let isOpen = false;
  /** The purge task the server returned; the dialog follows it while open. */
  export let taskId = '';
  export let title = '';
  export let onClose: () => void = () => {};
  export let onDone: (status: PurgeStatus) => void = () => {};
</script>

<BaseModal {isOpen} {onClose} size="md" {title}>
  {#if isOpen && taskId}
    {#key taskId}
      <PurgeProgress {taskId} {onDone} />
    {/key}
  {/if}
  <svelte:fragment slot="footer">
    <button class="btn btn-secondary" type="button" on:click={onClose}>{$t('common.close')}</button>
  </svelte:fragment>
</BaseModal>
