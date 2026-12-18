/**
 * How a summary reads top to bottom: the TypeScript twin of
 * `backend/app/services/summaries/summary_envelope.ordered_sections`.
 *
 * The six envelope keys come first in a fixed order, then every other top-level key in the order
 * the model emitted it; `metadata` and `content_type_detected` are never sections and an empty
 * value is skipped. The Markdown exporter calls the Python function, `SummaryDisplay.svelte`
 * calls this one, and both are held to `backend/tests/fixtures/summary_shapes/*.json`
 * (`summarySections.test.ts`), so the card and the export cannot disagree about the order.
 */

/** The six keys every curated template promises, with the heading the export gives each. */
const KNOWN: ReadonlyArray<readonly [string, string]> = [
  ['bluf', 'BLUF'],
  ['brief_summary', 'Summary'],
  ['key_decisions', 'Key Decisions'],
  ['action_items', 'Action Items'],
  ['follow_up_items', 'Follow-up Items'],
  ['speakers_analysis', 'Speakers Analysis'],
];

const KNOWN_KEYS: ReadonlySet<string> = new Set(KNOWN.map(([key]) => key));
const KNOWN_TITLES: ReadonlyMap<string, string> = new Map(KNOWN);

/** Describe the summary rather than say anything in it; `content_type_detected` is a suggestion only. */
const NOT_SECTIONS: ReadonlySet<string> = new Set(['metadata', 'content_type_detected']);

export interface SummarySection {
  key: string;
  /** Fixed title of a known key, else the key Title Cased (`qa_panel` -> `Qa Panel`). */
  title: string;
  value: unknown;
  /** Whether `key` is one of the six envelope keys. */
  known: boolean;
}

const isCased = (ch: string): boolean => ch.toLowerCase() !== ch.toUpperCase();

/** Python's `str.title()`: a letter after a non-letter is upper-cased, every other letter lower-cased. */
function pythonTitle(text: string): string {
  let previousCased = false;
  let out = '';
  for (const ch of text) {
    const cased = isCased(ch);
    out += cased ? (previousCased ? ch.toLowerCase() : ch.toUpperCase()) : ch;
    previousCased = cased;
  }
  return out;
}

function titleFor(key: string): string {
  return KNOWN_TITLES.get(key) ?? pythonTitle(key.replace(/_/g, ' ').trim());
}

function isEmpty(value: unknown): boolean {
  if (value === null || value === undefined) return true;
  if (typeof value === 'string') return value.trim() === '';
  if (Array.isArray(value)) return value.length === 0;
  if (typeof value === 'object') return Object.keys(value as object).length === 0;
  return false;
}

export function orderedSections(summary: Record<string, unknown>): SummarySection[] {
  const sections: SummarySection[] = KNOWN.filter(
    ([key]) => key in summary && !isEmpty(summary[key])
  ).map(([key, title]) => ({ key, title, value: summary[key], known: true }));

  for (const [key, value] of Object.entries(summary)) {
    if (KNOWN_KEYS.has(key) || NOT_SECTIONS.has(key) || isEmpty(value)) continue;
    sections.push({ key, title: titleFor(key), value, known: false });
  }
  return sections;
}
