/**
 * The caption stage's text size (plan section 4): three steps, remembered in this browser, the
 * way Teams and Meet remember theirs. A stored value outside the steps is dropped.
 */

export type CaptionSize = 1 | 2 | 3;

export const CAPTION_SIZE_KEY = 'opentranscribe.live.captionSize';
export const DEFAULT_CAPTION_SIZE: CaptionSize = 2;

const SIZES: readonly CaptionSize[] = [1, 2, 3];

export function loadCaptionSize(): CaptionSize {
  try {
    const stored = Number(localStorage.getItem(CAPTION_SIZE_KEY));
    return SIZES.find((size) => size === stored) ?? DEFAULT_CAPTION_SIZE;
  } catch {
    return DEFAULT_CAPTION_SIZE;
  }
}

export function saveCaptionSize(size: CaptionSize): void {
  try {
    localStorage.setItem(CAPTION_SIZE_KEY, String(size));
  } catch {
    // Storage is blocked or full: the size still applies for this session.
  }
}

/** One step larger (`+1`) or smaller (`-1`), clamped to the three sizes. */
export function stepCaptionSize(size: CaptionSize, direction: 1 | -1): CaptionSize {
  return SIZES.find((s) => s === Math.min(3, Math.max(1, size + direction))) ?? size;
}
