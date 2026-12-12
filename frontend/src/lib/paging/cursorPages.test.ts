import { describe, expect, it } from 'vitest';
import {
  currentCursor,
  firstPage,
  hasPrevious,
  nextPage,
  pageNumber,
  previousPage,
} from './cursorPages';

describe('cursorPages', () => {
  it('starts on page 1 with no cursor and nothing before it', () => {
    const p = firstPage();
    expect(currentCursor(p)).toBeNull();
    expect(pageNumber(p)).toBe(1);
    expect(hasPrevious(p)).toBe(false);
    expect(previousPage(p)).toEqual(p);
  });

  it('walks forward with each next_cursor and back to the cursor each page was loaded with', () => {
    let p = nextPage(firstPage(), 'c2');
    p = nextPage(p, 'c3');
    expect([currentCursor(p), pageNumber(p), hasPrevious(p)]).toEqual(['c3', 3, true]);
    p = previousPage(p);
    expect(currentCursor(p)).toBe('c2');
    p = previousPage(p);
    expect(currentCursor(p)).toBeNull();
  });

  it('forgets the pages ahead when it goes forward from an earlier page', () => {
    let p = nextPage(nextPage(firstPage(), 'c2'), 'c3');
    p = nextPage(previousPage(previousPage(p)), 'other');
    expect(p.cursors).toEqual([null, 'other']);
    expect(currentCursor(p)).toBe('other');
  });
});
