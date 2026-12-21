---
name: docs-screenshots
description: Capture or refresh OpenTranscribe docs-site screenshots and feature GIFs from the live dev stack. Use when the user says "update the screenshots", "the docs images are stale", "capture a screenshot of X", "make a GIF of the upload/view flow", "/docs-screenshots", or when a feature has shipped with no screenshots under docs-site/static/img/screenshots/. Also trigger after UI changes that would make existing screenshots visibly wrong (new tabs, renamed buttons, redesigned panels).
---

# Docs screenshots & GIFs

Repo-owned Playwright capture (`scripts/capture.py`) plus a GIF assembler
(`scripts/capture-gif.sh`). PNGs land in `docs-site/static/img/screenshots/<category>/`. The shot
list, sizes and exact UI states are in `docs/design/v070_docs_site_audit_plan.md` sections 6 and 8.

## Prerequisites

- A running stack. For docs work use a `--fresh` stack seeded from the demo bundle (below), never
  the live NAS data. The default `APP_URL` is `http://localhost:5173` (the dev stack).
- Python from `backend/venv/bin/python` (pins `playwright`; Pillow is there too). Chromium comes
  from `playwright install chromium` if the cache lacks the pinned build.
- `ffmpeg` for GIFs; `gifsicle` is used when installed (optional).
- Credentials come from env, never the command line: `APP_URL`, `E2E_ADMIN_EMAIL`,
  `E2E_ADMIN_PASSWORD` (defaults `admin@example.com` / `password`, dev stacks only).
- Headless by default; `--headed` needs a desktop `DISPLAY`.

## One command

`scripts/dev/docs-screenshots.sh --bundle <demo bundle dir> [--groups none,llm] [--only ids] [--keep-stack] [--dry-run]`
runs everything below in order: `./opentr.sh start dev --fresh docs --port-offset 400 --with-mock-llm`, the
seed, `capture-group.sh` per group, the workflow GIF (`capture-gif.sh` plus its provenance row) and
`./opentr.sh fresh-destroy docs --yes --keep-images` (also after a failure; `--keep-stack` skips it).
Use it for a full refresh; the sections below are the pieces for a single shot or a manual look.
Start with `--dry-run`. The wrapper refuses a project that already exists.

## Seeding a fresh stack (plan section 8)

```bash
./opentr.sh start dev --fresh docs070 --port-offset 400
CTR=$(docker ps -q --filter label=com.docker.compose.project=otfresh-docs070 \
      --filter label=com.docker.compose.service=backend)
B=<path to the demo bundle>   # built per docs-site/docs/operations/public-demo.md, "Building the seed bundle"
docker cp "$B" "$CTR:/tmp/ot-demo-bundle"
docker exec "$CTR" python -m app.scripts.demo_seed validate --bundle /tmp/ot-demo-bundle
docker exec -e DEMO_MODE=false -e DEMO_USER_EMAIL=admin@example.com \
  -e DEMO_USER_PASSWORD=password "$CTR" \
  python -m app.scripts.demo_seed import --bundle /tmp/ot-demo-bundle --if-empty
```

The bundle has transcripts, speakers, collections and 22 chats but **no summaries, tags or
comments**. Point the app at the mock LLM, then gallery bulk **Summarize** only the items shown in shots.
Summary and chat shots come from the seeded demo-bundle transcripts on a capture stack started
with `./opentr.sh start dev --fresh docs --with-mock-llm` (scenario models: `scripts/notes/test-overlays.md`);
`scripts/capture-group.sh llm --seed-bundle B --commit C` runs `setup/mock-llm.sh`, captures the group from `shots.toml`, then undoes the setup (one call per group: none llm watch mic grafana share). Read the published frontend port from
`docker ps` and set `APP_URL` to it; dismiss the first-run wizard before other shots. Create shot
state (trash, hold, comment, renamed speaker), capture, then undo it. Tear down with
`./opentr.sh fresh-destroy docs070 --yes` when done.

