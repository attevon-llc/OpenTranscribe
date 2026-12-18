import { describe, expect, it } from 'vitest';
import type { ServerFrame } from '$lib/live/generated/protocol';
import {
  confirmIdentity,
  dismissSuggestion,
  emptyTranscript,
  reduceTranscript,
  type TranscriptState,
} from '$lib/live/transcriptModel';
import { transcriptLines } from '$testMocks/transcriptLines';
import { OTHER_PROFILE, PROFILE, frame, ready, word } from '$testMocks/liveFrames';

function run(frames: ServerFrame[], from: TranscriptState = emptyTranscript()): TranscriptState {
  return frames.reduce(reduceTranscript, from);
}

describe('speaker chips: relabel', () => {
  it('relabel renames the chip, the turns and the words everywhere', () => {
    const state = run([
      frame<'speaker'>({ type: 'speaker', speaker: 3, first_heard: 0 }),
      frame<'turn'>({ type: 'turn', start: 0, end: 2, speaker: 3, provisional: false }),
      frame<'final'>({
        type: 'final',
        utt: 1,
        idx: 0,
        words: [word('x', 0.5, 0.9)],
        speaker: 3,
        eou: true,
      }),
      frame<'speaker_relabel'>({
        type: 'speaker_relabel',
        from: 3,
        to: 1,
        reason: 'consolidation',
      }),
    ]);
    expect(Object.keys(state.speakers)).toEqual(['1']);
    expect(transcriptLines(state)[0]?.speaker).toBe(1);
    expect(state.turns.map((t) => t.speaker)).toEqual([1]);
  });

  it('relabel into an existing speaker keeps one chip and the earliest first_heard', () => {
    const state = run([
      frame<'speaker'>({ type: 'speaker', speaker: 1, first_heard: 4 }),
      frame<'speaker'>({ type: 'speaker', speaker: 2, first_heard: 1 }),
      frame<'speaker_relabel'>({ type: 'speaker_relabel', from: 2, to: 1, reason: 'merge' }),
    ]);
    expect(Object.keys(state.speakers)).toEqual(['1']);
    expect(state.speakers[1]?.firstHeard).toBe(1);
  });
});

describe('speaker chips: what a name may show', () => {
  it('shows a HIGH-band identity as an unconfirmed name when identity_display allows it', () => {
    const state = run([
      ready('name_unconfirmed'),
      frame<'speaker'>({ type: 'speaker', speaker: 1, first_heard: 0 }),
      frame<'speaker_identity'>({
        type: 'speaker_identity',
        speaker: 1,
        profile_uuid: PROFILE,
        confidence: 0.93,
        unconfirmed: true,
      }),
    ]);
    expect(state.speakers[1]?.identity).toEqual({
      profileUuid: PROFILE,
      confidence: 0.93,
      confirmed: false,
    });
  });

  it('never renders a name under suggestion_only, even for a HIGH-band suggestion', () => {
    const state = run([
      ready('suggestion_only'),
      frame<'speaker'>({ type: 'speaker', speaker: 1, first_heard: 0 }),
      frame<'speaker_suggestion'>({
        type: 'speaker_suggestion',
        speaker: 1,
        profile_uuid: PROFILE,
        confidence: 0.97,
        band: 'high',
        margin: 0.2,
        evidence_s: 8,
      }),
      // A misbehaving engine that still sends an identity must not produce a name either.
      frame<'speaker_identity'>({
        type: 'speaker_identity',
        speaker: 1,
        profile_uuid: OTHER_PROFILE,
        confidence: 0.99,
        unconfirmed: true,
      }),
    ]);
    expect(state.speakers[1]?.identity).toBeNull();
    expect(state.speakers[1]?.suggestion?.band).toBe('high');
  });
});

