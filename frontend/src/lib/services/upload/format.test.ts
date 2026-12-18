import { describe, it, expect, vi } from 'vitest';

vi.mock('axios', () => ({
  default: { isCancel: (e: unknown) => (e as { cancel?: boolean })?.cancel === true },
}));
vi.mock('$lib/axios');
vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import {
  formatTimeRemaining,
  getSourceName,
  isConsentNoticeProblem,
  uploadErrorMessage,
} from './format';

describe('formatTimeRemaining', () => {
  it.each([
    [0, ''],
    [-5, ''],
    [1500, '2s'],
    [60_000, '1m'],
    [90_000, '1m 30s'],
    [3_660_000, '1h 1m'],
  ])('%i ms -> %s', (ms, expected) => {
    expect(formatTimeRemaining(ms)).toBe(expected);
  });
});

describe('getSourceName', () => {
  it('uses the file name', () => {
    expect(getSourceName(new File(['a'], 'talk.mp3'))).toBe('talk.mp3');
  });
  it('names YouTube urls generically and others by last path segment', () => {
    expect(getSourceName('https://youtu.be/abc')).toBe('upload.youtubeVideo');
    expect(getSourceName('https://example.com/a/clip.mp4')).toBe('clip.mp4');
    expect(getSourceName('not a url')).toBe('upload.videoUrl');
  });
  it('timestamps a recording blob', () => {
    expect(getSourceName(new Blob(['x']))).toMatch(/^recording_.*\.webm$/);
  });
});

describe('uploadErrorMessage', () => {
  it('prefers cancel, then server detail, then message, then fallback', () => {
    expect(uploadErrorMessage({ cancel: true })).toBe('upload.cancelled');
    expect(uploadErrorMessage({ response: { data: { detail: 'boom' } }, message: 'm' })).toBe(
      'boom'
    );
    expect(uploadErrorMessage({ message: 'm' })).toBe('m');
    expect(uploadErrorMessage({})).toBe('common.unknownError');
  });

  it('translates a refusal with a known code instead of echoing the server sentence', () => {
    const refusal = {
      response: {
        data: { detail: { code: 'summary_in_progress', message: 'A summary is already running' } },
      },
    };
    expect(uploadErrorMessage(refusal)).toBe('summary.alreadyInProgress');
  });
});

describe('isConsentNoticeProblem', () => {
  const refused = (code: string) => ({ response: { status: 409, data: { detail: { code } } } });

  it('is true for a refused or missing consent notice, which a retry cannot fix', () => {
    expect(isConsentNoticeProblem(refused('consent_notice_outdated'))).toBe(true);
    expect(isConsentNoticeProblem(refused('consent_notice_required'))).toBe(true);
  });

  it('is false for any other failure', () => {
    expect(isConsentNoticeProblem(refused('something_else'))).toBe(false);
    expect(isConsentNoticeProblem({ response: { data: { detail: 'plain text' } } })).toBe(false);
    expect(isConsentNoticeProblem(new Error('network'))).toBe(false);
    expect(isConsentNoticeProblem(undefined)).toBe(false);
  });
});
