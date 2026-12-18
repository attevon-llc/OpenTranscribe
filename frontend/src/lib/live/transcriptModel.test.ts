import { describe, expect, it } from 'vitest';
import type { ServerFrame } from '$lib/live/generated/protocol';
import {
  emptyTranscript,
  markOutOfSync,
  reduceTranscript,
  type TranscriptState,
} from '$lib/live/transcriptModel';
import { transcriptLines } from '$testMocks/transcriptLines';
import { frame, word } from '$testMocks/liveFrames';

function run(frames: ServerFrame[], from: TranscriptState = emptyTranscript()): TranscriptState {
  return frames.reduce(reduceTranscript, from);
}

const texts = (state: TranscriptState) =>
  transcriptLines(state).flatMap((line) => line.words.map((w) => w.text));

describe('committed words', () => {
  it('never change when a later partial disagrees with them', () => {
    const state = run([
      frame<'final'>({
        type: 'final',
        utt: 1,
        idx: 0,
        words: [word('hello', 0, 0.4), word('there', 0.4, 0.8)],
        speaker: null,
        eou: false,
      }),
      // A later partial re-decodes the same span differently: it must not touch committed text.
      frame<'partial'>({
        type: 'partial',
        utt: 1,
        rev: 3,
        text: 'hollow dare my',
        words: [word('hollow', 0, 0.4), word('dare', 0.4, 0.8), word('my', 0.8, 1.0)],
      }),
    ]);
    const [line] = transcriptLines(state);
    expect(line?.words.map((w) => [w.text, w.committed])).toEqual([
      ['hello', true],
      ['there', true],
      ['my', false],
    ]);
  });

  it('are appended at their word index', () => {
    const state = run([
      frame<'final'>({
        type: 'final',
        utt: 1,
        idx: 0,
        words: [word('one', 0, 0.3), word('two', 0.3, 0.6)],
        speaker: null,
        eou: false,
      }),
      frame<'final'>({
        type: 'final',
        utt: 1,
        idx: 2,
        words: [word('three', 0.6, 0.9)],
        speaker: null,
        eou: false,
      }),
    ]);
    expect(texts(state)).toEqual(['one', 'two', 'three']);
  });

  it('are not changed by a final of a different utterance with the same word index', () => {
    const state = run([
      frame<'final'>({
        type: 'final',
        utt: 1,
        idx: 0,
        words: [word('first', 0, 0.3)],
        speaker: null,
        eou: true,
      }),
      frame<'final'>({
        type: 'final',
        utt: 2,
        idx: 0,
        words: [word('second', 1, 1.3)],
        speaker: null,
        eou: true,
      }),
    ]);
    expect(texts(state)).toEqual(['first', 'second']);
  });
});

describe('resync (plan T-1)', () => {
  const first = () =>
    frame<'final'>({
      type: 'final',
      utt: 1,
      idx: 0,
      words: [word('one', 0, 0.3), word('two', 0.3, 0.6)],
      speaker: null,
      eou: false,
    });

  it('a final that does not continue the committed words stops live text and leaves committed words alone', () => {
    const state = run([
      first(),
      frame<'final'>({
        type: 'final',
        utt: 1,
        idx: 1,
        words: [word('TWO', 0.3, 0.6)],
        speaker: null,
        eou: false,
      }),
    ]);
    expect(state.outOfSync).toBe(true);
    expect(texts(state)).toEqual(['one', 'two']);
  });

  it('a final of a new utterance must start at word 0', () => {
    const state = run([
      first(),
      frame<'final'>({
        type: 'final',
        utt: 2,
        idx: 3,
        words: [word('late', 5, 5.3)],
        speaker: null,
        eou: false,
      }),
    ]);
    expect(state.outOfSync).toBe(true);
    expect(texts(state)).toEqual(['one', 'two']);
  });

  it('after that no partial or final changes the text, but speakers still update', () => {
    const lost = run([
      first(),
      frame<'final'>({
        type: 'final',
        utt: 1,
        idx: 9,
        words: [word('x', 1, 1.2)],
        speaker: null,
        eou: false,
      }),
      frame<'partial'>({ type: 'partial', utt: 1, rev: 1, text: 'y', words: [word('y', 1, 1.2)] }),
      frame<'final'>({
        type: 'final',
        utt: 1,
        idx: 2,
        words: [word('z', 1.2, 1.4)],
        speaker: null,
        eou: false,
      }),
      frame<'speaker'>({ type: 'speaker', speaker: 1, first_heard: 0 }),
    ]);
    expect(texts(lost)).toEqual(['one', 'two']);
    expect(Object.keys(lost.speakers)).toEqual(['1']);
  });

  it('markOutOfSync does the same for a gap the socket saw', () => {
    const state = markOutOfSync(run([first()]));
    const after = reduceTranscript(
      state,
      frame<'final'>({
        type: 'final',
        utt: 1,
        idx: 2,
        words: [word('three', 0.6, 0.9)],
        speaker: null,
        eou: false,
      })
    );
    expect(texts(after)).toEqual(['one', 'two']);
  });
});

