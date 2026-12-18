import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyWithOptionsLocale()
);

import TagBulkSummary from './TagBulkSummary.svelte';
import type { TagListEntry } from './TagList.svelte';
import type { TagImpact } from '$lib/types/tag';

function tag(uuid: string, name: string, usage_count: number): TagListEntry {
  return { uuid, name, source: 'manual', usage_count, ownership: 'mine', can_write: true };
}

const tags = [tag('p', 'notes', 3), tag('q', 'Notes', 8)];
const preview: TagImpact = { tags: [], accessible_file_count: 6, total_file_count: 30 };

describe('the delete confirmation', () => {
  it('reports cancelDelete when the modal is closed with Escape', async () => {
    const cancelDelete = vi.fn();
    render(TagBulkSummary, {
      props: { tags, deletePreview: preview, oncanceldelete: cancelDelete },
    });
    expect(screen.getByRole('alertdialog')).toBeInTheDocument();

    await fireEvent.keyDown(window, { key: 'Escape' });
    expect(cancelDelete).toHaveBeenCalledTimes(1);
  });
});

describe('the action buttons', () => {
  it('carry no title attribute on Merge and Delete', () => {
    render(TagBulkSummary, { props: { tags } });
    expect(screen.getByRole('button', { name: 'tags.manager.action.merge' })).not.toHaveAttribute(
      'title'
    );
    expect(screen.getByRole('button', { name: 'tags.manager.action.delete' })).not.toHaveAttribute(
      'title'
    );
  });
});
