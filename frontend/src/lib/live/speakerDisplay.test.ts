import { describe, expect, it } from 'vitest';
import type { SpeakerChip, Turn } from '$lib/live/transcriptModel';
import { emptyTranscript } from '$lib/live/transcriptModel';
import { describeSpeaker, speakingNow, talkTimes } from '$lib/live/speakerDisplay';

const names = new Map([['p-1', 'Ada Lovelace']]);
const chip = (over: Partial<SpeakerChip>): SpeakerChip => ({
  speaker: 1,
  firstHeard: 0,
  identity: null,
  suggestion: null,
  ...over,
});

describe('describeSpeaker', () => {
  it('is generic with no identity', () => {
    expect(describeSpeaker(chip({}), names, 'Speaker 1')).toEqual({
      label: 'Speaker 1',
      state: 'generic',
    });
  });

  it('shows an engine identity as an unconfirmed name', () => {
    const c = chip({ identity: { profileUuid: 'p-1', confidence: 0.9, confirmed: false } });
    expect(describeSpeaker(c, names, 'Speaker 1')).toEqual({
      label: 'Ada Lovelace',
      state: 'unconfirmed',
    });
  });

  it('shows a user-confirmed identity as confirmed', () => {
    const c = chip({ identity: { profileUuid: 'p-1', confidence: 0.9, confirmed: true } });
    expect(describeSpeaker(c, names, 'Speaker 1').state).toBe('confirmed');
  });

  it('never puts a suggestion in the label', () => {
    const c = chip({
      suggestion: { profileUuid: 'p-1', confidence: 0.99, band: 'high', margin: 0.3, evidenceS: 9 },
    });
    expect(describeSpeaker(c, names, 'Speaker 1')).toEqual({
      label: 'Speaker 1',
      state: 'generic',
    });
  });

  it('stays generic when the name cannot be resolved', () => {
    const c = chip({ identity: { profileUuid: 'unknown', confidence: 0.9, confirmed: false } });
    expect(describeSpeaker(c, names, 'Speaker 1').state).toBe('generic');
  });
});

describe('talkTimes and speakingNow', () => {
  const turns: Turn[] = [
    { start: 0, end: 4, speaker: 1, provisional: false },
    { start: 4, end: 5, speaker: 2, provisional: false },
    { start: 5, end: 7, speaker: 1, provisional: false },
  ];

  it('sums turn durations per speaker', () => {
    expect([...talkTimes(turns)]).toEqual([
      [1, 6],
      [2, 1],
    ]);
  });

  it('marks the speaker of the latest turn while it is recent, then nobody', () => {
    const state = { ...emptyTranscript(), turns };
    expect(speakingNow(state, 7.5)).toBe(1);
    expect(speakingNow(state, 9)).toBeNull();
    expect(speakingNow(emptyTranscript(), 1)).toBeNull();
  });
});
