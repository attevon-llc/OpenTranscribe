/**
 * The single-key shortcuts setting (WCAG 2.1.4): on by default, remembered when turned off,
 * and never broken by unavailable storage.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { get } from 'svelte/store';

beforeEach(() => {
  localStorage.clear();
  vi.resetModules();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('singleKeyShortcuts', () => {
  it('is on until the viewer turns it off', async () => {
    const { singleKeyShortcuts } = await import('./shortcutPrefs');
    expect(get(singleKeyShortcuts)).toBe(true);
  });

  it('remembers off across a reload', async () => {
    const first = await import('./shortcutPrefs');
    first.setSingleKeyShortcuts(false);
    expect(get(first.singleKeyShortcuts)).toBe(false);

    vi.resetModules();
    const second = await import('./shortcutPrefs');
    expect(get(second.singleKeyShortcuts)).toBe(false);
  });

  it('remembers on again after being turned off', async () => {
    const first = await import('./shortcutPrefs');
    first.setSingleKeyShortcuts(false);
    first.setSingleKeyShortcuts(true);

    vi.resetModules();
    const second = await import('./shortcutPrefs');
    expect(get(second.singleKeyShortcuts)).toBe(true);
  });

  it('keeps the shortcuts on and still switches in memory when storage throws', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    const { singleKeyShortcuts, setSingleKeyShortcuts } = await import('./shortcutPrefs');
    expect(get(singleKeyShortcuts)).toBe(true);
    setSingleKeyShortcuts(false);
    expect(get(singleKeyShortcuts)).toBe(false);
  });
});
