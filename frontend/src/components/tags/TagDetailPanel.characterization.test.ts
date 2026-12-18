import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyWithOptionsLocale()
);

import TagDetailPanel from './TagDetailPanel.svelte';
import type { TagListEntry } from './TagList.svelte';

const roadmap: TagListEntry = {
  uuid: '70000000-0000-4000-8000-000000000007',
  name: 'Roadmap',
  source: 'manual',
  usage_count: 4,
  ownership: 'mine',
  can_write: true,
};

const field = () => screen.getByLabelText('tags.manager.detail.renameLabel') as HTMLInputElement;

describe('opening the rename editor', () => {
  it('focuses the field and selects its whole text', async () => {
    render(TagDetailPanel, { props: { tag: roadmap } });
    await fireEvent.click(screen.getByRole('button', { name: 'tags.manager.detail.rename' }));
    await vi.waitFor(() => expect(document.activeElement).toBe(field()));
    expect(field().selectionStart).toBe(0);
    expect(field().selectionEnd).toBe('Roadmap'.length);
  });
});

describe('Escape in the rename field', () => {
  it('cancels the edit without letting the key reach the surrounding dialog', async () => {
    const reachedWindow = vi.fn();
    window.addEventListener('keydown', reachedWindow);
    try {
      render(TagDetailPanel, { props: { tag: roadmap } });
      await fireEvent.click(screen.getByRole('button', { name: 'tags.manager.detail.rename' }));
      const notPrevented = await fireEvent.keyDown(field(), { key: 'Escape' });

      expect(notPrevented).toBe(false);
      expect(reachedWindow).not.toHaveBeenCalled();
      expect(screen.queryByLabelText('tags.manager.detail.renameLabel')).toBeNull();
    } finally {
      window.removeEventListener('keydown', reachedWindow);
    }
  });
});
