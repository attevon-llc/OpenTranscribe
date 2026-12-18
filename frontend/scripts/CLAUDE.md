# frontend/scripts — build checks, gates and the npm scripts behind them

Moved intact from `frontend/CLAUDE.md`. Run every command in `frontend/`.

- `npm run dev` — Vite dev server (:5173, HMR). Prefer the whole stack via `./opentr.sh start dev`.
- `npm test` / `npm run test:coverage` — vitest; `maxWorkers: '50%'` from `vitest.config.ts`
  (CI and interactive runs). The **pre-commit hook** (`scripts/dev/frontend-check.sh`) overrides it
  with the CLI `--maxWorkers=${OT_HOOK_VITEST_WORKERS:-8}` (number or `N%`), because every
  concurrent commit otherwise spawns 24 workers (issue #77; five at once reached load 153 and
  timed out healthy tests). Coverage floors are unchanged. Tests must not depend on first-use
  latency: do one-off heavy loads at collection time (top-level `await`), not in the first test.
- `npm run build` — production build (catches Vite-only issues svelte-check misses).
- `npm run check` — `svelte-check --tsconfig ./tsconfig.json`. This **enforces type-checking
  only**: svelte-check exits non-zero on type errors, and its default `--threshold warning`
  only controls what gets _printed_, not the exit code — a11y issues surface as warnings in the
  output but never fail the command, because the script doesn't pass `--fail-on-warnings`
  (default `false`). Don't rely on this as an a11y gate; #785 tracks making a11y enforcement
  real. `npm run lint` / `lint:fix` — ESLint. `lint` uses a content-keyed result cache
  (`--cache --cache-strategy content`, `frontend/.cache/eslint/<lockfile hash>/`; cold 46 s, warm 2.7 s, identical
  JSON). The cache is for the base config ONLY: never add `--cache` to `lint:types` (ESLint docs: type-aware
  rules go stale). knip (`.cache/knip`) and stylelint (`.cache/stylelint/`) are cached the same way.
- `npm run lint:types` — type-aware ESLint (`eslint.typed.config.js` = `eslint.config.js` +
  typescript-eslint `projectService`): `no-floating-promises`, `no-misused-promises`,
  `await-thenable`, `require-await` (off in tests and `src/test-mocks`, where `async () => value`
  is how a mock returns a promise) and `switch-exhaustiveness-check` (a `default:` counts as
  exhaustive). All errors, no baseline. A separate config because the TypeScript program costs
  minutes (about 4 min vs 45 s for `npm run lint`, under load); it runs as the `eslint-typed`
  push-stage hook, which CI's push leg runs too. Fix a finding by awaiting, by `.catch(...)`, or
  with `void promise` **only when the callee already handles its own errors** (a try/catch that
  does not rethrow): `void` does not handle anything, it records the decision. For a callback
  slot typed `() => void`, pass `() => void asyncFn()` rather than the async function.
- `python3 scripts/guards/check_nuia_ratchet.py` — `noUncheckedIndexedAccess` guard (`guard-nuia`,
  push stage, about 50 s, shared with `guard-svelte-unused`: both read ONE svelte-check run cached in
  `.cache/svelte-check/` by content hash). `tsconfig.json` sets the flag, so `npm run check` enforces it and
  `arr[i]` and record lookups are `T | undefined` everywhere; `tsconfig.ratchets.json` only adds the two
  noUnused\* flags. The baseline `scripts/guards/baselines/nuia.txt` is empty and on the ZERO list. Handle the
  missing case (early return, destructure with a default, `?.`/`??`); in a test read an element with
  `defined(items[0])` from `$testMocks/defined`. Never `!` or a cast.
- `npm run lint:css` — Stylelint over `src/**/*.css` and every Svelte `<style>` block
  (`stylelint.config.mjs`: `stylelint-config-standard`, `postcss-html` as the Svelte custom syntax).
  It runs through `scripts/guards/check_stylelint_ratchet.py`, which counts findings per
  `path::rule` against `scripts/guards/baselines/stylelint.txt` (only `no-descending-specificity`
  debt is in it; counts may only fall, `--tighten` after a fix). Syntax errors and needless or
  reason-less `stylelint-disable` comments are never baselined; a disable needs `-- <reason>`.
  Hooks: `guard-stylelint-staged` (commit stage, staged files) and `guard-stylelint` (push stage,
  whole tree). ⚠️ Do not run `stylelint --fix` over `.svelte` files unreviewed: postcss-html
  rewrote a templated `style="..."` attribute and escaped a `<style>` inside a CSS comment.
