/**
 * `FileRowLink` is the one anchor of a gallery row or card (the stretched link), so it must
 * carry the navigation, the double-click guard and the hover prefetch the old whole-row
 * anchor carried, and the status control must not sit inside it.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent } from '@testing-library/svelte';
import type { MediaFile } from '$lib/types/media';

const mocks = await vi.hoisted(() => import('$testMocks/galleryRowMocks'));
vi.mock('$stores/gallery/gallery', () => mocks.galleryStoreModule());
vi.mock('$lib/gallery/prefetch', () => mocks.mockPrefetch);

import FileRowLink from './FileRowLink.svelte';
import { mockGalleryStore } from '$testMocks/galleryRowMocks';
import { gotoCalls } from '$testMocks/app-navigation';
import { prefetchFileDetails } from '$lib/gallery/prefetch';

const file = { uuid: 'f0', filename: 'f0.mp3', status: 'completed' } as MediaFile;

beforeEach(() => {
  vi.clearAllMocks();
  gotoCalls.length = 0;
  document.body.innerHTML = '';
});

describe('FileRowLink', () => {
  it('links to the file page and navigates on click', async () => {
    const { container } = render(FileRowLink, { props: { file } });
    const link = container.querySelector('a.file-row-link') as HTMLAnchorElement;
    expect(link.getAttribute('href')).toContain('/files/f0');
    await fireEvent.click(link);
    expect(gotoCalls).toContain('/files/f0');
  });

  it('toggles selection instead of navigating while selecting', async () => {
    const { container } = render(FileRowLink, { props: { file, isSelecting: true } });
    const link = container.querySelector('a.file-row-link') as HTMLAnchorElement;
    expect(link.getAttribute('href')).toBe('#');
    await fireEvent.click(link);
    expect(gotoCalls).toHaveLength(0);
    expect(mockGalleryStore.toggleFileSelection).toHaveBeenCalledWith('f0');
  });

  it('prefetches the file on hover, but not while selecting', async () => {
    const { container, rerender } = render(FileRowLink, { props: { file } });
    await fireEvent.mouseEnter(container.querySelector('a') as HTMLElement);
    expect(prefetchFileDetails).toHaveBeenCalledWith('f0', 'completed');
    vi.clearAllMocks();
    await rerender({ file, isSelecting: true });
    await fireEvent.mouseEnter(container.querySelector('a') as HTMLElement);
    expect(prefetchFileDetails).not.toHaveBeenCalled();
  });
});
