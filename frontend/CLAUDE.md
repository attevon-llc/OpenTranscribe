# frontend — OpenTranscribe SvelteKit SPA

Orientation for the web client. Repo-wide rules live in the root `CLAUDE.md`; this file
is frontend-specific. Folder-level `CLAUDE.md` files add detail where you're working.

## Stack

- **SvelteKit 2 + Svelte 5 + TypeScript + Vite 8**, `@sveltejs/adapter-static` → a pure
  **client-side SPA** (`fallback: index.html`, no SSR, no `+page.server.ts`). Data is fetched
  client-side (`onMount`/reactive) from the FastAPI backend.
- i18n via i18next (**12** locales in `src/lib/i18n/locales`: ar de en es fr it ja ko nl pt ru zh
  — `ar` is RTL, driven by `document.documentElement.dir` from `stores/locale.ts`). This said
  11 and called `it` the one language the UI lacked; `it.json` exists and `it` is registered in
  `lib/i18n/languages.ts`, so the count and the caveat were both stale.
  Node pinned to 26 (`.nvmrc`).
  Locales are **code-split, one chunk per language** — `src/lib/i18n/index.ts` globs them
  non-eagerly and `ensureLocaleLoaded()` fetches only the active one. Never static-import a
  locale JSON: that puts all ~6 MB (12 locales) back into the entry chunk. Only the active language is
  loaded (not the `en` fallback), which is safe because `npm run check:i18n` enforces exact
  key parity — keep it green. Plural keys (`_one`/`_other` in `en.json`) are held to each locale's own CLDR
  categories (`ru` needs `_few`/`_many`, `ja`/`ko`/`zh` only `_other`): a missing form falls back to English.
  **A link or badge inside a sentence is ONE translated string with a named placeholder**, rendered
  with `$lib/i18n/slots` (`$t(key, { link: SLOT })` then `splitAtSlot`); never a `*Suffix` key or a
  value that starts with a space, dash or punctuation (`lib/i18n/sourceCopy.test.ts`). Accents are
  part of the word: `lib/i18n/accents.test.ts` fails on es/fr/pt/de words written without them
  (#1222).

## Commands (run in `frontend/`)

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
- `python3 scripts/guards/check_nuia_ratchet.py` — `noUncheckedIndexedAccess` ratchet (`guard-nuia`,
  push stage, about 50 s, shared with `guard-svelte-unused`: both read ONE svelte-check run cached in
  `.cache/svelte-check/` by content hash). `tsconfig.ratchets.json` extends the real tsconfig with the
  flag (plus the two noUnused* flags), so `arr[i]` and record lookups are `T | undefined`; the guard
  counts non-unused-symbol errors per file against `scripts/guards/baselines/nuia.txt`.
  **Production code is at zero**: handle the missing case (early return, destructure with a
  default, `?.`/`??`), never `!` unless an invariant makes it impossible. The baseline holds only
  `*.test.ts`files (927 errors in 199 files); it can only shrink, and once it is empty the flag
moves into`tsconfig.json`and this config goes away.`--tighten` drops fixed entries.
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
  `prettier` pre-commit hook's rev (`backend/tests/unit/test_prettier_hook_version_parity.py`),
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
  `backend/tests/unit/test_node_version_consistency.py`, gated on `.nvmrc` so it lapses if we ever
  drop below 26. If you run bare `npx vitest` on Node 26 you will hit this.
- `npm run test:audit` — finds tests that pass whether the code works or not (below).
- `npm run test:coverage` — the suite with v8 coverage. `coverage.thresholds` in
  `vitest.config.ts` is **enforced, not report-only**: a run below any of the four floors exits
  non-zero, in CI and in `scripts/dev/frontend-check.sh` (the commit-stage hook runs
  `test:coverage`). The floors are a **ratchet** set about 1 point under the measured value, like
  the backend's `fail_under`: raise them (and `FLOOR_TABLE` in
  `backend/tests/unit/test_frontend_coverage_gate.py`) when coverage rises, never lower them to
  make a run pass.
