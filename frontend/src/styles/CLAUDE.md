# src/styles — global stylesheets

Loaded once by `routes/+layout.svelte`: `theme.css` (tokens, light on `:root`, dark on
`[data-theme='dark']`), `form-elements.css`, `range-slider.css`, plus `animations.css`, `tables.css`,
`search.css`. Tokens and their rules are below (Theming, Type and weight), moved from `frontend/CLAUDE.md`.

## Form fields (`form-elements.css`) — one source of truth

Every text-like `<input>` (text, email, password, search, number, url, tel, date, time, ...),
`<textarea>` and `<select>` is styled here with no class: 8px radius, `--field-border`, `--field-bg`,
0.875rem / 1.25rem text, 0.5rem x 0.75rem padding (38px tall), brand-blue focus ring
(`--field-focus-ring`), `--text-muted` placeholder, 0.6 opacity disabled, `aria-invalid="true"`
error state. `.field-sm` is the compact size for toolbars and dense tables.

- **Scoped, not global.** The rule is `:where(input:not([type=checkbox], [type=radio], [type=range],
[type=file], [type=color], [type=hidden], [type=image], [type=button], [type=submit],
[type=reset]), textarea, select)`. The old bare `input { width: 100% }` stretched checkboxes and sliders;
  do not widen the selector back.
- **Zero specificity on purpose** (`:where()` throughout): a component's deliberate exception still wins with
  one class. The flip side is the rule: a component sets layout (width, flex, margin) and, where it must, size
  (padding, font-size). It does **not** set a field's border, radius, background, shadow or outline —
  `formFields.test.ts` fails on it. A field embedded in a wrapper that draws the box uses `border: none`
  and the wrapper uses `--field-*` tokens.
- **Select is platform-agnostic**: `appearance: none` (both prefixes), one chevron as `--field-chevron`
  (light/dark variants) on the inline-end side, mirrored in RTL by `[dir='rtl']`, `padding-inline-end`
  clearing it, `::-ms-expand` hidden, `option` colours set. `color-scheme: light|dark` on `:root` /
  `[data-theme='dark']` makes the browser's own popup list, date picker, scrollbars and autofill follow the app
  theme (Safari ignores option colours and relies on it). `font-family: inherit` everywhere — never the OS
  control font. A `background` shorthand on a select deletes the chevron; never set one.
- **macOS/Windows differences removed**: `::-webkit-search-*` glyphs hidden (SearchBar draws its own clear
  button), date/time inner value height and padding normalised, native calendar indicator softened, WebKit
  autofill tint overridden.
- A `<select>` cannot show rich options; use `SearchableSelect` where it must (no new component library).

## Sliders (`range-slider.css`)

See `components/ui/CLAUDE.md` (RangeSlider): rounded track, blue fill to the thumb centre, oval white-ringed
thumb, identical for WebKit and Gecko, and `slider-dual` for the gallery duration slider. Thumb rules outside
this file fail `rangeSliderStructure.test.ts`.

## Design tokens and the style-literal guard

Method of record: the styling layer design notes. All tokens live in `theme.css`; component-level
tokens (`--field-*`, `--slider-*`) stay beside their stylesheet and are defined from role tokens, never literals.
Deprecated aliases (plan 3.9) stay defined in `theme.css` for compatibility, but core code uses the canonical name:
the guard's `alias` category fails any `var()` of a name in `DEPRECATED_ALIASES` (`scripts/guards/check_style_literals.py`).

