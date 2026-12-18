import { get } from 'svelte/store';
import { t } from '$stores/app/locale';
import { toastStore } from '$stores/app/toast';
import { uploadsStore } from '$stores/upload/uploads';
import type { UploadTranscriptionParams } from '$lib/services/uploadService';

/** Collections and tags the wizard chose; forwarded to every extracted-audio upload. */
export interface OrganizeParams {
  collectionIds?: string[];
  tagNames?: string[];
}

/**
 * Load the FFmpeg.wasm wrapper on first use.
 *
 * A static import pulled `@ffmpeg/ffmpeg` + `@ffmpeg/util` into the home-page
 * chunk, so every visitor downloaded the wrapper even though client-side audio
 * extraction is an opt-in path taken only for video uploads. The dynamic
 * `import()` moves it to its own chunk, fetched the first time a user actually
 * extracts. The module caches itself, so repeat calls are free.
 */
async function loadAudioExtractionService() {
  const { audioExtractionService } = await import('$lib/services/audioExtractionService');
  return audioExtractionService;
}

/**
 * Extract audio from one video in the background and queue the result. Never rejects: when
 * extraction fails (too large, a container the wasm core cannot read, out of memory) the
 * original video is queued instead, so the file is never dropped. Returns whether the
 * extracted audio was queued.
 */
export async function extractAndQueue(
  videoFile: File,
  transcriptionParams: UploadTranscriptionParams,
  organize: OrganizeParams = {}
): Promise<boolean> {
  try {
    const extractionService = await loadAudioExtractionService();
    const ea = await extractionService.extractAudio(videoFile);
    uploadsStore.addExtractedAudio(
      ea.blob,
      ea.filename,
      ea.metadata,
      ea.metadata.compressionRatio,
      transcriptionParams,
      organize.collectionIds,
      organize.tagNames
    );
    toastStore.success(
      get(t)('uploader.audioExtractedSuccess', { ratio: ea.metadata.compressionRatio })
    );
    return true;
  } catch {
    toastStore.warning(get(t)('uploader.failedToExtractAudio', { filename: videoFile.name }));
    uploadsStore.addFile(videoFile, transcriptionParams, organize.collectionIds, organize.tagNames);
    return false;
  }
}
