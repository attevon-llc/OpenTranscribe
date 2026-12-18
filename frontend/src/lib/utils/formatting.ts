/**
 * Single home for display formatting (dates, sizes, durations, relative time, subtitle
 * timestamps). A convention test (`conventions/formatters.convention.test.ts`) fails on a
 * same-named copy elsewhere; a component needing a different shape names its function for
 * what it does.
 *
 * Date helpers format in the APP locale (the language setting), never the browser's. Pass
 * `$locale` from a component so the text re-renders on a language switch; omitted, they read
 * the store's current value.
 */
import { get } from 'svelte/store';
import { locale as appLocale } from '$stores/app/locale';

import type { Translate } from '$lib/i18n';

const currentLocale = (locale?: string): string => locale || get(appLocale) || 'en';

/**
 * Formats a date string to a short date in the app locale.
 */
export function formatDate(dateStr: string, locale?: string): string {
  try {
    return new Date(dateStr).toLocaleDateString(currentLocale(locale));
  } catch {
    return dateStr;
  }
}

/**
 * Date and time in the app locale ("10/29/2026, 1:04:00 PM" for en-US) for an ISO string, a Date or
 * epoch milliseconds. Empty input returns `fallback` (default `''`), so a caller supplies its
 * own translated "never" / "n/a" text instead of re-implementing the formatter around it.
 * An unparseable value is returned as typed rather than rendered as "Invalid Date".
 */
export function formatDateTime(
  value: string | number | Date | null | undefined,
  fallback = '',
  locale?: string
): string {
  if (value === null || value === undefined || value === '') return fallback;
  const date = value instanceof Date ? value : new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString(currentLocale(locale));
}

/**
 * Binary file size with one decimal: 0 -> "0 B", 1536 -> "1.5 KB", 1048576 -> "1.0 MB".
 * Non-finite or negative input -> "0 B".
 */