describe('partials', () => {
  it('replace only the unstable tail of their own utterance', () => {
    const state = run([
      frame<'partial'>({
        type: 'partial',
        utt: 1,
        rev: 1,
        text: 'the quick',
        words: [word('the', 0, 0.2), word('quick', 0.2, 0.5)],
      }),
      frame<'partial'>({
        type: 'partial',
        utt: 1,
        rev: 2,
        text: 'the quick brown',
        words: [word('the', 0, 0.2), word('quick', 0.2, 0.5), word('brown', 0.5, 0.8)],
      }),
    ]);
    expect(texts(state)).toEqual(['the', 'quick', 'brown']);
    expect(transcriptLines(state)[0]?.words.every((w) => !w.committed)).toBe(true);
  });

  it('an older revision does not replace a newer one', () => {
    const state = run([
      frame<'partial'>({
        type: 'partial',
        utt: 1,
        rev: 5,
        text: 'new',
        words: [word('new', 0, 0.3)],
      }),
      frame<'partial'>({
        type: 'partial',
        utt: 1,
        rev: 4,
        text: 'old',
        words: [word('old', 0, 0.3)],
      }),
    ]);
    expect(texts(state)).toEqual(['new']);
  });

  it('disappear into the final that commits them', () => {
    const state = run([
      frame<'partial'>({
        type: 'partial',
        utt: 1,
        rev: 1,
        text: 'good morning',
        words: [word('good', 0, 0.3), word('morning', 0.3, 0.7)],
      }),
      frame<'final'>({
        type: 'final',
        utt: 1,
        idx: 0,
        words: [word('good', 0, 0.3), word('morning', 0.3, 0.7)],
        speaker: null,
        eou: true,
      }),
    ]);
    expect(transcriptLines(state)[0]?.words.map((w) => [w.text, w.committed])).toEqual([
      ['good', true],
      ['morning', true],
    ]);
  });

  it('are ignored for an utterance that already ended', () => {
    const state = run([
      frame<'final'>({
        type: 'final',
        utt: 1,
        idx: 0,
        words: [word('done', 0, 0.3)],
        speaker: null,
        eou: true,
      }),
      frame<'partial'>({
        type: 'partial',
        utt: 1,
        rev: 9,
        text: 'ghost',
        words: [word('ghost', 0.3, 0.6)],
      }),
    ]);
    expect(texts(state)).toEqual(['done']);
  });
});

describe('frame ordering', () => {
  it('ignores a frame whose seq is not newer than the last one', () => {
    const first = frame<'final'>({
      type: 'final',
      utt: 1,
      idx: 0,
      words: [word('a', 0, 0.2)],
      speaker: null,
      eou: false,
    });
    const state = run([first, first]);
    expect(texts(state)).toEqual(['a']);
  });
});

describe('speakers by time overlap', () => {
  it('assigns each word to the turn it overlaps most', () => {
    const state = run([
      frame<'speaker'>({ type: 'speaker', speaker: 1, first_heard: 0 }),
      frame<'speaker'>({ type: 'speaker', speaker: 2, first_heard: 1 }),
      frame<'turn'>({ type: 'turn', start: 0, end: 1, speaker: 1, provisional: false }),
      frame<'turn'>({ type: 'turn', start: 1, end: 2, speaker: 2, provisional: false }),
      frame<'final'>({
        type: 'final',
        utt: 1,
        idx: 0,
        words: [word('hi', 0.1, 0.5), word('yes', 1.1, 1.5), word('edge', 0.9, 1.3)],
        speaker: null,
        eou: true,
      }),
    ]);
    const lines = transcriptLines(state);
    expect(lines.map((l) => [l.speaker, l.words.map((w) => w.text)])).toEqual([
      [1, ['hi']],
      [2, ['yes', 'edge']],
    ]);
  });

  it('a later turn replaces a provisional one it overlaps', () => {
    const state = run([
      frame<'turn'>({ type: 'turn', start: 0, end: 2, speaker: 1, provisional: true }),
      frame<'turn'>({ type: 'turn', start: 0, end: 2, speaker: 2, provisional: false }),
      frame<'final'>({
        type: 'final',
        utt: 1,
        idx: 0,
        words: [word('x', 0.5, 0.9)],
        speaker: null,
        eou: true,
      }),
    ]);
    expect(transcriptLines(state)[0]?.speaker).toBe(2);
  });

  it('leaves words outside every turn unattributed', () => {
    const state = run([
      frame<'final'>({
        type: 'final',
        utt: 1,
        idx: 0,
        words: [word('x', 0.5, 0.9)],
        speaker: null,
        eou: true,
      }),
    ]);
    expect(transcriptLines(state)[0]?.speaker).toBeNull();
  });
});
