import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: null, plurals: true })
);

import TagFilterBar from './TagFilterBar.svelte';

describe('TagFilterBar', () => {
  it('leaves the ownership picker usable in the views the server scopes', () => {
    for (const filter of ['all', 'unused'] as const) {
      const { unmount } = render(TagFilterBar, { props: { filter } });
      expect(screen.getByLabelText('Tag ownership')).toBeEnabled();
      unmount();
    }
  });

  it('disables the ownership picker in the collisions view, which takes no scope', () => {
    render(TagFilterBar, { props: { filter: 'colliding', scope: 'mine' } });
    expect(screen.getByLabelText('Tag ownership')).toBeDisabled();
  });

  it('emits each ownership value the server accepts', async () => {
    const scopeChange = vi.fn();
    render(TagFilterBar, { events: { scopeChange } });
    for (const value of ['mine', 'system', 'shared_with_me', 'all']) {
      await fireEvent.change(screen.getByLabelText('Tag ownership'), { target: { value } });
    }
    expect(scopeChange.mock.calls.map(([event]) => event.detail)).toEqual([
      'mine',
      'system',
      'shared_with_me',
      'all',
    ]);
  });
});
