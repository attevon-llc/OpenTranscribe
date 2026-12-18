/**
 * Factories for the `$stores/toast` and `$lib/axios` module mocks. `vi.mock` is hoisted and must
 * stay in each test file; the factory bodies live here: `vi.mock('$stores/toast', async () =>
 * (await import('$testMocks/serviceMocks')).toastStoreMock())`.
 */
import { vi } from 'vitest';

/** A `toastStore` whose four notifiers are spies. */
export const toastStoreMock = () => ({
  toastStore: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
});

/**
 * The axios instance behind `vi.mock('$lib/axios')`: the four verbs the API modules use, as loosely
 * typed spies. A suite imports it to program and assert requests.
 */
export const mockAxios = { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() };

/** `$lib/axios` handing out `mockAxios`, plus the cancellation probe. */
export const axiosInstanceMock = () => ({
  default: mockAxios,
  isRequestCancelled: () => false,
});

/**
 * The real `$lib/axios` module (its helpers such as `isRequestCancelled` stay genuine) with the
 * default export swapped for a test-owned instance.
 */
export const axiosModuleWith = async (instance: unknown) => ({
  ...(await vi.importActual<typeof import('$lib/axios')>('$lib/axios')),
  default: instance,
});

/**
 * `$lib/axios` for a store that fetches in the background: GET answers an empty list, POST
 * answers 200, and `abortAllRequests` is a spy.
 */
export const backgroundAxiosModule = () => ({
  default: {
    get: vi.fn().mockResolvedValue({ data: [] }),
    post: vi.fn().mockResolvedValue({ status: 200, data: {} }),
  },
  abortAllRequests: vi.fn(),
});
