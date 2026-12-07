import { beforeEach, describe, expect, it } from 'vitest';
import {
  CAPTION_SIZE_KEY,
  DEFAULT_CAPTION_SIZE,
  loadCaptionSize,
  saveCaptionSize,
  stepCaptionSize,
} from '$lib/live/captionPrefs';

beforeEach(() => localStorage.clear());

describe('caption size preference', () => {
  it('defaults to the middle size', () => {
    expect(DEFAULT_CAPTION_SIZE).toBe(2);
    expect(loadCaptionSize()).toBe(2);
  });

  it('remembers the size the viewer chose', () => {
    saveCaptionSize(3);
    expect(loadCaptionSize()).toBe(3);
  });

  it('ignores a stored value outside the three steps', () => {
    localStorage.setItem(CAPTION_SIZE_KEY, '9');
    expect(loadCaptionSize()).toBe(2);
    localStorage.setItem(CAPTION_SIZE_KEY, 'huge');
    expect(loadCaptionSize()).toBe(2);
  });

  it('survives storage that throws', () => {
    const original = Storage.prototype.getItem;
    Storage.prototype.getItem = () => {
      throw new Error('denied');
    };
    try {
      expect(loadCaptionSize()).toBe(2);
    } finally {
      Storage.prototype.getItem = original;
    }
  });

  it('steps within 1..3 and stops at the ends', () => {
    expect(stepCaptionSize(2, 1)).toBe(3);
    expect(stepCaptionSize(3, 1)).toBe(3);
    expect(stepCaptionSize(2, -1)).toBe(1);
    expect(stepCaptionSize(1, -1)).toBe(1);
  });
});
