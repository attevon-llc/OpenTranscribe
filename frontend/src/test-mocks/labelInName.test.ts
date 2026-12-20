import { describe, it, expect } from 'vitest';
import { labelInName, labelInNameMismatches } from './labelInName';

describe('labelInName (the axe rule the e2e gate runs)', () => {
  it('accepts a name that holds the visible words in order', () => {
    expect(labelInName('Upload Date', 'Sort by: Upload Date')).toBe(true);
    expect(labelInName('Delete forever', 'Delete forever: interview.wav')).toBe(true);
  });

  it('rejects the defects D-029 found', () => {
    expect(labelInName('A Admin User', 'Open user menu for settings')).toBe(false);
    expect(labelInName('Delete forever', 'Delete interview.wav forever')).toBe(false);
    expect(labelInName('1 Media', 'Media (step 1 of 6)')).toBe(false);
    expect(labelInName('7', 'View notifications and alerts (7 unread)')).toBe(false);
    expect(labelInName('−1 s', 'Move the time 1 second earlier')).toBe(false);
  });

  it('does not count a number that only appears in parentheses', () => {
    expect(labelInName('3', 'Alerts, 3 unread')).toBe(true);
    expect(labelInName('3', 'Alerts (3 unread)')).toBe(false);
  });

  it('skips a lone symbol and an empty label', () => {
    expect(labelInName('?', 'Keyboard shortcuts')).toBe(true);
    expect(labelInName('', 'Close')).toBe(true);
  });

  it('lists the offending controls under a root', () => {
    document.body.innerHTML =
      '<button aria-label="Open menu">Ada</button><button aria-label="Save now">Save</button>';
    expect(labelInNameMismatches(document.body)).toEqual(['"Ada" is not in "Open menu"']);
  });
});
