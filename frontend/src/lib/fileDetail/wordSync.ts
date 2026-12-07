/**
 * Keeps the active-word highlight on the word being spoken (plan F-a): every playback tick it
 * finds the segment at that time, its word through the index, and moves ONE `Range` over the
 * existing text (`::highlight(ot-active-word)`), so nothing is added to the DOM. Whatever cannot be
 * placed exactly (no words, edited text, search or editing active, API missing) clears the
 * highlight and leaves the segment-level highlight alone, which is how the page behaved before.
 */
import { rangeForOffsets, type WordHighlighter } from '$lib/transcriptCore/wordHighlight';
import { wordAt } from '$lib/transcriptCore/wordIndex';
import { createPlaybackTicker } from './playbackTicker';
import type { WordTimings } from './segmentWords';

export interface TimedTextSegment {
  uuid?: string;
  start_time: number;
  end_time: number;
  text: string;
}

export interface WordSyncOptions {
  media: HTMLMediaElement;
  /** The element holding the rendered segments (`[data-segment-id]`). */
  container: HTMLElement;
  /** Segments in start order, as loaded. */
  segments: () => readonly TimedTextSegment[];
  timings: () => WordTimings | null;
  /** False while the user is searching or editing, or has switched the highlight off. */
  enabled: () => boolean;
  highlighter: WordHighlighter;
}

/** The segment containing `time`: the last one starting at or before it that has not ended. */
export function segmentAtTime(
  segments: readonly TimedTextSegment[],
  time: number
): TimedTextSegment | undefined {
  let lo = 0;
  let hi = segments.length - 1;
  let found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >>> 1;
    if ((segments[mid]?.start_time ?? Infinity) <= time) {
      found = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  // Overlapping speech can leave an earlier, longer segment still open: look back a little.
  for (let i = found; i >= 0 && i > found - 8; i -= 1) {
    const s = segments[i];
    if (s && time <= s.end_time) return s;
  }
  return undefined;
}

export interface WordSync {
  /**
   * Place the highlight again at the current time. The arguments are only what a caller's reactive
   * statement depends on (the toggle, the search, the editor, the timings); they are not read.
   */
  refresh(...inputs: readonly unknown[]): void;
  destroy(): void;
}

export function createWordSync(options: WordSyncOptions): WordSync {
  const { media, container, highlighter } = options;
  let lastWord: { uuid: string; word: number } | null = null;

  function clear() {
    if (lastWord !== null) highlighter.clear();
    lastWord = null;
  }

  function onTime(seconds: number) {
    const timings = options.timings();
    if (!highlighter.supported || !timings || !options.enabled()) return clear();
    const segment = segmentAtTime(options.segments(), seconds);
    if (!segment?.uuid) return clear();
    const index = timings.indexFor(segment.uuid, segment.text);
    if (!index) return clear();
    const word = wordAt(index, seconds);
    if (word < 0) return clear();
    if (lastWord?.uuid === segment.uuid && lastWord.word === word) return;
    const textRoot = container.querySelector(`[data-segment-id="${segment.uuid}"] .segment-text`);
    const range = textRoot
      ? rangeForOffsets(textRoot, index.c0[word] ?? 0, index.c1[word] ?? 0)
      : null;
    if (!range) return clear();
    highlighter.show(range);
    lastWord = { uuid: segment.uuid, word };
  }

  const ticker = createPlaybackTicker(media, onTime);
  return {
    refresh: () => onTime(media.currentTime),
    destroy() {
      ticker.destroy();
      clear();
    },
  };
}
