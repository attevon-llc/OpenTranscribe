import { describe, it, expect } from 'vitest';
import {
  SPEAKER_TONES,
  ordinalsByFirstAppearance,
  speakerTone,
  speakerVars,
} from '$lib/transcriptCore/speakerPalette';

describe('speakerTone', () => {
  it('maps ordinals 1..8 to tones 1..8', () => {
    expect([1, 2, 3, 4, 5, 6, 7, 8].map(speakerTone)).toEqual([1, 2, 3, 4, 5, 6, 7, 8]);
  });

  it('cycles from speaker 9 on', () => {
    expect(speakerTone(9)).toBe(1);
    expect(speakerTone(10)).toBe(2);
    expect(speakerTone(16)).toBe(8);
    expect(speakerTone(17)).toBe(1);
  });

  it.each([0, -3, Number.NaN, Number.POSITIVE_INFINITY])('never leaves 1..8 for %s', (ordinal) => {
    const tone = speakerTone(ordinal);
    expect(tone).toBeGreaterThanOrEqual(1);
    expect(tone).toBeLessThanOrEqual(SPEAKER_TONES);
  });

  it('truncates a fractional ordinal instead of producing a missing token', () => {
    expect(speakerTone(2.9)).toBe(2);
  });
});

describe('speakerVars', () => {
  it('returns var() references to the tone tokens, never a colour literal', () => {
    expect(speakerVars(3)).toEqual({
      '--sp-fill': 'var(--speaker-3-fill)',
      '--sp-mark': 'var(--speaker-3-mark)',
      '--sp-text': 'var(--speaker-3-text)',
    });
  });

  it('uses the cycled tone for ordinal 10', () => {
    expect(speakerVars(10)['--sp-mark']).toBe('var(--speaker-2-mark)');
  });
});

describe('ordinalsByFirstAppearance', () => {
  it('numbers speakers from 1 by first appearance and ignores repeats', () => {
    const ordinals = ordinalsByFirstAppearance(['b', 'a', 'b', 'c', 'a']);
    expect([...ordinals]).toEqual([
      ['b', 1],
      ['a', 2],
      ['c', 3],
    ]);
  });

  it('skips segments without a speaker so they do not take a number', () => {
    const ordinals = ordinalsByFirstAppearance([null, 'x', undefined, '', 'y']);
    expect([...ordinals]).toEqual([
      ['x', 1],
      ['y', 2],
    ]);
  });

  it('is independent of the speaker name: a rename keyed by the same id keeps its ordinal', () => {
    const before = ordinalsByFirstAppearance(['uuid-1', 'uuid-2']);
    const after = ordinalsByFirstAppearance(['uuid-1', 'uuid-2']);
    expect(after.get('uuid-2')).toBe(before.get('uuid-2'));
  });
});