export function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  const k = 1024;
  const i = Math.min(Math.max(Math.floor(Math.log(bytes) / Math.log(k)), 0), units.length - 1);
  return `${(bytes / Math.pow(k, i)).toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

/**
 * Coarse "5 minutes ago" label through the caller's translator (`notifications.*` keys).
 * `now` is passed in so a ticking store re-renders the label.
 */
export function formatRelativeTime(date: Date, now: number, t: Translate): string {
  const diff = Math.floor((now - new Date(date).getTime()) / 1000);
  if (diff < 60) return t('notifications.justNow');
  if (diff < 3600) return t('notifications.minutesAgo', { count: Math.floor(diff / 60) });
  if (diff < 86400) return t('notifications.hoursAgo', { count: Math.floor(diff / 3600) });
  return t('notifications.daysAgo', { count: Math.floor(diff / 86400) });
}

/**
 * Returns 1-2 character initials from a name or email.
 */
export function getInitials(name: string | null, email: string): string {
  if (name) {
    return name
      .split(' ')
      .filter(Boolean)
      .map((n) => n[0])
      .join('')
      .toUpperCase()
      .slice(0, 2);
  }
  return email ? email.charAt(0).toUpperCase() : '?';
}

/**
 * Formats a duration in seconds for video player UI (HH:MM:SS or MM:SS format).
 * `padHours` always emits the `HH:` part so a live timer keeps one width across the hour mark.
 * @param {number} totalSeconds - The duration in seconds.
 * @returns {string} The formatted duration string.
 */
export function formatDuration(
  totalSeconds: number,
  { padHours = false }: { padHours?: boolean } = {}
): string {
  if (isNaN(totalSeconds) || totalSeconds < 0) {
    return '00:00';
  }

  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = Math.floor(totalSeconds % 60);

  const paddedMinutes = String(minutes).padStart(2, '0');
  const paddedSeconds = String(seconds).padStart(2, '0');

  if (hours > 0 || padHours) {
    const paddedHours = String(hours).padStart(2, '0');
    return `${paddedHours}:${paddedMinutes}:${paddedSeconds}`;
  } else {
    return `${paddedMinutes}:${paddedSeconds}`;
  }
}

/**
 * Splits a duration in seconds into time parts, clamping invalid input to zero.
 * Shared internal helper for the clock/timestamp formatters below.
 */
function splitTime(totalSeconds: number): {
  hours: number;
  minutes: number;
  seconds: number;
  millis: number;
} {
  const s = isNaN(totalSeconds) || totalSeconds < 0 ? 0 : totalSeconds;
  return {
    hours: Math.floor(s / 3600),
    minutes: Math.floor((s % 3600) / 60),
    seconds: Math.floor(s % 60),
    millis: Math.floor((s % 1) * 1000),
  };
}

/**
 * Unpadded-minute clock for inline transcript/comment/playback labels.
 * e.g. 5 -> "0:05", 65 -> "1:05", 3661 -> "1:01:01". Invalid, `null`, or
 * `undefined` input -> "0:00".
 * Use this where the UI shows a compact running time; use {@link formatDuration}
 * where 2-digit-padded minutes are expected (e.g. "01:05").
 */
export function formatClock(totalSeconds: number | null | undefined): string {
  const { hours, minutes, seconds } = splitTime(totalSeconds ?? NaN);
  const ss = String(seconds).padStart(2, '0');
  return hours > 0 ? `${hours}:${String(minutes).padStart(2, '0')}:${ss}` : `${minutes}:${ss}`;
}

/**
 * The inverse of {@link formatClock}: `"83"`, `"1:23"`, `"01:23"`, `"1:02:03"` and
 * `"1:23.5"` -> seconds. Minutes and seconds after the first part must be under 60.
 * Arabic-Indic digits are accepted. Anything else -> `null`.
 */
export function parseClock(input: string): number | null {
  const text = input
    .trim()
    .replace(/[٠-٩]/g, (d) => String(d.charCodeAt(0) - 0x0660))
    .replace(/[٫]/g, '.');
  if (!/^\d+(:\d{1,2}){0,2}(\.\d+)?$/.test(text)) return null;
  const parts = text.split(':').map(Number);
  if (parts.slice(1).some((p) => p >= 60)) return null;
  return parts.reduce((total, part) => total * 60 + part, 0);
}

/**
 * Local wall-clock time (hour and minute, no seconds) of an ISO-8601 instant, in the
 * user's locale. An unparseable value is returned unchanged.
 */
export function formatTimeOfDay(iso: string, locale?: string): string {
  const date = new Date(iso);
  if (isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat(currentLocale(locale), {
    hour: '2-digit',
    minute: '2-digit',
  }).format(date);
}

/**
 * Compact `Xh Ym`/`Ym Zs`/`Zs` duration, the "how long did this take" idiom
 * (issue #753's notification duration chip; e.g. `125` -> `"2m 5s"`,
 * `45` -> `"45s"`, `3660` -> `"1h 1m"`). Unlike {@link formatDuration}/
 * {@link formatClock} this omits zero units entirely rather than padding —
 * intentionally different. {@link formatEta} wraps it with a no-ETA guard.
 */
export function formatCompactDuration(totalSeconds: number): string {
  const seconds = Math.round(isNaN(totalSeconds) || totalSeconds < 0 ? 0 : totalSeconds);
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  const secs = seconds % 60;
  if (minutes < 60) return secs > 0 ? `${minutes}m ${secs}s` : `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  const mins = minutes % 60;
  return mins > 0 ? `${hours}h ${mins}m` : `${hours}h`;
}

/**
 * ETA text, `''` when there is none to show (null, zero or negative): `125` -> `"2m 5s"`.
 * Callers test the result for truthiness to decide whether to render the label.
 */
export function formatEta(seconds: number | null | undefined): string {
  return seconds == null || seconds <= 0 ? '' : formatCompactDuration(seconds);
}

/**
 * Elapsed time with every unit below the largest kept: `3605` -> `"1h 0m 5s"`, `65` ->
 * `"1m 5s"`, zero or invalid -> `"0s"`.
 */
export function formatElapsed(totalSeconds: number): string {
  if (!totalSeconds) return '0s';
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const secs = Math.floor(totalSeconds % 60);
  let result = '';
  if (hours > 0) result += `${hours}h `;
  if (minutes > 0 || hours > 0) result += `${minutes}m `;
  result += `${secs}s`;
  return result;
}

