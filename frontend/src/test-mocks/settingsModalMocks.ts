/**
 * Factories and fixtures shared by the `SettingsModal.*` suites. `vi.mock` is hoisted and stays in
 * each test file; the factory bodies and the stubs they hand out live here:
 * `const mocks = await vi.hoisted(() => import('$testMocks/settingsModalMocks'));` then
 * `vi.mock('$stores/auth/auth', () => mocks.authUserMock())`. A suite imports `mockAxios` and
 * `mockUserSettingsApi` from this module to program and assert them.
 */
import { vi } from 'vitest';
import { writable } from 'svelte/store';

/** `$stores/auth/auth` as the modal reads it: a settable `user` store and no account-lifecycle state. */
export const authUserMock = () => ({
  user: writable<{ role: string; org_role?: string } | null>(null),
  readAccountLifecycle: () => null,
});

/** `$lib/axios` as the settings panels import it. */
export const settingsAxiosMock = (instance: object) => ({
  default: instance,
  isRequestCancelled: () => false,
});

/** `$lib/api/userApprovals` with an empty queue. */
export const userApprovalsMock = () => ({
  UserApprovalsApi: {
    list: vi.fn().mockResolvedValue({ items: [], limit: 200, next_cursor: null }),
  },
  isAlreadyDecided: () => false,
});

/** The axios instance the modal and its panels call. */
export const mockAxios = { get: vi.fn(), post: vi.fn() };

/** `$lib/axios` handing out `mockAxios`. */
export const axiosModule = () => settingsAxiosMock(mockAxios);

/** The recording-settings calls the modal makes on mount. */
export const mockUserSettingsApi = {
  getRecordingSettings: vi.fn(),
  updateRecordingSettings: vi.fn(),
  resetRecordingSettings: vi.fn(),
};

/** The real `$lib/api/userSettings` with `UserSettingsApi` swapped for `mockUserSettingsApi`. */
export const userSettingsModule = async () => ({
  ...(await vi.importActual<typeof import('$lib/api/userSettings')>('$lib/api/userSettings')),
  UserSettingsApi: mockUserSettingsApi,
});

export const RECORDING_SETTINGS = {
  max_recording_duration: 120,
  recording_quality: 'high',
  auto_stop_enabled: true,
};
