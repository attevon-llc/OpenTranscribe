import axios from 'axios';
import { get } from 'svelte/store';
import { t } from '$stores/locale';
import { getErrorMessage } from '$lib/utils/apiError';

/** Duration as `2m 30s`; empty while there is nothing meaningful to show yet. */
export function formatTimeRemaining(ms: number): string {
  if (!ms || ms <= 0) return '';

  const seconds = Math.ceil(ms / 1000);
  if (seconds < 60) return `${seconds}s`;

  const minutes = Math.floor(seconds / 60);
  const remainingSeconds = seconds % 60;

  if (minutes < 60) {
    return remainingSeconds > 0 ? `${minutes}m ${remainingSeconds}s` : `${minutes}m`;
  }

  const hours = Math.floor(minutes / 60);
  const remainingMinutes = minutes % 60;
  return `${hours}h ${remainingMinutes}m`;
}

export function getSourceName(source: File | string | Blob): string {
  if (source instanceof File) {
    return source.name;
  } else if (typeof source === 'string') {
    try {
      const url = new URL(source);
      // Try to extract YouTube video title or use a more descriptive name
      if (url.hostname.includes('youtube.com') || url.hostname.includes('youtu.be')) {
        return get(t)('upload.youtubeVideo');
      }
      return url.pathname.split('/').pop() || get(t)('upload.videoUrl');
    } catch {
      return get(t)('upload.videoUrl');
    }
  } else {
    // Blob (recording)
    return `recording_${new Date().toISOString().replace(/[:.]/g, '-')}.webm`;
  }
}

/**
 * Why an upload failed: the cancel sentence for a cancelled request, otherwise the shared API
 * error message (translated refusals first, then the server's words, then the client's).
 */
export function uploadErrorMessage(error: unknown): string {
  if (axios.isCancel(error)) {
    return get(t)('upload.cancelled');
  }
  return getErrorMessage(error, get(t)('common.unknownError'));
}

/**
 * True when the server refused the consent notice sent with the upload (409
 * `consent_notice_outdated` or `consent_notice_required`). A retry of the same request would be
 * refused the same way, so the caller stops and asks the person to start again.
 */
export function isConsentNoticeProblem(error: unknown): boolean {
  const detail = (error as { response?: { status?: number; data?: { detail?: unknown } } })
    ?.response?.data?.detail as { code?: unknown } | undefined;
  return detail?.code === 'consent_notice_outdated' || detail?.code === 'consent_notice_required';
}
