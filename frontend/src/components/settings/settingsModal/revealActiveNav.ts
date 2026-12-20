import { tick } from 'svelte';

/**
 * Scrolls the active sidebar row into view once the list has rendered, so a section change (a
 * click, an alias, a search hit, an in-panel jump link) shows where the user landed instead of
 * reading as "nothing happened". Calm when the user prefers reduced motion. The last two
 * arguments only make the caller's reactive statement re-run: the list is unmounted while a
 * search is open, so it also re-reveals when the search closes.
 */
export async function revealActiveNavItem(
  modal: HTMLElement | undefined,
  _section: string,
  _searching: boolean
) {
  await tick();
  const row = modal?.querySelector('.settings-sidebar .nav-item.active');
  if (!row?.scrollIntoView) return;
  const calm = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  row.scrollIntoView({ block: 'nearest', behavior: calm ? 'auto' : 'smooth' });
}