Families: colour roles (light on `:root`, dark on `[data-theme='dark']`; status families `error|warning|success|info`
with `-color`, `-solid`, `-text`, `-bg`, `-border`), `--space-*` (rem, 4px base), `--radius-*` (px), `--font-size-*`,
`--shadow-*` (both themes), `--duration-*`, `--z-*`. Search hits have two roles: a FILL mixed down from
`--highlight-search` / `--highlight-current` (`color-mix(in srgb, var(--highlight-search) N%, transparent)`, N% of the
token's alpha; text sits on it) and a RING (border, box-shadow) in `--highlight-search-ring` / `--highlight-current-ring`,
which reach 3:1 against the surface (SC 1.4.11). Never draw a ring with a fill token or fill with a ring token:
`contrast-pairs.test.ts` reads every mark and ring in `search.css` and SegmentSpeakerDropdown and checks both roles.
An overlay on a picture or avatar uses `--media-scrim` (not `--modal-backdrop`).
A tooltip chip uses `--tooltip-bg` / `--tooltip-text`; code highlighting uses the `--syntax-*` palette (a code palette
is its own role, never a UI colour); a QR code sits on `--qr-surface`, white in both themes on purpose. Scales are theme-independent and are not redeclared in dark
(`token-parity.test.ts`); `contrast-pairs.test.ts` checks AA for every text and control pair.

Rules for a component `<style>`:

1. Role and scale tokens only (`padding: var(--space-2) var(--space-3)`, `border-radius: var(--radius-md)`).
2. Tints are `rgba(var(--<family>-color-rgb), α)`, never numeric channels.
3. No `var(--token, literal)` fallbacks: every token is declared on `:root`, a fallback only hides a typo.
4. Dark mode comes from the token; a `:global([data-theme='dark'])` override needs a one-line reason.
5. Logical properties (`padding-inline-start`, `inset-inline-end`, `text-align: start`); `left: 50%` centring is fine.
6. Existing rules stand: no `.dark`, no colours on `button:<pseudo>` (#746), fields painted only by
   `form-elements.css`, text never `--primary-color`, no purple.
7. Canvas and inline-SVG colours read tokens at runtime via `getComputedStyle(document.documentElement)`.

Guard: `python3 scripts/guards/check_style_literals.py` (baseline `scripts/guards/baselines/style_literals.txt`) counts
colour, fallback, shadow, radius, spacing, font-size, font-weight, z-index, duration and physical-direction literals
per file. Counts may only fall; run with `--tighten` in the same commit that removes literals.
Screenshot A/B for any restyle: `scripts/test/e2e/styling-ab.sh` against a `--fresh` stack (never the live one), and the
`/a11y-fixtures/ui-kit` page shows every shared component in every state.

## Stylelint

`npm run lint:css` (see `frontend/CLAUDE.md`, Commands) lints this folder and every component `<style>`.
Repo conventions it is configured around, each with its reason in `frontend/stylelint.config.mjs`: legacy
`rgba(var(--x-rgb), α)` tints (the `-rgb` tokens are comma lists), `(max-width: …)` media queries, hand-written
`-webkit-` prefixes (dev has no prefixer), six-digit hex as written, BEM `__element` / `--modifier` classes, and
`:global(...)`. Class names a library emits (`.rangeSlider`, `.hljs-built_in`) carry a reasoned
`stylelint-disable`. `no-descending-specificity` debt is baselined per file; fix a file with a `styling-ab.sh` A/B
and `--tighten` the baseline in the same commit.

## Shared blocks (de-duplicated, issue: frontend duplicate-code ratchet)

- `auth.css` — the card/header/form/button/link base of the unauthenticated pages (login, register,
  forgot/reset password, accept invite, verify email); each page imports `$styles/auth.css` and restates
  only what differs. `utilities.css` also holds `.section-toggle` (+ `.section-toggle-heading`), `.text-btn`,
  `.link-btn-inline` (the always-underlined link-button inside a sentence), `.pill-chip`, `.preview-chip`
  (collapsed-section header chips), `.warning-note`, `.copy-button-header`,
  `.cursor-pager` (the keyset pager) and the `.filter-rail` shell.
- `settings-*-panels.css` — rules shared by a family of settings panels, each rooted at the family's class
  (`.ops-panel`, `.provider-panel`, `.auth-panel`, ...); a panel keeps only the declarations that differ.
  `settings-shared.css` holds `settings-*` classes used across families (state row, item list rows,
  panel text and note, the `settings-radio-*` option cards). `sharedPanelRules.test.ts` fails when a panel
  restates a declaration its family sheet already makes for the same selector. Before moving a rule here, check the panel has no other rule of equal
  specificity on the same element: global sheets load first, so the panel's own rules win ties.
- `components/supportAccess/support-access.css` — field label, modal lead and grant table, imported by
  each support-access component that uses them (the `ui/tag-pill.css` pattern).
- `sourceTree.ts` — `walkSource` / `rel` / `SRC` for the style-source tests; do not hand-roll another `walk()`.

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
