/**
 * What `vi.mock('$lib/axios')` (no factory) installs: Vitest loads the `__mocks__` module beside
 * the mocked file (https://vitest.dev/guide/mocking/modules, "Automocking modules"). An axios
 * instance whose four verbs are spies, plus the cancellation probe. A test that needs the real
 * helpers keeps a factory: `vi.mock('$lib/axios', () => axiosModuleWith(instance))`.
 */
import { axiosInstanceMock } from '$testMocks/serviceMocks';

const mock = axiosInstanceMock();

export default mock.default;
export const isRequestCancelled = mock.isRequestCancelled;