- **Before committing**: lint + svelte-check + build + test must be green (pre-commit enforces
  it via `scripts/dev/frontend-check.sh`: the commit stage runs it with `--check-only`, i.e. everything
  except `vite build`, and the build runs at the push stage).

## Test quality gate — `npm run test:audit`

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

**Vitest environment is `jsdom` for every file, deliberately.** Switching the ~25 pure-logic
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
the permanent control. Module mocks (default `__mocks__`, shared `$testMocks/<family>` stubs): `src/test-mocks/CLAUDE.md`.

## Path aliases (never use `../../`)

`$lib` → `src/lib` · `$components` → `src/components` · `$stores` → `src/stores` · `$styles` → `src/styles` · `$assets` → `src/assets` · `$testMocks` → `src/test-mocks`.

## Architecture rule: thin frontend, fat backend

The frontend renders backend data and captures input. Business logic, aggregation, and
domain formatting belong in the API. The backend already sends pre-formatted display fields
(`formatted_duration`, `display_status`, `resolved_speaker_name`, analytics, …) — render those,
don't recompute. ⚠️ **The former "approved client-side exception" for purely-presentational
transforms on already-downloaded data (TXT/SRT/VTT/CSV export) is retracted — it is the
mechanism of a live security bug, issue #673.** A client-side serializer cannot enforce a
server-side policy: five of the six user-clickable export formats build transcript text in
the browser, so none of them ever consult the server-side `export_locked` admin lock. An
admin can mandate censored exports and every SPA export button still writes the unredacted
original to disk. Transcript export is being moved server-side to close this. Do not add a
second client-side exporter believing this exception still applies.

## dev (Vite) vs prod (nginx) — both must work

- **dev**: `./opentr.sh start dev` bind-mounts source for HMR; the app is served by Vite at :5173.
- **prod**: `frontend/Dockerfile.prod` builds static assets served by **nginx** (`nginx.conf`,
  `nginx-pki.conf`) with CSP/HSTS/security headers. Any change touching `app.html`, asset paths,
  env (`import.meta.env.VITE_*`), or CSP must be verified in BOTH. No secrets in the bundle.
- **Optional upstreams (docs, flower) go through a variable plus `resolver 127.0.0.11`**: nginx resolves a
  literal `proxy_pass` host at startup and refuses to start without it (the no-Flower demo crash-looped;
  dev serves Vite, so only prod builds show it). Enforced by `test_nginx_upstreams_exist_in_every_mode.py`.
- **No service worker, deliberately.** This is an authenticated always-online SPA, so a worker
  buys nothing and risks plenty: a cache-first worker would cache the app shell _and_ same-origin
  `/s3/` media, and Cache Storage is not cleared by `$lib/session/clearUserState`. Chrome dropped
  the service-worker requirement for installability (M108/M112), so the manifest alone keeps the
  PWA installable. `$lib/app/serviceWorkerCleanup` unregisters strays on boot — don't re-add one.
- **Anything in `static/` is unhashed** and nginx caches `*.js`/`*.css`/images for a year. `app.html`
  busts `/theme.js` with a `?v=` content digest (`%sveltekit.env.PUBLIC_THEME_VERSION%`, computed in
  `vite.config.ts`); a new unhashed asset needs the same treatment. `static/fonts/` and
  `static/ffmpeg/` are gitignored and populated by the `prebuild` scripts (`download-fonts.js`,
  `build-ffmpeg.js`) — a clean checkout must still produce a complete image.
  `download-fonts.js` skips a font already on disk with content (no network on repeat builds). `static/ffmpeg/` is
  no longer fetched from a CDN: `build-ffmpeg.js` compiles a minimal, LGPL-2.1+-only FFmpeg.wasm
  core via `ffmpeg-wasm-build/` (issue #473 — the published `@ffmpeg/core` is GPL 2+, not just
  license-ambiguous). `Dockerfile.prod` compiles the same core as its own build stage, so prod
  images ship fully self-contained with no CDN dependency at all.
