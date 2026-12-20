/**
 * WCAG 2.5.3 Label in Name for the copy that is both a control's visible text and the start of
 * its `aria-label` (defect D-029). The e2e a11y gate checks English only; this reads every
 * shipped locale so a translation that moves the visible words out of the name fails here.
 */
import { readdirSync, readFileSync } from 'fs';
import { resolve } from 'path';
import { describe, it, expect } from 'vitest';
import { labelInName } from '$testMocks/labelInName';

const DIR = resolve(__dirname, 'locales');
const LOCALES = readdirSync(DIR)
  .filter((f) => f.endsWith('.json'))
  .map((f) => f.replace('.json', ''));
const load = (locale: string): Record<string, string> =>
  JSON.parse(readFileSync(resolve(DIR, `${locale}.json`), 'utf8'));
const fill = (text: string, vars: Record<string, string | number>) =>
  Object.entries(vars).reduce((out, [k, v]) => out.replaceAll(`{{${k}}}`, String(v)), text);

describe('visible text is inside the accessible name, in every locale', () => {
  it('found the twelve locales', () => {
    expect(LOCALES).toHaveLength(12);
  });

  it.each(LOCALES)('%s: trash "Delete forever" button', (locale) => {
    const m = load(locale);
    const name = fill(m['trash.deleteForeverLabel'] ?? '', { name: 'interview.wav' });
    expect(labelInName(m['trash.deleteForever'] ?? '', name)).toBe(true);
  });

  it.each(LOCALES)('%s: the unread count badge is in the notifications name', (locale) => {
    const name = fill(load(locale)['nav.notificationsWithUnread'] ?? '', { count: 7 });
    expect(labelInName('7', name)).toBe(true);
  });

  it.each(LOCALES)('%s: the reprocess step number is in the step name', (locale) => {
    const name = fill(load(locale)['reprocess.stepAria'] ?? '', { label: 'Models', step: 2 });
    expect(labelInName('2', name)).toBe(true);
  });

  it.each(LOCALES)('%s: the time nudge buttons name their visible amount', (locale) => {
    const m = load(locale);
    expect(
      labelInName(m['comments.timeNudgeBackShort'] ?? '', m['comments.timeNudgeBack'] ?? '')
    ).toBe(true);
    expect(
      labelInName(m['comments.timeNudgeForwardShort'] ?? '', m['comments.timeNudgeForward'] ?? '')
    ).toBe(true);
  });
});
