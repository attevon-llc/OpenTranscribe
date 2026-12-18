<script lang="ts">
  /**
   * The one anchor of a gallery row or card (list `.file-title`, grid `.file-name`).
   *
   * A stretched link: its `::after` covers the nearest positioned ancestor (the row's or
   * card's `.file-*-link` box), so a click anywhere opens the file while the error-state
   * status button sits above it, not nested inside a link (axe `nested-interactive`).
   */
  import { resolve } from '$app/paths';
  import { activateFileRow, prefetchOnMouseDown } from '$lib/gallery/fileRowActions';
  import { prefetchFileDetails, cancelPrefetch } from '$lib/gallery/prefetch';
  import type { MediaFile } from '$lib/types/media';

  export let file: MediaFile;
  export let isSelecting = false;
  /** The uuid now navigating: the caller's double-click guard and pressed-row styling. */
  export let navigatingTo: string | null = null;
</script>

<a
  href={isSelecting ? '#' : resolve('/files/[id]', { id: file.uuid })}
  class="file-row-link"
  aria-busy={navigatingTo === file.uuid}
  on:click={(e) => (navigatingTo = activateFileRow(file, e, isSelecting, navigatingTo))}
  on:mousedown={() => prefetchOnMouseDown(file, isSelecting)}
  on:mouseenter={() => !isSelecting && prefetchFileDetails(file.uuid, file.status)}
  on:mouseleave={cancelPrefetch}
>
  <slot />
</a>

<style>
  .file-row-link {
    color: inherit;
    text-decoration: none;
  }

  .file-row-link::after {
    content: '';
    position: absolute;
    inset: 0;
  }

  .file-row-link:focus-visible {
    outline: none;
  }

  .file-row-link:focus-visible::after {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: -2px;
  }
</style>
