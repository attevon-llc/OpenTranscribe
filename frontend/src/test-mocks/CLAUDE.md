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

files to `environment: 'node'` measures ~1.3 s faster, and was rejected: this is a
client-only SPA, several modules under test branch on `typeof window === 'undefined'`
(`$lib/utils/url`, `$lib/axios`), and a test running the SSR branch of code that has no SSR
in production passes while proving nothing. Correctness over 1.3 s.

## Unit tests may not touch the network

`src/test-setup.ts` installs `src/test-mocks/test-network-guard.ts`: any XHR (axios) or `fetch` that reaches
the real network layer throws immediately with `Unmocked network request in a unit test: GET /api/...`
and is also recorded, so an `afterEach` fails the test even when the component catches the error.
An unmocked request used to fail as an async "Network Error" that, under host load, logged after the
file tore down and aborted the whole run (`EnvironmentTeardownError: Closing rpc`). Fix a hit by
mocking the module that issues the call (`vi.mock('$lib/api/...')` or a `$testMocks/*` helper), never
by weakening the guard. This is Vitest's "Mocking requests" contract (unhandled requests are errors)
without adding MSW, because this suite stubs at module level. `src/test-mocks/test-network-guard.test.ts` is
the permanent control. Module mocks: see above.
