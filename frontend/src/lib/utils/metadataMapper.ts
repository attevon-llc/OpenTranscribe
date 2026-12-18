/** Size and duration estimates for audio extraction. */

import { DEFAULT_EXTRACTION_CONFIG } from '$lib/types/audioExtraction';

/**
 * Rough heuristic for a video's duration before its real metadata is available,
 * based on a typical size-to-duration ratio. Shared by the upload wizard and the
 * bulk extraction modal so both size estimates are derived the same way.
 * @param fileSizeBytes - Video file size in bytes
 * @returns Estimated duration in seconds
 */
export function estimateDurationFromFileSize(fileSizeBytes: number): number {
  return (fileSizeBytes / (1024 * 1024)) * 60;
}

/**
 * Estimate compressed audio size based on video duration
 * @param duration - Video duration in seconds
 * @param bitrate - Target audio bitrate in kbps. Defaults to
 *   `DEFAULT_EXTRACTION_CONFIG.bitrate` — the single source of truth for the
 *   real extraction bitrate (G3: two call sites previously hardcoded their own
 *   copy of this number, one of them wrong, and this default disagreed with
 *   both).
 * @returns Estimated audio file size in bytes
 */
export function estimateAudioSize(
  duration: number,
  bitrate: number = DEFAULT_EXTRACTION_CONFIG.bitrate
): number {
  // bitrate is in kbps, convert to bytes per second
  const bytesPerSecond = (bitrate * 1000) / 8;

  // Add 10% overhead for container format
  const overhead = 1.1;

  return Math.round(duration * bytesPerSecond * overhead);
}

/**
 * Calculate compression ratio
 * @param originalSize - Original video file size in bytes
 * @param compressedSize - Compressed audio file size in bytes
 * @returns Compression ratio as percentage (0-100)
 */
export function calculateCompressionRatio(originalSize: number, compressedSize: number): number {
  if (originalSize === 0) return 0;
  const ratio = ((originalSize - compressedSize) / originalSize) * 100;
  return Math.round(Math.max(0, Math.min(100, ratio)));
}
