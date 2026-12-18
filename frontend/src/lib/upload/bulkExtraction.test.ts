import { describe, it, expect, vi, beforeEach } from 'vitest';

const addExtractedAudio = vi.hoisted(() => vi.fn());
const addFile = vi.hoisted(() => vi.fn());
const extractAudio = vi.hoisted(() => vi.fn());
vi.mock('$stores/upload/uploads', () => ({ uploadsStore: { addExtractedAudio, addFile } }));
vi.mock('$stores/app/toast', async () =>
  (await import('$testMocks/serviceMocks')).toastStoreMock()
);
vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());
vi.mock('$lib/services/audioExtractionService', () => ({
  audioExtractionService: { extractAudio },
}));

import { extractAndQueue } from './bulkExtraction';

describe('extractAndQueue', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    extractAudio.mockResolvedValue({
      blob: new Blob(['a']),
      filename: 'a.mp3',
      metadata: { compressionRatio: 3 },
    });
  });

  it('queues the extracted audio with the wizard collections and tags', async () => {
    const params = { voiceprintConsent: 'granted' as const };
    await extractAndQueue(new File(['x'], 'v.mp4'), params as never, {
      collectionIds: ['c1'],
      tagNames: ['t1'],
    });
    expect(addExtractedAudio).toHaveBeenCalledWith(
      expect.any(Blob),
      'a.mp3',
      expect.anything(),
      3,
      params,
      ['c1'],
      ['t1']
    );
  });

  it('uploads the original video when extraction fails, instead of dropping it', async () => {
    extractAudio.mockRejectedValue(new Error('FILE_TOO_LARGE'));
    const params = { voiceprintConsent: 'granted' as const };
    const video = new File(['x'], 'v.mp4');

    const queuedAudio = await extractAndQueue(video, params as never, {
      collectionIds: ['c1'],
      tagNames: ['t1'],
    });

    expect(queuedAudio).toBe(false);
    expect(addExtractedAudio).not.toHaveBeenCalled();
    expect(addFile).toHaveBeenCalledWith(video, params, ['c1'], ['t1']);
  });
});
