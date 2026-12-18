/**
 * One home for each helper (layout standards L2 rule 5): the status label, `Retry-After` parsing,
 * the API error message, fixed-cadence polling and the HTTP client each live in one module. Every
 * scan below fails on a second copy; `detects each spelling` plants the copies it must catch and
 * the look-alikes it must leave alone.
 */
import { describe, it, expect } from 'vitest';
import fs from 'fs';
import { SRC, rel, walkSource } from '$styles/sourceTree';

const SOURCES = walkSource(SRC, /\.(ts|svelte)$/, {
  exclude: /\.(test|spec)\.ts$|\.d\.ts$/,
  skipDirs: ['test-mocks', '__mocks__', 'generated'],
}).map((file) => ({ file: rel(file), text: fs.readFileSync(file, 'utf8') }));

/** Files matching `pattern`, less the helper's own home and the allowlist. */
const copies = (pattern: RegExp, allowed: string[]) =>
  SOURCES.filter(({ file, text }) => !allowed.includes(file) && pattern.test(text)).map(
    ({ file }) => file
  );

/** A status-code to translation map: `completed: $t('common.completed')`. */
const STATUS_MAP = /\b(?:completed|in_progress|failed)\s*:\s*(?:\$t|get\(t\)|t)\(/;
/** `Retry-After` turned into a number by hand. */
const RETRY_AFTER = /(?:Number|parseInt|parseFloat)\([^()]*retry-after/i;
/** A second `getErrorMessage`. */
const ERROR_MESSAGE = /\bfunction getErrorMessage\b|\bconst getErrorMessage\s*=/;
/** A poll-and-load timer: `setInterval(() => void load(true), MS)` or `setInterval(pollX, MS)`. */
const POLL_TIMER = /setInterval\(\s*(?:\(\)\s*=>\s*void\s+\w+\(|\w*[Pp]oll\w*\s*,)/;
/** A request that does not go through `$lib/axios`. */
const RAW_REQUEST = /(?<![\w.$])fetch\(|\baxios\.(?:get|post|put|patch|delete|request)\(|\baxios\(/;

/** Deliberate bypasses of `$lib/axios`, each with its reason. */
const RAW_REQUEST_ALLOWED: Record<string, string> = {
  'lib/api/chatStream.ts': 'reads a streamed response body, which axios cannot',
  'lib/player/hlsRelease.ts': 'a keepalive beacon sent while the page unloads',
  'lib/gallery/thumbnailCache.ts': 'presigned storage URLs must not carry the app interceptors',
  'lib/services/upload/completion.ts':
    'PUTs a part to a presigned storage URL, which must not carry the app interceptors',
  'lib/services/upload/transfer.ts':
    'PUTs to a presigned storage URL, which must not carry the app interceptors',
};

describe('one home for each helper', () => {
  it('the status label map lives in $lib/fileStatus/statusLabel', () => {
    expect(copies(STATUS_MAP, ['lib/fileStatus/statusLabel.ts'])).toEqual([]);
  });

  it('Retry-After is parsed only by $lib/utils/retryAfter', () => {
    expect(copies(RETRY_AFTER, ['lib/utils/retryAfter.ts'])).toEqual([]);
  });

  it('getErrorMessage is defined only in $lib/utils/apiError', () => {
    expect(copies(ERROR_MESSAGE, ['lib/utils/apiError.ts'])).toEqual([]);
  });

  it('a poll-and-load timer is a $lib/utils/poller', () => {
    expect(copies(POLL_TIMER, ['lib/utils/poller.ts'])).toEqual([]);
  });

  it('requests go through $lib/axios, but for the listed bypasses', () => {
    expect(copies(RAW_REQUEST, Object.keys(RAW_REQUEST_ALLOWED))).toEqual([]);
    // Every allowlisted file still exists and still bypasses: a stale entry hides nothing.
    for (const file of Object.keys(RAW_REQUEST_ALLOWED)) {
      const source = SOURCES.find((s) => s.file === file);
      expect(source && RAW_REQUEST.test(source.text), file).toBe(true);
    }
  });

  it('detects each spelling', () => {
    expect(STATUS_MAP.test("completed: $t('common.completed'),")).toBe(true);
    expect(STATUS_MAP.test("in_progress: get(t)('fileStatus.inProgress')")).toBe(true);
    expect(STATUS_MAP.test("completed: 'common.completed',")).toBe(false);

    expect(RETRY_AFTER.test("Number(error.response?.headers?.['retry-after'])")).toBe(true);
    expect(RETRY_AFTER.test("parseInt(headers['Retry-After'], 10)")).toBe(true);
    expect(RETRY_AFTER.test("parseRetryAfter(headers?.['retry-after'])")).toBe(false);

    expect(ERROR_MESSAGE.test('export function getErrorMessage(error: unknown) {')).toBe(true);
    expect(ERROR_MESSAGE.test('const getErrorMessage = (e: unknown) => String(e);')).toBe(true);
    expect(ERROR_MESSAGE.test("import { getErrorMessage } from '$lib/utils/apiError';")).toBe(
      false
    );

    expect(POLL_TIMER.test('pollTimer = setInterval(() => void load(true), POLL_MS);')).toBe(true);
    expect(POLL_TIMER.test('timer = setInterval(pollIfVisible, POLL_MS);')).toBe(true);
    expect(POLL_TIMER.test('timer = setInterval(() => { left -= 1; }, 1000);')).toBe(false);

    expect(RAW_REQUEST.test('const r = await fetch(url);')).toBe(true);
    expect(RAW_REQUEST.test('await axios.put(presignedUrl, blob);')).toBe(true);
    expect(RAW_REQUEST.test('await axiosInstance.get(url); prefetch(id); axios.isCancel(e);')).toBe(
      false
    );
  });
});
