/**
 * A failed About chunk load must tell the user and let the next click retry, never a silent no-op.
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
vi.mock('./AboutModal.svelte', () => {
  throw new Error('chunk load failed');
});
vi.mock('$stores/settings/settingsModalStore', () => ({ settingsModalStore: { open: vi.fn() } }));
vi.mock('$lib/gallery/prefetch', () => ({
  prefetchSpeakersData: vi.fn(),
}));
vi.mock('$lib/edition', () => ({ isCloudEdition: true }));
vi.mock('$lib/cloud', async () => (await import('$testMocks/navbarMocks')).cloudMock());
vi.mock('$components/navbar/UserDropdown.svelte', async () => ({
  default: (await import('$testMocks/EmptyComponent.svelte')).default,
}));

import Navbar from './Navbar.svelte';
import { resetNavbarState } from '$testMocks/navbarMocks';
import { toastStore } from '$stores/app/toast';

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
