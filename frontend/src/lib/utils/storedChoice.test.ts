/** The device-remembered enum store: default, persistence, unknown values, unavailable storage. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { get } from 'svelte/store';
import { createStoredChoice } from './storedChoice';

const SIZES = ['s', 'm', 'l'] as const;

beforeEach(() => localStorage.clear());
afterEach(() => vi.restoreAllMocks());

describe('createStoredChoice', () => {
  it('starts at its default', () => {
    expect(get(createStoredChoice('k', SIZES, 's'))).toBe('s');
  });

  it('remembers a change for the next store with the same key', () => {
    createStoredChoice('k', SIZES, 's').set('l');
    expect(get(createStoredChoice('k', SIZES, 's'))).toBe('l');
  });

  it('ignores a stored value that is not one of the choices', () => {
    localStorage.setItem('k', 'xxl');
    expect(get(createStoredChoice('k', SIZES, 'm'))).toBe('m');
  });

  it('refuses a value outside the choices', () => {
    const choice = createStoredChoice('k', SIZES, 's');
    choice.set('xxl' as 's');
    expect(get(choice)).toBe('s');
    expect(localStorage.getItem('k')).toBeNull();
  });

  it('keeps the default and still switches in memory when storage throws', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    const choice = createStoredChoice('k', SIZES, 's');
    expect(get(choice)).toBe('s');
    choice.set('m');
    expect(get(choice)).toBe('m');
  });
});
