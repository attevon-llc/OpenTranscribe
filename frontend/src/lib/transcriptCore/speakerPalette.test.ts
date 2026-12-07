import { describe, it, expect } from 'vitest';
import {
  SPEAKER_TONES,
  ordinalsByFirstAppearance,
  ordinalsForSpeakers,
  segmentSpeakerKey,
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

describe('segmentSpeakerKey', () => {
  it('prefers the speaker uuid, then the wire id, then the label', () => {
    expect(segmentSpeakerKey({ speaker: { uuid: 'u' }, speaker_id: 'i', speaker_label: 'l' })).toBe(
      'u'
    );
    expect(segmentSpeakerKey({ speaker_id: 'i', speaker_label: 'l' })).toBe('i');
    expect(segmentSpeakerKey({ speaker_label: 'l' })).toBe('l');
    expect(segmentSpeakerKey({})).toBeNull();
  });
});

describe('ordinalsForSpeakers', () => {
  const speakers = [{ uuid: 'a' }, { uuid: 'b' }, { uuid: 'c' }];

  it('numbers heard speakers by first appearance, like the transcript badges', () => {
    const ordinals = ordinalsForSpeakers(speakers, [
      { speaker: { uuid: 'c' } },
      { speaker: { uuid: 'a' } },
      { speaker: { uuid: 'c' } },
    ]);
    expect(ordinals.get('c')).toBe(1);
    expect(ordinals.get('a')).toBe(2);
  });

  it('gives a speaker nobody has spoken yet the next number, in list order', () => {
    const ordinals = ordinalsForSpeakers(speakers, [{ speaker: { uuid: 'c' } }]);
    expect([...ordinals]).toEqual([
      ['c', 1],
      ['a', 2],
      ['b', 3],
    ]);
  });

  it('numbers every speaker from the list when no segment is loaded', () => {
    expect([...ordinalsForSpeakers(speakers, [])]).toEqual([
      ['a', 1],
      ['b', 2],
      ['c', 3],
    ]);
  });
});
