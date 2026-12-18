import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const mockGet = vi.hoisted(() => vi.fn());
vi.mock('$lib/axios', () => ({
  default: { get: mockGet },
  isRequestCancelled: () => false,
}));
vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);

import SearchFacets from './SearchFacets.svelte';

const facets = {
  speakers: [
    { key: 'Ann', count: 4 },
    { key: 'Bob', count: 2 },
  ],
  tags: [],
  languages: [{ key: 'en', count: 5 }],
  file_types: [{ key: 'audio', count: 5 }],
  collections: [{ uuid: 'c-1', name: 'Board', count: 3 }],
  dates: [
    { key: '2026-01-01T00:00:00.000Z', count: 4 },
    { key: '2026-02-01T00:00:00.000Z', count: 2 },
  ],
};

beforeEach(() => {
  vi.useFakeTimers();
  mockGet.mockResolvedValue({ data: facets });
});
afterEach(() => {
  vi.useRealTimers();
  mockGet.mockReset();
});

async function mount(props: Record<string, unknown> = {}, onFilter = vi.fn()) {
  const result = render(SearchFacets, {
    props: { params: { q: 'budget' }, ...props },
    events: { filter: (e: CustomEvent) => onFilter(e.detail) },
  } as never);
  await vi.advanceTimersByTimeAsync(300);
  await waitFor(() => expect(result.container.querySelector('[data-testid="facet-speakers"]')));
  return result;
}

describe('SearchFacets', () => {
  it('requests the facets of the current query once, after the debounce', async () => {
    await mount();
    expect(mockGet).toHaveBeenCalledTimes(1);
    expect(mockGet.mock.calls[0]![0]).toBe('/search/facets');
    expect(mockGet.mock.calls[0]![1].params).toEqual({ q: 'budget' });
  });

  it('shows file counts per value and hides facets with no values', async () => {
    const { container } = await mount();
    const speakers = container.querySelector('[data-testid="facet-speakers"]')!;
    expect(speakers.textContent).toContain('Ann');
    expect(speakers.textContent).toContain('4');
    expect(container.querySelector('[data-testid="facet-tags"]')).toBeNull();
  });

  it('dispatches the toggled selection, keeping what is already selected', async () => {
    const onFilter = vi.fn();
    const { container } = await mount({ selectedSpeakers: ['Ann'] }, onFilter);
    const buttons = container.querySelectorAll('[data-testid="facet-speakers"] button');
    await fireEvent.click(buttons[1]!);
    expect(onFilter).toHaveBeenCalledWith({ speaker: ['Ann', 'Bob'] });
    await fireEvent.click(buttons[0]!);
    expect(onFilter).toHaveBeenLastCalledWith({ speaker: [] });
  });

  it('picks a month as a whole-month date range', async () => {
    const onFilter = vi.fn();
    const { container } = await mount({}, onFilter);
    await fireEvent.click(container.querySelector('[data-testid="facet-dates"] .bar-row')!);
    const { dates } = onFilter.mock.calls[0]![0];
    expect(dates.from.toISOString().slice(0, 10)).toBe('2026-02-01');
    expect(dates.to.toISOString().slice(0, 10)).toBe('2026-02-28');
  });

  it('says so when the facets cannot be loaded', async () => {
    mockGet.mockRejectedValue(new Error('down'));
    const { findByText } = render(SearchFacets, { props: { params: { q: 'x' } } });
    await vi.advanceTimersByTimeAsync(300);
    expect(await findByText('searchFacets.unavailable')).toBeTruthy();
  });
});
