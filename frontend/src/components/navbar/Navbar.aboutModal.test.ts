/**
 * The navbar logo opens the About (credits) modal, including in the cloud build.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/svelte';

import { emptyUserDropdown, importNavbar, resetNavbarState } from '$testMocks/navbarMocks';

const Navbar = await importNavbar({
  '$lib/api/version': () => ({
    getServerVersion: vi.fn().mockResolvedValue({ version: '', git_sha: '' }),
  }),
  '$lib/edition': () => ({ isCloudEdition: true }),
  '$components/navbar/UserDropdown.svelte': emptyUserDropdown,
});

beforeEach(() => {
  resetNavbarState('cloud');
});

describe('Navbar logo opens the About modal (cloud edition build)', () => {
  it('shows the credits dialog on the first click', async () => {
    const { container } = render(Navbar);
    await fireEvent.click(container.querySelector('button.logo-link')!);
    expect(await screen.findByText('about.title')).toBeTruthy();
  });
});
