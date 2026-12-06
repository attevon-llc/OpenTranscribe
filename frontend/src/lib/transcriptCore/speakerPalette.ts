/**
 * Speaker colour by ordinal (plan `docs/design/v080_live_and_media_ux_plan.md` section 2.1).
 *
 * A speaker's colour comes from its ORDINAL, the order of first appearance, never from a hash of
 * its name: a rename must not recolour, and two names must not collide on one colour. The eight
 * tones are the `--speaker-1..8-{fill,mark,text}` tokens in `styles/theme.css` (Okabe-Ito,
 * colour-blind safe, light and dark). Speaker 9 and up cycle through them again; the badge's
 * label (a number or a name) is what tells them apart, so colour is never the only cue.
 *
 * Pure: no colour literal appears here or in any component, only `var()` references.
 */

/** How many distinct tones the theme defines. */
export const SPEAKER_TONES = 8;

/** Ordinals are 1-based ("Speaker 1"); anything below 1 or not finite falls back to tone 1. */
export function speakerTone(ordinal: number): number {
  if (!Number.isFinite(ordinal) || ordinal < 1) return 1;
  return ((Math.trunc(ordinal) - 1) % SPEAKER_TONES) + 1;
}

export interface SpeakerVars {
  '--sp-fill': string;
  '--sp-mark': string;
  '--sp-text': string;
}

/** The three role variables a component sets on its root so its own CSS reads `var(--sp-*)`. */
export function speakerVars(ordinal: number): SpeakerVars {
  const tone = speakerTone(ordinal);
  return {
    '--sp-fill': `var(--speaker-${tone}-fill)`,
    '--sp-mark': `var(--speaker-${tone}-mark)`,
    '--sp-text': `var(--speaker-${tone}-text)`,
  };
}

/**
 * Ordinals (1, 2, ...) by order of first appearance among `speakerKeys`, one entry per distinct
 * key. A missing key (a segment with no speaker) takes no number. Key by a stable id, not the
 * display name, so a rename keeps the ordinal. Used until the server's speaker timeline, which
 * is the authority on ordinals, has loaded.
 */
export function ordinalsByFirstAppearance(
  speakerKeys: Iterable<string | null | undefined>
): Map<string, number> {
  const ordinals = new Map<string, number>();
  for (const key of speakerKeys) {
    if (key && !ordinals.has(key)) ordinals.set(key, ordinals.size + 1);
  }
  return ordinals;
}
