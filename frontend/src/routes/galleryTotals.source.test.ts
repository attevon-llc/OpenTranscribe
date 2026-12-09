/**
 * The gallery page reports a changed file count (a live frame added or removed one) with
 * `galleryStore.setTotals`, never `appendFiles([], ...)`: on page 1 `appendFiles` replaces the
 * store's list, so an empty call emptied it while the grid still showed its cards, and the
 * toolbar's Select all (which reads the store) selected nothing. This is a source check
 * because the page is too wired to mount here.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

const source = readFileSync(resolve(__dirname, '+page.svelte'), 'utf8');

describe('gallery page count updates', () => {
  it('never passes an empty list to appendFiles', () => {
    expect(source).not.toMatch(/appendFiles\(\s*\[\s*\]/);
  });

  it('reports the add and remove totals through setTotals', () => {
    expect(source).toMatch(/setTotals\(totalsAfterAdd\(/);
    expect(source).toMatch(/setTotals\(totalsAfterRemove\(/);
  });
});