- **Build identity**: `__APP_VERSION__` / `__BUILD_TIME__` / `__GIT_SHA__` are `define`d in
  `vite.config.ts` (and mirrored in `vitest.config.ts`) and read through `$lib/utils/clientBuild`
  (a `define` constant cannot be stubbed in a test, a module can). The About dialog compares them
  against the backend's `/api/version` (`version`, `git_sha`) with `$lib/utils/buildIdentity`:
  **commit to commit when both sides know theirs, else release to release, else silent**. A
  `dev-<sha>` server version never equals a release semver, so comparing versions alone showed a
  false "app build doesn't match" banner on every dev image (#1273). `__GIT_SHA__` is set ONLY by
  the prod image (`Dockerfile.prod` `ARG`+`ENV GIT_SHA`, fed by `docker-build-push.sh` and
  `opentr.sh build_prod_images`; `check-version-consistency.py` enforces both lines); the Vite dev
  server stays `unknown` on purpose, because dev bind-mounts this code while the backend image's
  baked sha lags it. The same helpers pick the AGPL source link (`/tree/<sha>`, never
  `/releases/tag/vdev-<sha>`; a `-dirty` tree is not "exact").

## Where things live

- `src/components/ui` — shared primitives (see its CLAUDE.md). `src/lib/utils` — pure helpers
  (time formatting lives ONLY in `formatting.ts`). `src/lib/api` — typed API clients.
  `src/stores` — Svelte stores. `src/routes` — pages.
- `src/components/privacy` — the privacy-controls pieces (switch card, typed-`PURGE` dialog, speaker notice;
  see its CLAUDE.md); the panels that use them are in `src/components/settings`. User docs:
  `docs-site/docs/features/privacy-controls.md`.
- `src/components/chat` — RAG chat surface (see its CLAUDE.md). Assistant output renders
  through `renderChatMarkdown`'s dedicated DOMPurify profile, which blocks relative URLs so
  model text can never mint an app-internal link. Never route it through
  `sanitizeHighlightHtml` instead.
  **It is not the only model-authored HTML, though** — `SummaryDisplay.svelte` and
  `TopicsList.svelte` render LLM summaries, key decisions, follow-ups and topics through
  `sanitizeHighlightHtml`, the weaker profile. That is tolerable only because that profile
  allows no `a`/`href`/`src`/`style` at all, so model text cannot mint a link there either;
  `sanitizeHtml.test.ts` pins exactly that. Adding `a` or `href` to
  `HIGHLIGHT_ALLOWED_TAGS`/`_ATTR` would hand the LLM an app-internal link surface — route
  summaries through `renderChatMarkdown` first if you ever need links there.
- `src/lib/cloud` — **managed-edition seam stub** (see its README). The commercial repo replaces
  this directory at image-build time. Core code imports only `$lib/cloud` (+ its `components/`),
  gates every call site with `isCloudEdition` from `$lib/edition`, and must never name the
  edition's vendors — CI's seam-guard greps `frontend/src` (and `backend/app`) for `clerk|stripe`
  and fails the build on a match. Its exports, static importers and the six flat core modules an
  overlay imports (never move them) are pinned by `src/lib/cloud/seamContract.test.ts`; the
  `index.ts` header lists what an overlay must keep cheap (see "Bundle budget gate" below).

## Bundle budget gate (issues #1131, #1255)

**Headroom policy.** The base budgets sit about 10% (node) and 4% (closure) above the measured
stock build, so a normal feature PR or a derived overlay does not turn the gate red. The gate
prints the remaining headroom on every run and marks it `LOW` under 512 B. When a PR drives the
headroom to `LOW`, the fix is to move code out of the root closure with a dynamic `import()`;
only if that is impossible does the PR raise the base, stating the new measurement and keeping
about the same percentage of headroom. A budget is never raised to hide a regression.

`scripts/check-bundle-budget.mjs` runs from `postbuild` after `vite build` and gates the root
layout node (`nodes/0.*.js`, 22 KiB gzip) and its static import closure (143 KiB gzip), because
every page load pays for them, `/login` included. Heavy, conditionally shown components must be
loaded with a dynamic `import()`.

Issue #794 adds checks computed from Vite's build manifest (`.svelte-kit/output/client/.vite/manifest.json`,
`scripts/bundle-manifest.mjs`): **no locale JSON in the first-load static closure** (start and app entries,
root layout and error nodes; no budget, no allowance), an entry-chunk budget (5,000 B gzip), a first-load
closure budget (147 KiB gzip) and a total-JS budget (2791 KiB gzip of the downloadable JS: non-locale chunks plus the largest one locale chunk; values in the script). Measurements and date are in the
`check-bundle-budget.mjs` header. A missing manifest fails the gate. Tests: `src/build-checks/bundleBudget.manifest.test.ts`.
Issue #1327 adds two text checks with no budget: **no React runtime anywhere in `_app/immutable`**
(`Symbol.for("react.`; `@videojs/store` installs `react` for bindings the HTML player never uses)
and **no Video.js code in the first-load closure** (`@videojs/`; the player is route-scoped).
See `src/lib/player/CLAUDE.md`.

