/**
 * Export button of the custom vocabulary panel (owner ruling 2026-12-18: wire
 * `GET /custom-vocabulary/export` into the UI). The route answers a JSON attachment.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const api = vi.hoisted(() => ({
  getVocabulary: vi.fn(),
  exportVocabulary: vi.fn(),
}));
vi.mock('$lib/api/asrSettings', () => ({ CustomVocabularyApi: api }));

const dl = vi.hoisted(() => ({ downloadBackup: vi.fn() }));
vi.mock('$lib/live/backupDownload', () => dl);

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock('$stores/toast', () => ({ toastStore: toast }));

vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import CustomVocabularySettings from './CustomVocabularySettings.svelte';

const EXPORT = 'settings.customVocabulary.export';

beforeEach(() => {
  vi.clearAllMocks();
  api.getVocabulary.mockResolvedValue([]);
});

describe('CustomVocabularySettings export', () => {
  it('downloads the exported JSON as custom_vocabulary.json', async () => {
    const blob = new Blob(['{"terms":[]}'], { type: 'application/json' });
    api.exportVocabulary.mockResolvedValue(blob);
    const { getByRole } = render(CustomVocabularySettings);

    await fireEvent.click(getByRole('button', { name: EXPORT }));

    await waitFor(() =>
      expect(dl.downloadBackup).toHaveBeenCalledWith(blob, 'custom_vocabulary.json')
    );
    expect(toast.success).toHaveBeenCalledTimes(1);
  });

  it('toasts an error and saves nothing when the export fails', async () => {
    api.exportVocabulary.mockRejectedValue(new Error('boom'));
    const { getByRole } = render(CustomVocabularySettings);

    await fireEvent.click(getByRole('button', { name: EXPORT }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(dl.downloadBackup).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
  });
});
