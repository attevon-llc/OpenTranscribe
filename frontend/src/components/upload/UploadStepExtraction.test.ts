/**
 * DEFECT THIS CATCHES (G3): `UploadStepExtraction` hardcoded the audio-size
 * estimate's bitrate to 32 kbps instead of reading the actually-configured
 * 64 kbps (`DEFAULT_EXTRACTION_CONFIG.bitrate`, the value real extraction
 * uses), so the wizard showed an estimate half of what extraction produces.
 * The test asserts against the config value rather than a copied literal, so a
 * future change to the configured bitrate cannot silently desync the estimate.
 */

import { describe, it, expect, vi } from 'vitest';
import { render } from '@testing-library/svelte';
import { estimateAudioSize, estimateDurationFromFileSize } from '$lib/utils/metadataMapper';
import { formatFileSize } from '$lib/utils/formatting';
import { DEFAULT_EXTRACTION_CONFIG } from '$lib/types/audioExtraction';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLookupLocale()
);

import UploadStepExtraction from './UploadStepExtraction.svelte';

function videoFile(sizeBytes: number): File {
  const file = new File([new Uint8Array(1)], 'clip.mp4', { type: 'video/mp4' });
  Object.defineProperty(file, 'size', { value: sizeBytes });
  return file;
}

describe('UploadStepExtraction size estimate', () => {
  it('estimates the audio size from DEFAULT_EXTRACTION_CONFIG.bitrate', () => {
    const file = videoFile(200 * 1024 * 1024); // 200MB

    const expectedDuration = estimateDurationFromFileSize(file.size);
    const expectedAudioSize = estimateAudioSize(
      expectedDuration,
      DEFAULT_EXTRACTION_CONFIG.bitrate
    );

    const { container } = render(UploadStepExtraction, { props: { file, choice: 'extract' } });

    const audioValue = container.querySelector('.comparison-value.audio');
    expect(audioValue?.textContent).toBe(formatFileSize(expectedAudioSize));
  });

  it('control: shows the raw video size unchanged', () => {
    const file = videoFile(200 * 1024 * 1024);

    const { container } = render(UploadStepExtraction, { props: { file, choice: 'extract' } });

    const videoValue = container.querySelector('.comparison-value.video');
    expect(videoValue?.textContent).toBe(formatFileSize(file.size));
  });
});
