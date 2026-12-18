/**
 * The one `$stores/toast` module mock. A suite writes `vi.mock('$stores/toast')` with no factory:
 * Vitest then loads `src/stores/__mocks__/toast.ts`, which builds its `toastStore` here. Assert
 * through the real import, typed as a mock: `const notify = vi.mocked(toastStore)`.
 */
import { vi } from 'vitest';

const METHODS = ['show', 'success', 'error', 'warning', 'info', 'dismiss', 'clear'] as const;

/** A `toastStore` whose every public method is a spy that does nothing. */
export const toastStoreMock = () => ({
  toastStore: Object.fromEntries(METHODS.map((method) => [method, vi.fn()])),
});
