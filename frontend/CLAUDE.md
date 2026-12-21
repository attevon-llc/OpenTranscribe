# frontend — OpenTranscribe SvelteKit SPA

Orientation for the web client. Repo-wide rules live in the root `CLAUDE.md`; this file
is frontend-specific. Folder-level `CLAUDE.md` files add detail where you're working.

## Stack

- **SvelteKit 2 + Svelte 5 + TypeScript + Vite 8**, `@sveltejs/adapter-static` → a pure
  **client-side SPA** (`fallback: index.html`, no SSR, no `+page.server.ts`). Data is fetched
  client-side (`onMount`/reactive) from the FastAPI backend.
- **i18n is a requirement of EVERY release.** Any user-facing copy lands in all **12** locales together
  (`src/lib/i18n/locales`: ar de en es fr it ja ko nl pt ru zh; `ar` is RTL, check it renders).
  Never static-import a locale JSON (locales are code-split). `npm run check:i18n` enforces key
  PARITY, not translation. Every trap, hook and test: `src/lib/i18n/CLAUDE.md`.
- Node is pinned to 26 (`.nvmrc`).

## Commands (run in `frontend/`)

`npm run dev` (Vite :5173; prefer `./opentr.sh start dev`), `build`, `check` (svelte-check; types only, a11y
warnings never fail it, #785), `lint` / `lint:fix`, `lint:types` (type-aware, push stage), `lint:css`, `format`,
`test` / `test:coverage` (coverage floors are an enforced ratchet: raise, never lower), `test:audit`.
**Before committing**: lint + svelte-check + build + test green; the hook is `scripts/dev/frontend-check.sh`.

- ⚠️ `npm test` scripts set `NODE_OPTIONS=--no-experimental-webstorage`; it is load-bearing on Node 26. Never
  replace it with a hand-rolled Storage shim, and bare `npx vitest` hits the bug.
- ⚠️ Do not run `stylelint --fix` over `.svelte` files unreviewed; never add `--cache` to `lint:types`.
- ⚠️ Fix a `lint:types` finding by awaiting or `.catch(...)`; `void promise` only when the callee handles its own errors.
- Every flag, cache, ratchet and incident behind these commands, plus the test-audit gate: `scripts/CLAUDE.md`.
- Unit tests may not touch the network (`src/test-setup.ts` guard); vitest runs `jsdom` for every file on purpose.
  Reasons and fixes: `src/test-mocks/CLAUDE.md`.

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

- **dev**: `./opentr.sh start dev` bind-mounts source for HMR; Vite serves the app at :5173.
- **prod**: `frontend/Dockerfile.prod` builds static assets served by **nginx** (`nginx.conf`,
  `nginx-pki.conf`) with CSP/HSTS/security headers. A change touching `app.html`, asset paths,
  `import.meta.env.VITE_*` or CSP must be verified in BOTH. No secrets in the bundle.
- Optional upstreams (docs, flower) go through a variable plus `resolver 127.0.0.11`, or nginx refuses to start
  (`test_nginx_upstreams_exist_in_every_mode.py`).
- **No service worker, deliberately** (an authenticated always-online SPA; Cache Storage survives
  `$lib/session/clearUserState`). `$lib/app/serviceWorkerCleanup` unregisters strays; don't re-add one.
- **Anything in `static/` is unhashed** and nginx caches it for a year. `app.html` busts its two scripts with a `?v=`
  digest (`PUBLIC_*_VERSION`, computed in `vite.config.ts`); a new unhashed asset needs the same.
  `static/fonts/` and `static/ffmpeg/` are gitignored and filled by the `prebuild` scripts
  (`download-fonts.js`, `build-ffmpeg.js`); a clean checkout must still produce a complete image.
  The LGPL-only FFmpeg.wasm core (issue #473) is built by `ffmpeg-wasm-build/build.sh`; `Dockerfile.prod`
  builds the same core in its `ffmpeg-wasm-export` target, so prod images need no CDN.
- **Build identity**: `__APP_VERSION__` / `__BUILD_TIME__` / `__GIT_SHA__` are `define`d in `vite.config.ts`
  (mirrored in `vitest.config.ts`) and read through `$lib/utils/clientBuild`. The About dialog compares them with
  `/api/version` through `$lib/utils/buildIdentity`: commit to commit when both know theirs, else release to
  release, else silent (#1273). `__GIT_SHA__` is set only by the prod image; dev stays `unknown` on purpose.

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
  `index.ts` header lists what an overlay must keep cheap (see `src/build-checks/CLAUDE.md`).

## Gates and rules that moved down

- **Bundle budget** (issues #1131, #1255; root layout node and closure budgets, derived-build allowances,
  no locale JSON or React runtime in the first-load closure): `src/build-checks/CLAUDE.md`. Heavy,
  conditionally shown components load with a dynamic `import()`.
- **Theming and type** (issues #746, #1243), all ⚠️: the dark selector is `:global([data-theme='dark'])`, never
  `:global(.dark)`; no colours on `button:<pseudo-class>` in `form-elements.css`; the app has no purple; nothing is
  weight 700; logical properties and `dir="auto"` for RTL: `src/styles/CLAUDE.md`.
- **Floating panels** (dropdowns, menus, popovers) use `use:anchoredPanel` from `$lib/actions/anchoredPanel`, never
  `position: absolute; top: 100%`; `conventions/floatingPanel.convention.test.ts` enforces it. Usage:
  `src/components/ui/CLAUDE.md`.
- **Verify UI changes in a browser (light and dark)**: type-check is not feature-check.

## Image build rules

`Dockerfile.dev`/`Dockerfile.prod`/`docs-site/Dockerfile.prod`: `npm ci` under an npm cache mount (dev as `USER node`,
uid 1000; prod/docs `/root/.npm`), nginx html owned via `COPY --chown` and never a later `chown -R` layer, no apk build
tools. Guards: `backend/tests/unit/tooling/test_frontend_docker_build_efficiency.py`.
