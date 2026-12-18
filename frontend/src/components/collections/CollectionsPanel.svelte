<script lang="ts">
  import { SvelteURLSearchParams } from 'svelte/reactivity';
  import type { Collection, CollectionVisibility } from '$lib/types/collection';
  import type { SummaryPrompt } from '$lib/api/prompts';
  import { onMount, onDestroy } from 'svelte';
  import { fade } from 'svelte/transition';
  import axiosInstance from '$lib/axios';
  import { PromptsApi } from '$lib/api/prompts';
  import { toastStore } from '$stores/app/toast';
  import { t } from '$stores/app/locale';
  import { getErrorMessage } from '$lib/utils/apiError';
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import { createConfirmDialog } from '$lib/ui/confirmDialog';
  import MetadataChips from '$components/ui/MetadataChips.svelte';
  import ShareCollectionModal from '$components/sharing/ShareCollectionModal.svelte';
  import { SharingApi } from '$lib/api/sharing';
  import { CollectionsApi } from '$lib/api/collections';
  import { user as userStore } from '$stores/auth/auth';
  import type { SharedCollection } from '$lib/types/groups';
  import Spinner from '$components/ui/Spinner.svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import CollectionsList from '$components/collections/CollectionsList.svelte';
  import HeldCollectionCard from '$components/collections/HeldCollectionCard.svelte';
  import { heldCount, refreshHeldCount } from '$lib/legalHold/heldCount';
  import SharedCollectionsSection from '$components/collections/SharedCollectionsSection.svelte';
  import CollectionFormModal from '$components/collections/CollectionFormModal.svelte';

  // Props
  export let selectedMediaIds: string[] = []; // UUIDs
  export let onCollectionSelect: (collectionId: string) => void = () => {}; // UUID
  export let viewMode: 'manage' | 'add' = 'manage';
  /** The computed "Legal hold" collection was chosen: the gallery filters to held files. */
  export let onHeldSelect: (() => void) | null = null;

  // State
  let collections: Collection[] = [];
  let sharedCollections: SharedCollection[] = [];
  let showShareModal = false;
  let shareModalCollectionUuid = '';
  let shareModalCollectionName = '';
  let shareModalCanManage = false;
  let shareModalRestricted = false;
  let loading = false;
  const confirmDialog = createConfirmDialog();
  const {
    isOpen: confirmOpen,
    title: confirmTitle,
    message: confirmMessage,
    confirmText: confirmLabel,
  } = confirmDialog;
  let showCreateModal = false;
  let showEditModal = false;
  let collectionToEdit: Collection | null = null;
  let newCollectionName = '';
  let newCollectionDescription = '';
  let editCollectionName = '';
  let editCollectionDescription = '';
  let creating = false;
  let updating = false;
  let selectedCollectionId: string | null = null; // UUID
  let addingToCollection = false;

  /**
   * Which collections the selection already belongs to, shown as chips.
   *
   * The mirror of the tag modal's chips, using the same `MetadataChips`
   * component so both organizing modals read identically. Removable for a
   * single file; read-only with an "in N of M" count for several, because
   * removing across a mixed selection is ambiguous in a way adding is not.
   */
  let currentCollections: Array<{
    uuid: string;
    name: string;
    file_count: number;
    selection_size: number;
  }> = [];
  let currentLoading = false;
  // Guards against an earlier (slower) loadCurrentCollections() call resolving
  // AFTER a later (faster) one and overwriting the chips with stale data for a
  // previous selection — same pattern as TagManagerModal's fileRequestId.
  let currentCollectionsRequestId = 0;

  $: isSingleFile = selectedMediaIds.length === 1;

  async function loadCurrentCollections() {
    const requestId = ++currentCollectionsRequestId;
    if (viewMode !== 'add' || selectedMediaIds.length === 0) {
      currentCollections = [];
      return;
    }
    currentLoading = true;
    try {
      const params = new SvelteURLSearchParams();
      for (const uuid of selectedMediaIds) params.append('file_uuids', uuid);
      const response = await axiosInstance.get('/collections/for-files', { params });
      if (requestId !== currentCollectionsRequestId) return;
      currentCollections = response.data;
    } catch {
      if (requestId !== currentCollectionsRequestId) return;
      // Non-fatal: adding still works without the chips.
      currentCollections = [];
    } finally {
      if (requestId === currentCollectionsRequestId) currentLoading = false;
    }
  }

  $: if (selectedMediaIds) void loadCurrentCollections();

  async function removeFromCollection(chip: { uuid: string; name: string }) {
    if (!isSingleFile) return;
    try {
      await axiosInstance.delete(`/collections/${chip.uuid}/media`, {
        data: { media_file_ids: selectedMediaIds },
      });
      await loadCurrentCollections();
      await fetchCollections();
    } catch (error: unknown) {
      console.error('Failed to remove from collection', error);
    }
  }

  // Search state
  let searchQuery = '';

  // Filtered collections based on search
  $: filteredCollections = searchQuery.trim()
    ? collections.filter(
        (c) =>
          c.name.toLowerCase().includes(searchQuery.trim().toLowerCase()) ||
          (c.description && c.description.toLowerCase().includes(searchQuery.trim().toLowerCase()))
      )
    : collections;

  $: filteredSharedCollections = searchQuery.trim()
    ? sharedCollections.filter(
        (c) =>
          c.name.toLowerCase().includes(searchQuery.trim().toLowerCase()) ||
          (c.description && c.description.toLowerCase().includes(searchQuery.trim().toLowerCase()))
      )
    : sharedCollections;

  // Prompt selection state
  let availablePrompts: SummaryPrompt[] = [];
  let newCollectionPromptId: string | null = null;
  let editCollectionPromptId: string | null = null;
  let newCollectionVisibility: CollectionVisibility = 'organization';
  let editCollectionVisibility: CollectionVisibility = 'organization';
  // Only an organization has anyone to hide a collection from; the server refuses a
  // restricted personal collection (422), so the choice is not offered outside one.
  $: inOrganization = !!$userStore?.org_id;
  let loadingPrompts = false;

  // Fetch collections
  async function fetchCollections() {
    loading = true;

    try {
      collections = await CollectionsApi.list('mine');
    } catch (err: unknown) {
      console.error('Error fetching collections:', err);
      toastStore.error($t('collectionsPanel.failedToLoad'));
    } finally {
      loading = false;
    }
  }

  // System default prompt (Universal Content Analyzer) — used as the
  // default selection when creating new collections. Users can override.
  let systemDefaultPromptId: string | null = null;

  // Fetch available prompts for dropdown
  async function fetchPrompts() {
    loadingPrompts = true;
    try {
      availablePrompts = await PromptsApi.getAllPrompts();
      // Find the system default (Universal Content Analyzer) — used as
      // the pre-selected default when creating new collections.
      const systemDefault = availablePrompts.find((p) => p.is_system_default);
      if (systemDefault) {
        systemDefaultPromptId = systemDefault.uuid;
        // Apply to the Create form if it hasn't been touched yet
        if (newCollectionPromptId === null) {
          newCollectionPromptId = systemDefault.uuid;
        }
      }
    } catch (err: unknown) {
      console.error('Error fetching prompts:', err);
      // Non-critical: prompts dropdown will just be empty
    } finally {
      loadingPrompts = false;
    }
  }

  // Fetch shared collections
  async function fetchSharedCollections() {
    try {
      sharedCollections = await SharingApi.fetchSharedCollections();
    } catch (err: unknown) {
      console.error('Error fetching shared collections:', err);
    }
  }

  // Open share modal for a collection
  function openShareModal(collection: Collection) {
    shareModalCollectionUuid = collection.uuid;
    shareModalCollectionName = collection.name;
    // Backend already computes ownership per collection (`my_permission`,
    // default 'owner' when absent). Only the owner may manage shares
    // (`_require_collection_owner`) — mirror that here instead of assuming true.
    shareModalCanManage = (collection.my_permission ?? 'owner') === 'owner';
    shareModalRestricted = collection.visibility === 'restricted';
    showShareModal = true;
  }

  // Handle share completion - refresh collections
  function handleShared() {
    void fetchCollections();
    void fetchSharedCollections();
  }

  // Create new collection
  async function createCollection() {
    if (!newCollectionName.trim()) return;

    creating = true;

    try {
      const response = await axiosInstance.post('/collections', {
        name: newCollectionName.trim(),
        description: newCollectionDescription.trim() || null,
        default_prompt_id: newCollectionPromptId || null,
        ...(inOrganization ? { visibility: newCollectionVisibility } : {}),
      });

      collections = [...collections, { ...response.data, media_count: 0 }];

      // Reset form for potential next collection. Keep the system default prompt
      // pre-selected so users don't have to re-select it every time.
      newCollectionName = '';
      newCollectionDescription = '';
      newCollectionPromptId = systemDefaultPromptId;
      newCollectionVisibility = 'organization';

      // If in add mode and media is selected, add to new collection
      if (viewMode === 'add' && selectedMediaIds.length > 0) {
        await addMediaToCollection(response.data.uuid);
        // Close create modal after adding media since the workflow is complete
        showCreateModal = false;
        // Trigger callback to refresh filters after adding media
        onCollectionSelect(response.data.uuid);
      } else {
        toastStore.success($t('collectionsPanel.createdSuccess', { name: response.data.name }));
        // Close the create modal but keep the manage collections modal open
        showCreateModal = false;
        // Don't trigger collection selection callback in manage mode during creation
      }
    } catch (err: unknown) {
      console.error('Error creating collection:', err);
      toastStore.error(getErrorMessage(err, $t('collectionsPanel.failedToCreate')));
    } finally {
      creating = false;
    }
  }

  // Update collection
  async function updateCollection() {
    if (!collectionToEdit || !editCollectionName.trim()) return;
    // Capture before the await — the closure below can't rely on the narrowing.
    const editing = collectionToEdit;

    updating = true;

    try {
      const response = await axiosInstance.put(`/collections/${collectionToEdit.uuid}`, {
        name: editCollectionName.trim(),
        description: editCollectionDescription.trim() || null,
        default_prompt_id: editCollectionPromptId || null,
      });

      // Update local state
      collections = collections.map((col) =>
        col.uuid === editing.uuid ? { ...col, ...response.data } : col
      );

      // Visibility has its own owner-only route; PUT does not carry it.
      if (
        editing.can_change_visibility &&
        editCollectionVisibility !== (editing.visibility ?? 'organization')
      ) {
        await changeVisibility(editing, editCollectionVisibility);
      }

      toastStore.success($t('collectionsPanel.updatedSuccess', { name: editCollectionName }));
      showEditModal = false;
      collectionToEdit = null;
    } catch (err: unknown) {
      console.error('Error updating collection:', err);
      toastStore.error(getErrorMessage(err, $t('collectionsPanel.failedToUpdate')));
    } finally {
      updating = false;
    }
  }

  async function changeVisibility(collection: Collection, visibility: CollectionVisibility) {
    try {
      const updated = await CollectionsApi.setVisibility(collection.uuid, visibility);
      collections = collections.map((col) =>
        col.uuid === collection.uuid ? { ...col, ...updated } : col
      );
      toastStore.success(
        $t(
          visibility === 'restricted'
            ? 'collectionsPanel.visibility.nowRestricted'
            : 'collectionsPanel.visibility.nowOrganization',
          { name: collection.name }
        )
      );
    } catch (err: unknown) {
      console.error('Error changing collection visibility:', err);
      toastStore.error(getErrorMessage(err, $t('collectionsPanel.visibility.failed')));
    }
  }

  // Open edit modal
  function openEditModal(collection: Collection) {
    collectionToEdit = collection;
    editCollectionVisibility = collection.visibility ?? 'organization';
    editCollectionName = collection.name;
    editCollectionDescription = collection.description || '';
    editCollectionPromptId = collection.default_prompt_id || null;
    showEditModal = true;
  }

  // Open delete confirmation
  function openDeleteConfirm(collection: Collection) {
    confirmDialog.request(
      $t('collectionsPanel.deleteCollectionTitle'),
      $t('collectionsPanel.deleteConfirmMessage', { name: collection.name }),
      () => deleteCollection(collection),
      { confirmText: $t('collectionsPanel.deleteCollectionButton') }
    );
  }

  // Delete collection
  async function deleteCollection(deletingCollection: Collection) {
    try {
      await axiosInstance.delete(`/collections/${deletingCollection.uuid}`);
      collections = collections.filter((col) => col.uuid !== deletingCollection.uuid);

      if (selectedCollectionId === deletingCollection.uuid) {
        selectedCollectionId = null;
      }

      toastStore.success($t('collectionsPanel.deletedSuccess', { name: deletingCollection.name }));
    } catch (err: unknown) {
      console.error('Error deleting collection:', err);
      toastStore.error(getErrorMessage(err, $t('collectionsPanel.failedToDelete')));
    }
  }

  // Add selected media to collection
  async function addMediaToCollection(collectionId: string) {
    if (!selectedMediaIds.length) return;

    addingToCollection = true;

    try {
      const response = await axiosInstance.post(`/collections/${collectionId}/media`, {
        media_file_ids: selectedMediaIds,
      });

      // Update media count
      collections = collections.map((col) =>
        col.uuid === collectionId
          ? { ...col, media_count: col.media_count + (response.data.added || 0) }
          : col
      );

      // Show success message
      const collection = collections.find((c) => c.uuid === collectionId);
      toastStore.success(
        $t('collectionsPanel.addedSuccess', {
          count: response.data.added,
          name: collection?.name || 'collection',
        })
      );

      // Trigger callback to close modal and refresh
      onCollectionSelect(collectionId);
    } catch (err: unknown) {
      console.error('Error adding media to collection:', err);
      toastStore.error(getErrorMessage(err, $t('collectionsPanel.failedToAddMedia')));
    } finally {
      addingToCollection = false;
    }
  }

  // Handle collection click
  function handleCollectionClick(collection: Collection) {
    if (viewMode === 'manage') {
      selectedCollectionId = collection.uuid;
      onCollectionSelect(collection.uuid);
    } else if (viewMode === 'add' && selectedMediaIds.length > 0) {
      void addMediaToCollection(collection.uuid);
    }
  }

  function handleShareWsEvent() {
    void fetchCollections();
    void fetchSharedCollections();
  }

  // A collection this person could see was restricted: drop the row at once (the event
  // names only its uuid) instead of leaving a card that now 404s.
  function handleAccessChanged(event: Event) {
    const uuid = (event as CustomEvent<{ collection_uuid?: string }>).detail?.collection_uuid;
    if (uuid) {
      collections = collections.filter((col) => col.uuid !== uuid);
      if (selectedCollectionId === uuid) selectedCollectionId = null;
    }
    void fetchCollections();
    toastStore.info($t('collectionsPanel.visibility.accessChanged'));
  }

  onMount(() => {
    window.addEventListener('collection-shared', handleShareWsEvent);
    window.addEventListener('share-revoked', handleShareWsEvent);
    window.addEventListener('share-updated', handleShareWsEvent);
    window.addEventListener('collection-access-changed', handleAccessChanged);
    void fetchCollections();
    void fetchPrompts();
    void fetchSharedCollections();
    if (onHeldSelect) void refreshHeldCount();
  });

  onDestroy(() => {
    window.removeEventListener('collection-shared', handleShareWsEvent);
    window.removeEventListener('share-revoked', handleShareWsEvent);
    window.removeEventListener('share-updated', handleShareWsEvent);
    window.removeEventListener('collection-access-changed', handleAccessChanged);
  });
