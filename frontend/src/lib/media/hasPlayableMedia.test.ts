import { describe, expect, it } from 'vitest';
import { hasPlayableMedia, isImportedTranscript } from './hasPlayableMedia';

describe('hasPlayableMedia', () => {
  it('is false only for an imported transcript', () => {
    expect(hasPlayableMedia({ source_kind: 'import' })).toBe(false);
    expect(isImportedTranscript({ source_kind: 'import' })).toBe(true);
  });

  it.each([{ source_kind: null }, { source_kind: 'upload' }, { source_kind: 'url' }, {}])(
    'is true for a file that arrived as media (%j)',
    (file) => {
      expect(hasPlayableMedia(file)).toBe(true);
      expect(isImportedTranscript(file)).toBe(false);
    }
  );

  it('does not hide the player while the file is still loading', () => {
    expect(hasPlayableMedia(null)).toBe(true);
    expect(hasPlayableMedia(undefined)).toBe(true);
  });
});
