/**
 * What `vi.mock('$stores/locale')` (no factory) installs: Vitest loads the `__mocks__` module beside
 * the mocked file (https://vitest.dev/guide/mocking/modules, "Automocking modules"). The identity
 * translator (`$t(key)` is the key) and `locale` set to 'en'. A test that asserts English copy, vars
 * or another language keeps a factory from `$testMocks/localeMocks`.
 */
import { keyLocaleEn } from '$testMocks/localeMocks';

export const { t, locale } = keyLocaleEn() as Required<ReturnType<typeof keyLocaleEn>>;
