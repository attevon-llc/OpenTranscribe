<script lang="ts">
  import FiltersIcon from '$components/ui/FiltersIcon.svelte';
  import { createEventDispatcher } from 'svelte';
  import { resolve } from '$app/paths';
  import { t } from '$stores/app/locale';
  import SearchBar from '$components/ui/SearchBar.svelte';
  import GalleryCountChip from '$components/gallery/GalleryCountChip.svelte';
  import SortDropdown, { type SortOption } from '$components/ui/SortDropdown.svelte';
  import GalleryViewToggle from '$components/gallery/GalleryViewToggle.svelte';
  import GalleryPrimaryActions from '$components/gallery/GalleryPrimaryActions.svelte';
  import GallerySelectionActions from '$components/gallery/GallerySelectionActions.svelte';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import type { MediaFile } from '$lib/types/media';

  const sortOptions: SortOption[] = [
    { value: 'upload_time', label: 'gallery.sort.uploadDate' },
    { value: 'completed_at', label: 'gallery.sort.completedDate' },
    { value: 'filename', label: 'gallery.sort.filename' },
    { value: 'duration', label: 'gallery.sort.duration' },
    { value: 'file_size', label: 'gallery.sort.fileSize' },
  ];

  export let files: MediaFile[] = [];
  export let sortBy: string;
  export let sortOrder: 'asc' | 'desc';
  export let loading: boolean;
  export let showFilters: boolean;
  /** Toolbar filename/title search (issue #747 — moved out of the filter sidebar). */
  export let searchQuery = '';

  const dispatch = createEventDispatcher();

  function toggleFilters() {
    dispatch('togglefilters');
  }

  function handleSearch(event: CustomEvent<{ value: string }>) {
    dispatch('search', { value: event.detail.value });
  }
</script>

