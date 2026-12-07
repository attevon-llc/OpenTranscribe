/**
 * "Show uncertain words" (plan F-k): a dotted underline under every word the recogniser was
 * unsure of (score below 0.5), drawn with the CSS Custom Highlight API as `::highlight(ot-low-conf)`
 * over `Range`s on the existing text, so no word is wrapped in a `<span>` (MDN, "CSS Custom
 * Highlight API"). Only transcript segments that are loaded and rendered get ranges; the view
 * calls `refresh` again whenever the shown segments, the timings or the switch change.
 *
 * Confidence is shown subtly and on demand: it is off by default and the underline is the only
 * cue, so it does not claim a precision the score does not have.
 */
import { rangeForOffsets, type RangesHighlighter } from '$lib/transcriptCore/wordHighlight';
import type { WordTimings } from './segmentWords';

/** The highlight name `word-highlight.css` styles. */
export const UNCERTAIN_WORD_HIGHLIGHT = 'ot-low-conf';

/** A word scoring below this is underlined. */
export const UNCERTAIN_BELOW = 0.5;

export interface UncertainWordsOptions {
  /** The element holding the rendered segments (`[data-segment-id]`). */
  container: HTMLElement;
  /** The segments as loaded; only their uuid and text are read. */
  segments: () => readonly { uuid?: string; text: string }[];
  timings: () => WordTimings | null;
  /** The "Show uncertain words" switch. */
  enabled: () => boolean;
  highlighter: RangesHighlighter;
}

export interface UncertainWords {
  /** Redraw the underlines from the current state. */
  refresh(): void;
  destroy(): void;
}

export function createUncertainWords(options: UncertainWordsOptions): UncertainWords {
  const { container, highlighter } = options;

  function refresh() {
    const timings = options.timings();
    if (!highlighter.supported || !timings || !options.enabled()) return highlighter.clear();
    const ranges: Range[] = [];
    for (const segment of options.segments()) {
      if (!segment.uuid) continue;
      const index = timings.indexFor(segment.uuid, segment.text);
      if (!index) continue;
      const root = container.querySelector(`[data-segment-id="${segment.uuid}"] .segment-text`);
      if (!root) continue;
      for (let word = 0; word < index.scores.length; word += 1) {
        if ((index.scores[word] as number) >= UNCERTAIN_BELOW) continue;
        const range = rangeForOffsets(root, index.c0[word] ?? 0, index.c1[word] ?? 0);
        if (range) ranges.push(range);
      }
    }
    highlighter.showAll(ranges);
  }

  return {
    refresh,
    destroy: () => highlighter.destroy(),
  };
}
