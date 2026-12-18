/** The read model the live transcript tests assert on: consecutive words of one speaker, committed or not. */
import { speakerAt, type TranscriptState } from '$lib/live/transcriptModel';

interface LineWord {
  text: string;
  start: number;
  end: number;
  conf: number;
  committed: boolean;
}

interface TranscriptLine {
  /** Stable key: the first word's utterance and position. */
  key: string;
  speaker: number | null;
  words: readonly LineWord[];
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
