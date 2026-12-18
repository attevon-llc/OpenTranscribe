/**
 * The request `importTranscript` actually puts on the wire, seen through the real shared axios
 * instance and a real adapter. `imports.test.ts` mocks `post`, so it cannot see that the
 * instance's default `Content-Type: application/json` makes axios serialise a FormData body to
 * JSON (the server then answers 422 "file / format Field required").
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AxiosResponse, InternalAxiosRequestConfig } from 'axios';

vi.mock('$lib/edition', () => ({ isCloudEdition: false }));
vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import axiosInstance from '$lib/axios';
import { importTranscript } from './imports';

const originalAdapter = axiosInstance.defaults.adapter;

afterEach(() => {
  axiosInstance.defaults.adapter = originalAdapter;
});

describe('importTranscript on the wire', () => {
  it('sends a multipart FormData body, never a JSON string', async () => {
    let sent: InternalAxiosRequestConfig | undefined;
    axiosInstance.defaults.adapter = (config: InternalAxiosRequestConfig) => {
      sent = config;
      return Promise.resolve({
        status: 202,
        statusText: 'Accepted',
        data: { file_uuid: 'f' },
        headers: {},
        config,
      } as AxiosResponse);
    };

    await importTranscript(new File(['1\n00:00:00,000 --> 00:00:01,000\nhi\n'], 'a.srt'), {
      format: 'srt',
    });

    expect(sent?.data).toBeInstanceOf(FormData);
    const contentType = String(sent?.headers.get('Content-Type') ?? '');
    expect(contentType).not.toContain('application/json');
    const form = sent?.data as FormData;
    expect(form.get('format')).toBe('srt');
    expect((form.get('file') as File).name).toBe('a.srt');
  });
});
