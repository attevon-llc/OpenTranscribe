import { describe, it, expect, vi } from 'vitest';
import { render, fireEvent } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLookupLocale()
);

import SearchSyntaxHelp from './SearchSyntaxHelp.svelte';

describe('SearchSyntaxHelp', () => {
  it('is closed until the ? button is pressed, and lists every documented operator', async () => {
    const { getByRole, queryByRole } = render(SearchSyntaxHelp);
    const button = getByRole('button');
    expect(button.getAttribute('aria-expanded')).toBe('false');
    expect(queryByRole('region')).toBeNull();

    await fireEvent.click(button);
    expect(button.getAttribute('aria-expanded')).toBe('true');
    // anchoredPanel portals the panel to <body>, outside the component's container.
    const text = getByRole('region').textContent ?? '';
    for (const example of [
      '-budget',
      'OR',
      'speaker:',
      'tag:',
      'collection:',
      'date:',
      'type:',
      'lang:',
    ]) {
      expect(text).toContain(example);
    }
  });

  it('closes on Escape and on a click outside', async () => {
    const { getByRole, queryByRole } = render(SearchSyntaxHelp);
    const button = getByRole('button');
    await fireEvent.click(button);
    await fireEvent.keyDown(window, { key: 'Escape' });
    expect(queryByRole('region')).toBeNull();

    await fireEvent.click(button);
    await fireEvent.click(document.body);
    expect(queryByRole('region')).toBeNull();
  });
});
