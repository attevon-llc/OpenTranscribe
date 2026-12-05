import type { components } from '$lib/api/generated/openapi';
import { buildApiParams } from '$lib/mediaSearch/searchParams';

export type SearchFacets = components['schemas']['SearchFacets'];

/** Request parameters `GET /search` takes that a facet request has no use for. */
const NOT_FACET_PARAMS = ['page', 'page_size', 'sort_by', 'sort_order', 'search_mode', 'sources'];

/** The parameters of `GET /search/facets`: the search's own filters, no paging or ordering. */
export function buildFacetParams(
  query: string,
  s: Parameters<typeof buildApiParams>[2]
): Record<string, unknown> {
  const params = buildApiParams(query, 1, s);
  for (const key of NOT_FACET_PARAMS) delete params[key];
  return params;
}

/** Add `value` to `selected`, or remove it when already there. */
export function toggleValue(selected: string[], value: string): string[] {
  return selected.includes(value) ? selected.filter((v) => v !== value) : [...selected, value];
}

/** First and last day (ISO dates) of the month an ISO timestamp falls in, in UTC. */
export function monthBounds(monthStart: string): { from: Date; to: Date } {
  const start = new Date(monthStart);
  const from = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth(), 1));
  const to = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + 1, 0));
  return { from, to };
}

/** `2026-03` style key for a month bucket, for labels and test ids. */
export function monthLabelKey(monthStart: string): string {
  return monthStart.slice(0, 7);
}

/** Bar width in percent for the histogram; the largest bucket is full width. */
export function barPercent(count: number, max: number): number {
  return max > 0 ? Math.max(3, Math.round((count / max) * 100)) : 0;
}
