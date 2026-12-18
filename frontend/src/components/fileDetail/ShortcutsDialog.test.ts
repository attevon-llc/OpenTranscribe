/**
 * The shortcuts dialog: rows come from the player's own table, and its switch is the
 * single-key on/off setting (WCAG 2.1.4).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';
import { get } from 'svelte/store';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);

import ShortcutsDialog from './ShortcutsDialog.svelte';
import { setSingleKeyShortcuts, singleKeyShortcuts } from '$lib/player/shortcutPrefs';

afterEach(() => setSingleKeyShortcuts(true));

describe('ShortcutsDialog', () => {
  it('renders nothing while closed', () => {
    render(ShortcutsDialog, { props: { isOpen: false } });
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('lists the player shortcuts, one row per action', () => {
    render(ShortcutsDialog, { props: { isOpen: true } });
    expect(screen.getByRole('dialog')).toBeTruthy();
    expect(screen.getByText('fileDetail.shortcuts.action.playPause')).toBeTruthy();
    expect(screen.getByText('fileDetail.shortcuts.action.loop')).toBeTruthy();
    // Space and K both start playback, so they share the row.
    const row = screen.getByText('fileDetail.shortcuts.action.playPause').closest('tr');
    expect(row?.querySelectorAll('kbd')).toHaveLength(2);
  });

  it('flips the setting from the switch and strikes the keys it turns off', async () => {
    const { container } = render(ShortcutsDialog, { props: { isOpen: true } });
    const toggle = screen.getByRole('switch');
    expect(toggle).toBeChecked();
    expect(container.ownerDocument.querySelectorAll('kbd.off')).toHaveLength(0);

    await fireEvent.click(toggle);
    expect(get(singleKeyShortcuts)).toBe(false);
    const off = Array.from(document.querySelectorAll('kbd.off')).map((k) => k.textContent);
    expect(off).toEqual(expect.arrayContaining(['K', 'M', 'L']));
    // Space and the arrows are not character keys and stay struck-free.
    expect(off).not.toContain('fileDetail.shortcuts.keySpace');
  });
});
