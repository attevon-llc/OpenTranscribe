# src/lib/transcriptCore — shared transcript pieces (live view and file view)

## Purpose

Pure helpers both transcript surfaces use, so a user who watched a live session recognises the file page
afterwards (plan: `docs/design/v080_live_and_media_ux_plan.md` section 2). No API calls, no stores, no DOM
except where a file says so.

## Key files

- `speakerPalette.ts` — `speakerTone(ordinal)` (1..8, cycling from 9), `speakerVars(ordinal)` (the `--sp-fill`
  / `--sp-mark` / `--sp-text` `var()` references a component sets on its root), `ordinalsByFirstAppearance`, `ordinalsForSpeakers` (heard speakers by first appearance, the rest after them
  in list order) and `segmentSpeakerKey`.
- `wordIndex.ts` — `buildWordIndex(text, words)` (typed arrays; `null` on any malformed, overlapping or
  out-of-order offset, so the caller falls back to segment-level highlight), `wordAt(index, t)` and
  `wordAtOffset(index, charOffset)` (binary search, -1 for none). Words are `[start_s, end_s, char_start,
char_end, score?]` with the end exclusive; `scores` holds the confidence (1 when none was stored).
- `wordHighlight.ts` — the CSS Custom Highlight API (`CSS.highlights`) as `createWordHighlighter(name)`:
  a `Range` over the existing text, no span per word (`createRangesHighlighter(name)` is the many-range
  sibling for marks that stay, such as the uncertain-word underline). A no-op without the API (`supported: false`).
  Imports `styles/word-highlight.css` (`::highlight(ot-active-word)`, `--highlight-word-bg`), so only the
  routes that highlight words load it. `rangeForOffsets(root, c0, c1)` counts across text nodes, so a
  search `<mark>` inside the segment does not matter.
- `wordPick.ts` — click to seek: `caretPositionFromPoint` (fallback `caretRangeFromPoint`) to a segment
  text offset to a word. A non-collapsed selection never seeks. Words are not tab stops.
- `followScroll.ts` — `createFollowScroll({container, mode})` for "jump to live" (`live`: bottom, within 48 px
  counts as following, `newCount` of lines added while detached) and "resume auto-scroll" (`playback`: the
  active segment one third down the viewport). Only a user action detaches (wheel, touch, scroll keys,
  scrollbar drag, then the scroll it causes); the controller's own scrolling is ignored. `resume()` for the
  pill and for a click on a word or segment, `pause()` for the Pause scrolling button (WCAG 2.2.2). Playback
  scrolling is instant under `prefers-reduced-motion`.
- `announcer.ts` — `createAnnouncer({minGapMs, categoryGapMs?})`: one visually hidden polite `role=status`
  region plus a separate `role=alert` region. The first message goes out at once, then no two closer than
  `minGapMs` (a category may have a longer gap, e.g. 5000 for status); same-category messages replace each
  other, categories ready together are spoken as one. `alert()` is only for an error ending the session.
  Whether to announce at all (partials never, committed lines opt-in) is the view's policy.

## Conventions / patterns

- **A speaker's colour comes from its ordinal, never from its name.** Ordinals are 1-based, by order of first
  appearance; key them by a stable id so a rename keeps its colour. The tokens are
  `--speaker-1..8-{fill,mark,text}` in `styles/theme.css`; `contrast-pairs.test.ts` holds all three roles in
  both themes. No colour literal in a component.
- Colour is never the only cue: the badge always carries a text label.
- This is the only speaker palette: the old name-hash one (`lib/utils/speakerColors.ts`) is gone. Any
  list of speakers (the editor, merge, the analytics, the speaker menu) takes its tones from
  `ordinalsForSpeakers(speakers, segments)`, so a speaker has the same colour everywhere.
