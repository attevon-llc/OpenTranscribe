/**
 * Focus mode controls: the button always works, `t` obeys the single-key switch (WCAG 2.1.4),
 * Escape always leaves (but waits while a dialog is open), and leaving the page leaves the mode.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';
import { get } from 'svelte/store';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);

import FocusModeButton from './FocusModeButton.svelte';
import { focusMode, setFocusMode } from '$lib/fileDetail/focusMode';
import { setSingleKeyShortcuts } from '$lib/player/shortcutPrefs';

afterEach(() => {
  setFocusMode(false);
  setSingleKeyShortcuts(true);
  document.body.innerHTML = '';
});

const press = (key: string) =>
  document.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));
const button = () => screen.getByRole('button', { name: 'fileDetail.focus.toggle' });

describe('FocusModeButton', () => {
  it('toggles from the button and reports the state with aria-pressed', async () => {
    render(FocusModeButton);
    expect(button().getAttribute('aria-pressed')).toBe('false');
    await fireEvent.click(button());
    expect(get(focusMode)).toBe(true);
    expect(button().getAttribute('aria-pressed')).toBe('true');
  });

  it('toggles on t while single-key shortcuts are on, and not once they are off', () => {
    render(FocusModeButton);
    press('t');
    expect(get(focusMode)).toBe(true);
    press('t');
    expect(get(focusMode)).toBe(false);
    setSingleKeyShortcuts(false);
    press('t');
    expect(get(focusMode)).toBe(false);
  });

  it('leaves on Escape even with single-key shortcuts off', () => {
    render(FocusModeButton);
    setFocusMode(true);
    setSingleKeyShortcuts(false);
    press('Escape');
    expect(get(focusMode)).toBe(false);
  });

  it('leaves Escape to an open dialog', () => {
    render(FocusModeButton);
    setFocusMode(true);
    document.body.insertAdjacentHTML('beforeend', '<div role="dialog"></div>');
    press('Escape');
    expect(get(focusMode)).toBe(true);
  });

  it('leaves focus mode when the page goes away', () => {
    const { unmount } = render(FocusModeButton);
    setFocusMode(true);
    unmount();
    expect(get(focusMode)).toBe(false);
  });
});
