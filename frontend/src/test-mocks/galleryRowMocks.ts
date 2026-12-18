/**
 * Stubs shared by the gallery row suites (`VirtualList`, `VirtualGrid`). `vi.mock` stays in each
 * test file: `const mocks = await vi.hoisted(() => import('$testMocks/galleryRowMocks'));` then
 * `vi.mock('$stores/gallery/gallery', () => mocks.galleryStoreModule())`. Imports no app module.
 */
import { vi } from 'vitest';

export const mockGalleryStore = {
  handleMultiSelect: vi.fn(),
  toggleFileSelection: vi.fn(),
};

/** `$stores/gallery/gallery` handing out `mockGalleryStore`. */
export const galleryStoreModule = () => ({ galleryStore: mockGalleryStore });

/** `$lib/gallery/prefetch` as the rows call it. */
export const mockPrefetch = {
  prefetchFileDetails: vi.fn(),
  cancelPrefetch: vi.fn(),
};