</script>

<div class="collections-panel" transition:fade>
  <div class="panel-header">
    <h3>{$t('common.collections')}</h3>
    <button
      class="btn-create"
      on:click={() => {
        showCreateModal = true;
      }}
      disabled={creating}
    >
      <span class="icon">+</span>
      {$t('collectionsPanel.newCollection')}
    </button>
  </div>

  {#if viewMode === 'add' && currentCollections.length > 0 && !currentLoading}
    <div class="current-collections">
      <span class="current-label">
        {isSingleFile ? $t('collectionsPanel.currentSingle') : $t('collectionsPanel.currentMulti')}
      </span>
      <MetadataChips
        chips={currentCollections.map((c) => ({
          uuid: c.uuid,
          name: c.name,
          count: c.file_count,
          total: c.selection_size,
        }))}
        removable={isSingleFile}
        removeLabel={(name) => $t('collectionsPanel.removeChip', { name })}
        coverageLabel={(count, total) => $t('collectionsPanel.inCount', { count, total })}
        overflowLabel={(count) => $t('collectionsPanel.moreCollections', { count })}
        maxVisible={isSingleFile ? 40 : 10}
        on:remove={(event) => removeFromCollection(event.detail)}
      />
    </div>
  {/if}

  <!-- Search -->
  {#if !loading && (collections.length > 0 || sharedCollections.length > 0)}
    <div class="search-wrapper">
      <svg
        class="search-icon"
        xmlns="http://www.w3.org/2000/svg"
        width="16"
        height="16"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
      >
        <circle cx="11" cy="11" r="8"></circle>
        <line x1="21" y1="21" x2="16.65" y2="16.65"></line>
      </svg>
      <input
        type="text"
        class="search-input"
        placeholder={$t('collectionsPanel.searchPlaceholder')}
        bind:value={searchQuery}
      />
      {#if searchQuery}
        <button
          class="search-clear"
          on:click={() => (searchQuery = '')}
          title={$t('collectionsPanel.clearSearch')}
        >
          <svg
            xmlns="http://www.w3.org/2000/svg"
            width="14"
            height="14"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <line x1="18" y1="6" x2="6" y2="18"></line>
            <line x1="6" y1="6" x2="18" y2="18"></line>
          </svg>
        </button>
      {/if}
    </div>
  {/if}

  <!-- The computed "Legal hold" collection: manage mode only (nothing is added to it), and
       shown even when the person owns no collection of their own. -->
  {#if onHeldSelect && viewMode === 'manage'}
    <HeldCollectionCard count={$heldCount} on:select={() => onHeldSelect?.()} />
  {/if}

  {#if loading}
    <div class="loading">
      <Spinner size="large" />
      {$t('collectionsPanel.loading')}
    </div>
  {:else if collections.length === 0 && sharedCollections.length === 0}
    {#if onHeldSelect && viewMode === 'manage'}
      <!-- Under the computed "Legal hold" entry, "No collections yet" would read as if that entry
           were not there; the subheading says it is about the person's own collections. -->
      <h4 class="own-collections-heading" data-testid="own-collections-heading">
        {$t('collectionsPanel.yourCollections')}
      </h4>
    {/if}
    <EmptyState
      title={$t('collectionsPanel.noCollectionsYet')}
      description={$t('collectionsPanel.createFirstHint')}
      padding="40px 20px"
    />
  {:else}
    <div class="collections-list">
      {#if searchQuery && filteredCollections.length === 0 && filteredSharedCollections.length === 0}
        <div class="no-results">
          <p>{$t('collectionsPanel.noSearchResults')}</p>
        </div>
      {/if}

      <!-- My Collections -->
      <CollectionsList
        collections={filteredCollections}
        {viewMode}
        {selectedMediaIds}
        {selectedCollectionId}
        {addingToCollection}
        on:select={(e) => handleCollectionClick(e.detail)}
        on:share={(e) => openShareModal(e.detail)}
        on:edit={(e) => openEditModal(e.detail)}
        on:delete={(e) => openDeleteConfirm(e.detail)}
        on:add={(e) => addMediaToCollection(e.detail)}
      />

      <!-- Shared with Me -->
      <SharedCollectionsSection
        sharedCollections={filteredSharedCollections}
        {viewMode}
        {selectedMediaIds}
        {selectedCollectionId}
        {addingToCollection}
        on:select={(e) => handleCollectionClick(e.detail)}
        on:add={(e) => addMediaToCollection(e.detail)}
      />
    </div>
  {/if}

  <!-- Create Collection Modal -->
  <!--
    Backdrop click is intentionally NOT bound to close.
    Users have in-progress form state; stray clicks shouldn't destroy it.
    Close via X button or Escape only.
  -->
  {#if showCreateModal}
    <CollectionFormModal
      idPrefix="collection"
      titleId="create-collection-title"
      title={$t('collectionsPanel.createNewCollection')}
      namePlaceholder={$t('collectionsPanel.namePlaceholder')}
      submitLabel={$t('collectionsPanel.createCollection')}
      busyLabel={$t('collectionsPanel.creating')}
      bind:name={newCollectionName}
      bind:description={newCollectionDescription}
      bind:promptId={newCollectionPromptId}
      bind:visibility={newCollectionVisibility}
      showVisibility={inOrganization}
      busy={creating}
      {loadingPrompts}
      {availablePrompts}
      on:submit={createCollection}
      on:close={() => (showCreateModal = false)}
    />
  {/if}

  <!-- Edit Collection Modal -->
  {#if showEditModal && collectionToEdit}
    <CollectionFormModal
      idPrefix="edit-collection"
      titleId="edit-collection-title"
      title={$t('collectionsPanel.editCollectionTitle')}
      namePlaceholder={$t('collectionsPanel.collectionName')}
      submitLabel={$t('collectionsPanel.updateCollection')}
      busyLabel={$t('collectionsPanel.updating')}
      bind:name={editCollectionName}
      bind:description={editCollectionDescription}
      bind:promptId={editCollectionPromptId}
      bind:visibility={editCollectionVisibility}
      showVisibility={collectionToEdit.can_change_visibility === true}
      busy={updating}
      {loadingPrompts}
      {availablePrompts}
      on:submit={updateCollection}
      on:close={() => (showEditModal = false)}
    />
  {/if}

  <!-- Share Collection Modal -->
  {#if showShareModal}
    <ShareCollectionModal
      collectionUuid={shareModalCollectionUuid}
      collectionName={shareModalCollectionName}
      canManage={shareModalCanManage}
      restricted={shareModalRestricted}
      on:shared={handleShared}
      on:close={() => (showShareModal = false)}
    />
  {/if}

  <!-- Delete Confirmation Modal -->
  <ConfirmationModal
    bind:isOpen={$confirmOpen}
    title={$confirmTitle}
    message={$confirmMessage}
    confirmText={$confirmLabel}
    cancelText={$t('collectionsPanel.cancel')}
    variant="danger"
    on:confirm={confirmDialog.confirm}
    on:cancel={confirmDialog.cancel}
    on:close={confirmDialog.cancel}
  />
</div>

<style>
  .current-collections {
    display: flex;
    flex-direction: column;
    gap: var(--space-1-5);
    margin-bottom: var(--space-3);
  }

  .current-label {
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-medium);
    color: var(--text-secondary);
  }

  .collections-panel {
    /* No background/border — the parent modal-container provides the surface.
       Previously this created a nested "card-in-card" look with a gray inside white. */
    background: transparent;
    border: none;
    padding: 0;
    height: 100%;
    display: flex;
    flex-direction: column;
  }

  .panel-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: var(--space-5);
  }

  .panel-header h3 {
    margin: 0;
    font-size: 18px;
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .btn-create {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: var(--space-1-5);
    padding: var(--space-2-5) var(--space-5);
    background-color: var(--primary-color);
    color: var(--text-on-solid);
    border: none;
    border-radius: var(--radius-lg);
    font-size: 0.95rem;
    font-weight: var(--font-weight-medium);
    cursor: pointer;
    transition: all var(--duration-base) ease;
    box-shadow: var(--shadow-primary);
  }

  .btn-create:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .btn-create:hover:not(:disabled) {
    background-color: var(--primary-color);
    color: var(--text-on-solid);
    transform: scale(1.02);
    box-shadow: var(--shadow-primary-hover);
    text-decoration: none;
  }

  .btn-create:active:not(:disabled) {
    transform: scale(1);
  }

  .icon {
    font-size: 18px;
    line-height: 1;
    color: var(--text-on-solid);
    font-weight: var(--font-weight-semibold);
  }

  .search-wrapper {
    position: relative;
    margin-bottom: var(--space-3);
  }

  .search-icon {
    position: absolute;
    inset-inline-start: 12px;
    top: 50%;
    transform: translateY(-50%);
    color: var(--text-secondary);
    pointer-events: none;
  }

  .search-input {
    width: 100%;
    padding: var(--space-2) var(--space-8) var(--space-2) 2.25rem;
    /* The app's input tokens, not --surface-color/--border-color: matches
       form-elements.css and TagManagerModal, which this panel's search bar
       is converging on (issue #757). */
    font-size: var(--font-size-md);
    box-sizing: border-box;
  }

  .search-input::placeholder {
    color: var(--text-secondary);
    opacity: 0.7;
  }

  .search-clear {
    position: absolute;
    inset-inline-end: 6px;
    top: 50%;
    transform: translateY(-50%);
    background: none;
    border: none;
    cursor: pointer;
    padding: var(--space-1);
    color: var(--text-secondary);
    border-radius: var(--radius-sm);
    display: flex;
    align-items: center;
    justify-content: center;
    transition: color var(--duration-fast);
  }

  .search-clear:hover {
    color: var(--text-color);
  }

  .no-results {
    text-align: center;
    padding: var(--space-6) 0;
    color: var(--text-secondary);
    font-size: var(--font-size-md);
  }

  .no-results p {
    margin: 0;
  }

  .own-collections-heading {
    margin: var(--space-3) 0 0;
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-semibold);
    color: var(--text-secondary);
  }

  .loading {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    padding: var(--space-10);
    color: var(--text-secondary);
  }

  .collections-list {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    overflow-y: auto;
    flex: 1;
    max-height: 400px;
    padding-inline-end: var(--space-2);
  }

  /* Custom scrollbar styling */
  .collections-list::-webkit-scrollbar {
    width: 6px;
  }

  .collections-list::-webkit-scrollbar-track {
    background: var(--surface-color);
    border-radius: var(--radius-sm);
  }

  .collections-list::-webkit-scrollbar-thumb {
    background: var(--border-color);
    border-radius: var(--radius-sm);
  }

  .collections-list::-webkit-scrollbar-thumb:hover {
    background: var(--text-secondary);
  }
</style>
