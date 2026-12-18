/**
 * The shortcuts entry points: the header button always opens the dialog, the `?` key only while
 * single-key shortcuts are on (WCAG 2.1.4).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);

import ShortcutsButton from './ShortcutsButton.svelte';
import { setSingleKeyShortcuts } from '$lib/player/shortcutPrefs';

afterEach(() => setSingleKeyShortcuts(true));

const pressQuestion = () =>
  document.dispatchEvent(
    new KeyboardEvent('keydown', { key: '?', shiftKey: true, bubbles: true, cancelable: true })
  );

describe('ShortcutsButton', () => {
  it('opens the dialog from the button, even with single-key shortcuts off', async () => {
    setSingleKeyShortcuts(false);
    render(ShortcutsButton);
    expect(screen.queryByRole('dialog')).toBeNull();
    await fireEvent.click(screen.getByRole('button', { name: 'fileDetail.shortcuts.open' }));
    expect(screen.getByRole('dialog')).toBeTruthy();
  });

  it('opens the dialog from the ? key', async () => {
    render(ShortcutsButton);
    pressQuestion();
    expect(await screen.findByRole('dialog')).toBeTruthy();
  });

  it('ignores the ? key once single-key shortcuts are off', async () => {
    setSingleKeyShortcuts(false);
    render(ShortcutsButton);
    pressQuestion();
    await Promise.resolve();
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
