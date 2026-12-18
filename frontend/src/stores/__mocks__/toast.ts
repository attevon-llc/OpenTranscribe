/**
 * What `vi.mock('$stores/toast')` (no factory) installs: Vitest loads the `__mocks__` module beside
 * the mocked file (https://vitest.dev/guide/mocking/modules, "Automocking modules"). A `toastStore`
 * whose every public method is a spy. Assert through the real import:
 * `const toast = vi.mocked(toastStore)`.
 */
import { toastStoreMock } from '$testMocks/toastMocks';

export const { toastStore } = toastStoreMock();
