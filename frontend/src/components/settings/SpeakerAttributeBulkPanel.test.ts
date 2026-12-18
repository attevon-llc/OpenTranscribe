import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/svelte';

vi.mock('$lib/axios');

vi.mock('$stores/toast');

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).keyColonVarsLocale()
);

import axiosInstance from '$lib/axios';
import SpeakerAttributeBulkPanel from './SpeakerAttributeBulkPanel.svelte';

describe('SpeakerAttributeBulkPanel', () => {
  beforeEach(() => vi.clearAllMocks());

  it('requests migration status and offers the run button when files are pending', async () => {
    vi.mocked(axiosInstance.get).mockResolvedValue({
      data: { pending_files: 3, total_files: 10, progress: null },
    });
    render(SpeakerAttributeBulkPanel);
    expect(
      await screen.findByRole('button', { name: 'settings.speakerAttributes.runDetection' })
    ).toBeEnabled();
    expect(axiosInstance.get).toHaveBeenCalledWith('/speaker-attributes/migration/status');
  });
});