- `npm run format` / `format:check` — Prettier over every file it understands (`--ignore-unknown`,
  `.prettierignore` skips generated and vendored output). The devDependency is pinned to the
  `prettier` pre-commit hook's rev (`backend/tests/unit/tooling/test_prettier_hook_version_parity.py`),
  so the script and the hook format identically.
- `npm run test` / `test:watch` — Vitest unit/component tests (jsdom).
  ⚠️ **Those scripts set `NODE_OPTIONS=--no-experimental-webstorage`, and it is load-bearing on
  Node >=26.** Node 26 defines a `localStorage` accessor on `globalThis` that evaluates to
  `undefined` without `--localstorage-file`; vitest's `populateGlobal` skips any jsdom window key
  already present on `globalThis` (`localStorage` is in neither its KEYS nor jsdom's
  additionalKeys), so jsdom's real `Storage` is never installed and Node's `undefined` wins —
  15 failures in `FileUploader.test.ts` at `localStorage.clear()`. The flag removes the global so
  jsdom installs the real thing. **Do not replace it with a hand-rolled Storage shim**:
  `clearUserState`, `auth.logoutOrdering` and `txtExportPrefs` all `vi.spyOn(Storage.prototype, …)`,
  which cannot hook an object that doesn't inherit from it. Measured equivalent at the time — node:26+flag and
  node:24 both 189 files / 1747 passed (a point-in-time comparison; re-derive the current count with `npm run test`). Enforced by
  `backend/tests/unit/tooling/test_node_version_consistency.py`, gated on `.nvmrc` so it lapses if we ever
  drop below 26. If you run bare `npx vitest` on Node 26 you will hit this.
- `npm run test:audit` — finds tests that pass whether the code works or not (see `scripts/CLAUDE.md`).
- `npm run test:coverage` — the suite with v8 coverage. `coverage.thresholds` in
  `vitest.config.ts` is **enforced, not report-only**: a run below any of the four floors exits
  non-zero, in CI and in `scripts/dev/frontend-check.sh` (the commit-stage hook runs
  `test:coverage`). The floors are a **ratchet** set about 1 point under the measured value, like
  the backend's `fail_under`: raise them (and `FLOOR_TABLE` in
  `backend/tests/unit/tooling/test_frontend_coverage_gate.py`) when coverage rises, never lower them to
  make a run pass.
- **Before committing**: lint + svelte-check + build + test must be green (pre-commit enforces
  it via `scripts/dev/frontend-check.sh`: the commit stage runs it with `--check-only`, i.e. everything
  except `vite build`, and the build runs at the push stage).

`scripts/audit-frontend-tests.mjs` is the vitest counterpart of `scripts/guards/audit-tests.py`
(pytest). It parses every `src/**/*.{test,spec}.{ts,js}` with the **TypeScript compiler API**
(already a devDependency — do not swap it for a regex or a new parser) and exits non-zero on
any un-allowlisted finding, so it can gate a commit. Detectors: `only-leak`, `skipped-test`,
`no-assertion`, `unfalsifiable`, `weak-only`, `conditional-only`, `conditional-skip`,
`floating-async-assertion`, `mock-heavy`, `mock-only`.

- **Allowlist**: `frontend/test-audit-allowlist.txt`, one
  `<file>::<full test name>::<category>  # reason` per line. The **category is required** —
  an entry keyed only by test would exempt that test from every detector at once. So is the
  reason. Never allowlist `only-leak`; delete the `.only`.
- **`npm run test:audit:selftest` runs the auditor against in-memory fixtures** — 14 cases
  that must fire and 7 clean cases that must not. Run it after touching any detector: it
  already caught `conditional-skip` silently matching nothing (it only looked at the `then`
  branch, and `.pos` vs `.getStart()` made the early-return variant a no-op). A detector that
  cannot fire is indistinguishable from a clean suite.
- Two calibration traps, both load-bearing: Testing Library's `getBy*`/`findBy*` **throw**, so
  they are assertions (ignore that and a third of the component suite reads as assertion-free),
  and `expect.arrayContaining(...)` is a matcher **argument**, not an assertion head.
- The auditor counts source-level tests, so its total is lower than vitest's whenever
  `it.each` is used (one source test → N cases). That is the only legitimate difference; any
  other gap means it is blind to a file.
