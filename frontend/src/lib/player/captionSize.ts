/**
 * Caption text size (plan F-i): S, M, L or XL, which is 100%, 125%, 150% or 200% of the size the
 * overlay picks from the player width. Remembered per device (`createStoredChoice`). Low-vision
 * viewers set it once and every file follows.
 */
import { createStoredChoice } from '$lib/utils/storedChoice';

export const CAPTION_SIZES = ['s', 'm', 'l', 'xl'] as const;
export type CaptionSize = (typeof CAPTION_SIZES)[number];

export const CAPTION_SIZE_KEY = 'opentr:captionSize';

/** The multiplier each size applies. */
export const CAPTION_SCALE: Readonly<Record<CaptionSize, number>> = {
  s: 1,
  m: 1.25,
  l: 1.5,
  xl: 2,
};

const choice = createStoredChoice<CaptionSize>(CAPTION_SIZE_KEY, CAPTION_SIZES, 's');

export const captionSize = { subscribe: choice.subscribe };

export const setCaptionSize = choice.set;

/** True for a string that names a size, so an element event's value can be narrowed. */
export function isCaptionSize(value: unknown): value is CaptionSize {
  return CAPTION_SIZES.some((size) => size === value);
}
