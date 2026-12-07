/** Caption size: the four steps, their scale, and the narrowing guard. */
import { describe, expect, it } from 'vitest';
import { CAPTION_SCALE, CAPTION_SIZES, isCaptionSize } from './captionSize';

describe('captionSize', () => {
  it('scales S/M/L/XL to 100/125/150/200 percent', () => {
    expect(CAPTION_SIZES.map((size) => CAPTION_SCALE[size] * 100)).toEqual([100, 125, 150, 200]);
  });

  it('narrows only the four names', () => {
    expect(isCaptionSize('xl')).toBe(true);
    expect(isCaptionSize('XL')).toBe(false);
    expect(isCaptionSize(2)).toBe(false);
  });
});
