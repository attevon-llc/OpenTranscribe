/**
 * Recent searches: browser-only (owner decision, #1076 Q7). No server table, so there is no
 * erasure surface. Cleared on logout and on a tenant switch through `purgeTenantDataCaches`,
 * and the user can switch the feature off.
 */
export const RECENT_SEARCHES_KEY = 'recentSearches';
export const RECENT_SEARCHES_OPT_OUT_KEY = 'recentSearchesDisabled';
export const MAX_RECENT_SEARCHES = 10;

function storage(): Storage | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage;
  } catch {
    return null;
  }
}

export function recentSearchesEnabled(): boolean {
  return storage()?.getItem(RECENT_SEARCHES_OPT_OUT_KEY) !== '1';
}

export function setRecentSearchesEnabled(enabled: boolean): void {
  const store = storage();
  if (!store) return;
  if (enabled) {
    store.removeItem(RECENT_SEARCHES_OPT_OUT_KEY);
  } else {
    store.setItem(RECENT_SEARCHES_OPT_OUT_KEY, '1');
    clearRecentSearches();
  }
}

export function getRecentSearches(): string[] {
  const store = storage();
  if (!store || !recentSearchesEnabled()) return [];
  try {
    const parsed: unknown = JSON.parse(store.getItem(RECENT_SEARCHES_KEY) ?? '[]');
    return Array.isArray(parsed)
      ? parsed.filter((q): q is string => typeof q === 'string').slice(0, MAX_RECENT_SEARCHES)
      : [];
  } catch {
    return [];
  }
}

/** Newest first, case-insensitive dedupe, capped at `MAX_RECENT_SEARCHES`. */
export function addRecentSearch(query: string): void {
  const store = storage();
  const text = query.trim();
  if (!store || !text || !recentSearchesEnabled()) return;
  const rest = getRecentSearches().filter((q) => q.toLowerCase() !== text.toLowerCase());
  try {
    store.setItem(
      RECENT_SEARCHES_KEY,
      JSON.stringify([text, ...rest].slice(0, MAX_RECENT_SEARCHES))
    );
  } catch {
    // Quota or private mode: recent searches are a convenience.
  }
}

export function clearRecentSearches(): void {
  storage()?.removeItem(RECENT_SEARCHES_KEY);
}
