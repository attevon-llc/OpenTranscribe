import { describe, expect, it } from 'vitest';
import { searchProfiles, type ProfileOption } from '$lib/live/profileSearch';

const profiles: ProfileOption[] = [
  { uuid: 'p-1', name: 'Ada Lovelace' },
  { uuid: 'p-2', name: 'Grace Hopper' },
  { uuid: 'p-3', name: 'Adam Smith' },
  { uuid: 'p-4', name: 'Édith Piaf' },
];

describe('searchProfiles', () => {
  it('matches a name by any part, ignoring case', () => {
    expect(searchProfiles(profiles, 'ada').map((p) => p.uuid)).toEqual(['p-1', 'p-3']);
    expect(searchProfiles(profiles, 'HOPPER').map((p) => p.uuid)).toEqual(['p-2']);
  });

  it('puts names that start with the query first', () => {
    expect(searchProfiles(profiles, 'lace').map((p) => p.uuid)).toEqual(['p-1']);
    const sorted = searchProfiles(
      [
        { uuid: 'x', name: 'Mada' },
        { uuid: 'y', name: 'Ada' },
      ],
      'ada'
    );
    expect(sorted.map((p) => p.uuid)).toEqual(['y', 'x']);
  });

  it('ignores accents, as people type without them', () => {
    expect(searchProfiles(profiles, 'edith').map((p) => p.uuid)).toEqual(['p-4']);
  });

  it('returns nothing for a blank query and caps the list', () => {
    expect(searchProfiles(profiles, '   ')).toEqual([]);
    const many = Array.from({ length: 50 }, (_, i) => ({ uuid: `u${i}`, name: `Alex ${i}` }));
    expect(searchProfiles(many, 'alex')).toHaveLength(20);
  });
});
