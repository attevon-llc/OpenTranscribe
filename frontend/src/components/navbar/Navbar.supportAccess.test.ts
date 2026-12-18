/**
 * Which navbar entries show. While a support session is active the navbar must not offer
 * search, chat, the speaker manager or live transcription: the backend refuses all of them under
 * a grant (issue #1122), so the entries are hidden instead of failing. Live transcription shows
 * only when an engine can serve a session. The controls (no session, flag on) prove the links are
 * normally there, which keeps the "absent" assertions from passing on a navbar that never
 * rendered them.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/svelte';

import {
  appStateMock,
  emptyUserDropdown,
  importNavbar,
  liveAvailableFlag,
  pageState,
  resetNavbarState,
  supportGate,
} from '$testMocks/navbarMocks';

const Navbar = await importNavbar({
  '$app/state': appStateMock,
  '$lib/cloud': () => ({ refreshUsage: vi.fn(), refreshBilling: vi.fn() }),
  '$components/navbar/UserDropdown.svelte': emptyUserDropdown,
});

beforeEach(() => {
  resetNavbarState('community');
});

describe('Navbar entries under a support session', () => {
  it('shows gallery, search, chat and speakers normally', () => {
    render(Navbar);
    for (const id of ['nav-gallery', 'nav-search', 'nav-chat', 'nav-speakers']) {
      expect(screen.getByTestId(id)).toBeTruthy();
    }
  });

  it('hides search, chat and speakers during a session but keeps the gallery', () => {
    supportGate.set({ active: true, readOnly: true });
    render(Navbar);
    expect(screen.getByTestId('nav-gallery')).toBeTruthy();
    expect(screen.queryByTestId('nav-search')).toBeNull();
    expect(screen.queryByTestId('nav-chat')).toBeNull();
    expect(screen.queryByTestId('nav-speakers')).toBeNull();
  });
});

describe('Navbar destinations (issue #1243)', () => {
  it('has one home control and no File Status or All files tab', () => {
    const { container } = render(Navbar);
    const hrefs = Array.from(container.querySelectorAll('a.nav-link')).map((a) =>
      a.getAttribute('href')
    );
    expect(hrefs).toEqual(['/', '/search', '/chat', '/speakers']);
    expect(container.querySelector('.gallery-tabs')).toBeNull();
    expect(container.querySelector('a[href="/file-status"]')).toBeNull();
    expect(screen.queryByText('nav.fileStatus')).toBeNull();
    expect(screen.queryByText('nav.allFiles')).toBeNull();
  });
});

describe('Navbar live transcription entry', () => {
  it('is absent while no engine can serve a session', () => {
    render(Navbar);
    expect(screen.queryByTestId('nav-live')).toBeNull();
  });

  it('links to /live, marked current there, once an engine is available', () => {
    liveAvailableFlag.set(true);
    pageState.url = new URL('http://localhost/live');
    render(Navbar);
    const link = screen.getByTestId('nav-live');
    expect(link.getAttribute('href')).toBe('/live');
    expect(link.getAttribute('aria-current')).toBe('page');
  });

  it('is hidden during a support session, which the backend refuses', () => {
    liveAvailableFlag.set(true);
    supportGate.set({ active: true, readOnly: true });
    render(Navbar);
    expect(screen.queryByTestId('nav-live')).toBeNull();
  });
});
