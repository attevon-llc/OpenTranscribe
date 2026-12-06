# src/components/transcriptCore — shared transcript components

## Purpose

Presentational pieces shared by the live view and the file transcript. Logic lives in
`$lib/transcriptCore/`.

## Key files

- `SpeakerBadge.svelte` — the one speaker mark. Props `ordinal`, `label` (already resolved), `state`
  (`generic | confirmed | unconfirmed | pending`), `size` (`sm | md`), `speaking`, `ring`. Colour from the
  ordinal tokens only. `unconfirmed` draws a dotted underline plus the visible `live.identity.unconfirmed`
  text tag (never an icon alone); `pending` shows `live.speaker.identifying` in a neutral tone. The badge has
  no interaction: a host wraps it in a button or menu. Speaking glyph and relabel ring animate, and are a
  static ring under `prefers-reduced-motion: reduce`.