/**
 * Audit-log timestamp in the app locale. One formatter call with Latin digits, meant for an
 * LTR cell: concatenating a date and a time formatted separately put strong right-to-left
 * characters of the Arabic locale between the two, and the browser reordered the pieces (the
 * date read "2513:04:32 10/"). An unparseable value is returned unchanged.
 */
export function formatAuditTimestamp(
  value: string,
  locale?: string,
  { withYear = false }: { withYear?: boolean } = {}
): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return (
    date
      .toLocaleString(currentLocale(locale), {
        numberingSystem: 'latn',
        ...(withYear ? { year: '2-digit' } : {}),
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hour12: false,
      })
      // The Arabic locale inserts a right-to-left mark after the day, which re-orders the
      // slash and the month inside the LTR cell; the cell's own direction is what we want.
      .replace(/[\u200e\u200f]/g, '')
  );
}

/**
 * Live player time with decimal milliseconds (padded minutes).
 * e.g. 3.25 -> "00:03.250", 3661.5 -> "01:01:01.500". Invalid input -> "00:00.000".
 */
export function formatTimeWithMillis(totalSeconds: number): string {
  const { hours, minutes, seconds, millis } = splitTime(totalSeconds);
  const body = `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}.${String(
    millis
  ).padStart(3, '0')}`;
  return hours > 0 ? `${String(hours).padStart(2, '0')}:${body}` : body;
}

/**
 * SRT cue timestamp: "HH:MM:SS,mmm" (comma separator). Always emits full padded
 * hours, which SRT requires even under one hour. Invalid input -> "00:00:00,000".
 */
export function formatSrtTimestamp(totalSeconds: number): string {
  const { hours, minutes, seconds, millis } = splitTime(totalSeconds);
  return (
    `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}:` +
    `${String(seconds).padStart(2, '0')},${String(millis).padStart(3, '0')}`
  );
}

/**
 * WebVTT cue timestamp: "HH:MM:SS.mmm" (dot separator). Always emits full padded
 * hours, which VTT requires. Invalid input -> "00:00:00.000".
 */
export function formatVttTimestamp(totalSeconds: number): string {
  return formatSrtTimestamp(totalSeconds).replace(',', '.');
}

/**
 * Task progress (a backend `float` in 0..1) as an integer percentage 0-100.
 *
 * Guards three real failure modes in `TasksGrid.svelte` / `FileDetailModal.svelte`,
 * which each rendered `task.progress * 100` inline from an `any`-typed prop:
 *
 *  - **Missing/`null`/`NaN` → 0**, not `NaN`. `TasksGrid` had no guard at all, so a
 *    task row without `progress` rendered `style="width: NaN%"` (an invalid
 *    declaration the browser drops, leaving a zero-width bar and `NaN%` text).
 *    `FileDetailModal` guarded `!== undefined`, which `null` PASSES, so a nullable
 *    `progress` would have printed `Math.round(null * 100)` = "0%" — a plausible
 *    value, which is worse than a visibly broken one.
 *  - **Out-of-range → clamped.** The backend reported a hardcoded `0.5` for eleven
 *    months before it started reporting truthfully; if it ever switches to a 0-100
 *    scale, an unclamped `* 100` renders a 5000%-wide bar and no test fails.
 *    Clamping bounds the damage to "pinned at 100%", which is visible and safe.
 *
 * Deliberately does NOT try to auto-detect the scale: silently reinterpreting
 * `1` as either "1%" or "100%" would hide a contract change instead of surfacing it.
 */
export function taskProgressPercent(progress: unknown): number {
  const value = typeof progress === 'number' ? progress : Number.NaN;
  if (!Number.isFinite(value)) return 0;
  return Math.min(100, Math.max(0, Math.round(value * 100)));
}

/**
 * Translation key + plural count for a rate-limit "try again in..." hint
 * (issue #788). Returns a key rather than a rendered string so the caller
 * supplies the actual translation via `$t(key, { count })` — this file stays
 * i18n-agnostic like every other formatter here, and i18next's `_one`/`_other`
 * plural suffixes need the real `count` value at call time, not baked in here.
 *
 * Deliberately STATIC, not a live countdown (issue #788 J7): a ticking label
 * would re-announce on every assistive-tech pass since the toast/error region
 * is `role="alert"`/`role="status"`. One number, chosen once, is both simpler
 * and more accessible than a per-second re-render.
 *
 * @param seconds Seconds to wait, as parsed from a `Retry-After` header.
 *   Non-finite or non-positive input is clamped to 1 second — "try again in a
 *   moment" is safer than a nonsensical "in -3 seconds" or "in NaN seconds".
 */
