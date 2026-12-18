/**
 * The navbar logo opens the About (credits) modal, including in the cloud build.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/svelte';

vi.mock('$stores/supportAccess/supportSession', async () =>
  (await import('$testMocks/navbarMocks')).supportSessionMock()
);
vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/') } }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('$stores/auth/auth', async () => (await import('$testMocks/navbarMocks')).authMock());
vi.mock('$stores/app/locale', async () => (await import('$testMocks/navbarMocks')).localeMock());
vi.mock('$stores/websocket/websocket', async () =>
  (await import('$testMocks/navbarMocks')).websocketMock()
);
vi.mock('$stores/notifications/notificationsPanel', async () =>
  (await import('$testMocks/navbarMocks')).notificationsPanelMock()
);
vi.mock('$stores/live/liveAvailability', async () =>
  (await import('$testMocks/navbarMocks')).liveAvailabilityMock()
);
vi.mock('$stores/live/recording', async () =>
  (await import('$testMocks/navbarMocks')).recordingMock()
);
vi.mock('$stores/upload/uploads', () => ({ uploadsStore: {} }));
vi.mock('$stores/app/toast', async () =>
  (await import('$testMocks/serviceMocks')).toastStoreMock()
);
vi.mock('$stores/settings/settingsModalStore', () => ({ settingsModalStore: { open: vi.fn() } }));
vi.mock('$lib/gallery/prefetch', () => ({
  prefetchSpeakersData: vi.fn(),
}));
vi.mock('$lib/api/version', () => ({
  getServerVersion: vi.fn().mockResolvedValue({ version: '', git_sha: '' }),
}));
vi.mock('$lib/edition', () => ({ isCloudEdition: true }));
vi.mock('$lib/cloud', async () => (await import('$testMocks/navbarMocks')).cloudMock());
vi.mock('$components/navbar/UserDropdown.svelte', async () => ({
  default: (await import('$testMocks/EmptyComponent.svelte')).default,
}));

import Navbar from './Navbar.svelte';
import { resetNavbarState } from '$testMocks/navbarMocks';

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
