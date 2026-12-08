/**
 * Media URL Service - Secure presigned URL management
 *
 * This module handles fetching and caching presigned URLs for media streaming.
 * Presigned URLs are the industry standard (AWS S3, Google Cloud Storage, Azure)
 * for secure content delivery with time-limited access.
 *
 * Features:
 * - Automatic URL caching with expiration tracking
 * - URL refresh before expiration for long playback
 * - Batch fetching for gallery thumbnails (reduces API calls)
 */

import axiosInstance from '$lib/axios';

/**
 * What a media stream URL serves: the original, the original's own picture re-wrapped as HLS
 * with its sound re-encoded ('remuxed': the browser must decode that picture itself), an
 * H.264/AAC transcode of a video no browser decodes ('transcoded'), a playable copy of an audio
 * original no browser decodes ('converted'), the audio track of a video ('audio_only'), the
 * original because the transcoder is not reachable ('unavailable': the player says so and offers
 * the download), or the copy whose redacted passages are muted or toned over ('redacted').
 * Null for thumbnails.
 */
export type PlaybackMode =
  | 'original'
  | 'remuxed'
  | 'transcoded'
  | 'converted'
  | 'audio_only'
  | 'unavailable'
  | 'redacted';

/** `progressive` is a presigned object URL; `hls` is a playback session's playlist URL. */
export type PlaybackDelivery = 'progressive' | 'hls';

/** Why a playback session is being opened (the `reason` of `POST /files/{id}/playback-session`). */
export type PlaybackSessionReason = 'server_route' | 'client_codec' | 'media_error' | 'expired';

interface StreamUrlResponse {
  url: string;
  expires_in: number;
  content_type: string;
  playback?: PlaybackMode | null;
  /** Absent on a server that predates playback sessions: progressive. */
  delivery?: PlaybackDelivery;
  /** RFC 6381 type of the stored original (`video/mp4; codecs="..."`), for the client check. */
  mime?: string | null;
  is_public: boolean;
}

/** The 202 a stream URL request gets while the redacted copy renders. */
interface PreparingResponse {
  status: 'preparing';
  forced: boolean;
  retry_after: number;
}

/**
 * The redacted copy is still rendering. `forced` is the administrator's mask: playback is
 * blocked until it is ready. Otherwise it is the reader's own opt-in and the original can be
 * played instead (`getMediaStreamUrl(..., { redact: false })`, the owner's audited reveal).
 */
export class MediaPreparingError extends Error {
  constructor(readonly forced: boolean) {
    super('The redacted media is still being prepared');
    this.name = 'MediaPreparingError';
  }
}

// How long to wait for the redacted copy before handing the choice to the reader.
const PREPARING_POLL_LIMIT = 20;

interface PlaybackSessionResponse {
  url: string;
  playback: PlaybackMode;
  delivery: 'hls';
  /** RFC 6381 type of what the session streams (a remuxed picture), for the client check. */
  mime?: string | null;
  expires_in: number;
}

/** The server has no free transcode slot (`503`, code `playback_busy`). */
export class PlaybackBusyError extends Error {
  constructor() {
    super('playback_busy');
    this.name = 'PlaybackBusyError';
  }
}

export type MediaType = 'video' | 'thumbnail' | 'audio';

export interface CachedUrlInfo {
  url: string;
  expiresAt: number;
  contentType: string;
  playback: PlaybackMode | null;
  delivery: PlaybackDelivery;
  mime: string | null;
}

// In-memory cache for presigned URLs with expiration tracking
const urlCache = new Map<string, CachedUrlInfo>();

// Safety buffer: refresh URLs 30 seconds before expiration
const EXPIRY_BUFFER_MS = 30000;

/**
 * Generate a cache key for a file and media type
 */
function getCacheKey(fileId: string, mediaType: MediaType): string {
  return `${fileId}-${mediaType}`;
}

/**
 * Get a presigned URL for secure media streaming.
 *
 * This is the primary method for accessing media files. It:
 * 1. Returns cached URL if still valid
 * 2. Fetches a new presigned URL from the backend if cache expired
 * 3. Caches the new URL for subsequent requests
 * @param fileId - UUID of the media file
 * @param mediaType - Type of media: 'video', 'thumbnail', or 'audio'
 * @returns Presigned URL string
 * @throws {Error} if fetching fails
 */