## Category directory conventions

Existing categories: `auth`, `gallery`, `upload`, `processing`, `transcript`, `speakers`,
`search`, `settings`, `ai-features`, `info`, `workflow`, `chat`. Filenames are
`NN-kebab-case.png`; check `ls docs-site/static/img/screenshots/<category>/` for the next number.

## Step 1: capture

```bash
PY=backend/venv/bin/python; CAP=.claude/skills/docs-screenshots/scripts/capture.py
# full window, 1280x800 (default), dark (default)
$PY $CAP trash 01-trash-page --path /trash
# element crop of a dialog, 24 px padding, light
$PY $CAP upload 04-add-media-review-step --crop '[role=dialog]' --theme light \
  'click:button:has-text("Add Media")' 'wait:500'
```

- **Viewport:** default 1280x800, scale factor 1. A full window renders at about 0.62 in the
  ~800 px docs column, so use it only when the whole layout is the point.
- **Crop:** panels and dialogs use `--crop <selector>` (element box plus `--padding`, default 24),
  at most ~900 px wide so text stays legible. It clips the page at the element's box
  (`Page.screenshot(clip=)`), so overlapping popovers are included;
  `Locator.screenshot()` has no padding option. The selector's first match is used.
- **Theme:** `--theme dark|light` sets the browser colour scheme and the app's `localStorage`
  theme before first paint. Dark unless the shot list says light.
- **Steps** (after login and `--path`): `goto:/p`, `click:SEL`, `fill:SEL:TEXT`, `press:KEY`,
  `hover:SEL`, `wait:MS`, `wait-for:SEL`, `upload:SEL:FILE` (set a file input; no colon in the path),
  `eval:JS` (run a JavaScript expression, e.g. lift a modal's `max-height` so a tall pane fits, or set a
  value that contains a colon). `fill` splits at the last colon, so text with a colon goes through
  `eval`. `--no-login` for auth screens. `--dry-run` prints the
  plan without launching a browser. `--out-dir` redirects output (scratch checks go in
  `.claude/tmp/`).
- **Size:** PNGs are palette-quantized with Pillow and the colour count steps down until under
  `--max-kb` (default 200). Check the printed size.
- Find selectors with a headed run; prefer roles/text over generated classes.

## Step 2: wire into docs

Add `<Img src="/img/screenshots/<category>/<file>.png" .../>` (the lowercase custom `img` helper
in `getting-started/screenshots.mdx`, not the capitalised Docusaurus component, which recurses)
and run `cd docs-site && npm run build`. A rename updates every reference (`rg` the old name).

## GIFs

```bash
.claude/skills/docs-screenshots/scripts/capture-gif.sh \
  scenes/01-gallery.png:2.0 scenes/02-add-media.png:1.6 scenes/03-notifications.png:1.6
```

One frame per scene with its own delay (`path[:seconds]`, default 2.0), scaled to 960 px wide
(capture scenes at 1280x800, all the same size), output
`docs-site/static/img/opentranscribe-workflow.gif` unless `--out`. `gifsicle -O3` runs when
installed, else the ffmpeg two-pass palette stands alone (a one-graph palette pass silently drops the first scenes). Target under 1.2 MB, hard cap 1.5 MB; if
over, drop scenes or use `--width 800`. ffmpeg's concat demuxer appends a 40 ms duplicate of the
last frame; harmless.

## When re-running for a release

Compare `git log --oneline -1 -- docs-site/static/img/screenshots/<category>/` against the
feature's last UI change before recapturing; only recapture what is stale or missing.

## Docs consulted

Playwright Python: Screenshots (https://playwright.dev/python/docs/screenshots), `Page.screenshot`
`clip` and `Locator.screenshot` (https://playwright.dev/python/docs/api/class-page,
https://playwright.dev/python/docs/api/class-locator), emulation `color_scheme`
(https://playwright.dev/python/docs/emulation). Pillow `Image.quantize`.
