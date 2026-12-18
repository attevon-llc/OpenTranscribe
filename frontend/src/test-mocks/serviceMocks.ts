/**
 * Factories for the `$stores/app/toast` and `$lib/axios` module mocks. `vi.mock` is hoisted and must
 * stay in each test file; the factory bodies live here: `vi.mock('$stores/app/toast', async () =>
 * (await import('$testMocks/serviceMocks')).toastStoreMock())`.
 */
import { vi } from 'vitest';

/** A `toastStore` whose four notifiers are spies. */
export const toastStoreMock = () => ({
  toastStore: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
});

/** An axios instance with the four verbs the API modules use, plus the cancellation probe. */
export const axiosInstanceMock = () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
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
