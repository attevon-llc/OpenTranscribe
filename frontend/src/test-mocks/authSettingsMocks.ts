/**
 * Module mocks for the Authentication settings panel suites (`AuthenticationSettings.*.test.ts`).
 * `vi.mock` is hoisted and stays in each test file; the factory bodies live here:
 * `const authSettings = await vi.hoisted(() => import('$testMocks/authSettingsMocks'));` then
 * `vi.mock('$lib/api/authConfig', () => authSettings.authConfigApiMock())`.
 * Imports no app module.
 */
import { vi } from 'vitest';

/**
 * `AuthConfigApi` with every call the panel and its tabs make. With `readinessUnread` the
 * tab-strip dot's readiness read answers null ("could not be read", so no dot); without it the
 * suite sets the answer itself.
 */
export const authConfigApiMock = (options: { readinessUnread?: boolean } = {}) => ({
  AuthConfigApi: {
    getAllConfigs: vi.fn(),
    updateCategory: vi.fn(),
    testConnection: vi.fn(),
    getAuthMailReadiness: options.readinessUnread ? vi.fn().mockResolvedValue(null) : vi.fn(),
    getAuthMailDesignation: vi.fn(),
    setAuthMailDesignation: vi.fn(),
  },
});

/** The settings registry with nothing in it: no tab shows the ".env supplies this" note. */
export const emptyRegistrySettingsMock = () => ({
  listRegistrySettings: vi.fn().mockResolvedValue([]),
});

/** The password panel asks the server what it enforces; no network in unit tests. */
export const offlinePasswordPolicyMock = () => ({
  fetchPasswordPolicy: vi.fn().mockRejectedValue(new Error('offline')),
});

/** The mail configurations the Auth Email tab lists; each suite sets the answer. */
export const emailConfigsMock = () => ({ getEmailConfigs: vi.fn() });
