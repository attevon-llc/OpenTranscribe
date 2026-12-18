/**
 * Stubs shared by the `SelectiveReprocessModal.*` suites. `vi.mock` stays in each test file:
 * `const mocks = await vi.hoisted(() => import('$testMocks/reprocessModalMocks'));` then
 * `vi.mock('$lib/axios', () => mocks.axiosModule())`. Imports no app module.
 */
import { vi } from 'vitest';

/** The axios instance the dialog posts the reprocess request through. */
export const mockAxios = { get: vi.fn(), post: vi.fn() };

/** `$lib/axios` handing out `mockAxios`. */
export const axiosModule = () => ({ default: mockAxios, isRequestCancelled: () => false });

/** `$lib/api/asrSettings` of a deployment on the local large-v3-turbo model. */
export const localAsrModule = () => ({
  ASRSettingsApi: {
    getStatus: vi.fn().mockResolvedValue({ is_cloud_provider: false, active_provider: 'local' }),
    getActiveLocalModel: vi.fn().mockResolvedValue({ active_model: 'large-v3-turbo' }),
    getProviderDisplayName: (provider: string) => provider,
  },
});

export const mockGetSettings = vi.fn();
export const mockGetDefaults = vi.fn();

/** The real `$lib/api/transcriptionSettings` with the settings and defaults reads stubbed. */
export const transcriptionSettingsModule = async () => ({
  ...(await vi.importActual<typeof import('$lib/api/transcriptionSettings')>(
    '$lib/api/transcriptionSettings'
  )),
  getTranscriptionSettings: mockGetSettings,
  getTranscriptionSystemDefaults: mockGetDefaults,
});
