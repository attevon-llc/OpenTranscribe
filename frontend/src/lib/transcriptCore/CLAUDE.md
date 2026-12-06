# src/lib/transcriptCore — shared transcript pieces (live view and file view)

## Purpose

Pure helpers both transcript surfaces use, so a user who watched a live session recognises the file page
afterwards (plan: `docs/design/v080_live_and_media_ux_plan.md` section 2). No API calls, no stores, no DOM
except where a file says so.

## Key files

- `speakerPalette.ts` — `speakerTone(ordinal)` (1..8, cycling from 9), `speakerVars(ordinal)` (the `--sp-fill`
  / `--sp-mark` / `--sp-text` `var()` references a component sets on its root), `ordinalsByFirstAppearance`.

## Conventions / patterns

- **A speaker's colour comes from its ordinal, never from its name.** Ordinals are 1-based, by order of first
  appearance; key them by a stable id so a rename keeps its colour. The tokens are
  `--speaker-1..8-{fill,mark,text}` in `styles/theme.css`; `contrast-pairs.test.ts` holds all three roles in
  both themes. No colour literal in a component.
- Colour is never the only cue: the badge always carries a text label.
- The old name-hash palette (`lib/utils/speakerColors.ts`) is still used by five callers; it goes when the last
  one moves, so two palettes never stay half-migrated.
