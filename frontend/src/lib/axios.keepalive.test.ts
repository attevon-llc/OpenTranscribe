/**
 * A request that asks for `fetchOptions.keepalive` is sent over fetch (D-069 b).
 *
 * XHR, axios's browser default, has no keepalive and is cancelled when the page unloads. The
 * session refresh sends keepalive so that a reload mid-refresh still stores the rotated cookie;
 * over XHR the flag would be dropped without a word and the session would end on the next page.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import axios, { type AxiosAdapter, type InternalAxiosRequestConfig } from 'axios';

vi.mock('$lib/edition', () => ({ isCloudEdition: false }));

import axiosInstance, { pickAdapter } from '$lib/axios';

function config(fetchOptions?: Record<string, unknown>): InternalAxiosRequestConfig {
  return {
    url: '/x',
    headers: new axios.AxiosHeaders(),
    fetchOptions,
  } as InternalAxiosRequestConfig;
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('pickAdapter', () => {
  it('is the instance transport', () => {
    expect(axiosInstance.defaults.adapter).toBe(pickAdapter);
  });

  it.each([
    ['a keepalive request goes over fetch', { keepalive: true }, 'fetch'],
    ['any other request keeps the default', undefined, 'default'],
    ['keepalive false keeps the default', { keepalive: false }, 'default'],
  ])('%s', async (_label, fetchOptions, expected) => {
    const used: string[] = [];
    vi.spyOn(axios, 'getAdapter').mockImplementation((name) => {
      const adapter: AxiosAdapter = async (c) => {
        used.push(name === 'fetch' ? 'fetch' : 'default');
        return { data: null, status: 200, statusText: 'OK', headers: {}, config: c };
      };
      return adapter;
    });

    await pickAdapter(config(fetchOptions));

    expect(used).toEqual([expected]);
  });
});
