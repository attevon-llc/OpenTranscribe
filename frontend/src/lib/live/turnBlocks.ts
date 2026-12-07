/**
 * Groups the live transcript into the turn blocks the view renders (plan section 3.3).
 *
 * A block is one run of words by one speaker. The rule that keeps the page still: a block is
 * SETTLED once all its words are committed and its turn is no longer provisional, or once it is
 * more than 10 s behind the live edge. A settled block never splits, merges or changes speaker
 * by a provisional re-assignment; only blocks at the live edge can be regrouped. New words by
 * the same speaker may still extend the last settled block (the text only grows at its end),
 * and a `speaker_relabel` renames a block's speaker without merging it with its neighbour.
 *
 * Pure: `buildTurnBlocks(state, previous, edge)` reuses `previous` blocks that are settled, so
 * the view can key them and never re-render their text.
 */
import type { Word } from '$lib/live/generated/protocol';
import { speakerAt, type TranscriptState } from '$lib/live/transcriptModel';

/** A block this far behind the live edge is settled whatever its turn says. */
export const SETTLE_AFTER_S = 10;

export interface TurnBlock {
  /** Id of the first word: stable for the life of the block. */
  key: string;
  /** The engine's generic number, or null while no turn covers the words yet (a "pending" badge). */
  speaker: number | null;
  startS: number;
  endS: number;
  /** Committed words, one string: rendered as a single text node. */
  committed: string;
  /** The unstable tail of the current utterance; empty once everything is committed. */
  tail: string;
  settled: boolean;
  /** Id of the last committed word, to find where to continue after a settled block. */
  lastCommittedId: string | null;
  /** How many entries of `state.relabels` this block's speaker already reflects. */
  relabelsApplied: number;
}

interface FlatWord {
  id: string;
  word: Word;
  committed: boolean;
  fallbackSpeaker: number | null;
}

function flatten(state: TranscriptState): FlatWord[] {
  const out: FlatWord[] = [];
  for (const utterance of state.utterances) {
    utterance.committed.forEach((word, i) =>
      out.push({
        id: `${utterance.utt}:${i}`,
        word,
        committed: true,
        fallbackSpeaker: utterance.speaker,
      })
    );
    utterance.tail.forEach((word, i) =>
      out.push({
        id: `${utterance.utt}:t${i}`,
        word,
        committed: false,
        fallbackSpeaker: utterance.speaker,
      })
    );
  }
  return out;
}

function renumber(
  speaker: number | null,
  relabels: TranscriptState['relabels'],
  from: number
): number | null {
  let current = speaker;
  for (const { from: was, to } of relabels.slice(from)) {
    if (current === was) current = to;
  }
  return current;
}

function join(words: readonly string[], joiner: string): string {
  return words.join(joiner);
}

interface Group {
  speaker: number | null;
  provisional: boolean;
  words: FlatWord[];
}

function groupBySpeaker(words: readonly FlatWord[], state: TranscriptState): Group[] {
  const groups: Group[] = [];
  for (const flat of words) {
    const at = speakerAt(flat.word, state.turns, flat.fallbackSpeaker);
    const last = groups.at(-1);
    if (last && last.speaker === at.speaker) {
      last.words.push(flat);
      last.provisional ||= at.provisional;
    } else {
      groups.push({ speaker: at.speaker, provisional: at.provisional, words: [flat] });
    }
  }
  return groups;
}

function toBlock(group: Group, relabelsApplied: number, joiner: string): TurnBlock {
  const committed = group.words.filter((w) => w.committed);
  const tail = group.words.filter((w) => !w.committed);
  const first = group.words[0] as FlatWord;
  return {
    key: first.id,
    speaker: group.speaker,
    startS: first.word.start,
    endS: (group.words.at(-1) as FlatWord).word.end,
    committed: join(
      committed.map((w) => w.word.w),
      joiner
    ),
    tail: join(
      tail.map((w) => w.word.w),
      joiner
    ),
    settled: false,
    lastCommittedId: committed.at(-1)?.id ?? null,
    relabelsApplied,
  };
}

function isSettled(group: Group, block: TurnBlock, edgeS: number): boolean {
  const complete = block.tail === '' && group.speaker !== null && !group.provisional;
  return complete || edgeS - block.endS > SETTLE_AFTER_S;
}

/** Keeps the settled prefix of `previous`, renamed for any relabel since. */
function settledPrefix(previous: readonly TurnBlock[], state: TranscriptState): TurnBlock[] {
  const kept: TurnBlock[] = [];
  for (const block of previous) {
    if (!block.settled) break;
    const speaker = renumber(block.speaker, state.relabels, block.relabelsApplied);
    const unchanged =
      speaker === block.speaker &&
      block.relabelsApplied === state.relabels.length &&
      block.tail === '';
    // The tail is derived again below: a stale one must not outlive its partial.
    kept.push(
      unchanged ? block : { ...block, speaker, tail: '', relabelsApplied: state.relabels.length }
    );
  }
  return kept;
}

export function buildTurnBlocks(
  state: TranscriptState,
  previous: readonly TurnBlock[],
  edgeS: number,
  joiner = ' '
): TurnBlock[] {
  const words = flatten(state);
  let kept = settledPrefix(previous, state);
  let from = 0;
  const lastKept = kept.at(-1);
  if (lastKept) {
    const at = lastKept.lastCommittedId
      ? words.findIndex((w) => w.id === lastKept.lastCommittedId)
      : -1;
    if (at < 0) kept = [];
    else from = at + 1;
  }

  const groups = groupBySpeaker(words.slice(from), state);
  const blocks = [...kept];
  let settling = true;
  groups.forEach((group, index) => {
    const candidate = toBlock(group, state.relabels.length, joiner);
    const settled = settling && isSettled(group, candidate, edgeS);
    settling = settled;
    const last = blocks.at(-1);
    if (
      index === 0 &&
      last &&
      last.settled &&
      last.speaker !== null &&
      last.speaker === group.speaker
    ) {
      // The same speaker carries on: the settled block only grows at its end.
      const grown = join(
        [last.committed, candidate.committed].filter((s) => s !== ''),
        joiner
      );
      blocks[blocks.length - 1] = {
        ...last,
        endS: candidate.endS,
        committed: grown,
        tail: candidate.tail,
        lastCommittedId: candidate.lastCommittedId ?? last.lastCommittedId,
        settled: last.settled,
      };
      return;
    }
    blocks.push({ ...candidate, settled });
  });
  return blocks;
}
