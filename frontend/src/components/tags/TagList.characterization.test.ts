import { describe, it, expect, vi } from 'vitest';
import { render } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyWithOptionsLocale()
);

import TagList from './TagList.svelte';
import type { TagListEntry } from './TagList.svelte';
import type { TagCollisionCluster } from '$lib/types/tag';

function entry(uuid: string, name: string): TagListEntry {
  return { uuid, name, source: 'manual', usage_count: 1, can_write: true, ownership: 'mine' };
}

const clusters: TagCollisionCluster[] = [
  {
    normalized_name: 'sales call',
    members: [
      { ...entry('u1', 'Sales Call'), suggested_survivor: true },
      { ...entry('u2', 'sales-call'), suggested_survivor: false },
    ],
    suggested_survivor_uuid: 'u1',
    suggestions: [{ ...entry('u6', 'sales calls'), similarity: 0.95 }],
  },
  {
    normalized_name: 'q3',
    members: [{ ...entry('u4', 'Q3'), suggested_survivor: true }],
    suggested_survivor_uuid: 'u4',
    suggestions: [],
  },
];

describe('collision cluster layout', () => {
  it('writes the header as name, then member count, then the select hint', () => {
    render(TagList, { props: { clusters } });
    const header = document.querySelector('.cluster-header') as HTMLElement;
    expect(header.querySelector('.row-name')?.textContent).toBe('sales call');
    expect(header.querySelector('.tag-meta')?.textContent).toMatch(
      /tags\.manager\.cluster\.memberCount \{"count":2\}.*tags\.manager\.cluster\.select/s
    );
  });

  it('places a cluster suggestions block after its listbox and before the next cluster', () => {
    render(TagList, { props: { clusters } });
    const sections = Array.from(document.querySelectorAll('section.cluster'));
    expect(sections).toHaveLength(2);
    const first = sections[0] as HTMLElement;
    const listbox = first.querySelector('.listbox') as HTMLElement;
    const suggestions = first.querySelector('.suggestions') as HTMLElement;
    expect(listbox.contains(suggestions)).toBe(false);
    expect(listbox.nextElementSibling).toBe(suggestions);
    expect(sections[1]?.querySelector('.suggestions')).toBeNull();
  });
});
