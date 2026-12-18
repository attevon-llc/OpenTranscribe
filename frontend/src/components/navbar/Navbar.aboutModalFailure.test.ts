/**
 * A failed About chunk load must tell the user and let the next click retry, never a silent no-op.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/svelte';

import { emptyUserDropdown, importNavbar, resetNavbarState } from '$testMocks/navbarMocks';

const Navbar = await importNavbar({
  '$components/navbar/AboutModal.svelte': () => {
    throw new Error('chunk load failed');
  },
  '$lib/edition': () => ({ isCloudEdition: true }),
  '$components/navbar/UserDropdown.svelte': emptyUserDropdown,
});
const { toastStore } = await import('$stores/toast');

beforeEach(() => {
  resetNavbarState('cloud');
});

describe('Navbar About chunk failure', () => {
  it('shows an error toast and resets so the click can retry', async () => {
    const { container } = render(Navbar);
    await fireEvent.click(container.querySelector('button.logo-link')!);
    await vi.waitFor(() => expect(toastStore.error).toHaveBeenCalledWith('nav.aboutLoadFailed'));
    expect(screen.queryByText('about.title')).toBeNull();
  });
});
