/**
 * The live transcript as a pure reducer over the server's events.
 *
 * Invariants (plan 3.4, 14.4):
 *  - `final` words are committed and immutable: they are appended at their word index and no
 *    later `partial` or replayed `final` can change them.
 *  - a `partial` replaces only the unstable tail of its own utterance, and only if its `rev`
 *    is newer than the tail it replaces;
 *  - a word's speaker is the `turn` it overlaps most (the engine sends who spoke when, not
 *    which word);
 *  - frames whose `seq` is not newer than the last applied are ignored.
 *
 * Session-level events (`ready` aside, which carries `identity_display`) are the store's
 * business: `busy`, `error`, `ended`, `degraded` and `clock` leave the model unchanged.
 */
import type { ServerFrame, Word } from '$lib/live/generated/protocol';
import {
  addSpeaker,
  confirmSpeakerIdentity,
  dismissSpeakerSuggestion,
  emptySpeakers,
  relabelSpeaker,
  setIdentity,
  setSuggestion,
  withdrawIdentity,
  type IdentityDisplay,
  type SpeakerState,
} from '$lib/live/speakerModel';

export type { SpeakerChip, SpeakerIdentity, SpeakerSuggestion } from '$lib/live/speakerModel';

export interface Utterance {
  utt: number;
  committed: readonly Word[];
  tail: readonly Word[];
  tailRev: number;
  /** An `eou` final closed it: no further partial applies. */
  closed: boolean;
  /** The speaker the engine attached to the final, if any. */
  speaker: number | null;
}

export interface Turn {
  start: number;
  end: number;
  speaker: number;
  provisional: boolean;
}

export interface TranscriptState extends SpeakerState {
  utterances: readonly Utterance[];
  turns: readonly Turn[];
  /**
   * Set when a `final` does not continue the committed words of its utterance, or the socket saw a gap
   * in `seq` (plan T-1): live text stops here, speakers still update, and the batch pass fills the rest.
   */
  outOfSync: boolean;
  /** Every `speaker_relabel` so far, in order; blocks use it to rename settled text. */
  relabels: readonly { from: number; to: number }[];
  identityDisplay: IdentityDisplay;
  lastSeq: number;
}

export interface LineWord {
  text: string;
  start: number;
  end: number;
  conf: number;
  committed: boolean;
}

export interface TranscriptLine {
  /** Stable key: the first word's utterance and position. */
  key: string;
  speaker: number | null;
  words: readonly LineWord[];
}

export const emptyTranscript = (): TranscriptState => ({
  ...emptySpeakers(),
  utterances: [],
  turns: [],
  relabels: [],
  outOfSync: false,
  identityDisplay: 'suggestion_only',
  lastSeq: 0,
});

const EPSILON = 1e-3;

function speakerState(state: TranscriptState, next: SpeakerState): TranscriptState {
  return { ...state, speakers: next.speakers, dismissed: next.dismissed };
}

function upsert(
  utterances: readonly Utterance[],
  utt: number,
  change: (current: Utterance) => Utterance
): readonly Utterance[] {
  const current = utterances.find((u) => u.utt === utt) ?? {
    utt,
    committed: [],
    tail: [],
    tailRev: 0,
    closed: false,
    speaker: null,
  };
  const changed = change(current);
  const rest = utterances.filter((u) => u.utt !== utt);
  return [...rest, changed].sort((a, b) => a.utt - b.utt);
}

const committedEnd = (utterance: Utterance) => utterance.committed.at(-1)?.end ?? -Infinity;

function applyFinal(
  state: TranscriptState,
  frame: Extract<ServerFrame, { type: 'final' }>
): TranscriptState {
  const known = state.utterances.find((u) => u.utt === frame.utt)?.committed.length ?? 0;
  if (frame.idx !== known) return { ...state, outOfSync: true };
  const utterances = upsert(state.utterances, frame.utt, (current) => {
    const committed = [...current.committed, ...frame.words];
    const end = committed.at(-1)?.end ?? -Infinity;
    return {
      ...current,
      committed,
      tail: frame.eou ? [] : current.tail.filter((w) => w.start >= end - EPSILON),
      closed: current.closed || frame.eou,
      speaker: frame.speaker ?? current.speaker,
    };
  });
  return { ...state, utterances };
}

function applyPartial(
  state: TranscriptState,
  frame: Extract<ServerFrame, { type: 'partial' }>
): TranscriptState {
  const existing = state.utterances.find((u) => u.utt === frame.utt);
  if (existing && (existing.closed || frame.rev <= existing.tailRev)) return state;
  const utterances = upsert(state.utterances, frame.utt, (current) => {
    const end = committedEnd(current);
    return {
      ...current,
      tail: frame.words.filter((w) => w.start >= end - EPSILON),
      tailRev: frame.rev,
    };
  });
  return { ...state, utterances };
}

