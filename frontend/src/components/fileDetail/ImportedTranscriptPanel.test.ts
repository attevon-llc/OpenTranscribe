import { describe, expect, it, vi } from 'vitest';
import { render } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import ImportedTranscriptPanel from './ImportedTranscriptPanel.svelte';

describe('ImportedTranscriptPanel', () => {
  it('says there is no media and where the text came from', () => {
    const { getByTestId } = render(ImportedTranscriptPanel, {
      file: { import_format: 'SubRip (SRT)', upload_time: '2026-12-07T10:00:00Z' },
    });
    expect(getByTestId('imported-transcript-panel').textContent).toContain('nothing to play');
    expect(getByTestId('imported-source').textContent).toContain('SubRip (SRT)');
  });

  it('leaves the source line out when the format is unknown', () => {
    const { queryByTestId } = render(ImportedTranscriptPanel, {
      file: { import_format: null, upload_time: '2026-12-07T10:00:00Z' },
    });
    expect(queryByTestId('imported-source')).toBeNull();
  });
});
