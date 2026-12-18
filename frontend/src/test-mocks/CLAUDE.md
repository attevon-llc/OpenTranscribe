# src/test-mocks — test doubles

## Module mocks have one home

`vi.mock` is hoisted and stays in the test file; what it installs does not.

- **Default mocks** (Vitest `__mocks__`, https://vitest.dev/guide/mocking/modules): `vi.mock('$lib/axios')`,
  `vi.mock('$stores/toast')` and `vi.mock('$stores/locale')` with no factory load `src/lib/__mocks__/axios.ts`
  (four verb spies), `src/stores/__mocks__/toast.ts` (every notifier a spy) and `src/stores/__mocks__/locale.ts`
  (`$t(key)` is the key, `locale` is 'en'). Read them back through the real import: `vi.mocked(toastStore)`,
  `vi.mocked(axiosInstance.get)`. A test that needs English copy, vars or the real axios helpers keeps a factory
  from `$testMocks/localeMocks` / `$testMocks/apiModuleMocks`.
- **Stubs a family of suites shares** live in one `$testMocks/<family>` module (`settingsModalMocks`,
  `transcriptionSettingsFixtures`, `llmSettingsMocks`, `asrTabsFixtures`, `reprocessModalMocks`, `legalHoldMocks`):
  `const mocks = await vi.hoisted(() => import('$testMocks/<family>'));` then
  `vi.mock('$lib/api/<module>', () => mocks.<module>Module())`, and the suite imports the same stubs from that module to program
  and assert them. Such a module imports no app code: it loads before the suite's mocks are registered.
- Two suites of one component with the same mocks are one file with a `describe` per concern; a moved test gets a
  row in `backend/tests/parity/ledger/`.
