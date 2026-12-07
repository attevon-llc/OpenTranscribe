import { describe, expect, it } from 'vitest';
import type { ServerFrame } from '$lib/live/generated/protocol';
import { emptyTranscript, reduceTranscript, type TranscriptState } from '$lib/live/transcriptModel';
import { SETTLE_AFTER_S, buildTurnBlocks, type TurnBlock } from '$lib/live/turnBlocks';
import { frame, word } from '$testMocks/liveFrames';

function run(frames: ServerFrame[], from: TranscriptState = emptyTranscript()): TranscriptState {
  return frames.reduce(reduceTranscript, from);
}

/** Frames are built AFTER `from`, so their seq is newer than everything already applied. */
function then(from: TranscriptState, build: () => ServerFrame[]): TranscriptState {
  return run(build(), from);
}

const final = (utt: number, idx: number, words: [string, number, number][], eou = false) =>
  frame<'final'>({
    type: 'final',
    utt,
    idx,
    words: words.map(([w, s, e]) => word(w, s, e)),
    speaker: null,
    eou,
  });
const turn = (start: number, end: number, speaker: number, provisional = false) =>
  frame<'turn'>({ type: 'turn', start, end, speaker, provisional });

describe('blocks', () => {
  it('start a new block when the speaker changes', () => {
    const state = run([
      turn(0, 2, 1),
      turn(2, 4, 2),
      final(1, 0, [
        ['hello', 0, 0.5],
        ['there', 0.5, 1],
      ]),
      final(2, 0, [['hi', 2.1, 2.5]], true),
    ]);
    const blocks = buildTurnBlocks(state, [], 5);
    expect(blocks.map((b) => [b.speaker, b.committed])).toEqual([
      [1, 'hello there'],
      [2, 'hi'],
    ]);
  });

  it('keep committed text and the unstable tail apart', () => {
    const state = run([
      turn(0, 4, 1),
      final(1, 0, [['good', 0, 0.3]]),
      frame<'partial'>({
        type: 'partial',
        utt: 1,
        rev: 1,
        text: 'morning all',
        words: [word('morning', 0.3, 0.7), word('all', 0.7, 1)],
      }),
    ]);
    const [block] = buildTurnBlocks(state, [], 2);
    expect(block?.committed).toBe('good');
    expect(block?.tail).toBe('morning all');
    expect(block?.settled).toBe(false);
  });

  it('join with the given separator (none for CJK)', () => {
    const state = run([
      turn(0, 4, 1),
      final(
        1,
        0,
        [
          ['你', 0, 0.2],
          ['好', 0.2, 0.4],
        ],
        true
      ),
    ]);
    expect(buildTurnBlocks(state, [], 1, '')[0]?.committed).toBe('你好');
  });
});

describe('words before their turn arrives', () => {
  it('sit in a pending block that resolves in place', () => {
    const early = run([final(1, 0, [['hello', 0, 0.5]])]);
    const [pending] = buildTurnBlocks(early, [], 1);
    expect(pending?.speaker).toBeNull();
    expect(pending?.settled).toBe(false);

    const later = run([turn(0, 1, 2)], early);
    const [resolved] = buildTurnBlocks(later, [pending as TurnBlock], 1);
    expect(resolved?.speaker).toBe(2);
    expect(resolved?.key).toBe(pending?.key);
  });
});

describe('settled blocks', () => {
  const base = () =>
    run([
      turn(0, 1, 1),
      turn(1, 2, 2),
      final(
        1,
        0,
        [
          ['one', 0, 0.5],
          ['two', 0.5, 1],
        ],
        true
      ),
      final(2, 0, [['three', 1.1, 1.5]], true),
    ]);

  it('are blocks whose words are committed and whose turn is final', () => {
    const blocks = buildTurnBlocks(base(), [], 2);
    expect(blocks.map((b) => b.settled)).toEqual([true, true]);
  });

  it('are not settled while the turn is provisional', () => {
    const state = run([turn(0, 1, 1, true), final(1, 0, [['one', 0, 0.5]], true)]);
    expect(buildTurnBlocks(state, [], 1)[0]?.settled).toBe(false);
  });

  it('settle anyway once more than 10 s behind the live edge', () => {
    const state = run([turn(0, 1, 1, true), final(1, 0, [['one', 0, 0.5]], true)]);
    const blocks = buildTurnBlocks(state, [], 0.5 + SETTLE_AFTER_S + 0.1);
    expect(blocks[0]?.settled).toBe(true);
  });

  it('never re-split when the turn that covered them is replaced (red against regrouping every call)', () => {
    const provisional = run([
      turn(0, 2, 1, true),
      final(
        1,
        0,
        [
          ['one', 0, 0.5],
          ['two', 0.5, 1],
          ['three', 1, 1.5],
        ],
        true
      ),
    ]);
    // 20 s behind the edge: settled although its turn is provisional.
    const first = buildTurnBlocks(provisional, [], 20);
    expect(first.map((b) => [b.speaker, b.committed, b.settled])).toEqual([
      [1, 'one two three', true],
    ]);
    // The engine now says speaker 2 spoke from 0.4 on; the old provisional turn is dropped.
    const replaced = run([turn(0.4, 2, 2)], provisional);
    const second = buildTurnBlocks(replaced, first, 20);
    expect(second).toHaveLength(1);
    expect(second[0]).toBe(first[0]);
  });

  it('keep their text node content when the next words arrive', () => {
    const first = buildTurnBlocks(base(), [], 2);
    const more = then(base(), () => [turn(2, 3, 2), final(2, 1, [['four', 2.1, 2.4]], true)]);
    const second = buildTurnBlocks(more, first, 3);
    expect(second[0]).toBe(first[0]);
    expect(second[1]?.key).toBe(first[1]?.key);
    expect(second[1]?.committed).toBe('three four');
  });

  it('rename on a relabel without merging with the neighbour', () => {
    const first = buildTurnBlocks(base(), [], 2);
    const relabelled = then(base(), () => [
      frame<'speaker_relabel'>({ type: 'speaker_relabel', from: 2, to: 1, reason: 'merge' }),
    ]);
    const second = buildTurnBlocks(relabelled, first, 2);
    expect(second.map((b) => b.speaker)).toEqual([1, 1]);
    expect(second).toHaveLength(2);
    expect(second.map((b) => b.key)).toEqual(first.map((b) => b.key));
  });

  it('drop a stale tail when its partial goes away', () => {
    const withTail = run([
      turn(0, 4, 1),
      final(1, 0, [['a', 0, 0.2]], true),
      frame<'partial'>({ type: 'partial', utt: 2, rev: 1, text: 'b', words: [word('b', 1, 1.2)] }),
    ]);
    const first = buildTurnBlocks(withTail, [], 20);
    expect(first[0]?.settled).toBe(true);
    const cleared = run([final(2, 0, [['b', 1, 1.2]], true)], withTail);
    const second = buildTurnBlocks(cleared, first, 20);
    expect(second[0]?.tail).toBe('');
    expect(second[0]?.committed).toBe('a b');
  });
});
