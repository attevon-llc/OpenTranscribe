/**
 * Escape and full-screen behaviour of BaseModal.
 *
 * DEFECT THIS CATCHES: every BaseModal listened for Escape on `window`, so with a dialog
 * opened from another (the legal reader over the first-run wizard) one key press closed
 * both, and a closed modal still called its `onClose`. Only the topmost open dialog may
 * answer Escape.
 */
import { describe, it, expect, vi } from 'vitest';
import { flushSync } from 'svelte';
import { render, fireEvent } from '@testing-library/svelte';
import BaseModal from './BaseModal.svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

const escape = () => fireEvent.keyDown(window, { key: 'Escape' });

describe('BaseModal Escape with stacked dialogs', () => {
  it('closes only the topmost open modal', async () => {
    const closeLower = vi.fn();
    const closeUpper = vi.fn();
    render(BaseModal, { props: { isOpen: true, title: 'Lower', onClose: closeLower } });
    render(BaseModal, { props: { isOpen: true, title: 'Upper', onClose: closeUpper } });

    await escape();

    expect(closeUpper).toHaveBeenCalledTimes(1);
    expect(closeLower).not.toHaveBeenCalled();
  });

  it('hands Escape back to the lower modal once the upper one has closed', async () => {
    const closeLower = vi.fn();
    const closeUpper = vi.fn();
    render(BaseModal, { props: { isOpen: true, title: 'Lower', onClose: closeLower } });
    const upper = render(BaseModal, {
      props: { isOpen: true, title: 'Upper', onClose: closeUpper },
    });

    await upper.rerender({ isOpen: false });
    await escape();

    expect(closeLower).toHaveBeenCalledTimes(1);
    expect(closeUpper).not.toHaveBeenCalled();
  });

  it('a closed modal never answers Escape', async () => {
    const onClose = vi.fn();
    render(BaseModal, { props: { isOpen: false, title: 'Closed', onClose } });

    await escape();

    expect(onClose).not.toHaveBeenCalled();
  });
});

describe('BaseModal Escape that opens a second dialog', () => {
  // A browser runs microtasks between the listeners of one event, so the dialog a handler opens
  // is already mounted and topmost when the next window listener runs. jsdom does not, hence the
  // explicit flushSync inside the handler. Without the once-per-event guard the confirm
  // dialog that "unsaved changes" opens was dismissed by the very Escape that opened it.
  it('does not let the dialog opened by an Escape answer that same Escape', async () => {
    const closeConfirm = vi.fn();
    const opened: { confirm?: ReturnType<typeof render> } = {};
    render(BaseModal, {
      props: {
        isOpen: true,
        title: 'Editor',
        onClose: () => {
          void opened.confirm?.rerender({ isOpen: true });
          flushSync();
        },
      },
    });
    opened.confirm = render(BaseModal, {
      props: { isOpen: false, title: 'Discard?', onClose: closeConfirm },
    });

    await escape();

    expect(closeConfirm).not.toHaveBeenCalled();
    await escape();
    expect(closeConfirm).toHaveBeenCalledTimes(1);
  });
});

describe('BaseModal fullscreen', () => {
  it('fills the viewport: full-screen class and no width cap', () => {
    const { container } = render(BaseModal, {
      props: { isOpen: true, title: 'Reader', size: 'lg', fullscreen: true },
    });
    const el = container.querySelector('.modal-container') as HTMLElement;
    expect(el.classList.contains('fullscreen')).toBe(true);
    expect(el.style.maxWidth).toBe('');
  });

  it('keeps the size cap when not full screen (control)', () => {
    const { container } = render(BaseModal, {
      props: { isOpen: true, title: 'Dialog', size: 'lg' },
    });
    const el = container.querySelector('.modal-container') as HTMLElement;
    expect(el.classList.contains('fullscreen')).toBe(false);
    expect(el.style.maxWidth).toBe('720px');
  });
});
