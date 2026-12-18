/**
 * UX review item 40: row 1 of the gallery toolbar reads Tags, Collections, Import transcript,
 * Add media (Add media rightmost). The classes are e2e-guarded (`test_gallery_actions.py`,
 * `test_tag_management.py`), so this also pins that they survive the reorder.
 */
import { describe, it, expect, vi } from 'vitest';
import { render } from '@testing-library/svelte';

vi.mock('$stores/supportAccess/supportSession', async () => {
  const { readable } = await import('svelte/store');
  return { supportSessionGate: readable({ active: false, readOnly: false }) };
});
vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/galleryToolbarMocks')).keyOnlyLocale()
);

vi.mock('$components/import/ImportTranscriptDialog.svelte', async () => ({
  default: (await import('$testMocks/ImportDialogStub.svelte')).default,
}));

import GalleryPrimaryActions from './GalleryPrimaryActions.svelte';
import { galleryStore } from '$stores/gallery/gallery';

describe('GalleryPrimaryActions', () => {
  it('orders the buttons Tags, Collections, Import transcript, Add media', () => {
    const { container } = render(GalleryPrimaryActions);
    const order = Array.from(container.querySelectorAll('.gallery-primary-actions > button')).map(
      (b) =>
        (['tags-btn', 'collections-btn', 'import-btn', 'upload-btn'] as const).find((c) =>
          b.classList.contains(c)
        )
    );
    expect(order).toEqual(['tags-btn', 'collections-btn', 'import-btn', 'upload-btn']);
  });

  it('keeps each e2e-guarded class wired to its own gallery trigger', () => {
    // Real store, not a mock: each button must fire exactly its own trigger.
    const fired: string[] = [];
    const unsubs = [
      galleryStore.onTagsTrigger(() => fired.push('tags')),
      galleryStore.onCollectionsTrigger(() => fired.push('collections')),
      galleryStore.onUploadTrigger(() => fired.push('upload')),
    ];
    const { container } = render(GalleryPrimaryActions);
    (container.querySelector('.tags-btn') as HTMLElement).click();
    expect(fired).toEqual(['tags']);
    (container.querySelector('.collections-btn') as HTMLElement).click();
    expect(fired).toEqual(['tags', 'collections']);
    (container.querySelector('.upload-btn') as HTMLElement).click();
    expect(fired).toEqual(['tags', 'collections', 'upload']);
    unsubs.forEach((u) => u());
  });

  it('gives every button a leading icon, and Tags/Collections the notification glyphs', () => {
    const { container } = render(GalleryPrimaryActions);
    for (const cls of ['tags-btn', 'collections-btn', 'import-btn', 'upload-btn']) {
      const first = container.querySelector(`.${cls}`)?.firstElementChild;
      expect(first?.tagName.toLowerCase(), `${cls} should start with its icon`).toBe('svg');
    }
    // Same tag and folder glyphs NotificationsPanel uses, so the two surfaces stay consistent.
    expect(container.querySelector('.tags-btn path')?.getAttribute('d')).toBe(
      'M20.59 13.41L13.42 20.58a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z'
    );
    expect(container.querySelector('.collections-btn path')?.getAttribute('d')).toBe(
      'M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z'
    );
  });

  it('opens the import dialog from its own button without firing the upload trigger', async () => {
    const fired: string[] = [];
    const stop = galleryStore.onUploadTrigger(() => fired.push('upload'));
    const { container, findByTestId, queryByTestId } = render(GalleryPrimaryActions);
    expect(queryByTestId('import-dialog-stub')).toBeNull();

    (container.querySelector('.import-btn') as HTMLElement).click();

    expect(await findByTestId('import-dialog-stub')).toBeTruthy();
    expect(fired).toEqual([]);
    stop();
  });
});
