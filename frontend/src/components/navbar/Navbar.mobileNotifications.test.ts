/**
 * Opening the bell from the mobile (hamburger) menu must close that menu.
 *
 * DEFECT THIS CATCHES: at phone width the bell lives inside the open menu (z-index 1100),
 * and the notifications panel (z-index 1000) opened BEHIND it: the user saw the menu with
 * a grey overlay and no panel, and could not reach the panel without closing the menu.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { render, fireEvent } from '@testing-library/svelte';

import { importNavbar, supportGate } from '$testMocks/navbarMocks';

const Navbar = await importNavbar();

beforeEach(() => {
  supportGate.set({ active: false, readOnly: false });
});

describe('Navbar mobile menu and the notifications bell', () => {
  it('closes the mobile menu when the bell is pressed', async () => {
    const { container } = render(Navbar);
    const links = () => container.querySelector('.nav-links') as HTMLElement;

    await fireEvent.click(container.querySelector('.mobile-toggle button')!);
    expect(links().classList.contains('open')).toBe(true);

    await fireEvent.click(container.querySelector('.notifications-btn')!);
    expect(links().classList.contains('open')).toBe(false);
  });
});
