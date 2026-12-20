/**
 * The user button shows the person's name and carries a longer aria-label. WCAG 2.5.3 (Label in
 * Name): the label has to hold the visible name, and the avatar initial must not add a stray
 * letter to the visible text ("A Admin User") that the label cannot contain (defect D-029, one
 * node on every authenticated page).
 */
import { describe, it, expect, vi } from 'vitest';
import { render } from '@testing-library/svelte';

vi.mock('$lib/edition', () => ({ isCloudEdition: false }));
vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import UserDropdown from './UserDropdown.svelte';
import { labelInNameMismatches } from '$testMocks/labelInName';

const button = (container: HTMLElement) =>
  container.querySelector<HTMLButtonElement>('.user-button') as HTMLButtonElement;

describe('UserDropdown button', () => {
  it('has the name as its only visible text and starts its label with it', () => {
    const { container } = render(UserDropdown, { user: { full_name: 'Ada Lovelace' } });
    expect(button(container).textContent?.trim()).toBe('Ada Lovelace');
    expect(button(container).getAttribute('aria-label')).toMatch(/^Ada Lovelace, /);
    expect(labelInNameMismatches(container)).toEqual([]);
  });

  it('draws the initial from CSS, not from the text', () => {
    const { container } = render(UserDropdown, { user: { full_name: 'ada lovelace' } });
    const avatar = container.querySelector<HTMLElement>('.user-avatar');
    expect(avatar?.getAttribute('data-initial')).toBe('A');
    expect(avatar?.textContent).toBe('');
    expect(avatar?.getAttribute('aria-hidden')).toBe('true');
  });

  it('falls back to the generic user name and a U avatar', () => {
    const { container } = render(UserDropdown, { user: null });
    expect(button(container).textContent?.trim()).toBe('User');
    expect(container.querySelector('.user-avatar')?.getAttribute('data-initial')).toBe('U');
    expect(labelInNameMismatches(container)).toEqual([]);
  });
});
