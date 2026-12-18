/** The small parts of a prompt card: the tag pills and the linked-collections row. */
import { describe, it, expect, vi } from 'vitest';
import { render } from '@testing-library/svelte';

vi.mock('$stores/locale');

import PromptTagPills from './PromptTagPills.svelte';
import PromptLinkedCollections from './PromptLinkedCollections.svelte';

describe('prompt card badges', () => {
  it('renders one pill per tag, in order', () => {
    const { container } = render(PromptTagPills, { props: { tags: ['b', 'a'] } });
    expect([...container.querySelectorAll('.tag-pill')].map((e) => e.textContent)).toEqual([
      'b',
      'a',
    ]);
  });

  it('renders the label and one tag per linked collection', () => {
    const { container } = render(PromptLinkedCollections, {
      props: {
        collections: [
          { uuid: '1', name: 'Team' },
          { uuid: '2', name: 'Ops' },
        ],
      },
    });
    expect(container.querySelector('.linked-label')?.textContent).toBe(
      'prompts.usedByCollections:'
    );
    expect([...container.querySelectorAll('.collection-tag')].map((e) => e.textContent)).toEqual([
      'Team',
      'Ops',
    ]);
  });
});
