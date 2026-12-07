/**
 * Whether the speaker rail has room for full cards beside the transcript (plan section 3.4):
 * 1024 px and wider shows the 280 px rail, anything narrower a strip of chips above the
 * transcript. The rail picks a different component for each, so a stylesheet alone cannot do it.
 * Without `matchMedia` (a server render, a test) the wide layout is assumed.
 */
export const WIDE_RAIL_QUERY = '(min-width: 1024px)';

/** Calls `onChange` now and on every change; returns the cleanup. */
export function watchWideRail(onChange: (wide: boolean) => void): () => void {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    onChange(true);
    return () => undefined;
  }
  const query = window.matchMedia(WIDE_RAIL_QUERY);
  const sync = () => onChange(query.matches);
  sync();
  query.addEventListener('change', sync);
  return () => query.removeEventListener('change', sync);
}
