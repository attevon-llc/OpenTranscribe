/**
 * `SummaryDisplay` draws a summary section by section in `orderedSections` order, so a template's
 * own keys (the Q&A panel's `Questions`, a stand-up's `participant_updates`) show up instead of
 * vanishing behind the fixed BLUF layout, and the card agrees with the Markdown export about
 * order (shared fixtures: `backend/tests/fixtures/summary_shapes/*.json`).
 *
 * `$t` is left unmocked on purpose: i18next is uninitialised here, so `$t('key')` returns the
 * raw key, which lets the tests assert on which heading rendered.
 */
import { readdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { render } from '@testing-library/svelte';

import SummaryDisplay from './SummaryDisplay.svelte';
import type { SummaryData } from '$lib/types/summary';

const FIXTURES = path.resolve(process.cwd(), '../backend/tests/fixtures/summary_shapes');

interface Shape {
  summary: SummaryData;
  sections: [string, string, boolean][];
}

const shapes: [string, Shape][] = readdirSync(FIXTURES)
  .filter((name) => name.endsWith('.json'))
  .sort()
  .map((name) => [name, JSON.parse(readFileSync(path.join(FIXTURES, name), 'utf-8')) as Shape]);

// The heading each known key renders under (the card's own copy, not the export's English title).
const KNOWN_HEADING: Record<string, string> = {
  bluf: 'summary.executiveSummary',
  brief_summary: 'summary.briefSummary',
  key_decisions: 'summary.keyDecisions',
  action_items: 'summary.actionItems',
  follow_up_items: 'summary.followUpItems',
  speakers_analysis: 'summary.speakerAnalysis',
};

const headings = (container: HTMLElement): string[] =>
  Array.from(container.querySelectorAll('h3.section-title')).map(
    (h) => h.textContent?.trim() ?? ''
  );

describe('SummaryDisplay section order', () => {
  it('reads the shape fixtures (an empty directory would pass vacuously)', () => {
    expect(shapes.length).toBeGreaterThanOrEqual(4);
  });

  it.each(shapes)('%s renders its sections in the shared order', (_name, shape) => {
    const { container } = render(SummaryDisplay, { props: { summary: shape.summary } });
    const expected = shape.sections.map(([key, title, known]) =>
      known ? KNOWN_HEADING[key] : title
    );
    expect(headings(container)).toEqual(expected);
  });
});

describe('SummaryDisplay template sections', () => {
  it('renders the Q&A panel prompt output: every question and answer is on the page', () => {
    // The exact shape QA_PANEL_PROMPT asks for.
    const summary: SummaryData = {
      Speakers: 'Ada Vance (moderator), Ben Ortiz',
      brief_summary: 'A panel on the roadmap.',
      Questions: [
        {
          Question: 'What ships first?',
          Answer: 'The importer ships first.',
          Speakers: 'Ada Vance',
          timestamp_range: '[00:10] - [02:00]',
        },
        {
          Question: 'Who owns support?',
          Answer: 'Ben owns support.',
          Speakers: 'Ben Ortiz',
          timestamp_range: '[02:00] - [03:30]',
        },
      ],
    };
    const { container, getByText } = render(SummaryDisplay, { props: { summary } });

    expect(headings(container)).toContain('Questions');
    expect(getByText('What ships first?')).toBeTruthy();
    expect(getByText('The importer ships first.')).toBeTruthy();
    expect(getByText('Who owns support?')).toBeTruthy();
    expect(getByText('Ben owns support.')).toBeTruthy();
    // Each question is its own block, so two entries never run together.
    expect(container.querySelectorAll('.list-item')).toHaveLength(2);
  });

  it('keeps a template extra section next to the six known ones (stand-up shape)', () => {
    const summary: SummaryData = {
      bluf: 'No blockers.',
      brief_summary: 'Short round.',
      participant_updates: [{ speaker: 'Cy', done: ['Shipped the parser'], blockers: [] }],
    };
    const { container, getByText } = render(SummaryDisplay, { props: { summary } });

    expect(headings(container)).toEqual([
      'summary.executiveSummary',
      'summary.briefSummary',
      'Participant Updates',
    ]);
    expect(getByText('Shipped the parser')).toBeTruthy();
  });

  it('never prints content_type_detected or empty envelope fillers', () => {
    const summary: SummaryData = {
      bluf: 'b',
      brief_summary: 's',
      key_decisions: [],
      action_items: [],
      follow_up_items: [],
      speakers_analysis: [],
      content_type_detected: 'meeting',
      metadata: { envelope_filled: ['key_decisions'] } as unknown as SummaryData['metadata'],
    };
    const { container, queryByText } = render(SummaryDisplay, { props: { summary } });

    expect(headings(container)).toEqual(['summary.executiveSummary', 'summary.briefSummary']);
    expect(queryByText(/meeting/)).toBeNull();
  });

  it('does not drop a known key whose value is not the shape its block expects', () => {
    const summary: SummaryData = {
      bluf: 'b',
      brief_summary: 's',
      key_decisions: 'We decided to wait.' as unknown as string[],
    };
    const { getByText } = render(SummaryDisplay, { props: { summary } });
    expect(getByText('We decided to wait.')).toBeTruthy();
  });

  it('keeps a plain string that sits beside objects in a list', () => {
    const summary: SummaryData = {
      mixed: ['plain note', { label: 'structured' }],
    };
    const { getByText } = render(SummaryDisplay, { props: { summary } });
    expect(getByText('plain note')).toBeTruthy();
    expect(getByText('structured')).toBeTruthy();
  });
});

describe('SummaryDisplay search highlighting', () => {
  it('numbers matches in reading order across known blocks and extra sections', () => {
    const summary: SummaryData = {
      // Emitted extras-first on purpose: the card still reads known keys first.
      Questions: [{ Question: 'Budget?', Answer: 'The budget holds.' }],
      brief_summary: 'The budget is the topic.',
      bluf: 'Budget approved.',
    };
    const { container } = render(SummaryDisplay, {
      props: { summary, searchQuery: 'budget', currentMatchIndex: 0 },
    });

    const marks = Array.from(container.querySelectorAll('mark'));
    expect(marks.map((m) => m.getAttribute('data-match-index'))).toEqual(['0', '1', '2', '3']);
    expect(marks[0]?.textContent).toBe('Budget');
    expect(marks[0]?.classList.contains('current-match')).toBe(true);
    expect(container.querySelectorAll('mark.current-match')).toHaveLength(1);
  });
});

describe('SummaryDisplay template line', () => {
  const stamped = (): SummaryData => ({
    bluf: 'b',
    brief_summary: 's',
    metadata: {
      template: {
        uuid: 'u',
        name: 'Stand-up Notes',
        content_type: 'standup',
        prompt_text_sha256: 'x',
      },
    } as SummaryData['metadata'],
  });

  it('names the template that made the summary', () => {
    const { getByTestId, queryByTestId } = render(SummaryDisplay, {
      props: { summary: stamped(), templateOutdated: false },
    });
    expect(getByTestId('summary-template')).toBeTruthy();
    expect(queryByTestId('summary-template-outdated')).toBeNull();
  });

  it('discloses that the template was edited since, and only then', () => {
    const { getByTestId } = render(SummaryDisplay, {
      props: { summary: stamped(), templateOutdated: true },
    });
    expect(getByTestId('summary-template-outdated').textContent).toContain(
      'summary.templateOutdated'
    );
  });

  it('shows no template line for a summary with no stamp', () => {
    const { queryByTestId } = render(SummaryDisplay, {
      props: { summary: { bluf: 'b', brief_summary: 's' } },
    });
    expect(queryByTestId('summary-template')).toBeNull();
  });
});
