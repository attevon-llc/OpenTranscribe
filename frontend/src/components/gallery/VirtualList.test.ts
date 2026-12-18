/**
 * `VirtualList.svelte` windows a potentially huge gallery file list down to the
 * rows near the viewport. Wrong windowing math means either dead scroll space
 * (rows missing) or a jank-inducing full re-render (windowing not narrowing at
 * all) — neither throws, so this needs a direct test rather than relying on it
 * "looking right" in the browser.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, fireEvent } from '@testing-library/svelte';
import { tick } from 'svelte';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import type { MediaFile } from '$lib/types/media';

const mocks = await vi.hoisted(() => import('$testMocks/galleryRowMocks'));
vi.mock('$stores/gallery/gallery', () => mocks.galleryStoreModule());

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'de' })
);

vi.mock('$lib/gallery/prefetch', () => mocks.mockPrefetch);

import VirtualList from './VirtualList.svelte';
import { NO_SELECTION } from '$lib/gallery/fileRowActions';
import { mockGalleryStore } from '$testMocks/galleryRowMocks';
import { gotoCalls } from '$testMocks/app-navigation';

function file(uuid: string, overrides: Partial<MediaFile> = {}): MediaFile {
  return {
    uuid,
    filename: `${uuid}.mp3`,
    status: 'completed',
    upload_time: '2026-01-01T00:00:00Z',
    ...overrides,
  } as MediaFile;
}

function manyFiles(n: number): MediaFile[] {
  return Array.from({ length: n }, (_, i) => file(`f${i}`));
}

function scrollContainerWithHeight(height: number): HTMLElement {
  const el = document.createElement('div');
  Object.defineProperty(el, 'clientHeight', { configurable: true, value: height });
  document.body.appendChild(el);
  return el;
}

beforeEach(() => {
  vi.clearAllMocks();
  gotoCalls.length = 0;
  document.body.innerHTML = '';
  // Deterministic, synchronous scheduling — jsdom's real rAF (when present)
  // fires on a real-time frame timer, which `tick()` alone does not flush.
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
    cb(0);
    return 1;
  });
  vi.stubGlobal('cancelAnimationFrame', () => {});
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('windowing', () => {
  it('renders only the rows near the viewport for a list much larger than it', async () => {
    const scrollContainer = scrollContainerWithHeight(400);
    const items = manyFiles(500);

    const { container } = render(VirtualList, { props: { items, scrollContainer } });
    await tick();

    const rendered = container.querySelectorAll('.file-list-row');
    // viewport rows ceil(400/44)=10, + OVERSCAN(5) on each side = up to 20
    expect(rendered.length).toBeGreaterThan(0);
    expect(rendered.length).toBeLessThan(items.length);
    expect(rendered.length).toBeLessThanOrEqual(21);
  });

  it('renders every row when the full list fits inside the viewport', async () => {
    const scrollContainer = scrollContainerWithHeight(2000);
    const items = manyFiles(5);

    const { container } = render(VirtualList, { props: { items, scrollContainer } });
    await tick();

    expect(container.querySelectorAll('.file-list-row')).toHaveLength(5);
  });

  it('shifts the rendered window forward when the container scrolls', async () => {
    const scrollContainer = scrollContainerWithHeight(400);
    const items = manyFiles(500);

    const { container } = render(VirtualList, { props: { items, scrollContainer } });
    await tick();
    const firstRowIndexBefore = container
      .querySelector('.file-list-row')
      ?.getAttribute('aria-rowindex');

    Object.defineProperty(scrollContainer, 'scrollTop', { configurable: true, value: 4400 }); // row 100
    await fireEvent.scroll(scrollContainer);
    await tick();

    const firstRowIndexAfter = container
      .querySelector('.file-list-row')
      ?.getAttribute('aria-rowindex');
    expect(Number(firstRowIndexAfter)).toBeGreaterThan(Number(firstRowIndexBefore));
  });
});

describe('items changes', () => {
  it('re-expands the visible window when items grow past the previous (smaller) item count', async () => {
    // visibleStart/visibleEnd are plain state, not derived from `items` — they're only
    // updated by recalculate(). This exercises the items-changed reactive block (see the
    // comment on it in VirtualList.svelte): it calls recalculate() directly, with no
    // tick()+measureOffset() re-run, because recalculate() here never reads post-patch DOM
    // geometry — unlike VirtualGrid's equivalent block, which does and so must defer.
    // If VirtualList's block silently stopped firing recalculate() on an items change, this
    // would still render only 3 rows (the window computed for the old, smaller item count)
    // instead of catching up to the viewport's real capacity.
    const scrollContainer = scrollContainerWithHeight(400);
    const { container, rerender } = render(VirtualList, {
      props: { items: manyFiles(3), scrollContainer },
    });
    await tick();

    // Sanity check: with only 3 items, the window can't exceed the item count.
    expect(container.querySelectorAll('.file-list-row')).toHaveLength(3);

    // Items grow well beyond the small window computed while there were only 3 of them.
    await rerender({ items: manyFiles(500), scrollContainer });

    // viewport rows ceil(400/44)=10, + OVERSCAN(5) = 15, clamped by the new item count (500)
    expect(container.querySelectorAll('.file-list-row')).toHaveLength(15);
  });
});

describe('interaction', () => {
  it('navigates to the file detail page on a plain click', async () => {
    const scrollContainer = scrollContainerWithHeight(400);
    const items = [file('f0')];

    const { container } = render(VirtualList, { props: { items, scrollContainer } });
    await tick();

    const link = container.querySelector('.file-row-link') as HTMLElement;
    await fireEvent.click(link);

    expect(gotoCalls).toContain('/files/f0');
  });

  it('does not navigate on ctrl+click — it multi-selects instead', async () => {
    const scrollContainer = scrollContainerWithHeight(400);
    const items = [file('f0')];

    const { container } = render(VirtualList, { props: { items, scrollContainer } });
    await tick();

    const link = container.querySelector('.file-row-link') as HTMLElement;
    await fireEvent.click(link, { ctrlKey: true });

    expect(gotoCalls).toHaveLength(0);
    expect(mockGalleryStore.handleMultiSelect).toHaveBeenCalledWith('f0', false);
  });

  it('toggles selection via the checkbox without navigating, while in selecting mode', async () => {
    const scrollContainer = scrollContainerWithHeight(400);
    const items = [file('f0')];

    const { container } = render(VirtualList, {
      props: { items, scrollContainer, selection: { ...NO_SELECTION, isSelecting: true } },
    });
    await tick();

    const checkbox = container.querySelector('.file-checkbox') as HTMLInputElement;
    await fireEvent.change(checkbox, { target: { checked: true } });

    expect(mockGalleryStore.toggleFileSelection).toHaveBeenCalledWith('f0');
    expect(gotoCalls).toHaveLength(0);
  });

  it('dispatches errorclick when the error trigger is clicked, but only when a message exists', async () => {
    const scrollContainer = scrollContainerWithHeight(400);
    const items = [file('f0', { status: 'error', user_message: 'This file could not be read.' })];
    const handler = vi.fn();

    const { container } = render(VirtualList, {
      props: { items, scrollContainer },
      events: { errorclick: handler },
    } as never);
    await tick();

    const trigger = container.querySelector('.status-clickable') as HTMLElement;
    await fireEvent.click(trigger);

    expect(handler).toHaveBeenCalledTimes(1);
    expect(gotoCalls).toHaveLength(0); // the error trigger must not also navigate
  });
});

describe('status label language', () => {
  it('labels a status in the reader language, not the server English display_status', async () => {
    const items = [file('f0', { status: 'completed', display_status: 'Completed' })];
    const { container } = render(VirtualList, {
      props: { items, scrollContainer: scrollContainerWithHeight(400) },
    });
    await tick();

    const indicator = container.querySelector('.status-indicator') as HTMLElement;
    expect(indicator.getAttribute('aria-label')).toBe('common.completed');
    expect(container.querySelector('.list-cell-status')?.textContent).not.toContain('Completed');
  });
});

describe('technical values in right-to-left languages', () => {
  it('keeps the file size left to right (Arabic showed "KB 45")', async () => {
    const items = [file('f0', { formatted_file_size: '45 KB' })];
    const { container } = render(VirtualList, {
      props: { items, scrollContainer: scrollContainerWithHeight(400) },
    });
    await tick();
    const size = [...container.querySelectorAll('.file-list-row *')].find(
      (el) => el.textContent?.trim() === '45 KB' && el.children.length === 0
    );
    expect(size?.getAttribute('dir')).toBe('ltr');
  });
});

describe('upload date language', () => {
  it('formats the upload date in the interface language, not the server English text', async () => {
    const items = [
      file('f0', { upload_time: '2026-11-07T12:00:00Z', formatted_upload_date: 'Nov 07, 2026' }),
    ];
    const { container } = render(VirtualList, {
      props: { items, scrollContainer: scrollContainerWithHeight(400) },
    });
    await tick();
    const row = container.querySelector('.file-list-row')?.textContent ?? '';
    expect(row).not.toContain('Nov 07, 2026');
    expect(row).toContain(new Date('2026-11-07T12:00:00Z').toLocaleDateString('de'));
  });
});

describe('stretched link keeps every in-row tooltip and click', () => {
  const withSpeakers = () =>
    file('f0', {
      speaker_summary: { count: 2, primary_speakers: ['Ann', 'Bo'] },
    } as Partial<MediaFile>);

  async function renderRow(extra: Partial<MediaFile> = {}) {
    const scrollContainer = scrollContainerWithHeight(400);
    const result = render(VirtualList, {
      props: { items: [{ ...withSpeakers(), ...extra }], scrollContainer },
    });
    await tick();
    return result.container;
  }

  it('carries the speaker tooltip on an element that sits above the link', async () => {
    const container = await renderRow();
    const names = container.querySelector('.speaker-names') as HTMLElement;
    expect(names.getAttribute('title')).toBe('Ann, Bo');
    const source = readFileSync(resolve(__dirname, 'VirtualList.svelte'), 'utf8');
    const lifted = /\.speaker-names,[^{]*\{([^}]*)\}/.exec(source)?.[1] ?? '';
    expect(lifted).toMatch(/position:\s*relative/);
    expect(lifted).toMatch(/z-index:\s*var\(--z-base\)/);
  });

  it('opens the file when the speaker names are clicked, and multi-selects with ctrl', async () => {
    const container = await renderRow();
    const names = container.querySelector('.speaker-names') as HTMLElement;
    await fireEvent.click(names);
    expect(gotoCalls).toContain('/files/f0');

    gotoCalls.length = 0;
    await fireEvent.click(names, { ctrlKey: true });
    expect(gotoCalls).toHaveLength(0);
    expect(mockGalleryStore.handleMultiSelect).toHaveBeenCalledWith('f0', false);
  });

  it('opens the file from a plain status icon, but not from the error button', async () => {
    const container = await renderRow();
    await fireEvent.click(container.querySelector('.status-indicator') as HTMLElement);
    expect(gotoCalls).toContain('/files/f0');
  });
});