<!-- Gallery toolbar (sticky), two rows (issue #747):
       row 1: filename/title search (left) · primary actions (right)
       row 2: count chip + select/selection tools (left) · sort + view toggle (right)
     Row 2 is UNCONDITIONAL — never gated on `files.length`. Gating it used to hide
     the sort control, view toggle and count chip on a filtered-to-zero result set,
     and made `gallery.noFilesMatch` unreachable (see gallery/CLAUDE.md). -->
<div class="gallery-toolbar">
  <div class="toolbar-row toolbar-row-top">
    <div class="toolbar-row-left">
      <!-- Mobile filter toggle button (visible only on mobile) -->
      <button
        class="mobile-filter-toggle"
        on:click={toggleFilters}
        title={showFilters ? $t('gallery.hideFiltersPanel') : $t('gallery.showFiltersPanel')}
        aria-label={showFilters ? $t('gallery.hideFiltersPanel') : $t('gallery.showFiltersPanel')}
      >
        <FiltersIcon />
      </button>
      <div class="toolbar-search">
        <SearchBar
          value={searchQuery}
          placeholder={$t('filter.searchPlaceholder')}
          ariaLabel={$t('filter.searchPlaceholder')}
          clearLabel={$t('common.clear')}
          size="sm"
          debounceMs={400}
          on:search={handleSearch}
        />
      </div>
    </div>
    <div class="toolbar-row-right">
      <GalleryPrimaryActions />
    </div>
  </div>

  <div class="toolbar-row toolbar-row-bottom">
    <div class="toolbar-row-left">
      <GalleryCountChip loading={loading} filesLoaded={files.length} />
      <GallerySelectionActions {files} />
    </div>
    <div class="toolbar-row-right">
      <!-- Deleted files go to the trash (issue #1101); this is the way back to them. -->
      <a href={resolve('/trash')} class="trash-link" data-testid="gallery-trash-link">
        <MenuIcon name="trash" />
        <span>{$t('gallery.trashLink')}</span>
      </a>
      <SortDropdown
        {sortOptions}
        {sortBy}
        {sortOrder}
        ariaLabelKey="gallery.sort.label"
        on:change
      />
      <GalleryViewToggle />
    </div>
  </div>
</div>

<style>
  .gallery-toolbar {
    position: sticky;
    top: 0;
    z-index: var(--z-sticky);
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    margin-bottom: var(--space-3);
    padding: var(--space-3) var(--space-4);
    background-color: var(--surface-color);
    border-bottom: 1px solid var(--border-color);
    margin-inline: calc(-1 * var(--space-4));
  }

  /* Rows wrap at every width: a translated selection toolbar is wider than the 1280px content
     column, and without wrapping its buttons slid under the trash link and sort control and
     stopped taking clicks. The trailing group then drops to its own line, aligned to the end. */
  .toolbar-row {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: var(--space-2) var(--space-4);
  }

  .toolbar-row-left {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    flex: 1 1 auto;
    min-width: 0;
  }

  .toolbar-row-right {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    flex-shrink: 0;
    margin-inline-start: auto;
  }

  .trash-link {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1-5);
    padding-block: var(--space-1-5);
    padding-inline: var(--space-2-5);
    border-radius: var(--radius-md);
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-medium);
    text-decoration: none;
  }

  .trash-link:hover {
    background: var(--hover-color);
    color: var(--text-color);
  }

  .toolbar-search {
    flex: 1 1 auto;
    min-width: 0;
    max-width: 360px;
  }

  /* Mobile-only filter toggle button in the toolbar */
  .mobile-filter-toggle {
    display: none; /* Hidden on desktop */
    align-items: center;
    justify-content: center;
    width: 32px;
    height: 32px;
    padding: 0;
    background: var(--surface-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    color: var(--text-secondary);
    cursor: pointer;
    transition: all var(--duration-base) ease;
    flex-shrink: 0;
  }

  .mobile-filter-toggle:hover {
    border-color: var(--primary-color);
    color: var(--text-color);
    background: var(--hover-color);
  }

  .mobile-filter-toggle :global(svg) {
    flex-shrink: 0;
  }

  /* Tablet/iPad: allow the toolbar rows to wrap and right-justify their controls */
  @media (max-width: 1200px) and (min-width: 769px) {
    .toolbar-row {
      flex-wrap: wrap;
      gap: var(--space-2);
    }

    .toolbar-row-left {
      flex: 1 1 100%;
    }

    .toolbar-row-right {
      flex: 1 1 auto;
      justify-content: flex-end;
      gap: var(--space-1-5);
    }
  }

  @media (max-width: 768px) {
    .mobile-filter-toggle {
      display: flex; /* Visible on mobile */
    }

    .gallery-toolbar {
      margin-inline: calc(-1 * var(--space-4));
      padding: var(--space-2) var(--space-4);
      /* Prevent content showing through gap between navbar and toolbar */
      background-color: var(--background-color);
      box-shadow: 0 -20px 0 0 var(--background-color);
    }

    .toolbar-row {
      flex-wrap: wrap;
      gap: var(--space-2);
    }

    /* The count chip and "Select files" share this group; wrapping lets a long translated chip
       ("Aucun fichier correspondant...") take its own line instead of being ellipsized. */
    .toolbar-row-left {
      flex: 1 1 100%;
      flex-wrap: wrap;
      min-width: 0;
    }

    .toolbar-row-right {
      flex: 1 1 auto;
      justify-content: flex-end;
      gap: var(--space-1-5);
    }

    .toolbar-search {
      max-width: none;
    }
  }

  @media (max-width: 480px) {
    .gallery-toolbar {
      gap: var(--space-1-5);
      padding-top: var(--space-2);
      padding-bottom: var(--space-2);
    }

    .toolbar-row {
      gap: var(--space-1-5);
    }

    .toolbar-row-left {
      flex: 1 1 100%;
    }

    .toolbar-row-right {
      flex: 1 1 auto;
      justify-content: flex-end;
    }
  }
</style>