function applyTurn(state: TranscriptState, turn: Turn): TranscriptState {
  const overlaps = (other: Turn) => other.start < turn.end && turn.start < other.end;
  const kept = state.turns.filter(
    (other) => !(overlaps(other) && (other.provisional || other.start === turn.start))
  );
  return { ...state, turns: [...kept, turn].sort((a, b) => a.start - b.start) };
}

function relabel(state: TranscriptState, from: number, to: number): TranscriptState {
  const merged = speakerState(state, relabelSpeaker(state, from, to));
  const swap = (speaker: number | null) => (speaker === from ? to : speaker);
  return {
    ...merged,
    relabels: [...state.relabels, { from, to }],
    turns: state.turns.map((t) => (t.speaker === from ? { ...t, speaker: to } : t)),
    utterances: state.utterances.map((u) => ({ ...u, speaker: swap(u.speaker) })),
  };
}

/** Applies one server frame; unknown or session-level frames return the same state object. */
export function reduceTranscript(state: TranscriptState, frame: ServerFrame): TranscriptState {
  if (frame.seq <= state.lastSeq) return state;
  const next = { ...state, lastSeq: frame.seq };
  if (next.outOfSync && (frame.type === 'partial' || frame.type === 'final')) return next;
  switch (frame.type) {
    case 'ready':
      return { ...next, identityDisplay: frame.identity_display };
    case 'partial':
      return applyPartial(next, frame);
    case 'final':
      return applyFinal(next, frame);
    case 'turn':
      return applyTurn(next, {
        start: frame.start,
        end: frame.end,
        speaker: frame.speaker,
        provisional: frame.provisional,
      });
    case 'speaker':
      return speakerState(next, addSpeaker(next, frame.speaker, frame.first_heard));
    case 'speaker_relabel':
      return relabel(next, frame.from, frame.to);
    case 'speaker_identity':
      return speakerState(next, setIdentity(next, next.identityDisplay, frame, frame.t));
    case 'speaker_suggestion':
      return speakerState(next, setSuggestion(next, frame, frame.t));
    case 'speaker_identity_withdrawn':
      return speakerState(next, withdrawIdentity(next, frame));
    default:
      return next;
  }
}

/** The socket saw a gap in `seq`: what follows cannot be trusted as text. */
export const markOutOfSync = (state: TranscriptState): TranscriptState => ({
  ...state,
  outOfSync: true,
});

export const confirmIdentity = (state: TranscriptState, speaker: number, profileUuid: string) =>
  speakerState(state, confirmSpeakerIdentity(state, speaker, profileUuid));

export const dismissSuggestion = (state: TranscriptState, speaker: number, profileUuid: string) =>
  speakerState(state, dismissSpeakerSuggestion(state, speaker, profileUuid));

function overlap(word: Word, turn: Turn): number {
  return Math.min(word.end, turn.end) - Math.max(word.start, turn.start);
}

/** The turn a word overlaps most, falling back to the speaker the engine put on its final. */
export function speakerAt(
  word: Word,
  turns: readonly Turn[],
  fallback: number | null
): { speaker: number | null; provisional: boolean } {
  let best: Turn | null = null;
  let bestOverlap = 0;
  for (const turn of turns) {
    const shared = overlap(word, turn);
    if (shared > bestOverlap) {
      best = turn;
      bestOverlap = shared;
    }
  }
  return best
    ? { speaker: best.speaker, provisional: best.provisional }
    : { speaker: fallback, provisional: false };
}

/** What the transcript pane renders: consecutive words of one speaker, committed or not. */
export function transcriptLines(state: TranscriptState): TranscriptLine[] {
  const lines: TranscriptLine[] = [];
  for (const utterance of state.utterances) {
    const tagged = [
      ...utterance.committed.map((w) => ({ w, committed: true })),
      ...utterance.tail.map((w) => ({ w, committed: false })),
    ];
    tagged.forEach(({ w, committed }, index) => {
      const { speaker } = speakerAt(w, state.turns, utterance.speaker);
      const word: LineWord = { text: w.w, start: w.start, end: w.end, conf: w.conf, committed };
      const last = lines.at(-1);
      if (last && last.speaker === speaker) {
        lines[lines.length - 1] = { ...last, words: [...last.words, word] };
      } else {
        lines.push({ key: `${utterance.utt}:${index}`, speaker, words: [word] });
      }
    });
  }
  return lines;
}
