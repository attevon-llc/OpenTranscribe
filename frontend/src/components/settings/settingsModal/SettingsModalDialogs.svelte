<script lang="ts">
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import ProcessingDetailsModal from '$components/settings/ProcessingDetailsModal.svelte';
  import type { CloseFlow } from '$components/settings/settingsModal/closeFlow';
  import type { ConfirmDialog } from '$lib/ui/confirmDialog';
  import type { AdminStats } from '$lib/settings/adminStatsState';
  import { t } from '$stores/locale';

  /** The three dialogs the Settings modal owns: unsaved changes, an admin panel's confirmation, processing details. */
  export let closeFlow: CloseFlow;
  export let confirmDialog: ConfirmDialog;
  export let adminStats: AdminStats;
  export let showProcessingDetails: boolean;
  export let processingDetailsSection: string;

  const closeConfirming = closeFlow.confirming;
  const { isOpen: confirmOpen, title: confirmTitle, message: confirmMessage } = confirmDialog;
</script>

<!-- Close Confirmation Modal -->
<ConfirmationModal
  bind:isOpen={$closeConfirming}
  title={$t('settings.unsavedChanges')}
  message={$t('settings.unsavedChangesMessage')}
  confirmText={$t('settings.closeWithoutSaving')}
  cancelText={$t('settings.keepEditing')}
  variant="danger"
  on:confirm={closeFlow.close}
  on:cancel={() => closeConfirming.set(false)}
  on:close={() => closeConfirming.set(false)}
/>

<!-- Admin Confirmation Modal -->
<ConfirmationModal
  bind:isOpen={$confirmOpen}
  title={$confirmTitle}
  message={$confirmMessage}
  confirmText={$t('common.confirm')}
  cancelText={$t('settings.cancel')}
  variant="primary"
  on:confirm={confirmDialog.confirm}
  on:cancel={confirmDialog.cancel}
  on:close={confirmDialog.cancel}
/>

<!-- Processing Details Modal -->
<ProcessingDetailsModal
  bind:isOpen={showProcessingDetails}
  bind:section={processingDetailsSection}
  stats={$adminStats.stats}
/>