describe('speaker chips: withdrawal and user choices', () => {
  it('a withdrawn identity or suggestion disappears', () => {
    const state = run([
      ready(),
      frame<'speaker'>({ type: 'speaker', speaker: 1, first_heard: 0 }),
      frame<'speaker_identity'>({
        type: 'speaker_identity',
        speaker: 1,
        profile_uuid: PROFILE,
        confidence: 0.9,
        unconfirmed: true,
      }),
      frame<'speaker_identity_withdrawn'>({
        type: 'speaker_identity_withdrawn',
        speaker: 1,
        profile_uuid: PROFILE,
        reason: 'hysteresis',
      }),
      frame<'speaker_suggestion'>({
        type: 'speaker_suggestion',
        speaker: 1,
        profile_uuid: OTHER_PROFILE,
        confidence: 0.7,
        band: 'medium',
        margin: 0.1,
        evidence_s: 5,
      }),
      frame<'speaker_identity_withdrawn'>({
        type: 'speaker_identity_withdrawn',
        speaker: 1,
        profile_uuid: OTHER_PROFILE,
        reason: 'index_stale',
      }),
    ]);
    expect(state.speakers[1]?.identity).toBeNull();
    expect(state.speakers[1]?.suggestion).toBeNull();
  });

  it('a withdrawal for a different profile leaves the shown one alone', () => {
    const state = run([
      ready(),
      frame<'speaker'>({ type: 'speaker', speaker: 1, first_heard: 0 }),
      frame<'speaker_identity'>({
        type: 'speaker_identity',
        speaker: 1,
        profile_uuid: PROFILE,
        confidence: 0.9,
        unconfirmed: true,
      }),
      frame<'speaker_identity_withdrawn'>({
        type: 'speaker_identity_withdrawn',
        speaker: 1,
        profile_uuid: OTHER_PROFILE,
        reason: 'hysteresis',
      }),
    ]);
    expect(state.speakers[1]?.identity?.profileUuid).toBe(PROFILE);
  });

  it('keeps a user-confirmed identity through a hysteresis withdrawal but not a deleted profile', () => {
    const shown = run([
      ready(),
      frame<'speaker'>({ type: 'speaker', speaker: 1, first_heard: 0 }),
      frame<'speaker_identity'>({
        type: 'speaker_identity',
        speaker: 1,
        profile_uuid: PROFILE,
        confidence: 0.9,
        unconfirmed: true,
      }),
    ]);
    const confirmed = confirmIdentity(shown, 1, PROFILE);
    expect(confirmed.speakers[1]?.identity?.confirmed).toBe(true);
    const hysteresis = reduceTranscript(
      confirmed,
      frame<'speaker_identity_withdrawn'>({
        type: 'speaker_identity_withdrawn',
        speaker: 1,
        profile_uuid: PROFILE,
        reason: 'hysteresis',
      })
    );
    expect(hysteresis.speakers[1]?.identity?.confirmed).toBe(true);
    const deleted = reduceTranscript(
      confirmed,
      frame<'speaker_identity_withdrawn'>({
        type: 'speaker_identity_withdrawn',
        speaker: 1,
        profile_uuid: PROFILE,
        reason: 'profile_deleted',
      })
    );
    expect(deleted.speakers[1]?.identity).toBeNull();
  });

  it('confirming a suggestion is a user action: the suggestion becomes a confirmed identity', () => {
    const suggested = run([
      ready('suggestion_only'),
      frame<'speaker'>({ type: 'speaker', speaker: 1, first_heard: 0 }),
      frame<'speaker_suggestion'>({
        type: 'speaker_suggestion',
        speaker: 1,
        profile_uuid: PROFILE,
        confidence: 0.8,
        band: 'medium',
        margin: 0.1,
        evidence_s: 6,
      }),
    ]);
    expect(suggested.speakers[1]?.identity).toBeNull();
    const confirmed = confirmIdentity(suggested, 1, PROFILE);
    expect(confirmed.speakers[1]?.identity).toEqual({
      profileUuid: PROFILE,
      confidence: 0.8,
      confirmed: true,
    });
    expect(confirmed.speakers[1]?.suggestion).toBeNull();
  });

  it('a dismissed suggestion does not come back when the engine repeats it', () => {
    const suggestion = frame<'speaker_suggestion'>({
      type: 'speaker_suggestion',
      speaker: 1,
      profile_uuid: PROFILE,
      confidence: 0.8,
      band: 'medium',
      margin: 0.1,
      evidence_s: 6,
    });
    const dismissed = dismissSuggestion(
      run([frame<'speaker'>({ type: 'speaker', speaker: 1, first_heard: 0 }), suggestion]),
      1,
      PROFILE
    );
    expect(dismissed.speakers[1]?.suggestion).toBeNull();
    const again = reduceTranscript(
      dismissed,
      frame<'speaker_suggestion'>({
        type: 'speaker_suggestion',
        speaker: 1,
        profile_uuid: PROFILE,
        confidence: 0.85,
        band: 'medium',
        margin: 0.1,
        evidence_s: 9,
      })
    );
    expect(again.speakers[1]?.suggestion).toBeNull();
  });
});
