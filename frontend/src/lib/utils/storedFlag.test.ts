/** The device-remembered boolean store: default, persistence, and unavailable storage. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { get } from 'svelte/store';
import { createStoredFlag } from './storedFlag';

beforeEach(() => localStorage.clear());
afterEach(() => vi.restoreAllMocks());

describe('createStoredFlag', () => {
  it('starts at its default', () => {
    expect(get(createStoredFlag('k', true))).toBe(true);
    expect(get(createStoredFlag('k2', false))).toBe(false);
  });

  it('remembers a change for the next store with the same key', () => {
    createStoredFlag('k', true).set(false);
    expect(get(createStoredFlag('k', true))).toBe(false);
    createStoredFlag('k', true).set(true);
    expect(get(createStoredFlag('k', true))).toBe(true);
  });

  it('ignores a stored value it does not know', () => {
    localStorage.setItem('k', 'maybe');
    expect(get(createStoredFlag('k', true))).toBe(true);
  });

  it('keeps the default and still switches in memory when storage throws', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    const flag = createStoredFlag('k', true);
    expect(get(flag)).toBe(true);
    flag.set(false);
    expect(get(flag)).toBe(false);
  });
});
