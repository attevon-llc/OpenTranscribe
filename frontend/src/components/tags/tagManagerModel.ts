import type { TagCollisionCluster } from '$lib/types/tag';
import type { TagListEntry, TagSelectDetail } from './TagList.svelte';

/*
 * Pure rules of the tag manager: what it knows about, what is visible, and how a click on the
 * list changes the selection. The coordinator keeps the state; this keeps the decisions testable.
 */

export type TagSort = 'usage' | 'name';

/** Every tag the current view mentions, once: rows first, then cluster members and suggestions. */
export function buildEntryIndex(
  flat: TagListEntry[],
  clusters: TagCollisionCluster[]
): TagListEntry[] {
  const known = new Map<string, TagListEntry>();
  const add = (tag: TagListEntry) => {
    if (known.has(tag.uuid)) return;
    known.set(tag.uuid, {
      uuid: tag.uuid,
      name: tag.name,
      source: tag.source,
      usage_count: tag.usage_count,
      ownership: tag.ownership,
      can_write: tag.can_write,
    });
  };
  flat.forEach(add);
  for (const cluster of clusters) {
    cluster.members.forEach(add);
    cluster.suggestions.forEach(add);
  }
  return [...known.values()];
}

/** The rows to show: a case-insensitive substring match on the trimmed query, then the order. */
export function visibleTags(flat: TagListEntry[], search: string, sort: TagSort): TagListEntry[] {
  const query = search.trim().toLowerCase();
  const matching = query ? flat.filter((tag) => tag.name.toLowerCase().includes(query)) : flat;
  // "usage" is the order the server sent; only the name sort reorders.
  return sort === 'name' ? [...matching].sort((a, b) => a.name.localeCompare(b.name)) : matching;
}

/** The selection after a list gesture. */
export function reduceSelection(current: string[], { mode, uuids }: TagSelectDetail): string[] {
  const missing = uuids.filter((uuid) => !current.includes(uuid));
  switch (mode) {
    case 'replace':
    case 'range':
      return [...uuids];
    case 'add':
      return [...current, ...missing];
    case 'toggle':
      return [...current.filter((uuid) => !uuids.includes(uuid)), ...missing];
    case 'group':
      return missing.length === 0
        ? current.filter((uuid) => !uuids.includes(uuid))
        : [...current, ...missing];
  }
}

/** The server's suggested survivor of the first cluster that has one among the selection. */
export function suggestedSurvivor(
  clusters: TagCollisionCluster[],
  selected: string[]
): string | null {
  if (selected.length < 2) return null;
  const hit = clusters.find(
    (cluster) =>
      cluster.suggested_survivor_uuid !== null && selected.includes(cluster.suggested_survivor_uuid)
  );
  return hit?.suggested_survivor_uuid ?? null;
}
