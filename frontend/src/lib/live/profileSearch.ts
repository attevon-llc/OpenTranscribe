/**
 * The local search behind "Name this speaker": the profiles the page already loaded, filtered
 * by what the user types. Accent- and case-insensitive; names that start with the query come
 * first. Nothing is fetched per keystroke.
 */

export interface ProfileOption {
  uuid: string;
  name: string;
}

const MAX_RESULTS = 20;

const fold = (text: string): string =>
  text.normalize('NFD').replace(/\p{M}/gu, '').toLocaleLowerCase().trim();

export function searchProfiles(profiles: readonly ProfileOption[], query: string): ProfileOption[] {
  const needle = fold(query);
  if (needle === '') return [];
  const hits = profiles
    .map((profile) => ({ profile, at: fold(profile.name).indexOf(needle) }))
    .filter((hit) => hit.at >= 0);
  hits.sort((a, b) => Number(a.at !== 0) - Number(b.at !== 0));
  return hits.slice(0, MAX_RESULTS).map((hit) => hit.profile);
}
