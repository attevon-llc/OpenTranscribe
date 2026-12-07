/**
 * Turns the live turn blocks into the few caption lines of the caption stage (plan section 4).
 *
 * Rolling captions follow BBC Subtitle Guidelines s21.5 (live captions: two lines, scrolling,
 * a new line for a new speaker) and the Netflix line-length rule: a line is wrapped at word
 * boundaries to at most `maxChars` characters, and only the newest `maxLines` lines are shown,
 * so a line that fills rolls the oldest one off. Wrapping is append-only: words added at the
 * end never move an earlier line, so a line keeps its key while the text under it grows.
 *
 * Pure: no DOM, no time.
 */
import type { TurnBlock } from '$lib/live/turnBlocks';

export interface CaptionLine {
  /** `<block key>:<line index>`: stable while the block grows. */
  key: string;
  speaker: number | null;
  /** True on the first line of a turn: the speaker's label is printed before it. */
  showSpeaker: boolean;
  committed: string;
  /** The unstable tail on this line, shown at reduced opacity. */
  tail: string;
}

export interface CaptionOptions {
  /** Longest line, in characters, counting the speaker prefix on a turn's first line. */
  maxChars: number;
  maxLines: number;
  /** Between words: `' '`, or `''` for languages written without spaces (broken per character). */
  joiner: string;
  /** Characters the speaker prefix of a turn's first line takes (label and separator). */
  prefixChars: (speaker: number | null) => number;
}

interface Token {
  text: string;
  committed: boolean;
}

function tokenize(block: TurnBlock, joiner: string): Token[] {
  const split = (text: string, committed: boolean): Token[] =>
    (joiner === '' ? Array.from(text) : text.split(/\s+/))
      .filter((part) => part !== '')
      .map((part) => ({ text: part, committed }));
  return [...split(block.committed, true), ...split(block.tail, false)];
}

function wrap(tokens: readonly Token[], budgets: (index: number) => number, joiner: string) {
  const lines: Token[][] = [];
  let current: Token[] = [];
  let length = 0;
  for (const token of tokens) {
    const size = Array.from(token.text).length;
    const added = current.length === 0 ? size : length + joiner.length + size;
    if (current.length > 0 && added > budgets(lines.length)) {
      lines.push(current);
      current = [token];
      length = size;
    } else {
      current.push(token);
      length = added;
    }
  }
  if (current.length > 0) lines.push(current);
  return lines;
}

function toLine(block: TurnBlock, tokens: readonly Token[], index: number, joiner: string) {
  const join = (list: readonly Token[]) => list.map((t) => t.text).join(joiner);
  return {
    key: `${block.key}:${index}`,
    speaker: block.speaker,
    showSpeaker: index === 0,
    committed: join(tokens.filter((t) => t.committed)),
    tail: join(tokens.filter((t) => !t.committed)),
  } satisfies CaptionLine;
}

/** The newest `maxLines` caption lines of `blocks`, oldest first. */
export function captionLines(blocks: readonly TurnBlock[], options: CaptionOptions): CaptionLine[] {
  const { maxChars, maxLines, joiner, prefixChars } = options;
  const out: CaptionLine[] = [];
  // Newest blocks first: older blocks cannot reach the screen once enough lines are found.
  for (let b = blocks.length - 1; b >= 0 && out.length < maxLines; b -= 1) {
    const block = blocks[b];
    if (!block) continue;
    const budgets = (index: number) =>
      Math.max(1, index === 0 ? maxChars - prefixChars(block.speaker) : maxChars);
    const wrapped = wrap(tokenize(block, joiner), budgets, joiner);
    const lines = wrapped.map((tokens, i) => toLine(block, tokens, i, joiner));
    out.unshift(...lines.slice(-(maxLines - out.length)));
  }
  return out.slice(-maxLines);
}

/** Netflix's 42 characters per line for scripts with spaces. */
export const LATIN_LINE_CHARS = 42;
/** Mirrors `CJK_RULES.max_line_chars` in `backend/app/services/captions/rules.py`. */
export const CJK_LINE_CHARS = 16;

/** The longest caption line for a language, from how it joins words. */
export const maxLineChars = (joiner: string): number =>
  joiner === '' ? CJK_LINE_CHARS : LATIN_LINE_CHARS;

/** The widest share of the stage a caption line may take (plan section 4). */
const LINE_WIDTH_SHARE = 0.68;
/** Average glyph width in em: Latin text is about half an em, CJK glyphs a full em. */
const LATIN_GLYPH_EM = 0.55;
const CJK_GLYPH_EM = 1;
/** Narrower than this and a caption is unreadable whatever the viewport says. */
const MIN_LINE_CHARS = 8;

/**
 * The line length that fits: the language's limit, or fewer characters when 68% of the stage
 * is narrower than that many glyphs at the current text size. Falls back to the limit while
 * nothing can be measured (no layout yet).
 */
export function fitLineChars(joiner: string, stageWidthPx: number, fontPx: number): number {
  const limit = maxLineChars(joiner);
  if (!(stageWidthPx > 0) || !(fontPx > 0)) return limit;
  const glyph = fontPx * (joiner === '' ? CJK_GLYPH_EM : LATIN_GLYPH_EM);
  const fits = Math.floor((stageWidthPx * LINE_WIDTH_SHARE) / glyph);
  return Math.max(MIN_LINE_CHARS, Math.min(limit, fits));
}