export function retryWaitLabel(seconds: number): { key: string; count: number } {
  const clamped = Number.isFinite(seconds) ? Math.max(1, Math.round(seconds)) : 1;
  if (clamped < 60) {
    return { key: 'common.retryAfterSeconds', count: clamped };
  }
  const minutes = Math.max(1, Math.round(clamped / 60));
  return { key: 'common.retryAfterMinutes', count: minutes };
}

/**
 * Render ISO language codes as names in the reader's own language.
 *
 * Purely presentational, and one of the approved client-side transforms: it is
 * `Intl.*` locale formatting over data the backend already sent, not a business
 * rule. The backend deliberately sends codes rather than names — a name is a
 * display choice that depends on who is reading.
 *
 * Falls back to the raw code for anything `Intl.DisplayNames` does not know, and
 * for the whole call if the runtime lacks it, so an unrecognised code degrades to
 * "es" rather than disappearing. A language silently dropped from this list would
 * understate the warning it appears in.
 *
 * @param codes ISO 639-1 codes, e.g. `['es', 'fr']`.
 * @param locale BCP-47 locale to render the names in; defaults to the browser's.
 * @returns A localized, comma-joined list, or `''` when `codes` is empty.
 */
export function formatLanguageNames(codes: string[], locale?: string): string {
  if (!codes.length) return '';

  let display: Intl.DisplayNames | null = null;
  try {
    display = new Intl.DisplayNames([locale ?? navigator.language], { type: 'language' });
  } catch {
    display = null;
  }

  const names = codes.map((code) => {
    if (!display) return code;
    try {
      return display.of(code) ?? code;
    } catch {
      return code;
    }
  });

  return names.join(', ');
}

/**
 * How long ago a file was uploaded, in the reader's language ("2 hours ago", "قبل ساعتين").
 *
 * The server's `formatted_file_age` is English text; this is the client-side `Intl` replacement.
 * Returns `''` for a missing or unparseable time so callers can fall back to the server text.
 *
 * @param uploadTime ISO timestamp (or Date) of the upload.
 * @param locale BCP-47 locale of the interface.
 * @param now Epoch milliseconds to measure against (injectable for tests and ticking labels).
 */
export function formatFileAge(
  uploadTime: string | Date | null | undefined,
  locale?: string,
  now: number = Date.now()
): string {
  if (!uploadTime) return '';
  const then = new Date(uploadTime).getTime();
  if (!Number.isFinite(then)) return '';
  const seconds = Math.max(0, Math.floor((now - then) / 1000));
  const units: Array<[Intl.RelativeTimeFormatUnit, number]> = [
    ['day', 86400],
    ['hour', 3600],
    ['minute', 60],
  ];
  const formatter = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
  for (const [unit, size] of units) {
    if (seconds >= size) return formatter.format(-Math.floor(seconds / size), unit);
  }
  return formatter.format(0, 'second');
}

/**
 * A task's processing time as locale-aware units ("1 min 5 sec"), from the two timestamps the
 * server already sends, instead of its English `formatted_processing_time`. `''` when either
 * time is missing or the range is negative.
 */
export function formatProcessingTime(
  start: string | Date | null | undefined,
  end: string | Date | null | undefined,
  locale?: string
): string {
  if (!start || !end) return '';
  const total = Math.round((new Date(end).getTime() - new Date(start).getTime()) / 1000);
  if (!Number.isFinite(total) || total < 0) return '';
  const part = (value: number, unit: 'hour' | 'minute' | 'second') =>
    new Intl.NumberFormat(locale, { style: 'unit', unit, unitDisplay: 'narrow' }).format(value);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  const parts: string[] = [];
  if (hours) parts.push(part(hours, 'hour'));
  if (hours || minutes) parts.push(part(minutes, 'minute'));
  parts.push(part(seconds, 'second'));
  return parts.join(' ');
}
