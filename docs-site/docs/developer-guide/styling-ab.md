---
title: Styling A/B screenshots
description: Compare before and after screenshots and computed styles of a frontend styling change on an isolated stack, with a self-check and a negative control.
---

Part of [Ratchet guards and static checks](./ratchet-guards.md).


`scripts/test/e2e/styling-ab.sh` builds a BEFORE and an AFTER copy of `frontend/` from git refs (or the
working tree), serves each with its own Vite dev server against one shared isolated backend, and
compares screenshots and computed styles for every screen in English and Arabic, light and dark.
It refuses to run unless the named `--fresh` stack has a non-zero port offset and answers
`/health`, so it can never be pointed at the live stack. A tree whose `package-lock.json` differs
from the checkout's gets its own `npm ci`. Usage and exit codes are in the header of the script;
the capture code is `backend/tests/e2e/styling_ab.py`.

## Self-check, negative control and traps

Not a pytest suite: `styling_ab.py` (with `styling_screens.py`, the screen manifest, and the shared
`_visual_capture.py`) compares two frontends screen by screen, and `scripts/test/e2e/styling-ab.sh` is the
one command. It photographs
68 screens x 4 variants (`en-light en-dark ar-light ar-dark`) and diffs **computed styles of every
visible element** as well as pixels, because a 2 px padding change on one button is far below any
pixel tolerance of a full page.

```bash
# 1. The lead starts an ISOLATED stack (never the live one; the script refuses offset 0):
./opentr.sh start dev --fresh styling --port-offset 200 --seed-benchmark --with-mock-llm
#    wait until every seeded file has left "processing"

# 2. Self-check: before == after on one server. Must pass `zero` (this is the noise floor).
scripts/test/e2e/styling-ab.sh --lane noise --base HEAD --selfcheck --stack styling

# 3. Negative control: injects a +1px .btn padding on AFTER. Must FAIL on every screen with a .btn
#    and list padding-left / padding-right; the last line must read "NEGATIVE CONTROL OK".
scripts/test/e2e/styling-ab.sh --lane negctl --base HEAD --negative-control --stack styling

# 4. A real comparison: base git ref vs the working tree (a snapshot, rsync'd), pass rule `zero`.
scripts/test/e2e/styling-ab.sh --lane p0 --base master --after WORKTREE --mode zero --stack styling
#    --after <ref> compares two refs; --screens 'login,settings-*'; --variants en-light,ar-dark
#    --mode intended reports changes (changes.txt) instead of failing; --control a,b must still be zero
```

Output goes to `${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/styling/ab/<lane>/` (override with `STYLING_AB_WORK_ROOT`) (not `/tmp`, which is cleaned mid-session):
`before/ after/ diff/` PNGs named `<screen>__<variant>.png` (the diff is the AFTER image in grey with
differing pixels in magenta), `summary.json`, `changes.txt` (`property: before -> after (N elements;
screens ...)`, the list a lane's commit body quotes) and a console table. Exit 0 pass, 1 differences or
ERROR rows, 2 misuse, 3 precondition unmet. `SKIP` rows (a manifest `skip_reason`, or a section the
seeded admin cannot see) never fail a run but are printed; read them.

How it works: the wrapper builds `frontend/` for each side (`git archive`, or an rsync snapshot for
`WORKTREE`), links the worktree's `node_modules` (refusing if `package-lock.json` differs), copies the
gitignored `static/fonts`, and starts one Vite dev server per side on `5291+N` / `5292+N` (Node 26,
`nice -n 19`) with `VITE_API_PROXY_TARGET` at the ONE shared backend, so data is identical. Captures
are interleaved (A then B per screen). The EXIT trap `kill -TERM`s only the PIDs it started.

Requirements: `settings-*` screens need `data-section={item.id}` on the SettingsModal `.nav-item`
(the translated label cannot be selected in `ar`); without it those screens report ERROR with that
message. `chat` is skipped until a provider is configured.

States the seeded stack cannot show are reached by answering the page's own requests, never by
writing to the stack: `patch:<url regex>|<json>` merges fields into the real GET answer (a file that
is "shared", a speaker with suggestions), and `fixture:<url regex>|<file>` answers every matching
GET with a whole JSON file from `styling_fixtures/` when there is no row to merge into (speaker
clusters, a shared profile, inbox suggestions). Both register a Playwright `page.route`, so follow
them with `reload:page`: the page fetched before the route existed. A fixture file copies its
endpoint's serializer key for key; `test_speaker_fixtures_have_exactly_the_keys_their_serializers_send`
fails when the serializer gains or loses a key.

A screen's last `wait:` target must still be on the page AFTER the screenshot, or the screen is ERROR,
not PASS. A full-page capture lays the page out at its full height, which fires `resize`, and a menu
that closes on resize (SegmentSpeakerDropdown's body portal) was absent from the PNG while its `wait:`
had passed: two menu-less pages compared as "no difference". Give such a screen `full_page=False`.

`settings-*` screens wait for the gallery's own first load (`GALLERY_READY`: GalleryGrid's
`gallery-files-loaded` oracle, or its empty or error state) before opening the modal, so the skeleton
never swaps for cards behind the backdrop mid-capture. In `zero` mode a screen that passes only on a
retry is printed as flaky WITH the reason each discarded attempt failed (`retry_reasons` in
`summary.json`: the error, or the pixel share and which properties moved on which elements).
The reason also names:
- the root of any subtree present on one side only (`subtree body:1>div:1>div:9 (after only)`):
  an element inserted before a same-tag sibling renumbers that sibling's whole subtree, so a
  toast shown on one side once read as "the settings `aside` vanished" when nothing had moved;
- every request Playwright saw fail (`requests failed: GET /api/... net::ERR_...`), because a
  failed fetch puts that panel's error state on one side only.

Each discarded attempt's PNGs and snapshots are kept in `<out>/attempts/` for inspection.
Unit tests for the pure parts:
`backend/tests/unit/tooling/test_styling_ab.py`. The axe surface for the shared-component fixture
(`/a11y-fixtures/ui-kit`, surfaces `ui-kit` and `ui-kit-ar`) is in `test_a11y.py`.
