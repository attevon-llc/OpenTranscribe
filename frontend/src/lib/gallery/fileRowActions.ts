import { resolve } from '$app/paths';
import { goto } from '$app/navigation';
import { galleryStore } from '$stores/gallery/gallery';
import { formatDate } from '$lib/utils/formatting';
import { prefetchFileDetails } from '$lib/gallery/prefetch';
import type { MediaFile } from '$lib/types/media';

/** What the virtual list and grid need to know about the selection and in-flight rows. */
export interface RowSelection {
  isSelecting: boolean;
  selectedFiles: Set<string>;
  pendingNewFiles: Set<string>;
  pendingDeletions: Set<string>;
}

export const NO_SELECTION: RowSelection = {
  isSelecting: false,
  selectedFiles: new Set(),
  pendingNewFiles: new Set(),
  pendingDeletions: new Set(),
};

/** The server's `formatted_upload_date` is English-only; format the date in the app language. */
export function uploadDate(file: MediaFile, lang: string): string {
  return file.upload_time ? formatDate(file.upload_time, lang) : file.formatted_upload_date ?? '';
}

/**
 * Click on a gallery card or list row. Returns the uuid now navigating (or the
 * unchanged `navigatingTo`) so the caller can keep its double-click guard.
 */
export function activateFileRow(
  file: MediaFile,
  e: MouseEvent,
  isSelecting: boolean,
  navigatingTo: string | null
): string | null {
  e.preventDefault();
  const modifier = e.shiftKey || e.ctrlKey || e.metaKey;
  if (isSelecting) {
    if (modifier) {
      galleryStore.handleMultiSelect(file.uuid, e.shiftKey);
    } else {
      galleryStore.toggleFileSelection(file.uuid);
    }
    return navigatingTo;
  }
  if (modifier) {
    galleryStore.handleMultiSelect(file.uuid, e.shiftKey);
    return navigatingTo;
  }
  if (navigatingTo) return navigatingTo;
  void goto(resolve('/files/[id]', { id: file.uuid }));
  return file.uuid;
}

/** Prefetch on mousedown, slightly earlier than click, to head-start detail loading. */
export function prefetchOnMouseDown(file: MediaFile, isSelecting: boolean): void {
  if (!isSelecting) prefetchFileDetails(file.uuid, file.status);
}

export function handleCheckboxChange(fileId: string, e: Event): void {
  e.stopPropagation();
  e.preventDefault();
  galleryStore.toggleFileSelection(fileId);
}

export function handleCheckboxLabelClick(fileId: string, e: MouseEvent): void {
  if (e.shiftKey || e.ctrlKey || e.metaKey) {
    e.preventDefault();
    galleryStore.handleMultiSelect(fileId, e.shiftKey);
  }
}

/**
 * Svelte action for a row's or card's link box (the positioned parent of the stretched link).
 * Elements inside it that sit above the link to keep their own tooltip (speaker names, badges,
 * the status icon) swallow the pointer, so a click on one is forwarded to the row's anchor,
 * modifiers included: the row still opens, selects or multi-selects exactly as when the whole
 * row was one anchor. Real controls (a button, a link) keep their own action.
 */
export function forwardRowClicks(node: HTMLElement) {
  function onClick(e: MouseEvent) {
    const target = e.target as Element | null;
    const anchor = node.querySelector<HTMLAnchorElement>('a.file-row-link');
    if (
      !target ||
      !anchor ||
      anchor.contains(target) ||
      target.closest('button, a, [role="button"]')
    )
      return;
    anchor.dispatchEvent(
      new MouseEvent('click', {
        bubbles: true,
        cancelable: true,
        ctrlKey: e.ctrlKey,
        shiftKey: e.shiftKey,
        metaKey: e.metaKey,
        altKey: e.altKey,
      })
    );
  }
  node.addEventListener('click', onClick);
  return { destroy: () => node.removeEventListener('click', onClick) };
}