export async function getMediaStreamUrl(
  fileId: string,
  mediaType: MediaType = 'video',
  options: { redact?: boolean } = {}
): Promise<string> {
  const redact = options.redact ?? true;
  const cacheKey = getCacheKey(fileId, mediaType);
  const cached = urlCache.get(cacheKey);
  const now = Date.now();

  // Return cached URL if not expired (with safety buffer)
  if (redact && cached && cached.expiresAt > now + EXPIRY_BUFFER_MS) {
    return cached.url;
  }

  // Fetch new presigned URL from backend
  const { url, expires_in, content_type, playback, delivery, mime } = await requestStreamUrl(
    fileId,
    mediaType,
    redact
  );

  // Cache with expiration timestamp
  urlCache.set(cacheKey, {
    url,
    expiresAt: now + expires_in * 1000,
    contentType: content_type,
    playback: playback ?? null,
    delivery: delivery ?? 'progressive',
    mime: mime ?? null,
  });

  return url;
}

function isPlaybackBusy(error: unknown): boolean {
  const response = (
    error as { response?: { status?: number; data?: { detail?: { code?: string } } } }
  ).response;
  return response?.status === 503 && response.data?.detail?.code === 'playback_busy';
}

/** One stream-URL request, waiting out the 202 the redacted copy answers with while it renders. */
async function requestStreamUrl(
  fileId: string,
  mediaType: MediaType,
  redact: boolean
): Promise<StreamUrlResponse> {
  for (let attempt = 0; ; attempt += 1) {
    let response;
    try {
      response = await axiosInstance.get<StreamUrlResponse | PreparingResponse>(
        `/files/${fileId}/stream-url`,
        { params: redact ? { media_type: mediaType } : { media_type: mediaType, redact: false } }
      );
    } catch (error) {
      // A full engine is not a missing file: the page shows "busy" with a retry.
      if (isPlaybackBusy(error)) throw new PlaybackBusyError();
      throw error;
    }
    if (response.status !== 202) return response.data as StreamUrlResponse;
    const pending = response.data as PreparingResponse;
    if (attempt + 1 >= PREPARING_POLL_LIMIT) throw new MediaPreparingError(pending.forced);
    await new Promise((resolve) => setTimeout(resolve, Math.max(1, pending.retry_after) * 1000));
  }
}

/**
 * Open an HLS playback session for a file and make it the cached video URL.
 *
 * The browser asks for one when its own check says the original cannot play (`client_codec`),
 * when a direct source fails to decode (`media_error`), and when a session's token has expired
 * (`expired`). The server decides the route again from its stored profile.
 * @throws {PlaybackBusyError} when the server has no free transcode slot.
 */
export async function openPlaybackSession(
  fileId: string,
  reason: PlaybackSessionReason
): Promise<string> {
  let data: PlaybackSessionResponse;
  try {
    ({ data } = await axiosInstance.post<PlaybackSessionResponse>(
      `/files/${fileId}/playback-session`,
      { reason }
    ));
  } catch (error) {
    if ((error as { response?: { status?: number } }).response?.status === 503) {
      throw new PlaybackBusyError();
    }
    throw error;
  }
  urlCache.set(getCacheKey(fileId, 'video'), {
    url: data.url,
    expiresAt: Date.now() + data.expires_in * 1000,
    contentType: '',
    playback: data.playback,
    delivery: data.delivery,
    mime: data.mime ?? null,
  });
  return data.url;
}

/**
 * Get cached URL info including content type.
 * Returns null if not cached or expired.
 */
export function getCachedUrlInfo(fileId: string, mediaType: MediaType): CachedUrlInfo | null {
  const cacheKey = getCacheKey(fileId, mediaType);
  const cached = urlCache.get(cacheKey);
  const now = Date.now();

  if (cached && cached.expiresAt > now + EXPIRY_BUFFER_MS) {
    return cached;
  }

  return null;
}

