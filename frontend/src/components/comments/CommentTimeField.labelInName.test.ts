/**
 * The two "-1 s" / "+1 s" nudge buttons show a short amount and carry a longer aria-label.
 * WCAG 2.5.3 (Label in Name): the label has to hold the visible amount, or a voice-control
 * user who says "plus one s" gets nothing (defect D-029).
 */
import { describe, it, expect, vi } from 'vitest';
import { render } from '@testing-library/svelte';
import CommentTimeField from './CommentTimeField.svelte';
import { labelInNameMismatches } from '$testMocks/labelInName';

vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

describe('CommentTimeField nudge buttons', () => {
  it('name their visible amount', () => {
    const { container } = render(CommentTimeField, { props: { value: 5, currentTime: 5 } });
    const nudges = container.querySelectorAll<HTMLButtonElement>('button.nudge');
    expect(Array.from(nudges, (b) => b.textContent?.trim())).toEqual(['−1 s', '+1 s']);
    expect(labelInNameMismatches(container)).toEqual([]);
  });
});
