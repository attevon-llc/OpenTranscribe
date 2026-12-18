import { describe, it, expect } from 'vitest';
import { estimateAudioSize, calculateCompressionRatio } from './metadataMapper';
import { DEFAULT_EXTRACTION_CONFIG } from '$lib/types/audioExtraction';

describe('estimateAudioSize', () => {
  it('estimates size from duration and bitrate, including the 10% container overhead', () => {
    // 60s @ 32kbps: (32000/8) * 60 * 1.1 = 264000
    expect(estimateAudioSize(60, 32)).toBe(264000);
  });

  it('defaults to DEFAULT_EXTRACTION_CONFIG.bitrate when none is given', () => {
    // G3 follow-up: this default used to be a hardcoded 32 — half the real
    // 64kbps extraction uses — disagreeing with the config it should mirror.
    // No current caller omits the argument, but a future one would have
    // silently reproduced the original G3 bug via this default alone.
    expect(estimateAudioSize(60)).toBe(estimateAudioSize(60, DEFAULT_EXTRACTION_CONFIG.bitrate));
    expect(DEFAULT_EXTRACTION_CONFIG.bitrate).toBe(64);
  });

  it("tracks DEFAULT_EXTRACTION_CONFIG.bitrate as its one source, so it can't drift from it again", () => {
    // Proves the default is DERIVED, not a copied literal that happens to
    // match today: changing the config changes the default in lockstep.
    const original = DEFAULT_EXTRACTION_CONFIG.bitrate;
    try {
      DEFAULT_EXTRACTION_CONFIG.bitrate = 128;
      expect(estimateAudioSize(60)).toBe(estimateAudioSize(60, 128));
    } finally {
      DEFAULT_EXTRACTION_CONFIG.bitrate = original;
    }
  });
});

describe('calculateCompressionRatio', () => {
  it('computes the percentage reduction', () => {
    expect(calculateCompressionRatio(1000, 250)).toBe(75);
  });

  it('returns 0 rather than dividing by zero for an empty original file', () => {
    expect(calculateCompressionRatio(0, 0)).toBe(0);
  });

  it('clamps a negative ratio (compressed larger than original) to 0', () => {
    expect(calculateCompressionRatio(100, 200)).toBe(0);
  });

  it('clamps to 100 at most', () => {
    expect(calculateCompressionRatio(1000, 0)).toBe(100);
  });
});