/**
 * Clear cached URLs for a specific file or all files.
 *
 * Use this when:
 * - User logs out (clear all)
 * - File is deleted (clear specific file)
 * - File access changes (clear specific file)
 * @param fileId - Optional file UUID. If not provided, clears all cached URLs.
 */
export function clearMediaUrlCache(fileId?: string): void {
  if (fileId) {
    urlCache.delete(`${fileId}-video`);
    urlCache.delete(`${fileId}-thumbnail`);
    urlCache.delete(`${fileId}-audio`);
  } else {
    urlCache.clear();
  }
}

/**
 * Batch fetch presigned URLs for multiple files.
 *
 * Optimized for gallery views where many thumbnails need to be loaded.
 * - Checks cache first to avoid redundant API calls
 * - Fetches uncached URLs in parallel
 * - Handles individual failures gracefully (doesn't fail entire batch)
 * @param fileIds - Array of file UUIDs
 * @param mediaType - Type of media (default: 'thumbnail' for gallery use)
 * @returns Map of fileId -> presigned URL
 */
export async function getMediaStreamUrlsBatch(
  fileIds: string[],
  mediaType: MediaType = 'thumbnail'
): Promise<Map<string, string>> {
  const results = new Map<string, string>();
  const uncached: string[] = [];
  const now = Date.now();

  // Check cache first
  for (const fileId of fileIds) {
    const cacheKey = getCacheKey(fileId, mediaType);
    const cached = urlCache.get(cacheKey);
    if (cached && cached.expiresAt > now + EXPIRY_BUFFER_MS) {
      results.set(fileId, cached.url);
    } else {
      uncached.push(fileId);
    }
  }

  // Fetch uncached URLs in parallel
  if (uncached.length > 0) {
    const fetchPromises = uncached.map(async (fileId) => {
      try {
        const url = await getMediaStreamUrl(fileId, mediaType);
        return { fileId, url, success: true };
      } catch (error) {
        console.warn(`Failed to get ${mediaType} URL for ${fileId}:`, error);
        return { fileId, url: '', success: false };
      }
    });

    const fetchResults = await Promise.all(fetchPromises);

    for (const result of fetchResults) {
      if (result.success && result.url) {
        results.set(result.fileId, result.url);
      }
    }
  }

  return results;
}

/**
 * Create a URL refresher for long video playback.
 *
 * For videos longer than the URL expiration time, this creates a function
 * that automatically refreshes the URL before it expires.
 * @param fileId - UUID of the media file
 * @param onRefresh - Callback when URL is refreshed (receives new URL)
 * @param expiresIn - Initial expiration time in seconds
 * @returns Object with stop() method to cancel auto-refresh
 */
export function createUrlRefresher(
  fileId: string,
  onRefresh: (newUrl: string) => void,
  expiresIn: number
): { stop: () => void } {
  let timeoutId: ReturnType<typeof setTimeout> | null = null;

  const refresh = async () => {
    try {
      // An HLS session is refreshed by opening a new one: its token carries the expiry.
      const isHls = urlCache.get(getCacheKey(fileId, 'video'))?.delivery === 'hls';
      clearMediaUrlCache(fileId);
      const newUrl = isHls
        ? await openPlaybackSession(fileId, 'expired')
        : await getMediaStreamUrl(fileId, 'video');
      onRefresh(newUrl);

      // Get the new expiration from cache
      const cached = getCachedUrlInfo(fileId, 'video');
      if (cached) {
        const newExpiresIn = Math.floor((cached.expiresAt - Date.now()) / 1000);
        scheduleRefresh(newExpiresIn);
      }
    } catch (error) {
      console.error('Failed to refresh video URL:', error);
    }
  };

  const scheduleRefresh = (expiresInSeconds: number) => {
    // Refresh 30 seconds before expiration
    const refreshInMs = (expiresInSeconds - 30) * 1000;

    if (refreshInMs > 0) {
      timeoutId = setTimeout(() => void refresh(), refreshInMs);
    }
  };

  // Start the refresh cycle
  scheduleRefresh(expiresIn);

  return {
    stop: () => {
      if (timeoutId) {
        clearTimeout(timeoutId);
        timeoutId = null;
      }
    },
  };
}
