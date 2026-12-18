/**
 * The module mocks `Navbar.svelte` needs, registered in one place. A Navbar suite starts with
 * `const Navbar = await importNavbar({ ...its own modules });`: `importNavbar` registers every
 * mock with `vi.doMock` (not hoisted; it applies to the next import,
 * https://vitest.dev/api/vi#vi-domock) and then imports the component. A suite imports anything
 * else that reaches a mocked module (the toast store, a sibling component) dynamically after it.
 */
import { vi } from 'vitest';
import { readable, writable } from 'svelte/store';
import { capabilities } from '$stores/capabilities';

/** The one gate instance behind the mocked `$stores/supportAccess/supportSession`; tests drive it directly. */
export const supportGate = writable({ active: false, readOnly: false });

export const supportSessionMock = () => ({ supportSessionGate: supportGate });

export const authMock = (extra: Record<string, unknown> = {}) => ({
  user: writable({ role: 'admin', email: 'a@example.com' }),
  logout: vi.fn(),
  fetchUserInfo: vi.fn().mockResolvedValue(undefined),
  ...extra,
});

export const localeMock = () => ({ t: readable((k: string) => k), locale: readable('en') });

export const websocketMock = (extra: Record<string, unknown> = {}) => ({
  unreadCount: readable(0),
  ...extra,
});

export const notificationsPanelMock = () => ({
  showNotificationsPanel: writable(false),
  toggleNotificationsPanel: vi.fn(),
});

/** The `page` behind a mocked `$app/state`; a test sets `url` before it renders. */
export const pageState = { url: new URL('http://localhost/') };

export const appStateMock = () => ({ page: pageState });

/** The one availability flag behind the mocked `$stores/live/liveAvailability`; tests drive it directly. */
export const liveAvailableFlag = writable(false);

export const liveAvailabilityMock = () => ({
  liveAvailable: liveAvailableFlag,
  loadLiveAvailability: vi.fn(),
});

export const recordingMock = () => ({
  recordingStore: readable({ hasActiveRecording: false }),
  recordingManager: {},
});

export const cloudMock = () => ({
  refreshUsage: vi.fn().mockResolvedValue(undefined),
  refreshBilling: vi.fn().mockResolvedValue(undefined),
});

/** Loaded capabilities for `edition` with no gated features, and no support session. */
export const resetNavbarState = (edition: 'cloud' | 'community') => {
  capabilities.set({
    edition,
    loaded: true,
    capabilities: {},
    audience: {},
    maxUploadBytes: undefined,
  });
  supportGate.set({ active: false, readOnly: false });
  liveAvailableFlag.set(false);
  pageState.url = new URL('http://localhost/');
};

type ModuleFactory = () => Record<string, unknown> | Promise<Record<string, unknown>>;

/** What every Navbar suite mocks: the community build, no support session, a signed-in admin. */
const NAVBAR_MODULES: Record<string, ModuleFactory> = {
  '$stores/supportAccess/supportSession': supportSessionMock,
  '$app/state': () => ({ page: { url: new URL('http://localhost/') } }),
  '$app/navigation': () => ({ goto: vi.fn() }),
  '$stores/auth/auth': () => authMock(),
  '$stores/locale': localeMock,
  '$stores/websocket/websocket': () => websocketMock(),
  '$stores/notifications/notificationsPanel': notificationsPanelMock,
  '$stores/live/liveAvailability': liveAvailabilityMock,
  '$stores/live/recording': recordingMock,
  '$stores/upload/uploads': () => ({ uploadsStore: {} }),
  '$stores/settingsModalStore': () => ({ settingsModalStore: { open: vi.fn() } }),
  '$lib/gallery/prefetch': () => ({ prefetchSpeakersData: vi.fn() }),
  '$lib/edition': () => ({ isCloudEdition: false }),
  '$lib/cloud': cloudMock,
};

/** `$components/navbar/UserDropdown.svelte` as an empty component, for suites that do not open it. */
export const emptyUserDropdown = async () => ({
  default: (await import('$testMocks/EmptyComponent.svelte')).default,
});

/**
 * Registers the Navbar's module mocks, then imports and returns `Navbar.svelte`. `modules` adds
 * to the defaults or replaces one; `null` leaves that module real.
 */
export async function importNavbar(
  modules: Record<string, ModuleFactory | null> = {}
): Promise<typeof import('$components/navbar/Navbar.svelte').default> {
  vi.doMock('$stores/toast');
  for (const [path, factory] of Object.entries({ ...NAVBAR_MODULES, ...modules })) {
    if (factory) vi.doMock(path, factory);
  }
  return (await import('$components/navbar/Navbar.svelte')).default;
}
