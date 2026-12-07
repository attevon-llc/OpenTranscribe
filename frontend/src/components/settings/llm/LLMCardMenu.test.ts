/**
 * The card menu follows the WAI-ARIA menu button pattern: focus enters the menu on open, the
 * arrow keys, Home and End move between items, Escape closes and returns focus to the button.
 */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import LLMCardMenu from './LLMCardMenu.svelte';

const items = [
  { id: 'edit', label: 'Edit' },
  { id: 'probe', label: 'Probe', disabled: true },
  { id: 'delete', label: 'Delete', danger: true },
];

async function open() {
  const view = render(LLMCardMenu, { props: { items, label: 'Actions for X' } });
  const trigger = screen.getByRole('button', { name: 'Actions for X' });
  await fireEvent.click(trigger);
  return { view, trigger };
}

describe('LLMCardMenu', () => {
  it('announces itself as a menu button and opens a menu of items', async () => {
    const { trigger } = await open();
    expect(trigger).toHaveAttribute('aria-haspopup', 'menu');
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('menu')).toBeInTheDocument();
    expect(screen.getAllByRole('menuitem').map((i) => i.textContent?.trim())).toEqual([
      'Edit',
      'Probe',
      'Delete',
    ]);
  });

  it('moves focus into the menu and walks it with the arrow keys, skipping a disabled item', async () => {
    await open();
    const menu = screen.getByRole('menu');
    await waitFor(() => expect(screen.getByRole('menuitem', { name: 'Edit' })).toHaveFocus());
    await fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(screen.getByRole('menuitem', { name: 'Delete' })).toHaveFocus();
    await fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(screen.getByRole('menuitem', { name: 'Edit' })).toHaveFocus();
    await fireEvent.keyDown(menu, { key: 'End' });
    expect(screen.getByRole('menuitem', { name: 'Delete' })).toHaveFocus();
    await fireEvent.keyDown(menu, { key: 'Home' });
    expect(screen.getByRole('menuitem', { name: 'Edit' })).toHaveFocus();
    await fireEvent.keyDown(menu, { key: 'ArrowUp' });
    expect(screen.getByRole('menuitem', { name: 'Delete' })).toHaveFocus();
  });

  it('closes on Escape and returns focus to the button', async () => {
    const { trigger } = await open();
    await waitFor(() => expect(screen.getByRole('menuitem', { name: 'Edit' })).toHaveFocus());
    await fireEvent.keyDown(document.activeElement as HTMLElement, { key: 'Escape' });
    expect(screen.queryByRole('menu')).toBeNull();
    expect(trigger).toHaveFocus();
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
  });

  it('keeps Escape to itself: the Settings dialog listens on document and must not close too', async () => {
    const outer = vi.fn();
    document.addEventListener('keydown', outer);
    try {
      await open();
      await waitFor(() => expect(screen.getByRole('menuitem', { name: 'Edit' })).toHaveFocus());
      await fireEvent.keyDown(document.activeElement as HTMLElement, { key: 'Escape' });
      expect(screen.queryByRole('menu')).toBeNull();
      expect(outer).not.toHaveBeenCalled();
    } finally {
      document.removeEventListener('keydown', outer);
    }
  });

  it('raises the chosen item and closes, returning focus', async () => {
    const chosen = vi.fn();
    render(LLMCardMenu, {
      props: { items, label: 'Actions for X' },
      events: { select: (e: CustomEvent) => chosen(e.detail) },
    });
    const trigger = screen.getByRole('button', { name: 'Actions for X' });
    await fireEvent.click(trigger);
    await fireEvent.click(screen.getByRole('menuitem', { name: 'Delete' }));
    expect(chosen).toHaveBeenCalledWith({ id: 'delete' });
    expect(screen.queryByRole('menu')).toBeNull();
    expect(trigger).toHaveFocus();
  });

  it('does not select a disabled item', async () => {
    await open();
    expect(screen.getByRole('menuitem', { name: 'Probe' })).toBeDisabled();
  });
});
