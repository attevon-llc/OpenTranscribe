/**
 * Factory for the `$stores/app/toast` module mock. `vi.mock` is hoisted and must stay in each test
 * file; the factory body lives here:
 * `vi.mock('$stores/app/toast', async () => (await import('$testMocks/toastMocks')).toastStoreMock())`.
 * Assert through the real import, typed as a mock: `const notify = vi.mocked(toastStore)`.
 */
import { vi } from 'vitest';

const METHODS = ['show', 'success', 'error', 'warning', 'info', 'dismiss', 'clear'] as const;

/** A `toastStore` whose every public method is a spy that does nothing. */
export const toastStoreMock = () => ({
  toastStore: Object.fromEntries(METHODS.map((method) => [method, vi.fn()])),
});
