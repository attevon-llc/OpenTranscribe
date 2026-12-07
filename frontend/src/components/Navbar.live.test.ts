/**
 * The Live transcription entry shows only when an engine can serve a session, and is hidden
 * (with the other entries the backend refuses) while a support session is active. The control
 * (flag off) keeps the "shown" assertion from passing on a navbar that never rendered it.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/svelte';

vi.mock('$stores/supportSession', async () =>
  (await import('$testMocks/navbarMocks')).supportSessionMock()
);
vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/live') } }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('$stores/auth', async () => (await import('$testMocks/navbarMocks')).authMock());
vi.mock('$stores/locale', async () => (await import('$testMocks/navbarMocks')).localeMock());
vi.mock('$stores/websocket', async () => (await import('$testMocks/navbarMocks')).websocketMock());
vi.mock('$stores/notificationsPanel', async () =>
  (await import('$testMocks/navbarMocks')).notificationsPanelMock()
);
vi.mock('$stores/liveAvailability', async () =>
  (await import('$testMocks/navbarMocks')).liveAvailabilityMock()
);
vi.mock('$stores/recording', async () => (await import('$testMocks/navbarMocks')).recordingMock());
vi.mock('$stores/uploads', () => ({ uploadsStore: {} }));
vi.mock('$stores/toast', async () => (await import('$testMocks/serviceMocks')).toastStoreMock());
vi.mock('$stores/settingsModalStore', () => ({ settingsModalStore: { open: vi.fn() } }));
vi.mock('$lib/prefetch', () => ({ prefetchSpeakersData: vi.fn() }));
vi.mock('$lib/edition', () => ({ isCloudEdition: false }));
vi.mock('$lib/cloud', () => ({ refreshUsage: vi.fn(), refreshBilling: vi.fn() }));
vi.mock('$components/navbar/UserDropdown.svelte', async () => ({
  default: (await import('$testMocks/EmptyComponent.svelte')).default,
}));

import Navbar from './Navbar.svelte';
import { liveAvailableFlag, resetNavbarState, supportGate } from '$testMocks/navbarMocks';

beforeEach(() => {
  resetNavbarState('community');
});

describe('Navbar live transcription entry', () => {
  it('is absent while no engine can serve a session', () => {
    render(Navbar);
    expect(screen.queryByTestId('nav-live')).toBeNull();
  });

  it('links to /live, marked current there, once an engine is available', () => {
    liveAvailableFlag.set(true);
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
