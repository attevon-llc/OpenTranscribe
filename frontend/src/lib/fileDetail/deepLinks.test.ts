import { describe, it, expect } from 'vitest';
import { opensSummaryView, searchQueryFromSearch, seekTimeFromSearch } from './deepLinks';

describe('opensSummaryView', () => {
  it('is true only for view=summary, with or without a section', () => {
    expect(opensSummaryView('?view=summary')).toBe(true);
    expect(opensSummaryView('?view=summary&section=3')).toBe(true);
    expect(opensSummaryView('?view=transcript')).toBe(false);
    expect(opensSummaryView('?t=12')).toBe(false);
    expect(opensSummaryView('')).toBe(false);
  });
});

describe('seekTimeFromSearch', () => {
  it('reads a non-negative number of seconds, else null', () => {
    expect(seekTimeFromSearch('?t=12.5')).toBe(12.5);
    expect(seekTimeFromSearch('?t=0')).toBe(0);
    expect(seekTimeFromSearch('?t=-3')).toBeNull();
    expect(seekTimeFromSearch('?t=abc')).toBeNull();
    expect(seekTimeFromSearch('?view=summary')).toBeNull();
  });
});

describe('searchQueryFromSearch', () => {
  it('reads the query with its syntax intact, else null', () => {
    expect(searchQueryFromSearch('?q=%22next+quarter%22+-budget&t=4')).toBe(
      '"next quarter" -budget'
    );
    expect(searchQueryFromSearch('?q=%20%20')).toBeNull();
    expect(searchQueryFromSearch('?t=4')).toBeNull();
  });
});