- **Headroom is printed for both metrics on every run, pass or fail**, with a `LOW` marker under
  512 B. A failing run still shows the passing metric's margin. Exit codes: `0` pass, `1` over
  budget (or no/ambiguous root node), `2` misconfigured allowance.
- **Derived builds** (those that replace `$lib/cloud`) keep running the stock `npm run build` and
  pass a bounded allowance through build-time environment variables, never by editing or
  skipping the script: `BUNDLE_BUDGET_ALLOWANCE_NODE_BYTES`,
  `BUNDLE_BUDGET_ALLOWANCE_CLOSURE_BYTES` (whole bytes, unset or empty means 0) and
  `BUNDLE_BUDGET_ALLOWANCE_REASON` (one line, 20 to 300 characters, required when either value is
  above 0). The effective budget is base plus allowance, per metric. The caps live in the script
  (3,072 B node, 20,480 B closure), so an allowance cannot disable the gate; raising a cap is a
  core PR. An active allowance is printed with its reason on every run, an unknown
  `BUNDLE_BUDGET_*` variable (a typo) is an error, and an allowance that is no longer needed
  produces a "remove it" warning. Set the values in the derived repo's Dockerfile build stage next
  to the overlay, sized as measured size minus base rounded up to 512 B. Do not name them
  `VITE_*`: Vite would inline the reason into the client bundle.
- **Why lazy loading alone is not enough:** `Navbar.svelte` imports `$lib/cloud` statically, so
  the seam module's own static import graph is in the root closure however lazily other files
  import it. An `export ... from './heavyModule'` in the overlay's `index.ts` defeats every
  dynamic import in core.
- The gate measures the community build, where `isCloudEdition` branches are dead-code
  eliminated; a derived build also pays for core's own edition-gated code and its eager
  `lib/cloud/locales/*.json` packs. Size an allowance from a measurement of the derived build.
- Tests: `src/build-checks/bundleBudget.test.ts` (helpers, layout lazy-import contract) and
  `src/build-checks/bundleBudget.allowance.test.ts` (allowance rules, headroom output, exit codes).

## Theming — two rules that have both already shipped a bug (issue #746)

Tokens live in `src/styles/theme.css`; the light values are on `:root`, the dark ones on
`[data-theme='dark']`. `src/stores/app/theme.js` sets **`data-theme` on `<html>`** and
`theme-<light|dark>` on `<body>`.

- **The dark-mode selector is `:global([data-theme='dark'])`, never `:global(.dark)`.** No
  element in this app is ever given the class `dark`, so 34 components had written their entire
  dark-mode override against a selector that could not match: the light value stayed applied in
  dark mode and nothing failed. `src/styles/theme-parity.test.ts` now fails on any new one.
- **Token families and consumption rules** (space, radius, type, elevation, motion, status roles; no
  literals, no `var(--x, literal)` fallbacks, logical properties) are in `src/styles/CLAUDE.md`. The
  `guard-style-literals` ratchet (`scripts/guards/check_style_literals.py`) blocks new literals; run
  `--tighten` when a count falls. Before/after screenshots: `scripts/test/e2e/styling-ab.sh` (fresh stack only).

