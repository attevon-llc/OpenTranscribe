# src/lib/player — the media-player seam (issue #1327)

## Purpose

The app's only route to a media-player library (Video.js 10; Plyr was removed in #1327, see
the player replacement design notes). Everything that plays media talks to the
library-neutral `PlayerHandle` here, so a library swap changes the adapter, not the app.

## Key files

- `types.ts` — `PlayerHandle` (play, pause, seek, playback rate, captions on/off, `media`),
  `OwnedPlayer` (adds `destroy`, for the host that built it) and `PlayerOptions`
  (`variant: 'full' | 'mini'`, `audio`, `onReady`). Library-neutral on purpose: no library names.
- `mediaEvents.ts` — `listenToMedia(media, handlers)` (returns one remover) and
  `mediaDuration(media)` (NaN/Infinity read as 0).
- `hlsSource.ts` — `attachHls(media, url, {startPosition, onFatal})`: the ONLY importer of hls.js (pinned `1.7.4`),
  lazy (`await import('hls.js/light')`, its own chunk: the `light` build, 374 KB min against 597 KB, leaves out alternate audio,
  subtitles, DRM and interstitials, none of which the engine's one-rendition fMP4 playlists use; its types are `hlsLight.d.ts`). `Hls.isSupported()` plays with hls.js, else a browser that plays the
  playlist itself gets `media.src` (iPhone Safari without MSE), else `unsupported`. One `recoverMediaError()` per
  attachment; any other fatal goes to `onFatal` as a `HlsFatalKind` (`hlsErrors.ts`: 503 = `busy`, other network =
  `network`, media = `media`). A **non-fatal** 404 (`sessionGone`) ends the attachment at once as `network`: with one
  variant hls.js retries even a 4xx fragment for ~31 s (`fragLoadPolicy`, its `noAlternate` path) before going fatal. API: github.com/video-dev/hls.js/blob/v1.7.4/docs/API.md.
- `hlsPlayback.ts` — one player's HLS lifecycle (`createHlsPlayback`): attach at a position, re-attach on a new URL or
  element, a fatal failure becomes a transport state or a `reopen(reason)` request, at most once until `progressed()`.
- `hlsRelease.ts` — `releaseHlsSession(playlistUrl)`: `POST <session>/release` as a `sendBeacon` (keepalive `fetch` when the
  browser will not queue it), fire and forget, no `Authorization` (the path token is the credential). `hlsPlayback` calls it
  when the player stops, when a different URL replaces the session, and on `pagehide` (not `visibilitychange`: a hidden tab
  may still play audio). Without it a viewer who left held an engine slot for `playback.session_idle_s`.
- `transport.ts` — `TransportState` (`ready`/`preparing`/`busy`/`unavailable`), the name set shared with the UX plan's
  `playerStatus.ts`; `outcomeOfFatal`, `createReopenGuard`, `directPlayFailed` (a direct original that will not decode
  asks for a `media_error` session once per file view).
- `capabilities.ts` — `cannotPlay(mime)`: `canPlayType('')` is the only definite no, so the browser check can only demote
  direct play to a session, never promote.
- `fakePlayer.ts` — test-only `createFakePlayer` + `fakePlayers`; host tests mock the adapter
  (`$lib/player/videojsPlayer`) with it instead of mocking
  the library.

## Conventions / patterns

- **Events are native.** Hosts listen on their own `<video>`/`<audio>` element
  (`timeupdate`, `play`, `pause`, `playing`, `seeking`, `seeked`, `ended`, `error`) through
  `listenToMedia`, never through the library's event API. Every candidate library keeps those.
- **Hosts:** `components/player/VideoPlayer.svelte` (variant `full`, on Video.js through
  `createVideojsPlayer` inside `components/player/MediaPlayer`) and
  `components/player/MiniPlayer.svelte` (variant `mini`, the floating preview). See
  `components/player/CLAUDE.md`. `FloatingPreviewPlayer.getPlayer()` hands the search and
  speakers pages a `PlayerHandle`; they only call `play()`/`pause()`.
- `seek()` is pre-metadata safe: before the library knows the duration it assigns
  `media.currentTime` directly, which the browser keeps as the start position.
- **Guard:** `playerSeam.guard.test.ts` fails on a `plyr` import (static, dynamic, `vi.mock`, CSS
  `@import`) anywhere, so it cannot creep back in, and on a successor-library import
  (`@videojs/*` and friends) outside `lib/player/` and `components/player/`.
- Real playback is proven in a browser by `backend/tests/e2e/test_media_playback.py` (page object
  `backend/tests/e2e/media_player.py`); jsdom cannot play media.

## Video.js 10 rules

- **Only `components/player/*` and this folder import `@videojs/*`.** Everything else takes a
  `PlayerHandle`.
- **Import Video.js from `@videojs/html` entry points only.** `@videojs/store` depends on `react`
  for its React bindings, so `react` and `react-compiler-runtime` sit in `node_modules` and the
  licence inventory. They must never reach the client: `scripts/check-bundle-budget.mjs` fails
  the build on any `Symbol.for("react.` in `_app/immutable`, and on any Video.js code
  (`@videojs/`) in the first-load closure, since the player is route-scoped.
- The dependency is pinned exactly (`10.3.0`, no caret). Re-read the "Not supported" list in
  the Plyr-to-Video.js migration guide (`node_modules/@videojs/html/docs/guides/migrate-from-plyr.md`) on
  every bump; the preferences, captions-on and `L` loop gaps it lists are closed below.
- In 10.3.0 `VideoPlayerElement['store']` is typed `any` (its `.d.ts` references a type the
  package does not export, hidden by `skipLibCheck`). Derive store types through
  `createPlayer` as `videojsHandle.test.ts` does, or a type check passes vacuously.

## Video.js 10 modules

| File               | Purpose                                                                                                                                                                                                                                                                                                                                                                                                                   |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `types.ts`         | `PlayerHandle`                                                                                                                                                                                                                                                                                                                                                                                                            |
| `videojsStore.ts`  | `VideojsStore`, the store slice these modules use (type-checked against the real video and audio stores), plus `captionTracks`/`captionsShowing`                                                                                                                                                                                                                                                                          |
| `videojsHandle.ts` | `createVideojsHandle(media, store)`: store actions once attached, the element before that. `seek` always writes the element at once (#647, `$lib/utils/mediaReady`)                                                                                                                                                                                                                                                       |
| `prefs.ts`         | Remembered volume, mute, rate and captions in `localStorage['opentr:playerPrefs']`; carries a viewer's old `localStorage['plyr']` choices over once. `bindPlayerPrefs(store, media)` restores on attach and on each new caption track list, then saves changes. Captions default ON                                                                                                                                       |
| `i18n.ts`          | `PLAYER_LOCALE_PACKS` (one lazy `/register` chunk per app locale; English is built in) and `bindPlayerLocale($locale)`. `<media-i18n>` follows `<html lang>`/`dir`, which `$stores/locale` already sets                                                                                                                                                                                                                   |
| `hotkeys.ts`       | `PLAYER_HOTKEYS` for `<media-hotkey>` (page-wide on file detail, container-scoped on the mini player) and `attachLoopHotkey` for `L`, which Video.js has no action for. `j`/`l` are not bound to seek (owner question Q2). `playerHotkeys(scope, singleKey)` leaves the character keys out when the viewer turned single-key shortcuts off (WCAG 2.1.4, `shortcutPrefs.ts`); `attachShortcutsHotkey` opens the `?` dialog |
| `videojsPlayer.ts` | `createVideojsPlayer(media, options)`: the `OwnedPlayer` for a media element inside `<video-player>`/`<audio-player>` . Binds prefs and the `L` key (document for `full`, the container for `mini`), calls `onReady` once the store attaches, and `destroy` releases both. The elements tear themselves down when removed                                                                                                 |
| `fullWindow.ts`    | The mini player's full-window fallback where the element Fullscreen API is missing (iPhone): `supportsElementFullscreen()` and `attachFullWindowKeys` (`F` in the player, Escape anywhere). Video.js has no such mode (`migrate-from-plyr.md`)                                                                                                                                                                            |
| `fakeVideojs.ts`   | Test-only fake store and media element. jsdom does upgrade the real custom elements and runs their store, so labels, translations, the status region and hotkeys are unit-testable (`components/player/MiniPlayer.controls.test.ts`); playback, layout and the Popover top layer are not, and Playwright proves those                                                                                                     |

Values the prefs binding saves are read from the media element, not store state: the store
learns of a rate or caption-mode change from a media event a task later, so reading it right
after a restore would save the old value over the one just restored.

## Single-key shortcuts (WCAG 2.1.4)

`shortcutPrefs.ts` holds the on/off store (`localStorage['opentr:singleKeyShortcuts']`, default on). It
removes the page-wide **character** keys only: `k m f c i < > 0-9`, `L` and `?`
(`isCharacterKeyPattern`). Space and the arrow keys are not character keys and stay. The mini player's
container-scoped keys act only while it has focus, which the criterion exempts, so they ignore the
switch. The switch lives in the shortcuts dialog (`components/fileDetail/ShortcutsDialog.svelte`, rows
from `shortcutList.ts`, generated from `PLAYER_HOTKEYS`); a key added to the table appears there on its own.
