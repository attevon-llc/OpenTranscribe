import { beforeEach, describe, expect, it } from 'vitest';
import {
  MAX_RECENT_SEARCHES,
  addRecentSearch,
  clearRecentSearches,
  getRecentSearches,
  setRecentSearchesEnabled,
} from './recentSearches';
import { purgeTenantDataCaches } from '$lib/session/clearUserState';

describe('recentSearches', () => {
  beforeEach(() => localStorage.clear());

  it('keeps newest first and dedupes case-insensitively', () => {
    addRecentSearch('budget');
    addRecentSearch('review');
    addRecentSearch('Budget');
    expect(getRecentSearches()).toEqual(['Budget', 'review']);
  });

  it('caps the list', () => {
    for (let i = 0; i < MAX_RECENT_SEARCHES + 5; i++) addRecentSearch(`q${i}`);
    const list = getRecentSearches();
    expect(list).toHaveLength(MAX_RECENT_SEARCHES);
    expect(list[0]).toBe(`q${MAX_RECENT_SEARCHES + 4}`);
  });

  it('ignores blank queries and survives corrupt storage', () => {
    addRecentSearch('   ');
    expect(getRecentSearches()).toEqual([]);
    localStorage.setItem('recentSearches', '{not json');
    expect(getRecentSearches()).toEqual([]);
  });

  it('clearRecentSearches empties the list', () => {
    addRecentSearch('budget');
    clearRecentSearches();
    expect(getRecentSearches()).toEqual([]);
  });

  it('opting out clears and stops recording', () => {
    addRecentSearch('budget');
    setRecentSearchesEnabled(false);
    addRecentSearch('review');
    expect(getRecentSearches()).toEqual([]);
    setRecentSearchesEnabled(true);
    addRecentSearch('review');
    expect(getRecentSearches()).toEqual(['review']);
  });

  it('is cleared on logout and on a tenant switch (purgeTenantDataCaches)', async () => {
    addRecentSearch('budget');
    await purgeTenantDataCaches();
    expect(getRecentSearches()).toEqual([]);
  });
});