- **A global element rule can out-specify a component's scoped rule, so don't set colours on
  `button:<pseudo-class>` in `src/styles/form-elements.css`.** Svelte compiles `.foo { … }` to
  `.foo.svelte-HASH` — specificity (0,2,0) — which `button:focus:not(:disabled)` (0,2,1) beats.
  That is exactly how #746 happened: the global focus rule repainted `background-color`, browsers
  put `:focus` on a button on mouse-down, and every icon button styled
  `.foo { background: <solid>; color: white }` turned into a white glyph on a near-transparent
  background — invisible in light mode — as soon as it was clicked. Focus feedback is an
  `outline` on `:focus-visible` now; keep it that way.

Hand-rolled icon buttons are where this recurs, because they are copied rather than reused.
Prefer the `ui/` primitives (`SearchBar`'s clear/next controls, `CopyButton`, `Chip`,
`BaseModal`'s header close) over re-declaring the pattern.

- **The app has no purple.** `a:visited` used to set `--link-visited` (indigo), which also repainted
  every visited `.btn`-style anchor (the `:visited` selector out-specifies `.btn`); the rule and token are
  gone, visited links keep the link blue. `src/styles/noPurple.test.ts` fails on any violet-to-magenta
  hex/rgb/hsl literal or purple colour keyword in `.svelte`/`.css`/`.ts`, and on a `:visited` rule that sets
  a colour. Use `--primary-color-rgb` / `--primary-on-surface` for tints, never an indigo literal. Allowlisted
  with reasons: the speaker palette (data) and the CUI classification banner colour (regulatory).

## Type and weight rules (issue #1243)

The scale, weights, line heights and prose measure are tokens in `src/styles/theme.css`
(`--font-size-2xs … --font-size-2xl`, `--font-weight-regular|medium|semibold`,
`--line-height-tight|snug|body`, `--measure-prose`). New and edited CSS uses them; don't add
another literal size (the tree had ~60 distinct ones).

- **Body text is regular (400).** 500 is for labels, chips, meta and result titles; 600 is
  for headings and true emphasis (`strong`, `th`). **Nothing is 700** — `theme.css` maps
  `strong`/`b`/`th`/`h1-h6` to semibold, since the browser default (700) is Poppins Bold.
- **`app.html`'s `@font-face` weights must point at the file downloaded for that weight**
  (`scripts/download-fonts.js`). Weight 600 used to load `Poppins-Bold.woff2`, so every
  "semibold" in the app rendered bold; `src/styles/typography.test.ts` pins the mapping.
- Reading text (chat answers and messages) is `--font-size-body` (15px) at
  `--line-height-body` (1.6), capped at `--measure-prose` (72ch). Snippets and dense lists
  are `--font-size-md`; metadata `--font-size-sm`/`xs`, in `--text-secondary`.
- Chat: the user's turn is the tinted bubble, the assistant's answer is plain text with no
  surface. Assistant markdown styling lives ONLY in `chat/ChatMarkdown.svelte`.
- Legal documents (terms, privacy, operator acknowledgment) are typeset ONLY by
  `legal/LegalProse.svelte`: hanging-indent list numbers, `1.` / `(a)` / `(i)` nesting, heading
  rhythm, scrollable tables. `app.html`'s `* { margin: 0; padding: 0 }` reset means rendered
  markdown has no list gutter or paragraph spacing unless a component restores them.
- Search results follow search-engine hierarchy: title (`--font-size-lg`, medium, link colour
  `--primary-on-surface`), then muted meta, then the snippet with a `--highlight-bg` mark. A
  bare `<mark>` anywhere gets that highlight from `theme.css`.
- Link-coloured TEXT uses `--primary-on-surface`, never `--primary-color`: the button blue is
  2.9:1 on the dark card.
- **RTL**: use logical properties (`padding-inline-start`, `border-inline-start`,
  `text-align: start`, `inset-inline-end`), and give user/model-authored text `dir="auto"` so
  an English answer in the `ar` UI keeps its own direction. Code blocks are always LTR.
  `typography.test.ts` fails on physical left/right properties in the chat prose and search
  result components.
- Empty states: `ui/EmptyState` owns the icon -> title -> description -> action rhythm
  (`--empty-state-gap`, `--empty-state-action-gap`); pass actions in its default slot and
  never add your own margin to them. Buttons need the base `.btn` class as well as
  `.btn-secondary`/`.btn-primary`, which carry colour only, no padding.

## Floating panels flip and clamp: use the `anchoredPanel` action

Any dropdown, menu, popover or suggestion panel is placed with `use:anchoredPanel` from
`$lib/actions/anchoredPanel` — never `position: absolute; top: 100%`. It portals the panel to `<body>`
(`position: fixed`, so no scrolling sidebar/modal body clips it and no transformed ancestor re-roots it),
opens below, flips above when there is no room below, caps `max-height` so the panel scrolls internally,
and clamps to the viewport in LTR and RTL. `conventions/floatingPanel.convention.test.ts` fails on a
component that skips it; exceptions need a written reason in its `ALLOWED` map. Usage and the click-outside
caveat: `src/components/ui/CLAUDE.md`.

## Verify UI changes in a browser (light + dark) — type-check ≠ feature-check.

## i18n (every release)

- **i18n is a requirement of EVERY release, not a task in one of them.** Any change that adds or
  edits user-facing copy must land the string in all **12** locales
  (`frontend/src/lib/i18n/locales`: ar de en es fr it ja ko nl pt ru zh), and `ar` is RTL — check
  it renders, don't assume. Two traps:

  - **`npm run check:i18n` also fails on a key in `en.json` that nothing in `src/` references**
    (`scripts/check-i18n-unused.mjs`). It understands full-key literals, template-literal families
    (`chat.trace.stage.${stage}`); settings-search namespaces get no exemption, so a key there that no
    component renders fails too (it would be a search hit for text no page shows). Anything else built at runtime
    needs a prefix and a reason in `scripts/i18n-dynamic-prefixes.json`. Delete a dead key from all
    12 locales rather than allowlisting it. Test files do not count as a reference.
  - **Untranslated copy is caught by vitest, not `check:i18n`.** `lib/i18n/untranslated.test.ts`
    fails when a locale repeats English: any Latin word in the non-Latin locales (ar ru ja ko zh),
    prose-length strings in the Latin ones. Brands and protocol terms go in
    `SAME_IN_EVERY_LANGUAGE` (`untranslatedCheck.ts`) with a reason.
  - **`npm run check:i18n` enforces key PARITY, not translation.** A key copied into all 12 files
    with English text passes the gate and ships untranslated. Parity is the floor, not the goal.
  - **It runs in three places.** (1) CI runs it explicitly (`.github/workflows/pre-commit.yml`,
    step "Check i18n key parity"). (2) `scripts/dev/frontend-check.sh` calls it, and that script is
    the `frontend-check` pre-commit hook, so a commit touching frontend code runs it. (3) That
    hook's `types_or` has no `json` (locale files are tagged `json` by `identify`), so a commit
    touching ONLY locale JSON used to fire nothing and fail only in CI; the `i18n-parity` hook
    (commit stage, `files: ^frontend/src/lib/i18n/locales/`, `types: [json]`) now covers exactly
    that case. `backend/tests/unit/test_precommit_i18n_locale_hook.py` pins both filters.

  This bites hardest on releases that touch a lot of copy at once, and on any long-lived branch:
  every locale file is a shared edit surface, so a branch that sits unmerged collects conflicts in
  all 12 at the same time.

## Image build rules (v0.7.0 build-efficiency)

`Dockerfile.dev`/`Dockerfile.prod`/`docs-site/Dockerfile.prod`: `npm ci` runs under an npm cache mount
(dev: `/home/node/.npm` uid 1000 because dev installs as `USER node`, then returns to `USER root` for
the entrypoint, so the image's `node_modules` is already uid 1000 and a fresh volume needs no
`chown -R`; prod/docs: `/root/.npm`). nginx html is owned via `COPY --chown`, never a later
`chown -R` layer. No apk build tools (python3/make/g++/git): the lockfile has no install script that
needs them on Linux. Guards: `backend/tests/unit/test_frontend_docker_build_efficiency.py`.
