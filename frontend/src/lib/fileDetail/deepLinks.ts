/**
 * Query-string deep links into the file-detail page.
 */

/**
 * `?view=summary[&section=N]` — the deep link a `kind: "summary"` chat citation points at
 * (issue #464 amendment c). A summary citation labels machine-generated prose about the
 * whole recording, never a moment in it, so it opens the summary modal instead of seeking.
 * `section` is accepted (forward-compatible with the citation's `digest_section`) but not
 * yet used: `summary_data` has no per-section structure to scroll to or highlight.
 */
export function opensSummaryView(search: string): boolean {
  return new URLSearchParams(search).get('view') === 'summary';
}

/**
 * `?t=<seconds>` — the playback position a search result links to. `null` when absent,
 * not a number, or negative.
 */
export function seekTimeFromSearch(search: string): number | null {
  const seekTime = new URLSearchParams(search).get('t');
  if (!seekTime) return null;
  const targetTime = parseFloat(seekTime);
  return !isNaN(targetTime) && targetTime >= 0 ? targetTime : null;
}

/**
 * `?q=<query>` — the search a results page hands to the file's own find bar ("Show all matches
 * in this file"). The query keeps its syntax (phrases, `-x`, `OR`); the server parses it. `null`
 * when absent or blank.
 */
export function searchQueryFromSearch(search: string): string | null {
  const query = new URLSearchParams(search).get('q')?.trim();
  return query ? query : null;
}
